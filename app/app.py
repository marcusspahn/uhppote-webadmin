"""uhppote-webadmin – web user management for UHPPOTE-compatible RFID access controllers.

The SQLite database is the source of truth for names, card numbers and door permissions.
Every change is written to the controller via UDP immediately (the device itself knows no names).
Meant to run behind an authenticating reverse proxy (Authentik, oauth2-proxy, …); the user name
is taken from the header AUTH_USER_HEADER (default X-authentik-username).
"""
import csv
import os
import re
import sqlite3
import threading
import time
from datetime import datetime
from urllib.parse import urlparse

import json
import urllib.request

from flask import Flask, Response, abort, flash, g, jsonify, redirect, render_template, request, url_for

from uhppote import Controller, ControllerError

DB = os.environ.get('DB_PATH', '/data/webadmin.db')
SEED = os.environ.get('SEED_CSV', '/seed/benutzer.csv')
SN = int(os.environ['CONTROLLER_SN'])          # serial number of the controller (required)
IP = os.environ['CONTROLLER_IP']               # IP address of the controller (required)
DOORS = [x.strip() for x in os.environ.get('DOOR_NAMES', 'Tür 1,Tür 2,Tür 3,Tür 4').split(',')]
# Columns of the seed CSV (UserID;CardNO;Name;<door columns>), values Allow/Forbid
SEED_DOOR_COLS = [x.strip() for x in os.environ.get('SEED_DOOR_COLUMNS', 'Door1,Door2,Door3,Door4').split(',')]
DEFAULT_FROM = os.environ.get('DEFAULT_FROM', '2016-01-01')
DEFAULT_TO = os.environ.get('DEFAULT_TO', '2029-12-31')
# Department → prefix of the User ID. we=True: User ID = PREFIX_<unit>_<no>, else PREFIX_<no>.
# Override with GROUPS_FILE (JSON list of the same objects), see groups.example.json.
DEFAULT_GROUPS = [
    {'name': 'Bewohner', 'prefix': 'WE', 'we': True, 'unit': 'Wohneinheit', 'max': 0,
     'info': 'Wohneinheit und laufende Nr. des ausgegebenen RFID-Tokens'},
    {'name': 'Personal', 'prefix': 'PE', 'we': False, 'info': 'Angestellte'},
    {'name': 'Handwerker', 'prefix': 'HW', 'we': False, 'info': 'Handwerker, Dienstleister'},
    {'name': 'Allgemein', 'prefix': 'Allgemein', 'we': False, 'info': 'sonstige, z. B. Hausmeister'},
]
GROUPS_FILE = os.environ.get('GROUPS_FILE', '')
GROUPS = json.load(open(GROUPS_FILE, encoding='utf-8')) if GROUPS_FILE else DEFAULT_GROUPS
GROUP = {g['name']: g for g in GROUPS}
DEPARTMENTS = [g['name'] for g in GROUPS]
STATUS = ('aktiv', 'gesperrt')


def group_re(g, we=None):
    w = r'(\d+)_' if g['we'] and we is None else (f'{int(we)}_' if g['we'] else '')
    return re.compile(rf'{re.escape(g["prefix"])}_{w}(\d+)')


def next_user_no(con, dept, we=None, exclude=None):
    g = GROUP[dept]
    rx = group_re(g, we)
    nums = [int(rx.fullmatch(str(r[0])).groups()[-1]) for r in
            con.execute('SELECT user_no FROM users WHERE id IS NOT ?', (exclude,))
            if r[0] is not None and rx.fullmatch(str(r[0]))]
    n = max(nums, default=0) + 1
    return f'{g["prefix"]}_{int(we)}_{n}' if g['we'] else f'{g["prefix"]}_{n}'
USER_NO_RE = re.compile(r'[0-9A-Za-zÄÖÜäöüß_\-]{1,40}')
TITLE = os.environ.get('APP_TITLE', 'Zutritt')
INSTANCE = os.environ.get('INSTANCE', 'dev')               # prod | dev (label only)
DEFAULT_PIN = int(os.environ.get('DEFAULT_PIN', '0'))       # PIN for new cards (0 = none)
AUTH_USER_HEADER = os.environ.get('AUTH_USER_HEADER', 'X-authentik-username')
POLL_HISTORY = os.environ.get('POLL_HISTORY', '5000')       # 'all' = ganze Ereignis-Historie des Geräts holen
API_TOKEN = os.environ.get('API_TOKEN', '')                 # gemeinsames Geheimnis prod ↔ dev für /api/ereignisse
PROD_URL = os.environ.get('PROD_URL', '')                   # nur dev: z. B. http://zutritt-prod:8080
PROD_SN = int(os.environ.get('PROD_SN', '0'))               # nur dev: SN des produktiven Geräts (für PROD_URL)
PULL_SECONDS = int(os.environ.get('PULL_SECONDS', '900'))   # nur dev: Ereignisse von prod alle 15 min

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', os.urandom(32))
ctl = Controller(SN, IP, read_only=os.environ.get('READ_ONLY', '0') == '1')
READ_ONLY = ctl.read_only     # produktives Gerät: App zeigt nur an, schreibt nie

EVENT_TYPES = {0: '–', 1: 'Karte', 2: 'Tür', 3: 'Alarm', 0xff: 'überschrieben'}
REASONS = {1: 'Karte ok', 5: 'keine Berechtigung', 6: 'Karte unbekannt', 18: 'kein Zutritt (Zeit)',
           20: 'Fernöffnung', 23: 'Tür geöffnet', 24: 'Tür geschlossen', 28: 'Fernöffnung'}


# --- Datenbank -------------------------------------------------------------
def db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB, timeout=15)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_):
    d = g.pop('db', None)
    if d:
        d.close()


