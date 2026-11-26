"""Database schema and helpers (SQLite, one file: ~/TravelLog/data/travel.db).

Design notes for future development:
- Trips are the core record.
- Reusable lists (countries, cities, hotels, cruise lines, activities, sights...)
  all live in ONE table, `items`, with a `kind`. The kinds themselves are rows
  in `kinds`, so adding a new list later is a data change, not a schema change.
- Items can have a parent (city -> country, hotel -> city, ship -> cruise line).
  When an item is linked to a trip, its parents are linked automatically, so
  "Tokyo" also counts as a trip to "Japan".
- Celebrity encounters and shows are their own records; they MAY link to a trip.
- Attachments (photos, scans, PDFs) belong to a trip, show, encounter, or the
  scan inbox. Files are stored as ordinary files under ~/TravelLog/media.
"""
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from . import config

SCHEMA_VERSION = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS kinds (
    key TEXT PRIMARY KEY,
    label TEXT NOT NULL,          -- singular, e.g. "City"
    plural TEXT NOT NULL,         -- e.g. "Cities"
    parent_kind TEXT,             -- e.g. city -> country
    detail_label TEXT,            -- optional extra field, e.g. "Passengers" for ships
    on_trip INTEGER NOT NULL DEFAULT 1,  -- shown on the trip form
    sort INTEGER NOT NULL DEFAULT 100,
    builtin INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL REFERENCES kinds(key),
    name TEXT NOT NULL COLLATE NOCASE,
    parent_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
    detail TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (kind, name)
);

CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    start_date TEXT,              -- YYYY-MM-DD
    date_approx INTEGER NOT NULL DEFAULT 0,
    days INTEGER,
    description TEXT NOT NULL DEFAULT '',
    cost REAL,
    journal_ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trip_items (
    trip_id INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    PRIMARY KEY (trip_id, item_id)
);

CREATE TABLE IF NOT EXISTS labels (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);

CREATE TABLE IF NOT EXISTS trip_labels (
    trip_id INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    label_id INTEGER NOT NULL REFERENCES labels(id) ON DELETE CASCADE,
    PRIMARY KEY (trip_id, label_id)
);

