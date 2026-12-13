# UDP protocol – what this project uses

The controllers speak the well-known "UHPPOTE" UDP protocol on port **60000**. The
[uhppoted](https://github.com/uhppoted) project documents it in full and offers a CLI, a REST
service and more. This page only lists what `app/uhppote.py` and the tools use, plus a few things
learned on real devices.

## Packet

- Every request and every reply is exactly **64 bytes**.
- Byte 0 = `0x17`, byte 1 = function code, bytes 4–7 = **serial number** (little endian), payload from byte 8.
- A device only answers requests carrying **its own** serial number (or 0 for a broadcast search).
  A second controller on the same network ignores packets for the first one, even when broadcast.
  This makes it safe to run a test device next to a production device.
- Dates and times are **BCD** (`20261231` → bytes `20 26 12 31`).
- There is **no authentication**: anyone who can reach UDP 60000 can read cards and open doors.

## Commands

| Code | Name | Payload (from byte 8) | Reply |
|---|---|---|---|
| `0x94` | get-device | – (SN 0 = broadcast search) | SN, IP, mask, gateway, MAC, firmware version, date |
| `0x96` | set-ip | IP, mask, gateway, magic `55 aa aa 55` | – (device does not answer) |
| `0x20` | get-status | – | last event index, door contacts, buttons, relays, inputs, … |
| `0x30` / `0x32` | set-time / get-time | BCD `YYYYMMDDhhmmss` / – | current time |
| `0x40` | open-door | door 1–4 | byte 8 = 1 ok |
| `0x50` | put-card | card (u32), from (BCD date), to (BCD date), 4 × door, PIN (3 bytes LE) | byte 8 = 1 ok |
| `0x52` | delete-card | card (u32) | byte 8 = 1 ok |
| `0x54` | delete-all-cards | magic `55 aa aa 55` | byte 8 = 1 ok |
| `0x58` | get-cards (count) | – | number of cards |
| `0x5A` | get-card by number | card (u32) | card record or 0 / `0xFFFFFFFF` |
| `0x5C` | get-card by index | index (u32, from 1) | card record; 0 = end, `0xFFFFFFFF` = deleted slot |
| `0x80` / `0x82` | set / get door control | door, mode, delay (s) | door, mode (1 normally open, 2 normally closed, 3 controlled), delay |
| `0x88` / `0x98` | set / get time profile | profile id 2–254 … | profile |
| `0xB0` | get-event | index (u32) | index, type, granted, door, direction, card, time, reason |
| `0xB4` | get-event-index | – | "read pointer" the device keeps for you |

Door byte in a card record: 0 = no access, 1 = access, 2–254 = id of a time profile.

### Event reasons seen in practice

| Reason | Meaning |
|---|---|
| 1 | card ok |
| 5 | no permission for this door |
| 6 | card unknown (not stored in the device) |
| 18 | no access at this time (time profile) |
| 20, 28 | remote open (software / web UI) |
| 23 / 24 | door opened / closed |

## Things learned on real devices

- **Clock:** the controller has no time zone and no daylight saving time. It keeps whatever local
  time you send with `set-time`, so re-sync after every DST change.
- **Card numbers:** the stored number is the Wiegand value as an integer. For Wiegand-26 cards it is
  `facility × 65536 + number` (e.g. `123,45678` → 8106606). Numbers above 2²⁴ also work
  (other tag formats). The app accepts decimal, `facility,number` and hex.
- **No names:** the protocol stores no names. Names live only in your own database (the app's SQLite).
- **Broadcast reply address:** the reply to a broadcast search can arrive from a different (odd)
  source address than the device's configured IP. Unicast replies come from the right address.
- **Fresh/unknown device on macOS:** with a USB Ethernet adapter directly connected, macOS sends the
  broadcast out of the default interface (Wi-Fi) unless the socket is bound to the adapter
  (`setsockopt(IPPROTO_IP, IP_BOUND_IF=25, if_nametoindex('enX'))` and bind to the adapter's
  link-local address). Then `set-ip` (broadcast) gives the device a usable address.
- Some units have the built-in **web UI** (TCP 80) switched on, others only answer on UDP 60000.
  See [webui.md](webui.md).
- Polling events: read `0x20` for the last index, then fetch new indices with `0xB0`. When catching
  up thousands of events, a few milliseconds of pause between requests keep the device responsive.