def init_db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    con = sqlite3.connect(DB, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript('''
      CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        card INTEGER NOT NULL UNIQUE,
        d1 INTEGER NOT NULL DEFAULT 0, d2 INTEGER NOT NULL DEFAULT 0,
        d3 INTEGER NOT NULL DEFAULT 0, d4 INTEGER NOT NULL DEFAULT 0,
        valid_from TEXT NOT NULL, valid_to TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        updated_at TEXT, updated_by TEXT,
        prod_id INTEGER);
      CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, who TEXT, action TEXT, detail TEXT);
      CREATE TABLE IF NOT EXISTS events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dev_sn INTEGER NOT NULL, dev_index INTEGER NOT NULL,
        time TEXT, type INTEGER, granted INTEGER, door INTEGER, direction INTEGER,
        card INTEGER, reason INTEGER,
        name TEXT, prod_id INTEGER, fetched_at TEXT,
        UNIQUE(dev_sn, dev_index, time));
      CREATE INDEX IF NOT EXISTS events_time ON events(time);
      CREATE INDEX IF NOT EXISTS events_card ON events(card);
      CREATE TABLE IF NOT EXISTS card_assign (
        id INTEGER PRIMARY KEY AUTOINCREMENT, card INTEGER NOT NULL, uid INTEGER, name TEXT,
        since TEXT, until TEXT, by TEXT);
      CREATE INDEX IF NOT EXISTS card_assign_card ON card_assign(card);
    ''')
    # Migration: UserID des produktiven Geräts als eigene Spalte (vorher nur in der Notiz)
    cols = [r[1] for r in con.execute('PRAGMA table_info(users)')]
    for col, typ in (('prod_id', 'INTEGER'), ('user_no', 'INTEGER'), ('first_name', "TEXT NOT NULL DEFAULT ''"),
                     ('last_name', "TEXT NOT NULL DEFAULT ''"), ('card2', 'INTEGER'), ('card3', 'INTEGER'), ('status', "TEXT NOT NULL DEFAULT 'aktiv'"),
                     ('medium', "TEXT NOT NULL DEFAULT ''"), ('issued_on', "TEXT NOT NULL DEFAULT ''"), ('pin', 'INTEGER NOT NULL DEFAULT 0'), ('department', "TEXT NOT NULL DEFAULT ''")):
        if col not in cols:
            con.execute(f'ALTER TABLE users ADD COLUMN {col} {typ}')
    con.execute('CREATE UNIQUE INDEX IF NOT EXISTS users_user_no ON users(user_no) WHERE user_no IS NOT NULL')
    con.execute('CREATE UNIQUE INDEX IF NOT EXISTS users_card2 ON users(card2) WHERE card2 IS NOT NULL')
    con.execute('CREATE UNIQUE INDEX IF NOT EXISTS users_card3 ON users(card3) WHERE card3 IS NOT NULL')
    for uid, note in con.execute("SELECT id, note FROM users WHERE prod_id IS NULL AND note LIKE '%UserID %'").fetchall():
        m = re.search(r'UserID (\d+)', note)
        if m:
            con.execute('UPDATE users SET prod_id=? WHERE id=?', (int(m.group(1)), uid))
    con.execute('UPDATE users SET user_no = prod_id WHERE user_no IS NULL AND prod_id IS NOT NULL')
    if con.execute('SELECT COUNT(*) FROM users').fetchone()[0] == 0 and os.path.exists(SEED):
        n = 0
        for r in csv.DictReader(open(SEED, encoding='utf-8'), delimiter=';'):
            d = [1 if r.get(k) == 'Allow' else 0 for k in SEED_DOOR_COLS]
            con.execute('INSERT OR IGNORE INTO users (name, card, d1, d2, d3, d4, valid_from, valid_to, note, updated_at, updated_by, prod_id, user_no)'
                        ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (r['Name'], int(r['CardNO']), *d, DEFAULT_FROM, DEFAULT_TO,
                         f"Import UserID {r['UserID']}", now(), 'import', int(r['UserID']), int(r['UserID'])))
            n += 1
        con.execute('INSERT INTO audit (at, who, action, detail) VALUES (?,?,?,?)',
                    (now(), 'system', 'seed', f'{n} Benutzer aus {SEED} importiert'))
    con.commit()
    con.close()


APP_VERSION = (open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'VERSION')).read().strip()
               if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'VERSION')) else '?')


def now():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def who():
    return request.headers.get(AUTH_USER_HEADER) or request.remote_addr or '?'


def audit(action, detail):
    db().execute('INSERT INTO audit (at, who, action, detail) VALUES (?,?,?,?)', (now(), who(), action, detail))


def owner(con, card, exclude=None):
    """Benutzer, dem eine Kartennummer gehört (Haupt- oder Alternativnummer)."""
    return con.execute('SELECT * FROM users WHERE (card=? OR card2=? OR card3=?) AND id IS NOT ?',
                       (card, card, card, exclude)).fetchone()


def display_name(r):
    if r is None:
        return ''
    if r['last_name'] or r['first_name']:
        return ', '.join(x for x in (r['last_name'], r['first_name']) if x)
    return r['name']


def all_cards_of(r):
    return [c for c in (r['card'], r['card2'], r['card3']) if c]


def card_since(con, card, uid):
    """Seit wann gehört die Nummer diesem Benutzer (nach einer Weitergabe), sonst None = schon immer."""
    r = con.execute('SELECT MAX(since) FROM card_assign WHERE card=? AND uid=? AND until IS NULL', (card, uid)).fetchone()
    return r[0] if r else None


