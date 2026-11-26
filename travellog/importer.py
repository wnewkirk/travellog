"""Import trips from Dad's spreadsheet workbook (.xlsx).

Nothing personal lives in this code. Everything comes from the workbook:

Trip sheets (columns found by their header row: Title, Sdate, Days, Doc, Jr, People, Cost, Notes/Description)
    "Master"    -> trips labeled "Travel"
    "Master-N"  -> trips labeled "Clothing Optional"
    Doc = X/XX  -> label "Paper documents"
    Jr  = n     -> journal field "Journal n"

Link sheets, one row per detail, keyed by the trip's start date (column A = date, B = value):
    People, Highlights, Celebrities, Hotels, Tour, TvlAg, Cities ("City, Country"), States,
    Countries, Cruise Ship (B = ship, C = cruise line), Airline, Cemeteries

Optional private sheets prepared for this family (keep them out of the public repo):
    "TL People Codes"  A = code (e.g. TLLM), B = names separated by ";"   (code "_exclude" = names to skip)
    "TL Celebrities"   A = trip start date, B = celebrity, C = how, D = include (yes/no)
    "TL Nicknames"     A = list (person, city, celebrity...), B = entry, C = nickname
    "TL Notes"         A = list, B = entry, C = note (e.g. "Grandson"); only fills empty notes

Trips are matched on start date (Dad's design: SDATE is the trip ID). A trip that
already exists is never overwritten: only blank fields are filled and missing
details/labels/highlights are added. So importing twice is safe.
"""
import difflib
import json
import secrets
from datetime import date, datetime

from . import backup, config, db

TRIP_SHEETS = {"master": ["Travel"], "master-n": ["Clothing Optional"]}
DOC_LABEL = "Paper documents"
LINK_SHEETS = {
    "people": "person", "hotels": "hotel", "tour": "tour_company", "tvlag": "tour_company",
    "cities": "city", "states": "state", "countries": "country", "airline": "airline",
    "airlines": "airline", "cemeteries": "cemetery",
}
HOW_DEFAULT = "Saw in person"


