# Built-in web UI ("Web Controller")

Some controllers have a small built-in web UI on TCP 80. It is not needed for this project, but it
is useful for a backup of users and door permissions. These notes come from read-only inspection with
`curl`.

## Basics

- Plain HTTP on port 80, XHTML-mobile pages, everything via `POST`, **no cookies, no CSRF token**.
- The login is bound to the **client's IP address**. When another client logs in, your login may
  expire and you get the login page again.
- The login page pre-fills the factory defaults `username=abc` / `pwd=654321`. **Change them.**

## Forms

| Action | Target | Fields | Effect |
|---|---|---|---|
| Login | `ACT_ID_1` | `username`, `pwd`, `logId=20101222` | logs in |
| Menu | `ACT_ID_21` | `s7=Home`, `s1=AddCard`, `s2=Users`, `s4=Swipe`, `s5=Configure`, `s6=Exit` | navigation only |
| **Open door** | `ACT_ID_701` | `UNCLOSE1` … `UNCLOSE4` | **opens the door immediately** |
| Search users | `ACT_ID_323` | `US21=<term>`, `22=0`, `23=`, `24=Search` | read |
| Page through users | `ACT_ID_325` | `PC=<first row, 5 digits>`, `PE=00020`, `PF`/`PP`/`PN`/`PE` | read (PC must be the current page) |
| Edit user | `ACT_ID_324` | `E<n>=Edit` opens the form (read). Then `USX<n>` = name, selects `24`–`27` = door 1–4 (0 forbid / 1 allow), `S<n>=Save` / `C<n>=Cancel` | **Save writes** |
| **Delete user** | `ACT_ID_324` | `D<n>=Delete` | **deletes** |
| Configuration | `ACT_ID_355` | `E16` reboot, `E23` set time, `E30`–`E33` door names, `E40`–`E43` open time, `E50`–`E53` door PIN, `E24` event log, `E25` super card, `E12` network, more for system manager / language | Edit opens a form. **E16 reboots** |
| Add card | AddCard | card number + name, or "Auto Add by Swiping" | writes |
| Event log | Swipe | 20 entries per page, "To Search" | read |

- The `E<n>` numbering in the user list does not restart per page (page 2 starts at E20).
  Always take the names from the page you just read.
- The web UI shows **no validity dates and no PINs**. A backup from the web UI is therefore only
  user id, card number, name and door permissions. `tools/read_device.py` (UDP) adds dates and PINs,
  but no names.
- Backup CSV format used by the app's import: `UserID;CardNO;Name;Door1;Door2;Door3;Door4` with
  `Allow`/`Forbid` (see `examples/benutzer.example.csv`).