def detach_card(con, src, card, target_desc):
    """Nimmt `card` dem Benutzer `src` weg (nur Datenbank). Rückt Alternativnummern nach.
    Bleibt keine Nummer übrig, wird `src` gelöscht. Gibt einen Text für Meldung/Protokoll zurück."""
    rest = [c for c in all_cards_of(src) if c != card]
    t = now()
    con.execute('UPDATE card_assign SET until=? WHERE card=? AND until IS NULL', (t, card))
    if not con.execute('SELECT 1 FROM card_assign WHERE card=? AND uid=?', (card, src['id'])).fetchone():
        con.execute('INSERT INTO card_assign (card, uid, name, since, until, by) VALUES (?,?,?,?,?,?)',
                    (card, src['id'], display_name(src), None, t, who()))
    if rest:
        rest += [None] * (3 - len(rest))
        con.execute('UPDATE users SET card=?, card2=?, card3=?, updated_at=?, updated_by=? WHERE id=?',
                    (*rest, t, who(), src['id']))
        what = f'„{display_name(src)}“ behält {" / ".join(str(c) for c in rest if c)}'
    else:
        con.execute('DELETE FROM users WHERE id=?', (src['id'],))
        what = f'„{display_name(src)}“ (User ID {src["user_no"]}) hatte keine weitere Nummer und wurde entfernt'
    con.execute('INSERT INTO audit (at, who, action, detail) VALUES (?,?,?,?)',
                (t, who(), 'weitergeben', f'Karte {card} von User ID {src["user_no"]} „{display_name(src)}“ an {target_desc}; {what}'))
    return what


def assign_card(con, card, uid, name):
    con.execute('INSERT INTO card_assign (card, uid, name, since, until, by) VALUES (?,?,?,?,?,?)',
                (card, uid, name, now(), None, who()))



# --- Ereignis-Log: holt alle neuen Ereignisse vom Gerät und speichert sie dauerhaft ---------
POLL_SECONDS = float(os.environ.get('POLL_SECONDS', '3'))
poll_state = {'ok': None, 'last_error': '', 'last_run': '', 'stored': 0}


def poll_once(con):
    last_dev = ctl.status()['last_event']
    row = con.execute('SELECT MAX(dev_index) FROM events WHERE dev_sn=?', (SN,)).fetchone()
    last_db = row[0] or 0
    if last_dev < last_db:          # Zähler im Gerät zurückgesetzt (z. B. Ereignisse gelöscht)
        last_db = 0
        poll_state['base'] = 0
    keep = last_dev if POLL_HISTORY == 'all' else int(POLL_HISTORY)
    if last_db:                     # schon Ereignisse in der DB: lückenlos ab dem letzten weiter
        start = last_db + 1
    else:                           # erster Lauf: nur die letzten `keep` (0 = nur neue ab Start); Basis merken
        start = poll_state.setdefault('base', max(last_dev - keep, 0)) + 1
    n = 0
    for i in range(start, last_dev + 1):
        e = ctl.event(i)
        if e['index'] != i:          # älter als der Speicher des Geräts
            continue
        if last_dev - start > 100:   # beim Nachholen das Gerät nicht fluten
            time.sleep(0.003)
            if (i - start) % 500 == 0:
                con.commit()
                poll_state['catchup'] = f'{i - start + 1} / {last_dev - start + 1}'
        con.row_factory = sqlite3.Row
        u = owner(con, e['card']) if e['type'] == 1 else None
        cur = con.execute('INSERT OR IGNORE INTO events (dev_sn, dev_index, time, type, granted, door, direction, card, reason, name, prod_id, fetched_at)'
                          ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                          (SN, e['index'], e['time'], e['type'], e['granted'], e['door'], e['direction'],
                           e['card'], e['reason'], display_name(u) if u else None, u['user_no'] if u else None, now()))
        n += cur.rowcount
    con.commit()
    poll_state['catchup'] = ''
    return n


def pull_from_prod(con):
    """dev: holt neue Ereignisse des produktiven Geräts aus der Datenbank von zutritt-prod (nicht vom Gerät)."""
    con.row_factory = sqlite3.Row
    total = 0
    while True:
        after = con.execute('SELECT COALESCE(MAX(dev_index), 0) FROM events WHERE dev_sn=?', (PROD_SN,)).fetchone()[0]
        req = urllib.request.Request(f'{PROD_URL}/api/ereignisse?nach={after}&n=5000', headers={'X-Api-Token': API_TOKEN})
        rows = json.load(urllib.request.urlopen(req, timeout=60))
        for e in rows:
            u = owner(con, e['card']) if e['type'] == 1 else None
            con.execute('INSERT OR IGNORE INTO events (dev_sn, dev_index, time, type, granted, door, direction, card,'
                        ' reason, name, prod_id, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                        (PROD_SN, e['dev_index'], e['time'], e['type'], e['granted'], e['door'], e['direction'],
                         e['card'], e['reason'], display_name(u) if u else e['name'],
                         u['user_no'] if u else e['prod_id'], now()))
        con.commit()
        total += len(rows)
        if len(rows) < 5000:
            return total


def puller():
    con = sqlite3.connect(DB, timeout=30)
    while True:
        try:
            n = pull_from_prod(con)
            pull_state.update(ok=True, last_error='', last_n=n)
        except Exception as e:
            pull_state.update(ok=False, last_error=str(e))
        pull_state['last_run'] = now()
        time.sleep(PULL_SECONDS)


pull_state = {'ok': None, 'last_error': '', 'last_run': '', 'last_n': 0}


def poller():
    con = sqlite3.connect(DB, timeout=30)
    while True:
        try:
            poll_state['stored'] += poll_once(con)
            poll_state.update(ok=True, last_error='')
        except Exception as e:  # Gerät weg, Netzwerk o. ä. – weiter versuchen
            poll_state.update(ok=False, last_error=str(e))
        poll_state['last_run'] = now()
        time.sleep(POLL_SECONDS)


def start_poller():
    if os.environ.get('POLL_DISABLED') == '1':
        return
    threading.Thread(target=poller, name='event-poller', daemon=True).start()
    if PROD_URL:
        threading.Thread(target=puller, name='prod-puller', daemon=True).start()


# --- Kartennummer ----------------------------------------------------------
def parse_card(raw: str) -> int:
    """Akzeptiert: Dezimal (8106606), Wiegand-26 'Anlage,Nummer' (123,45678), Hex (0x7BB26E / 7BB26Eh)."""
    s = (raw or '').strip().replace(' ', '')
    if not s:
        raise ValueError('Kartennummer fehlt')
    m = re.fullmatch(r'(\d{1,3})[,/](\d{1,5})', s)
    if m:
        fac, num = int(m.group(1)), int(m.group(2))
        if fac > 255 or num > 65535:
            raise ValueError('Wiegand-26: Anlage 0–255, Nummer 0–65535')
        v = fac << 16 | num
    elif re.fullmatch(r'\d+', s):
        v = int(s)
    elif re.fullmatch(r'(0x)?[0-9a-fA-F]+h?', s):
        v = int(s.lower().removeprefix('0x').removesuffix('h'), 16)
    else:
        raise ValueError(f'Kartennummer „{raw}“ nicht erkannt')
    if not 1 <= v <= 0xFFFFFFFE:
        raise ValueError('Kartennummer außerhalb 1–4294967294')
    return v