CREATE TABLE IF NOT EXISTS highlights (
    id INTEGER PRIMARY KEY,
    trip_id INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    sort INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS shows (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    venue TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    show_date TEXT,
    trip_id INTEGER REFERENCES trips(id) ON DELETE SET NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS encounters (
    id INTEGER PRIMARY KEY,
    celebrity_id INTEGER NOT NULL REFERENCES items(id),
    how TEXT NOT NULL DEFAULT '',
    encounter_date TEXT,
    place TEXT NOT NULL DEFAULT '',
    trip_id INTEGER REFERENCES trips(id) ON DELETE SET NULL,
    show_id INTEGER REFERENCES shows(id) ON DELETE SET NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY,
    owner_type TEXT NOT NULL,     -- trip | show | encounter | inbox
    owner_id INTEGER NOT NULL DEFAULT 0,
    path TEXT NOT NULL,           -- relative to ~/TravelLog/media
    original_name TEXT NOT NULL DEFAULT '',
    media_type TEXT NOT NULL,     -- image | pdf | other
    caption TEXT NOT NULL DEFAULT '',
    ocr_text TEXT NOT NULL DEFAULT '',
    ocr_status TEXT NOT NULL DEFAULT 'pending',  -- pending | done | unavailable | error | skipped
    created_at TEXT NOT NULL
);

-- v2: nicknames ("also known as") for any list entry
CREATE TABLE IF NOT EXISTS item_aliases (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    alias TEXT NOT NULL COLLATE NOCASE,
    UNIQUE (kind, alias)
);

-- v2: names the celebrity finder should not suggest again for a trip
CREATE TABLE IF NOT EXISTS celeb_dismissed (
    trip_id INTEGER NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    name TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY (trip_id, name)
);

-- v4: sections for a trip's files (one shared list for all trips)
CREATE TABLE IF NOT EXISTS sections (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    kind TEXT NOT NULL DEFAULT 'files',   -- files | celebrities | shows
    sort INTEGER NOT NULL DEFAULT 100,
    builtin INTEGER NOT NULL DEFAULT 0,
    role TEXT UNIQUE                      -- built-ins only: photos | tickets | documents | celebrities | shows
);

CREATE INDEX IF NOT EXISTS idx_items_kind ON items(kind);
CREATE INDEX IF NOT EXISTS idx_alias_item ON item_aliases(item_id);
CREATE INDEX IF NOT EXISTS idx_trip_items_item ON trip_items(item_id);
CREATE INDEX IF NOT EXISTS idx_attach_owner ON attachments(owner_type, owner_id);
CREATE INDEX IF NOT EXISTS idx_trips_date ON trips(start_date);
"""

# key, label, plural, parent_kind, detail_label, on_trip, sort
BUILTIN_KINDS = [
    ("country", "Country", "Countries & territories", None, None, 1, 10),
    ("state", "State", "States", "country", None, 1, 20),
    ("city", "City", "Cities", "country", None, 1, 30),
    ("person", "Person", "People we traveled with", None, None, 1, 40),
    ("hotel", "Hotel", "Hotels", "city", None, 1, 50),
    ("airline", "Airline", "Airlines", None, None, 1, 60),
    ("cruise_line", "Cruise line", "Cruise lines", None, None, 1, 70),
    ("cruise_ship", "Cruise ship", "Cruise ships", "cruise_line", "Passengers", 1, 80),
    ("tour_company", "Tour company / agency", "Tour companies & travel agencies", None, None, 1, 90),
    ("activity", "Activity", "Activities", None, None, 1, 100),
    ("sight", "Sight", "Sights & landmarks", None, None, 1, 110),
    ("cemetery", "U.S. cemetery", "U.S. cemeteries (ABMC)", None, None, 1, 120),
    ("celebrity", "Celebrity", "Celebrities", None, None, 0, 200),
]

DEFAULT_LABELS = ["Travel", "Clothing Optional", "Visit"]

# role, name, kind, sort. Files go to "photos" or "documents" automatically.
BUILTIN_SECTIONS = [("photos", "Photos", "files", 10), ("tickets", "Tickets", "files", 20), ("documents", "Documents", "files", 30),
                    ("celebrities", "Celebrities", "celebrities", 40), ("shows", "Shows", "shows", 50)]

ENCOUNTER_HOW = ["Met in person", "Saw perform", "Photo together", "Autograph", "Saw in person", "Other"]


def now():
    return datetime.now().isoformat(timespec="seconds")


def connect(path=None):
    conn = sqlite3.connect(str(path or config.DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(path=None):
    conn = connect(path)
    conn.executescript(SCHEMA)
    for k in BUILTIN_KINDS:
        conn.execute(
            "INSERT OR IGNORE INTO kinds(key,label,plural,parent_kind,detail_label,on_trip,sort,builtin) "
            "VALUES (?,?,?,?,?,?,?,1)", k)
    seeded = conn.execute("SELECT value FROM meta WHERE key='seeded'").fetchone()
    if not seeded:
        seed_dir = Path(__file__).parent / "seed"
        ts = now()
        for name in json.loads((seed_dir / "countries.json").read_text()):
            conn.execute("INSERT OR IGNORE INTO items(kind,name,created_at) VALUES ('country',?,?)", (name, ts))
        us = conn.execute("SELECT id FROM items WHERE kind='country' AND name='United States'").fetchone()
        for name in json.loads((seed_dir / "us_states.json").read_text()):
            conn.execute("INSERT OR IGNORE INTO items(kind,name,parent_id,created_at) VALUES ('state',?,?,?)",
                         (name, us["id"] if us else None, ts))
        for name in DEFAULT_LABELS:
            conn.execute("INSERT OR IGNORE INTO labels(name) VALUES (?)", (name,))
        conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('seeded','1')")
    # v3: a main picture for any list entry (people, celebrities, ships...)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
    if "photo_id" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN photo_id INTEGER")
    # v4: which section a trip file is in (NULL = automatic: pictures -> Photos, everything else -> Documents)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(attachments)")}
    if "section_id" not in cols:
        conn.execute("ALTER TABLE attachments ADD COLUMN section_id INTEGER")
    for role, name, kind, sort in BUILTIN_SECTIONS:
        if not conn.execute("SELECT 1 FROM sections WHERE role=?", (role,)).fetchone():
            conn.execute("INSERT OR IGNORE INTO sections(name,kind,sort,builtin,role) VALUES (?,?,?,1,?)", (name, kind, sort, role))
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('schema_version',?)", (str(SCHEMA_VERSION),))
    conn.commit()
    conn.close()


# ---------- kinds & items ----------

def kinds(conn, on_trip=None):
    sql = "SELECT * FROM kinds"
    if on_trip is not None:
        sql += " WHERE on_trip=%d" % (1 if on_trip else 0)
    return conn.execute(sql + " ORDER BY sort, label").fetchall()


def kind(conn, key):
    return conn.execute("SELECT * FROM kinds WHERE key=?", (key,)).fetchone()


def find_item(conn, kind_key, name):
    """Find by name, or by nickname ("Bob" finds "Robert Smith")."""
    name = " ".join((name or "").split())
    row = conn.execute("SELECT * FROM items WHERE kind=? AND name=?", (kind_key, name)).fetchone()
    if row:
        return row
    return conn.execute("SELECT i.* FROM item_aliases a JOIN items i ON i.id=a.item_id WHERE a.kind=? AND a.alias=?",
                        (kind_key, name)).fetchone()


def aliases(conn, item_id):
    return [r["alias"] for r in conn.execute("SELECT alias FROM item_aliases WHERE item_id=? ORDER BY alias", (item_id,))]


def add_alias(conn, item_id, alias):
    """Returns None on success, or an explanation of why not."""
    alias = " ".join((alias or "").split())
    it = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    if not alias or not it:
        return "Please type a nickname."
    other = find_item(conn, it["kind"], alias)
    if other and other["id"] != item_id:
        return f"“{alias}” is already used by “{other['name']}”."
    if other and other["id"] == item_id:
        return None  # already its name or one of its nicknames
    conn.execute("INSERT OR IGNORE INTO item_aliases(item_id,kind,alias) VALUES (?,?,?)", (item_id, it["kind"], alias))
    return None


def remove_alias(conn, item_id, alias):
    conn.execute("DELETE FROM item_aliases WHERE item_id=? AND alias=?", (item_id, alias))


def get_or_create_item(conn, kind_key, raw_name, parent_guess=None):
    """Find or create an item. Supports 'Name, Parent' when Parent is an
    existing item of the parent kind (e.g. 'Hamilton, Bermuda')."""
    name = " ".join(raw_name.split())
    if not name:
        return None
    existing = find_item(conn, kind_key, name)
    if existing:
        return existing["id"]
    k = kind(conn, kind_key)
    parent_id = None
    if k and k["parent_kind"] and "," in name:
        base, _, suffix = name.rpartition(",")
        p = find_item(conn, k["parent_kind"], suffix.strip())
        if p and base.strip():
            name, parent_id = base.strip(), p["id"]
            existing = find_item(conn, kind_key, name)
            if existing:
                if existing["parent_id"] is None:
                    conn.execute("UPDATE items SET parent_id=? WHERE id=?", (parent_id, existing["id"]))
                return existing["id"]
    if parent_id is None and parent_guess:
        parent_id = parent_guess
    cur = conn.execute("INSERT INTO items(kind,name,parent_id,created_at) VALUES (?,?,?,?)",
                       (kind_key, name, parent_id, now()))
    return cur.lastrowid


def item_ancestors(conn, item_id):
    out, seen = [], set()
    row = conn.execute("SELECT parent_id FROM items WHERE id=?", (item_id,)).fetchone()
    while row and row["parent_id"] and row["parent_id"] not in seen:
        pid = row["parent_id"]
        seen.add(pid)
        out.append(pid)
        row = conn.execute("SELECT parent_id FROM items WHERE id=?", (pid,)).fetchone()
    return out


def set_trip_items(conn, trip_id, by_kind):
    """Replace the trip's list entries with exactly these (used by the trip form)."""
    _link_items(conn, trip_id, by_kind, replace=True)


def add_trip_items(conn, trip_id, by_kind):
    """Add these list entries to the trip, keeping what's already there (used by import)."""
    _link_items(conn, trip_id, by_kind, replace=False)


def _link_items(conn, trip_id, by_kind, replace):
    # Guess parents for brand-new items from what's on this same trip,
    # e.g. a new city on a trip with exactly one country.
    lookup = {}
    for kk, names in by_kind.items():
        lookup[kk] = [find_item(conn, kk, n) for n in names if n.strip()]
    if replace:
        conn.execute(
            "DELETE FROM trip_items WHERE trip_id=? AND item_id IN "
            "(SELECT i.id FROM items i JOIN kinds k ON k.key=i.kind WHERE k.on_trip=1)", (trip_id,))
    ids = []
    order = {k["key"]: k["sort"] for k in kinds(conn)}  # parents sort before children
    for kk in sorted(by_kind, key=lambda x: order.get(x, 999)):
        k = kind(conn, kk)
        guess = None
        if k and k["parent_kind"]:
            parents = [r for r in lookup.get(k["parent_kind"], []) if r]
            parent_names = by_kind.get(k["parent_kind"], [])
            if len(parent_names) == 1:
                p = find_item(conn, k["parent_kind"], parent_names[0])
                guess = p["id"] if p else None
            elif len(parents) == 1:
                guess = parents[0]["id"]
        for n in by_kind[kk]:
            iid = get_or_create_item(conn, kk, n, guess)
            if iid:
                ids.append(iid)
    all_ids = set(ids)
    for iid in ids:
        all_ids.update(item_ancestors(conn, iid))
    for iid in all_ids:
        conn.execute("INSERT OR IGNORE INTO trip_items(trip_id,item_id) VALUES (?,?)", (trip_id, iid))


def trip_items(conn, trip_id):
    rows = conn.execute(
        "SELECT i.*, k.sort FROM trip_items ti JOIN items i ON i.id=ti.item_id "
        "JOIN kinds k ON k.key=i.kind WHERE ti.trip_id=? ORDER BY k.sort, i.name", (trip_id,)).fetchall()
    out = {}
    for r in rows:
        out.setdefault(r["kind"], []).append(r)
    return out


def item_names(conn, kind_key):
    return [r["name"] for r in conn.execute("SELECT name FROM items WHERE kind=? ORDER BY name", (kind_key,))]


def item_choices(conn, kind_key):
    """(value, label) pairs for type-ahead lists, nicknames included."""
    out = [(r["name"], "") for r in conn.execute("SELECT name FROM items WHERE kind=? ORDER BY name", (kind_key,))]
    out += [(r["alias"], r["name"]) for r in conn.execute(
        "SELECT a.alias, i.name FROM item_aliases a JOIN items i ON i.id=a.item_id WHERE a.kind=? ORDER BY a.alias", (kind_key,))]
    return out


def link_parent_to_trips(conn, item_id):
    """After an item gets a parent, add the parent(s) to every trip with the item."""
    anc = item_ancestors(conn, item_id)
    trips = [r["trip_id"] for r in conn.execute("SELECT trip_id FROM trip_items WHERE item_id=?", (item_id,))]
    for t in trips:
        for a in anc:
            conn.execute("INSERT OR IGNORE INTO trip_items(trip_id,item_id) VALUES (?,?)", (t, a))


def merge_items(conn, keep_id, remove_id):
    """Merge duplicate items (e.g. 'NYC' into 'New York City')."""
    if keep_id == remove_id:
        return
    conn.execute("INSERT OR IGNORE INTO trip_items(trip_id,item_id) "
                 "SELECT trip_id, ? FROM trip_items WHERE item_id=?", (keep_id, remove_id))
    conn.execute("DELETE FROM trip_items WHERE item_id=?", (remove_id,))
    conn.execute("UPDATE items SET parent_id=? WHERE parent_id=?", (keep_id, remove_id))
    conn.execute("UPDATE encounters SET celebrity_id=? WHERE celebrity_id=?", (keep_id, remove_id))
    gone = conn.execute("SELECT kind, name FROM items WHERE id=?", (remove_id,)).fetchone()
    conn.execute("UPDATE OR IGNORE item_aliases SET item_id=? WHERE item_id=?", (keep_id, remove_id))
    conn.execute("DELETE FROM items WHERE id=?", (remove_id,))
    if gone:  # the merged-away name becomes a nickname, so typing it still works
        conn.execute("INSERT OR IGNORE INTO item_aliases(item_id,kind,alias) VALUES (?,?,?)", (keep_id, gone["kind"], gone["name"]))
    link_parent_to_trips(conn, keep_id)


# ---------- sections ----------

def sections(conn):
    return conn.execute("SELECT * FROM sections ORDER BY sort, name").fetchall()


def auto_section_id(conn, media_type):
    """Where a file goes when no section was chosen (works even if Photos/Documents were renamed)."""
    role = "photos" if media_type == "image" else "documents"
    row = conn.execute("SELECT id FROM sections WHERE role=?", (role,)).fetchone()
    return row["id"] if row else None


def get_or_create_section(conn, name):
    name = " ".join((name or "").split())
    if not name:
        return None
    row = conn.execute("SELECT * FROM sections WHERE name=?", (name,)).fetchone()
    if row:
        return row["id"] if row["kind"] == "files" else None
    top = conn.execute("SELECT COALESCE(MAX(sort),100) FROM sections").fetchone()[0]
    return conn.execute("INSERT INTO sections(name,kind,sort,builtin) VALUES (?,?,?,0)", (name, "files", top + 10)).lastrowid


# ---------- labels ----------

def labels(conn):
    return conn.execute("SELECT * FROM labels ORDER BY name").fetchall()


def trip_labels(conn, trip_id):
    return conn.execute("SELECT l.* FROM trip_labels tl JOIN labels l ON l.id=tl.label_id "
                        "WHERE tl.trip_id=? ORDER BY l.name", (trip_id,)).fetchall()


def set_trip_labels(conn, trip_id, label_ids, new_label=""):
    conn.execute("DELETE FROM trip_labels WHERE trip_id=?", (trip_id,))
    ids = {int(x) for x in label_ids if str(x).isdigit()}
    for nl in [x.strip() for x in new_label.split(",") if x.strip()]:
        conn.execute("INSERT OR IGNORE INTO labels(name) VALUES (?)", (nl,))
        ids.add(conn.execute("SELECT id FROM labels WHERE name=?", (nl,)).fetchone()["id"])
    for lid in ids:
        conn.execute("INSERT OR IGNORE INTO trip_labels(trip_id,label_id) VALUES (?,?)", (trip_id, lid))


# ---------- trips ----------

def trip_choices(conn):
    return conn.execute("SELECT id, title, start_date FROM trips ORDER BY start_date DESC, title").fetchall()


def end_date(start, days):
    from datetime import date, timedelta
    try:
        d = date.fromisoformat(start)
        return (d + timedelta(days=max(int(days or 1), 1) - 1)).isoformat()
    except Exception:
        return None
