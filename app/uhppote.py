"""Minimal UHPPOTE UDP client (port 60000) for Wiegand-to-TCP/IP access controllers
(Shenzhen Weigeng / WGACCESS boards, sold e.g. as UHPPOTE UT0311-L0x and under many other brands).

Every request carries the serial number of the target device. A device with a different
serial number ignores it, even when sent as broadcast.
"""
import os
import socket
import struct
import threading
from datetime import datetime

# Write lock: devices listed here are only ever READ, never written – e.g. a production
# controller you want to monitor without any risk. Every write method checks this.
# READ_ONLY_SN / READ_ONLY_IP: comma-separated lists, e.g. READ_ONLY_SN=423000001,423000002
WRITE_FORBIDDEN_SN = {int(x) for x in os.environ.get('READ_ONLY_SN', '').replace(' ', '').split(',') if x}
WRITE_FORBIDDEN_IP = {x for x in os.environ.get('READ_ONLY_IP', '').replace(' ', '').split(',') if x}


class ControllerError(Exception):
    pass


def _bcd(s: str) -> bytes:
    return bytes.fromhex(s)


def _dt(b: bytes) -> str:
    h = b.hex()
    if h.strip('0') == '':
        return ''
    return f'{h[0:4]}-{h[4:6]}-{h[6:8]} {h[8:10]}:{h[10:12]}:{h[12:14]}'


def _date(b: bytes) -> str:
    h = b.hex()
    return f'{h[0:4]}-{h[4:6]}-{h[6:8]}'


class Controller:
    def __init__(self, sn: int, ip: str, port: int = 60000, timeout: float = 2.0, read_only: bool = False):
        self.sn, self.addr, self.timeout = sn, (ip, port), timeout
        self.read_only = read_only or sn in WRITE_FORBIDDEN_SN or ip in WRITE_FORBIDDEN_IP
        self.lock = threading.Lock()

    def _write_ok(self):
        if self.read_only:
            raise ControllerError(f'Gerät SN {self.sn} / {self.addr[0]} ist schreibgeschützt (READ_ONLY): nur lesen.')

    def _req(self, fn: int, payload: bytes = b'') -> bytes:
        p = bytearray(64)
        p[0], p[1] = 0x17, fn
        p[4:8] = struct.pack('<I', self.sn)
        p[8:8 + len(payload)] = payload
        with self.lock:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(self.timeout)
            try:
                for _ in range(3):
                    s.sendto(bytes(p), self.addr)
                    try:
                        while True:
                            d, _ = s.recvfrom(2048)
                            if len(d) == 64 and d[1] == fn and struct.unpack('<I', d[4:8])[0] == self.sn:
                                return d
                    except socket.timeout:
                        continue
            finally:
                s.close()
        raise ControllerError(f'Keine Antwort vom Gerät auf Befehl 0x{fn:02x}')

    @staticmethod
    def _u32(d, o):
        return struct.unpack('<I', d[o:o + 4])[0]

    # --- lesen -----------------------------------------------------------
    def info(self) -> dict:
        d = self._req(0x94)
        return {'sn': self._u32(d, 4), 'ip': socket.inet_ntoa(d[8:12]), 'mask': socket.inet_ntoa(d[12:16]),
                'gw': socket.inet_ntoa(d[16:20]), 'mac': ':'.join(f'{x:02x}' for x in d[20:26]),
                'version': d[26:28].hex(), 'date': _date(d[28:32])}

    def get_time(self) -> str:
        return _dt(self._req(0x32)[8:15])

    def status(self) -> dict:
        d = self._req(0x20)
        return {'last_event': self._u32(d, 8), 'doors_open': list(d[28:32]), 'buttons': list(d[32:36]),
                'system_error': d[36], 'relays': d[49], 'inputs': d[50]}

    def door_control(self, door: int) -> dict:
        d = self._req(0x82, bytes([door]))
        return {'door': d[8], 'mode': d[9], 'delay': d[10]}

    def time_profile(self, pid: int):
        d = self._req(0x98, bytes([pid]))
        if d[8] != pid:
            return None
        return {'id': pid, 'from': _date(d[9:13]), 'to': _date(d[13:17]), 'weekdays': list(d[17:24]),
                'segments': [(d[24 + 4 * i:26 + 4 * i].hex(), d[26 + 4 * i:28 + 4 * i].hex()) for i in range(3)],
                'linked': d[36], 'raw': d[8:37].hex()}

    def card_count(self) -> int:
        return self._u32(self._req(0x58), 8)

    def _card(self, d) -> dict:
        return {'card': self._u32(d, 8), 'from': _date(d[12:16]), 'to': _date(d[16:20]),
                'doors': [d[20], d[21], d[22], d[23]], 'pin': d[24] | d[25] << 8 | d[26] << 16}

    def get_card(self, card: int):
        d = self._req(0x5A, struct.pack('<I', card))
        c = self._u32(d, 8)
        return None if c in (0, 0xFFFFFFFF) else self._card(d)

    def all_cards(self) -> list:
        n = self.card_count()
        out, i = [], 1
        while len(out) < n and i < n + 2000:
            d = self._req(0x5C, struct.pack('<I', i))
            c = self._u32(d, 8)
            if c == 0:
                break
            if c != 0xFFFFFFFF:
                out.append(self._card(d))
            i += 1
        return out

    def event(self, index: int) -> dict:
        d = self._req(0xB0, struct.pack('<I', index))
        return {'index': self._u32(d, 8), 'type': d[12], 'granted': d[13], 'door': d[14],
                'direction': d[15], 'card': self._u32(d, 16), 'time': _dt(d[20:27]), 'reason': d[27]}

    # --- schreiben -------------------------------------------------------
    def put_card(self, card: int, doors, valid_from: str, valid_to: str, pin: int = 0) -> bool:
        """doors: je Tür 0 = nein, 1 = ja, 2–254 = Nummer eines Zeitprofils."""
        self._write_ok()
        payload = (struct.pack('<I', card) + _bcd(valid_from.replace('-', '')) + _bcd(valid_to.replace('-', ''))
                   + bytes(int(x) if 0 <= int(x) <= 254 else 1 for x in doors)
                   + bytes([pin & 0xff, (pin >> 8) & 0xff, (pin >> 16) & 0xff]))
        return self._req(0x50, payload)[8] == 1

    def delete_card(self, card: int) -> bool:
        self._write_ok()
        return self._req(0x52, struct.pack('<I', card))[8] == 1

    def delete_all_cards(self) -> bool:
        self._write_ok()
        return self._req(0x54, bytes.fromhex('55aaaa55'))[8] == 1

    def set_door_control(self, door: int, mode: int, delay: int) -> dict:
        self._write_ok()
        d = self._req(0x80, bytes([door, mode, delay]))
        return {'door': d[8], 'mode': d[9], 'delay': d[10]}

    def set_time_profile(self, raw_hex: str) -> bool:
        """raw_hex: Profil-Bytes wie von time_profile()['raw'] (ID, Datum, Wochentage, Segmente, Verknüpfung)."""
        self._write_ok()
        return self._req(0x88, bytes.fromhex(raw_hex))[8] == 1

    def open_door(self, door: int) -> bool:
        self._write_ok()
        return self._req(0x40, bytes([door]))[8] == 1

    def set_time(self, when: datetime = None) -> str:
        self._write_ok()
        when = when or datetime.now()
        return _dt(self._req(0x30, _bcd(when.strftime('%Y%m%d%H%M%S')))[8:15])