def parse_date(raw, default):
    s = (raw or '').strip() or default
    datetime.strptime(s, '%Y-%m-%d')
    return s


# --- Schutz gegen fremde POSTs ---------------------------------------------
@app.before_request
def same_origin():
    if request.method == 'POST' and READ_ONLY:
        flash(f'Diese Instanz zeigt das Gerät {IP} nur an (READ_ONLY) – Änderungen sind gesperrt.', 'err')
        return redirect(request.referrer or url_for('index'))
    if request.method == 'POST':
        src = request.headers.get('Origin') or request.headers.get('Referer') or ''
        if src and urlparse(src).netloc != request.host:
            return 'Fremde Herkunft abgelehnt', 403


@app.context_processor
def ctx():
    return {'DOORS': DOORS, 'TITLE': TITLE, 'SN': SN, 'IP': IP, 'user': who(), 'DEPARTMENTS': DEPARTMENTS, 'GROUPS': GROUPS, 'dn': display_name,
            'RO': READ_ONLY, 'INSTANCE': INSTANCE, 'DEVLABEL': {SN: INSTANCE, PROD_SN: 'prod'}, 'VERSION': APP_VERSION}


# --- Seiten ----------------------------------------------------------------
@app.get('/benutzer')
def users():
    q = request.args.get('q', '').strip()
    sql, args = 'SELECT * FROM users', []
    if q:
        sql += (' WHERE name LIKE ? OR first_name LIKE ? OR last_name LIKE ? OR note LIKE ? OR department LIKE ?'
                ' OR CAST(card AS TEXT) LIKE ? OR CAST(card2 AS TEXT) LIKE ? OR CAST(card3 AS TEXT) LIKE ?'
                ' OR CAST(user_no AS TEXT) LIKE ?')
        args = [f'%{q}%'] * 9
    rows = sorted(db().execute(sql, args).fetchall(), key=lambda r: natkey(r['user_no'], r['name']))
    return render_template('index.html', rows=rows, q=q)


@app.route('/neu', methods=['GET', 'POST'])
def new():
    return edit(None)


def natkey(user_no, name=''):
    """Sortierung ZF_2 vor ZF_10, Zahlen vor Text, leere User ID ans Ende."""
    if user_no is None or user_no == '':
        return (2, [], name or '')
    parts = re.split(r'(\d+)', str(user_no))
    return (0 if str(user_no).isdigit() else 1, [(0, int(x)) if x.isdigit() else (1, x.lower()) for x in parts], name or '')


def recent_unknown(limit=15):
    """Zuletzt gelesene Karten, die keinem Benutzer gehören (für den Hinzufügen-Dialog)."""
    return db().execute(
        'SELECT card, MAX(time) AS last, COUNT(*) AS n, MAX(door) AS door FROM events e WHERE type=1 AND NOT EXISTS'
        ' (SELECT 1 FROM users u WHERE u.card=e.card OR u.card2=e.card OR u.card3=e.card) GROUP BY card ORDER BY last DESC LIMIT ?',
        (limit,)).fetchall()


def _render_edit(row, form):
    pre = {}
    if not row and not form:
        pre = {'card': request.args.get('card', ''), 'card2': request.args.get('card2', ''),
               'card3': request.args.get('card3', '')}
    # Weitergabe: von der Seite des bisherigen Besitzers (?von=&nk=) oder nach einem Konflikt beim Speichern
    src_id = (form.get('von') if form else None) or request.args.get('von', '')
    give = None
    if str(src_id).isdigit():
        src = db().execute('SELECT * FROM users WHERE id=?', (int(src_id),)).fetchone()
        nk = (form.get('nk') if form else None) or request.args.get('nk') or request.args.get('card', '')
        if src and str(nk).isdigit() and int(nk) in all_cards_of(src):
            nk = int(nk)
            give = {'src': src, 'card': nk, 'rest': [c for c in all_cards_of(src) if c != nk]}
            if row and not form:            # bestehendes Ziel: Nummer in den ersten freien Platz vorbelegen
                slot = next((k for k in ('card2', 'card3') if not row[k]), None)
                form = {k: row[k] for k in row.keys()}
                form.update({k: ('1' if row[k] else '') for k in ('d1', 'd2', 'd3', 'd4')})
                form['we'] = ''
                if slot:
                    form[slot] = nk
                give['slot'] = slot
    elif row and not (row['first_name'] or row['last_name']) and row['name']:
        parts = row['name'].split(None, 1)       # Vorschlag aus dem alten Namen „Nachname Vorname“
        pre = {'last_name': parts[0], 'first_name': parts[1] if len(parts) > 1 else ''}
    ids = [str(r[0]) for r in db().execute('SELECT user_no FROM users WHERE user_no IS NOT NULL AND id IS NOT ?',
                                           (row['id'] if row else None,))]
    we = ''
    m = row and row['department'] in GROUP and GROUP[row['department']]['we'] and \
        group_re(GROUP[row['department']]).fullmatch(str(row['user_no']))
    if m:
        we = m.group(1)
    if give and row and form is not None and form.get('we') == '':
        form['we'] = we                      # vorbelegtes Formular: Wohneinheit/Eigentümer-Nr. übernehmen
    units = {}   # je Gruppe: Einheit → Namen, als Hinweis in der Maske
    for g in GROUPS:
        if g['we']:
            rx, d = group_re(g), {}
            for r in db().execute('SELECT * FROM users WHERE user_no IS NOT NULL'):
                m = rx.fullmatch(str(r['user_no']))
                if m:
                    d.setdefault(m.group(1), []).append(f"{r['user_no']} {display_name(r)}")
            units[g['prefix']] = {k: d[k] for k in sorted(d, key=int)}
    uev, uev_total = [], 0
    cards = all_cards_of(row) if row else []
    if cards:                       # Ereignisse dieser Person (alle Nummern, beide Geräte, erst ab Zuordnung)
        cond = ' OR '.join('(card=? AND time>=?)' for _ in cards)
        args = [x for c in cards for x in (c, card_since(db(), c, row['id']) or '')]
        uev_total = db().execute(f'SELECT COUNT(*) FROM events WHERE type=1 AND ({cond})', args).fetchone()[0]
        uev = db().execute(f'SELECT * FROM events WHERE type=1 AND ({cond}) ORDER BY time DESC, dev_index DESC LIMIT 20',
                           args).fetchall()
    others = db().execute('SELECT id, name, first_name, last_name, user_no, department, card FROM users WHERE id IS NOT ?',
                          (row['id'] if row else None,)).fetchall() if row else []
    named = lambda r: bool((display_name(r) or '').strip()) and not str(display_name(r)).strip().isdigit()
    others = sorted(others, key=lambda r: (not named(r), (display_name(r) or '').lower()))
    return render_template('edit.html', row=row, form=form, pre=pre, unknown=recent_unknown(), ids=ids, we=we, units=units,
                           DEFAULT_FROM=DEFAULT_FROM, DEFAULT_TO=DEFAULT_TO, uev=uev, uev_total=uev_total,
                           REASONS=REASONS, PROD_SN=PROD_SN, give=give, others=others)


