#!/usr/bin/env python3
"""Write cards from a CSV to a UHPPOTE-compatible controller (put-card 0x50).

Usage:  python3 tools/cards_from_csv.py --sn 423000001 --ip 192.168.1.50 cards.csv [--dry]

CSV (semicolon separated, see examples/benutzer.example.csv):
    UserID;CardNO;Name;Door1;Door2;Door3;Door4      (door values: Allow / Forbid)
Validity 2016-01-01 – 2029-12-31 (override with --from/--to), no PIN unless --pin.
The UDP protocol cannot store names; they stay in the CSV / in the web app.
"""
import argparse
import csv
import socket
import struct

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--sn', type=int, required=True)
ap.add_argument('--ip', required=True)
ap.add_argument('--port', type=int, default=60000)
ap.add_argument('--from', dest='vfrom', default='2016-01-01')
ap.add_argument('--to', dest='vto', default='2029-12-31')
ap.add_argument('--pin', type=int, default=0)
ap.add_argument('--doors', default='Door1,Door2,Door3,Door4', help='names of the door columns')
ap.add_argument('--dry', action='store_true', help='only show what would be written')
ap.add_argument('csv')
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


VON, BIS = bytes.fromhex(args.vfrom.replace('-', '')), bytes.fromhex(args.vto.replace('-', ''))
PIN = bytes([args.pin & 0xff, (args.pin >> 8) & 0xff, (args.pin >> 16) & 0xff])
cols = [c.strip() for c in args.doors.split(',')]
ok = err = 0
for r in csv.DictReader(open(args.csv, encoding='utf-8'), delimiter=';'):
    doors = [1 if r.get(k) == 'Allow' else 0 for k in cols]
    if args.dry:
        print('PLAN', r['CardNO'], doors, r.get('Name', ''))
        continue
    d = req(0x50, struct.pack('<I', int(r['CardNO'])) + VON + BIS + bytes(doors) + PIN)
    if d[8] == 1:
        ok += 1
    else:
        err += 1
        print('FEHLER', r['CardNO'], r.get('Name', ''))
if not args.dry:
    print(ok, 'geschrieben,', err, 'Fehler. Karten im Gerät jetzt:', struct.unpack('<I', req(0x58)[8:12])[0])
