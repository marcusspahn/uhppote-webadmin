# Hardware notes (4-door controller)

Tested with a 4-door "Wiegand to TCP/IP" access controller, firmware V7.70. The board is the
common Shenzhen Weigeng (WGACCESS) design. It is sold under many names, e.g. **UHPPOTE UT0311-L04**,
or as "FENGLIANSECURITY Model L04". The serial number starts with the number of doors
(4xxxxxxxx = 4 doors). It is printed on the network daughter board.

## Board

- 4 relays (HF JQC-3FF, 12 V DC coil) with COM / NO / NC for the locks DR1–DR4.
  Fail-open locks ("power fail to open") go to NC.
- 4 Wiegand reader inputs RD1–RD4: LED, D0, D1, GND, +12 V.
- Exit buttons P1–P4 against GND. Door contacts ("magnetism input") S1–S4 against GND. Without
  contacts the status shows all doors as "open".
- Power: 12 V DC. Network: RJ45 on a daughter board (LINK / ACT LEDs).
- Connector for an optional alarm / fire extension module (4 alarm relays, inputs for intrusion,
  smoke/gas, panic, fire. The fire signal opens all doors).

## LEDs

| LED | Meaning |
|---|---|
| POWER on | power ok |
| SYS blinking | CPU running |
| ERR off | ok |
| IN blinking | valid card read |
| DR1–DR4 yellow on | relay / door open |
| LINK green blinking | network connected |
| ACT orange blinking | network traffic |

## Wiegand reader

A typical wall reader with an 8-pin connector (colours as labelled on our reader; check yours):

| Wire | Function | Controller (RDn, n = door) |
|---|---|---|
| red | +12 V | +12 |
| black | GND | GND |
| green | Data0 | D0 |
| white | Data1 | D1 |
| orange | LED control | LED (optional: reader turns green on a valid card) |
| yellow | buzzer | leave free |
| brown | format W26/W34 | free = usually W26, to GND = usually W34 |
| blue | output / tamper | leave free |

- Only rewire with the controller powered off.
- Swapped D0/D1 produce wrong card numbers.
- Card numbers read on one controller work 1:1 on another controller of the same type.

## Wiring rules from the printed manual

- Mains supply cable: 3 wires, ≥ 1.0 mm², earthed.
- Lock cable: 2 wires, ≥ 1.0 mm². Over 50 m use a thicker cable or parallel wires.
- Reader, door contact and exit button may run over network cable.
- Mount readers at about 1.45 m.