@app.route('/benutzer/<int:uid>', methods=['GET', 'POST'])
def edit(uid):
    row = db().execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone() if uid else None
    if uid and not row:
        flash('Benutzer nicht gefunden', 'err')
        return redirect(url_for('users'))
    if request.method == 'GET':
        return _render_edit(row, None)
    f = request.form
    try:
        dept = f.get('department', '')
        if dept not in GROUP:
            raise ValueError('Department auswählen')
        g = GROUP[dept]
        we = f.get('we', '').strip()
        if g['we'] and not (we.isdigit() and int(we) >= 1 and (not g['max'] or int(we) <= g['max'])):
            raise ValueError(f'Bei „{dept}“ die {g["unit"]} angeben' + (f' (1–{g["max"]})' if g['max'] else ''))
        raw_no = f.get('user_no', '').strip() or next_user_no(db(), dept, we or None, uid)
        if not group_re(g, we or None).fullmatch(raw_no):
            raise ValueError(f'User ID „{raw_no}“ passt nicht zu „{dept}“ – erwartet '
                             + (f'{g["prefix"]}_{we}_<Nr.>' if g['we'] else f'{g["prefix"]}_<Nr.>'))
        if not USER_NO_RE.fullmatch(raw_no):
            raise ValueError('User ID fehlt oder enthält andere Zeichen als Buchstaben, Ziffern, _ und -')
        user_no = int(raw_no) if raw_no.isdigit() else raw_no
        dup = db().execute('SELECT * FROM users WHERE user_no=? AND id IS NOT ?', (user_no, uid)).fetchone()
        if dup:
            raise ValueError(f'User ID {user_no} gehört schon zu „{display_name(dup)}“')
        first, last = f.get('first_name', '').strip(), f.get('last_name', '').strip()
        if not last:
            raise ValueError('Nachname (bzw. Bezeichnung) angeben')
        medium = f.get('medium', '').strip()[:80]
        issued = f.get('issued_on', '').strip()
        if issued:
            parse_date(issued, '')
        card = parse_card(f.get('card'))
        card2 = parse_card(f.get('card2')) if f.get('card2', '').strip() else None
        card3 = parse_card(f.get('card3')) if f.get('card3', '').strip() else None
        if card2 is None and card3 is not None:
            card2, card3 = card3, None
        nums = [c for c in (card, card2, card3) if c]
        if len(set(nums)) != len(nums):
            raise ValueError('Card NO und Alternativnummern müssen verschieden sein')
        doors = [1 if f.get(f'd{i}') else 0 for i in range(1, 5)]
        if not any(doors):
            raise ValueError('Mindestens ein Privileg (Eingang) auswählen')
        vf, vt = parse_date(f.get('valid_from'), DEFAULT_FROM), parse_date(f.get('valid_to'), DEFAULT_TO)
        if vt < vf:
            raise ValueError('„gültig bis“ liegt vor „gültig ab“')
        take = []                   # (Nummer, bisheriger Besitzer), die mit diesem Speichern übernommen werden
        for c in nums:
            o = owner(db(), c, uid)
            if o:
                if f.get('uebernehmen') and str(o['id']) == f.get('von', '') and str(c) == f.get('nk', ''):
                    take.append((c, o))
                    continue
                f = f.copy(); f['von'], f['nk'] = str(o['id']), str(c)
                raise ValueError(f'Die Nummer {c} gehört bisher „{display_name(o)}“ (User ID {o["user_no"]}). '
                                 f'Soll sie übertragen werden (z. B. Mieterwechsel), unten „Nummer übernehmen“ ankreuzen und nochmal speichern.')
    except ValueError as e:
        flash(str(e), 'err')
        return _render_edit(row, f)
    locked = bool(row) and row['status'] == 'gesperrt'
    new_cards = [] if locked else nums      # gesperrte Benutzer bleiben aus dem Gerät draußen
    try:
        for c in (all_cards_of(row) if row else []) + [c for c, _ in take]:
            if c not in new_cards:
                ctl.delete_card(c)
        for c in new_cards:
            if not ctl.put_card(c, doors, vf, vt, row['pin'] if row else DEFAULT_PIN):
                raise ControllerError(f'Gerät hat das Schreiben von Karte {c} abgelehnt')
    except ControllerError as e:
        flash(f'Nicht gespeichert – Gerät: {e}', 'err')
        return _render_edit(row, f)
    name = f'{last} {first}'.strip()
    gave = []
    for c, o in take:                       # erst beim bisherigen Besitzer austragen (Nummern sind eindeutig)
        gave.append(detach_card(db(), o, c, f'User ID {user_no} „{display_name({"first_name": first, "last_name": last, "name": name})}“'))
    vals = (name, first, last, user_no, dept, card, card2, card3, medium, issued, *doors, vf, vt,
            f.get('note', '').strip(), now(), who())
    desc = f'User ID {user_no} „{display_name({"first_name": first, "last_name": last, "name": name})}“ ({dept}) Karte {" / ".join(map(str, nums))} Türen {doors} {vf}–{vt}'
    if row:
        db().execute('UPDATE users SET name=?, first_name=?, last_name=?, user_no=?, department=?, card=?, card2=?, card3=?,'
                     ' medium=?, issued_on=?,'
                     ' d1=?, d2=?, d3=?, d4=?, valid_from=?, valid_to=?, note=?, updated_at=?, updated_by=? WHERE id=?',
                     (*vals, uid))
        audit('ändern', f'{desc} (vorher User ID {row["user_no"]} „{display_name(row)}“ Karte {" / ".join(map(str, all_cards_of(row)))})')
    else:
        db().execute('INSERT INTO users (name, first_name, last_name, user_no, department, card, card2, card3,'
                     ' medium, issued_on, d1, d2, d3, d4, valid_from, valid_to, note, updated_at, updated_by, pin)'
                     ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (*vals, DEFAULT_PIN))
        audit('anlegen', desc)
    tid = uid or db().execute('SELECT id FROM users WHERE user_no=?', (user_no,)).fetchone()[0]
    for c, _ in take:
        assign_card(db(), c, tid, name)
    db().commit()
    for g in gave:
        flash(f'Nummer übertragen: {g}.', 'ok')
    if locked:
        flash(f'„{name}“ (User ID {user_no}) gespeichert. Gesperrt: Karte {" / ".join(map(str, nums))} nicht im Gerät.', 'ok')
    else:
        flash(f'„{name}“ (User ID {user_no}) gespeichert und ins Gerät geschrieben (Karte {" / ".join(map(str, nums))}).', 'ok')
    return redirect(url_for('users'))


