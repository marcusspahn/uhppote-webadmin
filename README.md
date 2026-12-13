# uhppote-webadmin

Small self-hosted web app to manage users and RFID cards on **UHPPOTE-compatible access
controllers**. These are the cheap Wiegand-to-TCP/IP boards (Shenzhen Weigeng / WGACCESS) sold under
many brand names, e.g. UHPPOTE UT0311-L0x. It replaces the old Windows software and runs in
Docker, e.g. on a NAS.

[Deutsch: README.de.md](README.de.md) · The user interface is in German.

> Unofficial project. Not affiliated with UHPPOTE, Weigeng or any vendor. Use at your own risk: this
> software opens doors.

## Features

- **Users**: list with search. Create, edit, lock/unlock and delete users. Each user has a name,
  department, a user id scheme (e.g. `WE_3_1` = unit 3, token 1), up to 3 card numbers per person,
  doors 1–4, validity, medium and an issue date.
  Every change is written to the controller **immediately** via UDP. If the device refuses, nothing is
  saved.
- **Card numbers** as decimal, Wiegand-26 `facility,number` or hex. Recently read unknown cards can
  be picked when adding a user.
- **Hand over a card** (e.g. a tenant moves out): the event history stays with the previous owner.
- **Event log**: events are polled from the controller and stored permanently, with name, door and
  result. Filter by name, card, door and date. CSV export.
- **Sync**: compares the database with the device (missing cards, unknown cards, different permissions)
  and can write everything back to the device.
- **Device page**: serial number, IP, firmware, clock, door modes. Set the clock, open doors remotely
  (relay test), audit log of who changed what.
- **Read-only mode** (`READ_ONLY=1`, or a hard lock by serial number / IP) to monitor a production
  controller without any risk of writing to it.
- Optional dev/prod pair: a dev instance on a test controller pulls the events of a read-only prod
  instance.
- **Emulator** (`tools/emulator.py`) to try everything without hardware.

## Quick start (without hardware)

```bash
python3 tools/emulator.py --sn 423000001          # terminal 1
cd app && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
CONTROLLER_SN=423000001 CONTROLLER_IP=127.0.0.1 DB_PATH=./data/test.db .venv/bin/python app.py   # terminal 2
```

Open http://127.0.0.1:8080.

## Docker

```bash
cp .env.example .env              # set CONTROLLER_SN, CONTROLLER_IP, DOOR_NAMES, SECRET_KEY …
cp docker-compose.example.yml docker-compose.yml
docker compose up -d --build
```

The serial number is printed on the board, and `tools/read_device.py` shows it too. You can also
broadcast `get-device` with the uhppoted CLI. All settings are listed in [.env.example](.env.example).

## Security – please read

- **Never expose the app without authentication.** It has no login of its own. Run it behind an
  authenticating reverse proxy, e.g. Authentik, Authelia, oauth2-proxy or Cloudflare Access. The
  proxy must pass the user name in a header (`AUTH_USER_HEADER`, default `X-authentik-username`),
  which goes into the audit log.
  POSTs from a foreign origin are rejected.
- The controller's UDP protocol has **no authentication**. Anyone on the same network can read
  cards and open doors. Put the controller in its own VLAN / firewall zone, so that only the app can
  reach UDP 60000.
- Wiegand between reader and controller is unencrypted, and simple 125 kHz cards can be cloned.
- Change the factory login of the built-in web UI if your device has one (see [docs/webui.md](docs/webui.md)).

## Tools

| Script | Purpose |
|---|---|
| `tools/read_device.py` | read-only backup via UDP: info, doors, cards (with validity and PIN), events → JSON/CSV |
| `tools/cards_from_csv.py` | write cards from a CSV (`UserID;CardNO;Name;Door1..4`) to a device, `--dry` first |
| `tools/emulator.py` | in-memory UDP emulator of a 4-door controller |

## Docs

- [docs/protocol.md](docs/protocol.md): the UDP commands used and lessons from real devices
- [docs/hardware.md](docs/hardware.md): board, wiring, LEDs, Wiegand reader
- [docs/webui.md](docs/webui.md): the built-in web UI's forms

## Related

- [uhppoted](https://github.com/uhppoted): complete open-source tooling for these controllers
  (CLI, REST, MQTT, …). If you need more than a simple user admin, look there.

## License

[MIT](LICENSE)
