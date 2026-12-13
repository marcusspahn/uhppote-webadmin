#!/usr/bin/env python3
"""Tiny UDP emulator of a 4-door UHPPOTE controller – try the web app without hardware.

Usage:  python3 tools/emulator.py [--sn 423000001] [--bind 127.0.0.1] [--port 60000]
Then start the app with CONTROLLER_SN=<sn> CONTROLLER_IP=127.0.0.1.
Supports: 0x94 info, 0x20 status, 0x30/0x32 time, 0x40 open door, 0x50/0x52/0x54 cards,
0x58 card count, 0x5A card by number, 0x5C card by index, 0x80/0x82 door control,
0x98 time profile, 0xB0 event, 0xB4 event index. Every "open door" creates an event.
State is kept in memory only.
"""
import argparse
import socket
import struct
from datetime import datetime

ap = argparse.ArgumentParser()
ap.add_argument('--sn', type=int, default=423000001)
ap.add_argument('--bind', default='127.0.0.1')
ap.add_argument('--port', type=int, default=60000)
args = ap.parse_args()

cards = {}                      # card -> bytes 12..27 (from, to, doors, pin)
doors = {i: [3, 3] for i in range(1, 5)}
events = []                     # list of 64-byte event payloads (bytes 8..)


def bcd_now():
    return bytes.fromhex(datetime.now().strftime('%Y%m%d%H%M%S'))


def add_event(etype, granted, door, card, reason):
    idx = len(events) + 1
    events.append(struct.pack('<I', idx) + bytes([etype, granted, door, 1]) + struct.pack('<I', card)
                  + bcd_now() + bytes([reason]))


def handle(p):
    fn = p[1]
    r = bytearray(64)
    r[0], r[1] = 0x17, fn
    r[4:8] = struct.pack('<I', args.sn)
    if fn == 0x94:
        r[8:12] = socket.inet_aton(args.bind if args.bind != '0.0.0.0' else '127.0.0.1')
        r[12:16] = socket.inet_aton('255.255.255.0')
        r[20:26] = bytes.fromhex('00661900beef')
        r[26:28] = bytes.fromhex('0770')
        r[28:32] = bytes.fromhex('20161227')
    elif fn == 0x20:
        r[8:12] = struct.pack('<I', len(events))
    elif fn in (0x30, 0x32):
        r[8:15] = p[8:15] if fn == 0x30 else bcd_now()
    elif fn == 0x40:
        add_event(2, 1, p[8], 0, 20)
        r[8] = 1
    elif fn == 0x50:
        card = struct.unpack('<I', p[8:12])[0]
        cards[card] = bytes(p[12:27])
        r[8] = 1
    elif fn == 0x52:
        cards.pop(struct.unpack('<I', p[8:12])[0], None)
        r[8] = 1
    elif fn == 0x54:
        cards.clear()
        r[8] = 1
    elif fn == 0x58:
        r[8:12] = struct.pack('<I', len(cards))
    elif fn in (0x5A, 0x5C):
        if fn == 0x5A:
            card = struct.unpack('<I', p[8:12])[0]
            card = card if card in cards else None
        else:
            i = struct.unpack('<I', p[8:12])[0]
            keys = sorted(cards)
            card = keys[i - 1] if 1 <= i <= len(keys) else None
        if card is not None:
            r[8:12] = struct.pack('<I', card)
            r[12:27] = cards[card]
    elif fn == 0x80:
        doors[p[8]] = [p[9], p[10]]
        r[8:11] = p[8:11]
    elif fn == 0x82:
        r[8], (r[9], r[10]) = p[8], doors.get(p[8], [0, 0])
    elif fn == 0x98:
        r[8] = 0
    elif fn == 0xB0:
        i = struct.unpack('<I', p[8:12])[0]
        if 1 <= i <= len(events):
            e = events[i - 1]
            r[8:8 + len(e)] = e
    elif fn == 0xB4:
        r[8:12] = struct.pack('<I', 0)
    else:
        return None
    return bytes(r)


s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.bind((args.bind, args.port))
print(f'emulator SN {args.sn} listening on {args.bind}:{args.port}/udp')
while True:
    p, addr = s.recvfrom(2048)
    if len(p) != 64 or p[0] != 0x17:
        continue
    sn = struct.unpack('<I', p[4:8])[0]
    if sn not in (0, args.sn):
        continue
    r = handle(p)
    if r:
        s.sendto(r, addr)