@app.get('/benutzer/<int:uid>/weitergeben')
def give_card(uid):
    """Öffnet das Formular des neuen Besitzers mit vorbelegter Nummer. Gespeichert wird erst dort."""
    card, ziel = request.args.get('nk', ''), request.args.get('ziel', '')
    if ziel == 'neu':
        return redirect(url_for('new', card=card, von=uid, nk=card))
    if ziel.isdigit():
        return redirect(url_for('edit', uid=int(ziel), von=uid, nk=card))
    flash('Bitte auswählen, wer die Nummer bekommt.', 'err')
    return redirect(url_for('edit', uid=uid))


@app.post('/benutzer/<int:uid>/status')
def set_status(uid):
    row = db().execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
    new = request.form.get('status')
    if not row or new not in STATUS:
        flash('Benutzer oder Status ungültig', 'err')
        return redirect(url_for('users'))
    cards = all_cards_of(row)
    try:
        if new == 'gesperrt':
            for c in cards:
                ctl.delete_card(c)
                if ctl.get_card(c):
                    raise ControllerError(f'Karte {c} ist nach dem Löschen noch im Gerät')
        else:
            for c in cards:
                if not ctl.put_card(c, [row['d1'], row['d2'], row['d3'], row['d4']], row['valid_from'], row['valid_to'], row['pin']):
                    raise ControllerError(f'Gerät hat das Schreiben von Karte {c} abgelehnt')
    except ControllerError as e:
        flash(f'Status nicht geändert – Gerät: {e}', 'err')
        return redirect(url_for('edit', uid=uid))
    db().execute('UPDATE users SET status=?, updated_at=?, updated_by=? WHERE id=?', (new, now(), who(), uid))
    audit('sperren' if new == 'gesperrt' else 'freischalten',
          f'User ID {row["user_no"]} „{display_name(row)}“ Karte {" / ".join(map(str, cards))}')
    db().commit()
    flash(f'„{display_name(row)}“ ist jetzt {new}. Karte {" / ".join(map(str, cards))} '
          + ('aus dem Gerät entfernt.' if new == 'gesperrt' else 'wieder ins Gerät geschrieben.'), 'ok')
    return redirect(url_for('edit', uid=uid))


@app.post('/benutzer/<int:uid>/loeschen')
def delete(uid):
    row = db().execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
    if not row:
        flash('Benutzer nicht gefunden', 'err')
        return redirect(url_for('users'))
    try:
        for c in all_cards_of(row):
            ctl.delete_card(c)
            if ctl.get_card(c):
                raise ControllerError(f'Karte {c} ist nach dem Löschen noch im Gerät')
    except ControllerError as e:
        flash(f'Nicht gelöscht – Gerät: {e}', 'err')
        return redirect(url_for('edit', uid=uid))
    db().execute('DELETE FROM users WHERE id=?', (uid,))
    cards = ' und '.join(map(str, all_cards_of(row)))
    audit('löschen', f'User ID {row["user_no"]} „{display_name(row)}“ Karte {cards}')
    db().commit()
    flash(f'„{display_name(row)}“ gelöscht (Karte {cards} aus dem Gerät entfernt).', 'ok')
    return redirect(url_for('users'))


@app.get('/abgleich')
def sync():
    try:
        dev = {c['card']: c for c in ctl.all_cards()}
    except ControllerError as e:
        flash(f'Gerät nicht erreichbar: {e}', 'err')
        return redirect(url_for('index'))
    rows, locked = {}, {}
    for r in db().execute('SELECT * FROM users').fetchall():
        for c in all_cards_of(r):
            (locked if r['status'] == 'gesperrt' else rows)[c] = r
    missing = [rows[c] for c in rows if c not in dev]
    extra = [dict(dev[c], locked_owner=display_name(locked[c]) if c in locked else '') for c in dev if c not in rows]
    differ = []
    for c, r in rows.items():
        if c in dev:
            d = dev[c]
            want = [r['d1'], r['d2'], r['d3'], r['d4']]
            if d['doors'] != want or d['from'] != r['valid_from'] or d['to'] != r['valid_to']:
                differ.append((r, d))
    return render_template('sync.html', missing=missing, extra=extra, differ=differ, n_dev=len(dev), n_db=len(rows))