def _s(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return " ".join(str(v).split())


def _date(v):
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    s = _s(v)
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m-%d-%Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None


def _rows(ws):
    return [list(r) for r in ws.iter_rows(values_only=True)]


def _header(rows):
    for i, r in enumerate(rows[:6]):
        names = [_s(c).lower() for c in r]
        if "title" in names and ("sdate" in names or "start date" in names):
            return i, {n: j for j, n in enumerate(names) if n}
    return None, None


def _private(wb):
    sheets = {ws.title.strip().lower(): ws for ws in wb.worksheets}
    codes, exclude, celebs, nicks, notes = {}, set(), [], [], []
    ws = sheets.get("tl people codes")
    if ws:
        for r in _rows(ws)[1:]:
            code, names = _s(r[0] if r else ""), _s(r[1] if len(r) > 1 else "")
            people = [n.strip() for n in names.split(";") if n.strip()]
            if code == "_exclude":
                exclude.update(p.lower() for p in people)
            elif code:
                codes[code.lower()] = people
    ws = sheets.get("tl celebrities")
    if ws:
        for r in _rows(ws)[1:]:
            r = (r + [None] * 4)[:4]
            d, name = _date(r[0]), _s(r[1])
            if d and name:
                celebs.append({"date": d, "name": name, "how": _s(r[2]) or HOW_DEFAULT,
                               "include": _s(r[3]).lower() not in ("no", "n", "false", "0")})
    ws = sheets.get("tl nicknames")
    if ws:
        for r in _rows(ws)[1:]:
            r = (r + [None] * 3)[:3]
            if _s(r[0]) and _s(r[1]) and _s(r[2]):
                nicks.append({"kind": _s(r[0]).lower().replace(" ", "_"), "entry": _s(r[1]), "alias": _s(r[2])})
    ws = sheets.get("tl notes")
    if ws:
        for r in _rows(ws)[1:]:
            r = (r + [None] * 3)[:3]
            if _s(r[0]) and _s(r[1]) and _s(r[2]):
                notes.append({"kind": _s(r[0]).lower().replace(" ", "_"), "entry": _s(r[1]), "note": _s(r[2])})
    return sheets, codes, exclude, celebs, nicks, notes


def build_plan(conn, path):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    sheets, codes, exclude, celebs, nicks, notes = _private(wb)
    warnings, corrections = [], []
    trips, by_date = [], {}
    kinds = {k["key"] for k in db.kinds(conn)}

    for sheet_key, labels in TRIP_SHEETS.items():
        ws = sheets.get(sheet_key)
        if not ws:
            continue
        rows = _rows(ws)
        h, cols = _header(rows)
        if h is None:
            warnings.append(f"Sheet “{ws.title}”: couldn't find the header row (Title, Sdate…); skipped.")
            continue
        get = lambda r, *names: next((r[cols[n]] for n in names if n in cols and cols[n] < len(r)), None)
        for r in rows[h + 1:]:
            title = _s(get(r, "title"))
            if not title:
                continue
            d = _date(get(r, "sdate", "start date"))
            if not d:
                warnings.append(f"“{title}” ({ws.title}) has no usable start date; skipped.")
                continue
            if d in by_date:
                warnings.append(f"Two trips start on {d} (“{by_date[d]['title']}” and “{title}”); only the first was used.")
                continue
            t = {"date": d, "title": title, "sheet": ws.title, "labels": list(labels),
                 "days": int(_num(get(r, "days"))) if _num(get(r, "days")) else None,
                 "cost": _num(get(r, "cost")),
                 "description": str(get(r, "notes", "description") or "").strip(),
                 "journal_ref": "", "items": {}, "highlights": [], "people_code": _s(get(r, "people"))}
            jr = _num(get(r, "jr", "journal"))
            if jr:
                t["journal_ref"] = f"Journal {int(jr) if float(jr).is_integer() else jr}"
            if _s(get(r, "doc")).lower().startswith("x"):
                t["labels"].append(DOC_LABEL)
            code = t["people_code"]
            if code:
                people = codes.get(code.lower())
                if people is None:
                    people = codes.get(code.replace(" ", "").lower())
                if people is None:
                    if codes:
                        warnings.append(f"“{title}” ({d[:4]}): people code “{code}” isn't in the TL People Codes sheet; not imported.")
                else:
                    t["items"].setdefault("person", []).extend(people)
            trips.append(t)
            by_date[d] = t

    # Link sheets
    for sheet_key, ws in sheets.items():
        if sheet_key == "cruise ship" or sheet_key == "highlights" or sheet_key == "celebrities" or sheet_key in LINK_SHEETS:
            for r in _rows(ws)[1:]:
                r = (r + [None] * 3)[:3]
                d, val = _date(r[0]), _s(r[1])
                if not d or not val:
                    continue
                t = by_date.get(d)
                if not t:
                    warnings.append(f"{ws.title}: “{val}” is dated {d}, but no trip starts that day; not imported.")
                    continue
                if sheet_key == "highlights":
                    t["highlights"].append(val)
                elif sheet_key == "celebrities":
                    celebs.append({"date": d, "name": val, "how": HOW_DEFAULT, "include": True})
                elif sheet_key == "cruise ship":
                    line = _s(r[2])
                    if line:
                        t["items"].setdefault("cruise_line", []).append(line)
                        t["items"].setdefault("cruise_ship", []).append(f"{val}, {line}")
                    else:
                        t["items"].setdefault("cruise_ship", []).append(val)
                else:
                    kind_key = LINK_SHEETS[sheet_key]
                    if kind_key == "person" and val.lower() in exclude:
                        continue
                    t["items"].setdefault(kind_key, []).append(val)

    # Spelling fixes for countries (against TravelLog's full country list)
    countries = db.item_names(conn, "country")
    def fix_country(name, where):
        if db.find_item(conn, "country", name):
            return name
        close = difflib.get_close_matches(name, countries, n=1, cutoff=0.8)
        if close:
            msg = f"{where}: “{name}” → “{close[0]}”"
            if msg not in corrections:
                corrections.append(msg)
            return close[0]
        warnings.append(f"{where}: “{name}” isn't in the country list; it will be added as a new entry.")
        return name
    for t in trips:
        where = f"{t['title']} ({t['date'][:4]})"
        if "country" in t["items"]:
            t["items"]["country"] = [fix_country(c, where) for c in t["items"]["country"]]
        if "city" in t["items"]:
            fixed = []
            for c in t["items"]["city"]:
                if "," in c:
                    base, _, ctry = c.rpartition(",")
                    c = f"{base.strip()}, {fix_country(ctry.strip(), where)}"
                fixed.append(c)
            t["items"]["city"] = fixed
        for k in list(t["items"]):
            seen, uniq = set(), []
            for v in t["items"][k]:
                if v.lower() not in seen:
                    seen.add(v.lower())
                    uniq.append(v)
            t["items"][k] = uniq
            if k not in kinds:
                warnings.append(f"Unknown list “{k}”; skipped.")
                del t["items"][k]

    # Already in TravelLog?
    for t in trips:
        ex = conn.execute("SELECT id, title FROM trips WHERE start_date=?", (t["date"],)).fetchone()
        t["existing_id"] = ex["id"] if ex else None
        t["existing_title"] = ex["title"] if ex else None

    for c in celebs:
        t = by_date.get(c["date"])
        c["trip_title"] = t["title"] if t else None
        if not t:
            warnings.append(f"Celebrity “{c['name']}” is dated {c['date']}, but no trip starts that day; it will be skipped.")

    plan = {"trips": trips, "celebs": [c for c in celebs if c.get("trip_title")], "nicknames": nicks, "notes": notes,
            "warnings": warnings, "corrections": corrections, "created": db.now(),
            "has_codes": bool(codes)}
    return plan


# ---------- storing a plan between preview and import ----------

def _tmp_dir():
    d = config.HOME / "import_tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_plan(plan):
    token = secrets.token_hex(8)
    (_tmp_dir() / f"{token}.json").write_text(json.dumps(plan))
    return token


def load_plan(token):
    if not token.isalnum():
        return None
    p = _tmp_dir() / f"{token}.json"
    return json.loads(p.read_text()) if p.exists() else None


# ---------- applying ----------

def apply(conn, plan, celeb_rows=None):
    """celeb_rows: list of {date, name, how} chosen in the preview (None = use plan defaults)."""
    backup.backup_now("before-import")
    result = {"new": 0, "updated": 0, "celebs": 0, "nicknames": 0, "highlights": 0}
    ts = db.now()

    for n in plan.get("nicknames", []):
        if not db.kind(conn, n["kind"]):
            continue
        iid = db.get_or_create_item(conn, n["kind"], n["entry"])
        if iid and db.add_alias(conn, iid, n["alias"]) is None:
            result["nicknames"] += 1

    for n in plan.get("notes", []):
        if not db.kind(conn, n["kind"]):
            continue
        iid = db.get_or_create_item(conn, n["kind"], n["entry"])
        if iid:
            conn.execute("UPDATE items SET notes=? WHERE id=? AND notes=''", (n["note"], iid))

    trip_ids = {}
    for t in plan["trips"]:
        tid = t.get("existing_id")
        if tid and not conn.execute("SELECT 1 FROM trips WHERE id=?", (tid,)).fetchone():
            tid = None
        if not tid:
            again = conn.execute("SELECT id FROM trips WHERE start_date=?", (t["date"],)).fetchone()
            tid = again["id"] if again else None
        if tid:
            cur = conn.execute("SELECT * FROM trips WHERE id=?", (tid,)).fetchone()
            conn.execute(
                "UPDATE trips SET days=COALESCE(days,?), cost=COALESCE(cost,?), "
                "description=CASE WHEN description='' THEN ? ELSE description END, "
                "journal_ref=CASE WHEN journal_ref='' THEN ? ELSE journal_ref END, updated_at=? WHERE id=?",
                (t["days"], t["cost"], t["description"], t["journal_ref"], ts, tid))
            result["updated"] += 1
        else:
            tid = conn.execute(
                "INSERT INTO trips(title,start_date,date_approx,days,description,cost,journal_ref,created_at,updated_at) "
                "VALUES (?,?,0,?,?,?,?,?,?)",
                (t["title"], t["date"], t["days"], t["description"], t["cost"], t["journal_ref"], ts, ts)).lastrowid
            result["new"] += 1
        trip_ids[t["date"]] = tid
        db.add_trip_items(conn, tid, t["items"])
        for name in t["labels"]:
            conn.execute("INSERT OR IGNORE INTO labels(name) VALUES (?)", (name,))
            lid = conn.execute("SELECT id FROM labels WHERE name=?", (name,)).fetchone()["id"]
            conn.execute("INSERT OR IGNORE INTO trip_labels(trip_id,label_id) VALUES (?,?)", (tid, lid))
        have = {r["text"].lower() for r in conn.execute("SELECT text FROM highlights WHERE trip_id=?", (tid,))}
        n = conn.execute("SELECT COUNT(*) FROM highlights WHERE trip_id=?", (tid,)).fetchone()[0]
        for h in t["highlights"]:
            if h.lower() not in have:
                conn.execute("INSERT INTO highlights(trip_id,text,sort) VALUES (?,?,?)", (tid, h, n))
                have.add(h.lower())
                n += 1
                result["highlights"] += 1

    rows = celeb_rows if celeb_rows is not None else [c for c in plan.get("celebs", []) if c.get("include")]
    for c in rows:
        tid = trip_ids.get(c["date"])
        name = " ".join((c.get("name") or "").split())
        if not tid or not name:
            continue
        cid = db.get_or_create_item(conn, "celebrity", name)
        if conn.execute("SELECT 1 FROM encounters WHERE celebrity_id=? AND trip_id=?", (cid, tid)).fetchone():
            continue
        conn.execute("INSERT INTO encounters(celebrity_id,how,encounter_date,trip_id,created_at) VALUES (?,?,?,?,?)",
                     (cid, c.get("how") or HOW_DEFAULT, c["date"], tid, ts))
        result["celebs"] += 1
    return result
