#!/usr/bin/env python3
"""Read a UHPPOTE-compatible controller via UDP (read-only commands only):
device info, clock, door settings, cards and events.

Usage:  python3 tools/read_device.py --sn 423000001 --ip 192.168.1.50 [--out ./backup]
Writes geraet.json, karten.csv and ereignisse.csv to --out.
Only read commands are sent (0x94, 0x32, 0x82, 0x58, 0x5C, 0x20, 0xB0, 0xB4).
"""
import argparse
import csv
import json
import os
import socket
import struct

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--sn', type=int, required=True, help='serial number of the controller')
ap.add_argument('--ip', required=True, help='IP address of the controller')
ap.add_argument('--port', type=int, default=60000)
ap.add_argument('--out', default='.', help='output folder')
args = ap.parse_args()

SN, ADDR = args.sn, (args.ip, args.port)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.settimeout(2)


def req(fn, payload=b''):
    p = bytearray(64)
    p[0], p[1] = 0x17, fn
    p[4:8] = struct.pack('<I', SN)
    p[8:8 + len(payload)] = payload
    for _ in range(3):
        s.sendto(bytes(p), ADDR)
        try:
            d, _ = s.recvfrom(2048)
            if d[1] == fn:
                return d
        except socket.timeout:
            pass
    raise RuntimeError(f'no answer to 0x{fn:02x}')


def u32(d, o):
    return struct.unpack('<I', d[o:o + 4])[0]


def dt(b):
    h = b.hex()
    return f'{h[0:4]}-{h[4:6]}-{h[6:8]} {h[8:10]}:{h[10:12]}:{h[12:14]}'


def date(b):
    h = b.hex()
    return f'{h[0:4]}-{h[4:6]}-{h[6:8]}'


info = req(0x94)
res = {'sn': u32(info, 4), 'ip': socket.inet_ntoa(info[8:12]), 'mask': socket.inet_ntoa(info[12:16]),
       'gw': socket.inet_ntoa(info[16:20]), 'mac': ':'.join(f'{x:02x}' for x in info[20:26]),
       'version': info[26:28].hex(), 'datum': date(info[28:32]), 'uhr': dt(req(0x32)[8:15])}
modes = {1: 'normal offen', 2: 'normal zu', 3: 'gesteuert'}
res['tueren'] = []
for door in range(1, 5):
    d = req(0x82, bytes([door]))
    res['tueren'].append({'tuer': d[8], 'modus': modes.get(d[9], d[9]), 'oeffnungszeit_s': d[10]})

n = u32(req(0x58), 8)
res['karten_anzahl'] = n
cards, i = [], 1
while len(cards) < n and i < n + 500:
    d = req(0x5C, struct.pack('<I', i))
    c = u32(d, 8)
    if c == 0:
        break
    if c != 0xFFFFFFFF:
        cards.append({'index': i, 'karte': c, 'von': date(d[12:16]), 'bis': date(d[16:20]),
                      'tuer1': d[20], 'tuer2': d[21], 'tuer3': d[22], 'tuer4': d[23],
                      'pin': d[24] | d[25] << 8 | d[26] << 16})
    i += 1

types = {0: 'keine', 1: 'Karte', 2: 'Tür', 3: 'Alarm', 0xff: 'überschrieben'}
last = u32(req(0x20), 8)
events = []
for i in range(1, last + 1):
    d = req(0xB0, struct.pack('<I', i))
    events.append({'index': u32(d, 8), 'typ': types.get(d[12], d[12]), 'erlaubt': d[13], 'tuer': d[14],
                   'richtung': 'rein' if d[15] == 1 else 'raus', 'karte': u32(d, 16), 'zeit': dt(d[20:27]),
                   'grund': d[27]})
res['ereignisse_anzahl'] = last
res['event_lesezeiger'] = u32(req(0xB4), 8)

os.makedirs(args.out, exist_ok=True)
json.dump(res, open(os.path.join(args.out, 'geraet.json'), 'w'), indent=2, ensure_ascii=False)
for name, rows in (('karten.csv', cards), ('ereignisse.csv', events)):
    with open(os.path.join(args.out, name), 'w', newline='') as f:
        if rows:
            w = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter=';')
            w.writeheader()
            w.writerows(rows)
print(json.dumps(res, indent=1, ensure_ascii=False))
print(len(cards), 'Karten gelesen,', len(events), 'Ereignisse')