@app.post('/abgleich/schreiben')
def sync_push():
    n = err = 0
    for r in db().execute("SELECT * FROM users WHERE status != 'gesperrt'").fetchall():
        for c in all_cards_of(r):
            try:
                if ctl.put_card(c, [r['d1'], r['d2'], r['d3'], r['d4']], r['valid_from'], r['valid_to'], r['pin']):
                    n += 1
                else:
                    err += 1
            except ControllerError:
                err += 1
    audit('abgleich', f'alle Benutzer ins Gerät geschrieben: {n} ok, {err} Fehler')
    db().commit()
    flash(f'{n} Karten ins Gerät geschrieben, {err} Fehler.', 'ok' if not err else 'err')
    return redirect(url_for('sync'))


@app.post('/abgleich/entfernen/<int:card>')
def sync_remove(card):
    o = owner(db(), card)
    if o and o['status'] != 'gesperrt':
        flash('Karte gehört zu einem Benutzer – bitte über den Benutzer löschen.', 'err')
        return redirect(url_for('sync'))
    try:
        ctl.delete_card(card)
    except ControllerError as e:
        flash(f'Gerät: {e}', 'err')
        return redirect(url_for('sync'))
    audit('abgleich', f'Karte {card} ohne Benutzer aus dem Gerät entfernt')
    db().commit()
    flash(f'Karte {card} aus dem Gerät entfernt.', 'ok')
    return redirect(url_for('sync'))


@app.post('/abgleich/uebernehmen/<int:card>')
def sync_adopt(card):
    try:
        d = ctl.get_card(card)
    except ControllerError as e:
        flash(f'Gerät: {e}', 'err')
        return redirect(url_for('sync'))
    if not d:
        flash('Karte nicht im Gerät', 'err')
        return redirect(url_for('sync'))
    name = request.form.get('name', '').strip() or f'Karte {card}'
    db().execute('INSERT OR IGNORE INTO users (name, card, d1, d2, d3, d4, valid_from, valid_to, note, updated_at, updated_by)'
                 ' VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                 (name, card, *d['doors'], d['from'], d['to'], 'aus dem Gerät übernommen', now(), who()))
    audit('abgleich', f'Karte {card} aus dem Gerät als „{name}“ übernommen')
    db().commit()
    flash(f'Karte {card} als „{name}“ übernommen.', 'ok')
    return redirect(url_for('sync'))


@app.get('/herkunft')
def origin():
    """Prüft jeden Eintrag der Import-CSV (SEED_CSV) gegen die App-Datenbank und das Gerät."""
    if not os.path.exists(SEED):
        flash('Import-CSV (SEED_CSV) nicht gefunden', 'err')
        return redirect(url_for('users'))
    src = list(csv.DictReader(open(SEED, encoding='utf-8'), delimiter=';'))
    by_pid = {r['prod_id']: r for r in db().execute('SELECT * FROM users WHERE prod_id IS NOT NULL')}
    try:
        dev = {c['card']: c for c in ctl.all_cards()}
        dev_err = None
    except ControllerError as e:
        dev, dev_err = None, str(e)
    keys = SEED_DOOR_COLS
    rows, ok = [], 0
    for r in src:
        pid, card = int(r['UserID']), int(r['CardNO'])
        want = [1 if r[k] == 'Allow' else 0 for k in keys]
        u = by_pid.get(pid)
        issues = []
        if not u:
            issues.append('fehlt in der App')
        else:
            if u['name'] != r['Name']:
                issues.append('Name in der App geändert')
            if u['card'] != card:
                issues.append('Karte in der App geändert')
            if [u['d1'], u['d2'], u['d3'], u['d4']] != want:
                issues.append('Rechte in der App geändert')
        if dev is not None:
            d = dev.get(card)
            if u and u['status'] == 'gesperrt':
                if d:
                    issues.append('gesperrt, aber noch im Gerät')
            elif not d:
                issues.append('Karte fehlt im Gerät')
            elif d['doors'] != want:
                issues.append('Rechte im Gerät anders')
        ok += not issues
        rows.append({'pid': pid, 'name_src': r['Name'], 'card': card, 'want': want, 'u': u, 'issues': issues})
    src_cards = {int(r['CardNO']) for r in src}
    app_only = db().execute('SELECT * FROM users WHERE prod_id IS NULL ORDER BY name').fetchall()
    app_cards = {c for r in db().execute('SELECT card, card2, card3 FROM users') for c in r if c}
    dev_only = sorted(c for c in (dev or {}) if c not in src_cards and c not in app_cards)
    return render_template('herkunft.html', rows=rows, ok=ok, total=len(src), app_only=app_only,
                           dev_only=dev_only, dev_err=dev_err, seed=os.path.basename(SEED))


def _log_query():
    q = request.args.get('q', '').strip()
    day_from = request.args.get('von', '').strip()
    day_to = request.args.get('bis', '').strip()
    door = request.args.get('tuer', '').strip()
    sql = ('SELECT e.*, u.id AS uid, u.name AS u_name, u.first_name, u.last_name, u.user_no AS cur_pid, u.status AS u_status,'
           ' u.department AS dept FROM events e'
           ' LEFT JOIN users u ON (u.card = e.card OR u.card2 = e.card OR u.card3 = e.card) AND e.type = 1 WHERE 1=1')
    args = []
    if q:
        sql += (' AND (e.name LIKE ? OR u.name LIKE ? OR u.first_name LIKE ? OR u.last_name LIKE ?'
                ' OR CAST(e.card AS TEXT) LIKE ? OR CAST(COALESCE(u.user_no, e.prod_id) AS TEXT) LIKE ?)')
        args += [f'%{q}%'] * 6
    if day_from:
        sql += ' AND e.time >= ?'; args.append(day_from + ' 00:00:00')
    if day_to:
        sql += ' AND e.time <= ?'; args.append(day_to + ' 23:59:59')
    if door.isdigit():
        sql += ' AND e.door = ?'; args.append(int(door))
    dev = request.args.get('geraet', '').strip()
    if dev.isdigit():
        sql += ' AND e.dev_sn = ?'; args.append(int(dev))
    uid = request.args.get('uid', '').strip()
    if uid.isdigit():
        sql += (' AND u.id = ? AND e.time >= COALESCE((SELECT MAX(ca.since) FROM card_assign ca'
                ' WHERE ca.card = e.card AND ca.uid = u.id AND ca.until IS NULL), \'\')')
        args.append(int(uid))
    return sql + ' ORDER BY e.time DESC, e.dev_index DESC', args, dict(q=q, von=day_from, bis=day_to, tuer=door, geraet=dev, uid=uid)


def _cur_name(r):
    if r['uid'] is None:
        return None
    if r['last_name'] or r['first_name']:
        return ', '.join(x for x in (r['last_name'], r['first_name']) if x)
    return r['u_name']


@app.get('/')
def index():
    sql, args, f = _log_query()
    per = request.args.get('n', '20')
    per = int(per) if per in ('20', '50', '100') else 20
    total = db().execute(f'SELECT COUNT(*) FROM ({sql})', args).fetchone()[0]
    pages = max(1, (total + per - 1) // per)
    page = request.args.get('s', '1')
    page = min(max(int(page) if page.isdigit() else 1, 1), pages)
    since = {(r[0], r[1]): r[2] for r in db().execute('SELECT card, uid, MAX(since) FROM card_assign WHERE until IS NULL GROUP BY card, uid')}
    rows = []
    for r in db().execute(sql + ' LIMIT ? OFFSET ?', args + [per, (page - 1) * per]).fetchall():
        r = dict(r, cur_name=_cur_name(r))
        s0 = since.get((r['card'], r['uid']))
        r['prev'] = bool(r['uid'] is not None and s0 and r['time'] < s0)   # vor der Weitergabe: gehörte jemand anderem
        rows.append(r)
    return render_template('log.html', rows=rows, f=f, per=per, page=page, pages=pages, total=total,
                           all_total=db().execute('SELECT COUNT(*) FROM events').fetchone()[0], st=poll_state, pst=pull_state,
                           multi=db().execute('SELECT COUNT(DISTINCT dev_sn) FROM events').fetchone()[0] > 1,
                           REASONS=REASONS, EVENT_TYPES=EVENT_TYPES, auto=request.args.get('auto', '1') != '0')


@app.get('/log')
def log():
    return redirect(url_for('index', **request.args))


@app.get('/log.csv')
def log_csv():
    import io
    sql, args, _ = _log_query()
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=';')
    w.writerow(['Zeit', 'Name', 'Tag-ID', 'User ID', 'Tür', 'Ergebnis', 'Grund', 'Ereignis-Nr. Gerät'])
    for r in db().execute(sql, args):
        door = DOORS[r['door'] - 1] if 1 <= (r['door'] or 0) <= 4 else r['door']
        w.writerow([r['time'], _cur_name(r) or r['name'] or '', r['card'] if r['type'] == 1 else '',
                    r['cur_pid'] or r['prod_id'] or '', door, 'erlaubt' if r['granted'] else 'abgelehnt',
                    REASONS.get(r['reason'], r['reason']), r['dev_index']])
    return Response('\ufeff' + buf.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename=zutritt-log-{datetime.now():%Y%m%d-%H%M}.csv'})


@app.get('/ereignisse')
def events():
    return redirect(url_for('index'))


@app.route('/geraet', methods=['GET', 'POST'])
def device():
    if request.method == 'POST':
        act = request.form.get('action', '')
        try:
            if act == 'zeit':
                t = ctl.set_time()
                audit('gerät', f'Uhr gestellt auf {t}')
                flash(f'Uhr gestellt: {t}', 'ok')
            elif act.startswith('oeffnen'):
                door = int(act[-1])
                if not 1 <= door <= 4:
                    raise ValueError
                ok = ctl.open_door(door)
                audit('gerät', f'Tür {door} ({DOORS[door - 1]}) ferngeöffnet: {ok}')
                flash(f'Tür {door} ({DOORS[door - 1]}) geöffnet' if ok else 'Gerät hat abgelehnt', 'ok' if ok else 'err')
            db().commit()
        except (ControllerError, ValueError) as e:
            flash(f'Fehler: {e}', 'err')
        return redirect(url_for('device'))
    info, err = {}, None
    try:
        info = ctl.info()
        info['time'] = ctl.get_time()
        info['status'] = ctl.status()
        info['doors'] = [ctl.door_control(i) for i in range(1, 5)]
        info['cards'] = ctl.card_count()
    except ControllerError as e:
        err = str(e)
    log = db().execute('SELECT * FROM audit ORDER BY id DESC LIMIT 100').fetchall()
    return render_template('device.html', info=info, err=err, log=log, now=now())


@app.get('/api/ereignisse')
def api_events():
    if not API_TOKEN or request.headers.get('X-Api-Token') != API_TOKEN:
        abort(403)
    after = int(request.args.get('nach', 0))
    n = min(int(request.args.get('n', 5000)), 5000)
    rows = db().execute('SELECT dev_index, time, type, granted, door, direction, card, reason, name, prod_id FROM events'
                        ' WHERE dev_sn=? AND dev_index>? ORDER BY dev_index LIMIT ?', (SN, after, n)).fetchall()
    return jsonify([dict(r) for r in rows])


@app.get('/version')
def version():
    return {'version': APP_VERSION, 'instance': INSTANCE, 'device_sn': SN, 'read_only': READ_ONLY}


@app.get('/healthz')
def healthz():
    return 'ok'


init_db()
start_poller()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=8080, debug=True)
