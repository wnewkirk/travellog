"""TravelLog web app (Flask). Runs only on this Mac at http://127.0.0.1:8765."""
import os
import re
import threading
from datetime import date, datetime, timedelta

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template, request,
                   send_file, send_from_directory, url_for)

from . import backup, celebs, config, db, importer, media, updater, whatsnew


def create_app(start_worker=True):
    config.ensure_dirs()
    db.init_db()
    app = Flask(__name__)
    app.secret_key = "travellog-local-only"
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024  # 1 GB per upload batch

    if start_worker:
        media.worker.start()

    @app.before_request
    def _open():
        g.conn = db.connect()

    @app.teardown_request
    def _close(exc):
        c = g.pop("conn", None)
        if c:
            if exc is None:
                c.commit()
            c.close()

    @app.context_processor
    def _ctx():
        return {"version": config.version(), "fmt_date": fmt_date, "fmt_money": fmt_money,
                "helper": config.load_settings().get("help_contact") or "your family helper",
                "year_of": year_of, "kinds_by_key": {k["key"]: k for k in db.kinds(g.conn)}}

    register_routes(app)
    return app


# ---------- formatting helpers ----------

def fmt_date(s, approx=False):
    if not s:
        return ""
    try:
        d = date.fromisoformat(s)
        out = d.strftime("%B %-d, %Y") if os.name != "nt" else d.strftime("%B %d, %Y")
        return ("about " + d.strftime("%B %Y")) if approx else out
    except Exception:
        return s


def year_of(s):
    return s[:4] if s else ""


def fmt_money(v):
    if v is None or v == "":
        return ""
    try:
        return "${:,.0f}".format(float(v))
    except Exception:
        return str(v)


def parse_money(s):
    s = (s or "").replace("$", "").replace(",", "").strip()
    try:
        return float(s) if s else None
    except ValueError:
        return None


def parse_int(s):
    try:
        return int(str(s).strip()) if str(s).strip() else None
    except ValueError:
        return None


def parse_date(s):
    s = (s or "").strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s).isoformat()
    except ValueError:
        return None


def opt_id(s):
    return int(s) if s and str(s).isdigit() else None


# ---------- queries ----------

def stats(conn):
    q = lambda sql: conn.execute(sql).fetchone()[0]
    return {
        "trips": q("SELECT COUNT(*) FROM trips"),
        "countries": q("SELECT COUNT(DISTINCT ti.item_id) FROM trip_items ti JOIN items i ON i.id=ti.item_id WHERE i.kind='country'"),
        "cruises": q("SELECT COUNT(DISTINCT ti.trip_id) FROM trip_items ti JOIN items i ON i.id=ti.item_id WHERE i.kind IN ('cruise_line','cruise_ship')"),
        "celebrities": q("SELECT COUNT(DISTINCT celebrity_id) FROM encounters"),
        "shows": q("SELECT COUNT(*) FROM shows"),
        "scans_waiting": q("SELECT COUNT(*) FROM attachments WHERE owner_type='inbox'"),
    }


def trips_query(conn, label=None, year=None, sort="date_desc", ids=None, to_scan=False):
    sql = "SELECT t.* FROM trips t"
    where, args = [], []
    if to_scan:  # has a paper folder but nothing scanned/attached yet
        where.append("t.id IN (SELECT tl.trip_id FROM trip_labels tl JOIN labels l ON l.id=tl.label_id WHERE l.name=?) "
                     "AND NOT EXISTS (SELECT 1 FROM attachments a WHERE (a.owner_type='trip' AND a.owner_id=t.id) "
                     "OR (a.owner_type='encounter' AND a.owner_id IN (SELECT id FROM encounters WHERE trip_id=t.id)) "
                     "OR (a.owner_type='show' AND a.owner_id IN (SELECT id FROM shows WHERE trip_id=t.id)))")
        args.append(importer.DOC_LABEL)
    if label:
        sql += " JOIN trip_labels tl ON tl.trip_id=t.id"
        where.append("tl.label_id=?")
        args.append(label)
    if year:
        where.append("substr(t.start_date,1,4)=?")
        args.append(str(year))
    if ids is not None:
        if not ids:
            return []
        where.append("t.id IN (%s)" % ",".join("?" * len(ids)))
        args += list(ids)
    if where:
        sql += " WHERE " + " AND ".join(where)
    order = {"date_desc": "t.start_date DESC", "date_asc": "t.start_date ASC", "title": "t.title COLLATE NOCASE",
             "cost": "t.cost DESC", "days": "t.days DESC"}.get(sort, "t.start_date DESC")
    rows = conn.execute(sql + " ORDER BY " + order + ", t.title", args).fetchall()
    return [decorate_trip(conn, r) for r in rows]


def decorate_trip(conn, r):
    d = dict(r)
    d["labels"] = [l["name"] for l in db.trip_labels(conn, r["id"])]
    d["countries"] = [x["name"] for x in conn.execute(
        "SELECT i.name FROM trip_items ti JOIN items i ON i.id=ti.item_id WHERE ti.trip_id=? AND i.kind='country' ORDER BY i.name",
        (r["id"],))]
    th = conn.execute("SELECT id FROM attachments WHERE owner_type='trip' AND owner_id=? AND media_type IN ('image','pdf') "
                      "ORDER BY media_type='pdf', id LIMIT 1", (r["id"],)).fetchone()
    d["thumb_id"] = th["id"] if th else None
    return d


def attachments_for(conn, owner_type, owner_id):
    return conn.execute("SELECT * FROM attachments WHERE owner_type=? AND owner_id=? ORDER BY media_type!='image', id",
                        (owner_type, owner_id)).fetchall()


def on_this_day(conn):
    today = date.today()
    out = []
    for r in conn.execute("SELECT * FROM trips WHERE start_date IS NOT NULL AND date_approx=0"):
        try:
            d = date.fromisoformat(r["start_date"])
        except ValueError:
            continue
        if d.year == today.year:
            continue
        try:
            this_year = d.replace(year=today.year)
        except ValueError:
            continue
        end = this_year + timedelta(days=max((r["days"] or 1) - 1, 0))
        if this_year - timedelta(days=3) <= today <= end + timedelta(days=3):
            dd = decorate_trip(conn, r)
            dd["years_ago"] = today.year - d.year
            out.append(dd)
    return sorted(out, key=lambda x: x["years_ago"])


def search(conn, q):
    like = f"%{q}%"
    trip_ids = set()
    for sql in [
        "SELECT id FROM trips WHERE title LIKE ? OR description LIKE ? OR journal_ref LIKE ?",
        "SELECT trip_id FROM highlights WHERE text LIKE ?",
        "SELECT ti.trip_id FROM trip_items ti JOIN items i ON i.id=ti.item_id WHERE i.name LIKE ?",
        "SELECT ti.trip_id FROM trip_items ti JOIN item_aliases a ON a.item_id=ti.item_id WHERE a.alias LIKE ?",
        "SELECT owner_id FROM attachments WHERE owner_type='trip' AND (caption LIKE ? OR ocr_text LIKE ? OR original_name LIKE ?)",
        "SELECT t.id FROM trips t JOIN trip_labels tl ON tl.trip_id=t.id JOIN labels l ON l.id=tl.label_id WHERE l.name LIKE ?",
    ]:
        n = sql.count("?")
        trip_ids.update(r[0] for r in conn.execute(sql, [like] * n))
    items = conn.execute(
        "SELECT i.*, k.label kind_label, (SELECT COUNT(*) FROM trip_items ti WHERE ti.item_id=i.id) n "
        "FROM items i JOIN kinds k ON k.key=i.kind WHERE (i.name LIKE ? OR i.id IN (SELECT item_id FROM item_aliases WHERE alias LIKE ?)) "
        "AND (k.on_trip=0 OR EXISTS (SELECT 1 FROM trip_items ti WHERE ti.item_id=i.id) OR i.kind NOT IN ('country','state')) "
        "ORDER BY n DESC, i.name LIMIT 40", (like, like)).fetchall()
    shows = conn.execute("SELECT * FROM shows WHERE title LIKE ? OR venue LIKE ? OR city LIKE ? OR notes LIKE ? "
                         "OR id IN (SELECT owner_id FROM attachments WHERE owner_type='show' AND (caption LIKE ? OR ocr_text LIKE ?)) "
                         "ORDER BY show_date DESC", [like] * 6).fetchall()
    encs = conn.execute(
        "SELECT e.*, i.name celeb FROM encounters e JOIN items i ON i.id=e.celebrity_id "
        "WHERE i.name LIKE ? OR e.place LIKE ? OR e.notes LIKE ? OR e.how LIKE ? "
        "OR i.id IN (SELECT item_id FROM item_aliases WHERE alias LIKE ?) "
        "OR e.id IN (SELECT owner_id FROM attachments WHERE owner_type='encounter' AND (caption LIKE ? OR ocr_text LIKE ?)) "
        "ORDER BY e.encounter_date DESC", [like] * 7).fetchall()
    scans = conn.execute("SELECT * FROM attachments WHERE owner_type='inbox' AND (ocr_text LIKE ? OR original_name LIKE ?)",
                         (like, like)).fetchall()
    return {"trips": trips_query(conn, ids=trip_ids), "items": items, "shows": shows, "encounters": encs, "scans": scans}


def kind_items(conn, kind_key, show_all=False):
    rows = conn.execute(
        "SELECT i.*, p.name parent_name, COUNT(t.id) n, MIN(t.start_date) first, MAX(t.start_date) last "
        "FROM items i LEFT JOIN trip_items ti ON ti.item_id=i.id LEFT JOIN trips t ON t.id=ti.trip_id "
        "LEFT JOIN items p ON p.id=i.parent_id WHERE i.kind=? GROUP BY i.id ORDER BY n DESC, i.name COLLATE NOCASE",
        (kind_key,)).fetchall()
    if not show_all:
        rows = [r for r in rows if r["n"] > 0 or kind_key not in ("country", "state")]
    return rows


def trip_form_data(form, conn):
    data = {
        "title": form.get("title", "").strip(),
        "start_date": parse_date(form.get("start_date")),
        "date_approx": 1 if form.get("date_approx") else 0,
        "days": parse_int(form.get("days")),
        "description": form.get("description", "").strip(),
        "cost": parse_money(form.get("cost")),
        "journal_ref": form.get("journal_ref", "").strip(),
    }
    items = {}
    for k in db.kinds(conn, on_trip=True):
        vals = [v.strip() for v in form.getlist("items-" + k["key"]) if v.strip()]
        seen, uniq = set(), []
        for v in vals:
            if v.lower() not in seen:
                seen.add(v.lower())
                uniq.append(v)
        items[k["key"]] = uniq
    highlights = [h.strip() for h in form.get("highlights", "").splitlines() if h.strip()]
    return data, items, highlights


def save_trip(conn, trip_id, data, items, highlights, label_ids, new_label):
    ts = db.now()
    if trip_id:
        conn.execute("UPDATE trips SET title=?, start_date=?, date_approx=?, days=?, description=?, cost=?, journal_ref=?, "
                     "updated_at=? WHERE id=?",
                     (data["title"], data["start_date"], data["date_approx"], data["days"], data["description"],
                      data["cost"], data["journal_ref"], ts, trip_id))
    else:
        cur = conn.execute("INSERT INTO trips(title,start_date,date_approx,days,description,cost,journal_ref,created_at,updated_at) "
                           "VALUES (?,?,?,?,?,?,?,?,?)",
                           (data["title"], data["start_date"], data["date_approx"], data["days"], data["description"],
                            data["cost"], data["journal_ref"], ts, ts))
        trip_id = cur.lastrowid
    db.set_trip_items(conn, trip_id, items)
    db.set_trip_labels(conn, trip_id, label_ids, new_label)
    conn.execute("DELETE FROM highlights WHERE trip_id=?", (trip_id,))
    for i, h in enumerate(highlights):
        conn.execute("INSERT INTO highlights(trip_id,text,sort) VALUES (?,?,?)", (trip_id, h, i))
    return trip_id


def add_uploads(conn, files, owner_type, owner_id, caption="", section_id=None):
    n = 0
    for f in files:
        if not f or not f.filename:
            continue
        rel = media.store_upload(f.stream, f.filename, owner_type, owner_id)
        mt = media.media_type_for(f.filename)
        status = "skipped" if (mt == "other" or owner_type == "item") else "pending"  # no text reading for portraits
        cur = conn.execute("INSERT INTO attachments(owner_type,owner_id,path,original_name,media_type,caption,ocr_status,created_at,section_id) "
                           "VALUES (?,?,?,?,?,?,?,?,?)",
                           (owner_type, owner_id, rel, f.filename, mt, caption, status, db.now(),
                            section_id if owner_type == "trip" else None))
        if owner_type == "item" and mt == "image":  # first picture becomes the main picture
            conn.execute("UPDATE items SET photo_id=? WHERE id=? AND photo_id IS NULL", (cur.lastrowid, owner_id))
        conn.commit()
        if mt != "other":
            media.worker.add(cur.lastrowid)
        n += 1
    return n


def owner_url(owner_type, owner_id):
    return {"trip": lambda: url_for("trip_detail", trip_id=owner_id),
            "show": lambda: url_for("show_detail", show_id=owner_id),
            "encounter": lambda: url_for("encounter_detail", enc_id=owner_id),
            "item": lambda: url_for("item_detail", item_id=owner_id),
            "inbox": lambda: url_for("scans")}[owner_type]()


def picture_candidates(conn, a):
    """Which list entries could use this photo as their main picture?"""
    if a["media_type"] != "image":
        return []
    if a["owner_type"] == "item":
        sql, args = "SELECT * FROM items WHERE id=?", (a["owner_id"],)
    elif a["owner_type"] == "encounter":
        sql, args = "SELECT i.* FROM encounters e JOIN items i ON i.id=e.celebrity_id WHERE e.id=?", (a["owner_id"],)
    elif a["owner_type"] == "trip":
        sql = ("SELECT i.* FROM trip_items ti JOIN items i ON i.id=ti.item_id WHERE ti.trip_id=? AND i.kind='person' "
               "UNION SELECT i.* FROM encounters e JOIN items i ON i.id=e.celebrity_id WHERE e.trip_id=? ORDER BY name")
        args = (a["owner_id"], a["owner_id"])
    elif a["owner_type"] == "show":
        sql, args = "SELECT i.* FROM encounters e JOIN items i ON i.id=e.celebrity_id WHERE e.show_id=? ORDER BY name", (a["owner_id"],)
    else:
        return []
    return conn.execute(sql, args).fetchall()


def trip_sections(conn, trip_id):
    """The trip's files grouped into sections. Only sections with something in them are returned."""
    files = conn.execute("SELECT * FROM attachments WHERE owner_type='trip' AND owner_id=? ORDER BY id", (trip_id,)).fetchall()
    by_section = {}
    for a in files:
        sid = a["section_id"] or db.auto_section_id(conn, a["media_type"])
        by_section.setdefault(sid, []).append(a)
    out = []
    for s in db.sections(conn):
        if s["kind"] == "files":
            if by_section.get(s["id"]):
                out.append({"section": s, "kind": "files", "files": by_section.pop(s["id"])})
        elif s["kind"] == "celebrities":
            groups = [{"enc": e, "files": attachments_for(conn, "encounter", e["id"])} for e in conn.execute(
                "SELECT e.*, i.name celeb, i.photo_id FROM encounters e JOIN items i ON i.id=e.celebrity_id "
                "WHERE e.trip_id=? ORDER BY e.encounter_date, i.name", (trip_id,))]
            if groups:
                out.append({"section": s, "kind": "celebrities", "groups": groups})
        elif s["kind"] == "shows":
            groups = [{"show": sh, "files": attachments_for(conn, "show", sh["id"])} for sh in conn.execute(
                "SELECT * FROM shows WHERE trip_id=? ORDER BY show_date, title", (trip_id,))]
            if groups:
                out.append({"section": s, "kind": "shows", "groups": groups})
    leftovers = [a for v in by_section.values() for a in v]  # e.g. a section that was deleted
    if leftovers:
        out.append({"section": {"id": None, "name": "Other files", "kind": "files"}, "kind": "files", "files": leftovers})
    return out


def move_targets(conn, trip_id):
    """Choices for the 'Move to' menus on a trip page."""
    secs = [s for s in db.sections(conn) if s["kind"] == "files"]
    encs = conn.execute("SELECT e.id, i.name FROM encounters e JOIN items i ON i.id=e.celebrity_id WHERE e.trip_id=? ORDER BY i.name",
                        (trip_id,)).fetchall()
    shows = conn.execute("SELECT id, title FROM shows WHERE trip_id=? ORDER BY title", (trip_id,)).fetchall()
    return {"sections": secs, "encounters": encs, "shows": shows}


def resolve_target(conn, target, new_name, trip_id):
    """Turn a menu choice into (owner_type, owner_id, section_id).
    target: '' (automatic) | 's:<section>' | 'e:<encounter>' | 'h:<show>' | 'new' (use new_name)"""
    if target == "new" or (new_name or "").strip():
        sid = db.get_or_create_section(conn, new_name)
        return ("trip", trip_id, sid) if sid else ("trip", trip_id, None)
    if target.startswith("s:") and target[2:].isdigit():
        return "trip", trip_id, int(target[2:])
    if target.startswith("e:") and target[2:].isdigit():
        ok = conn.execute("SELECT 1 FROM encounters WHERE id=? AND trip_id=?", (int(target[2:]), trip_id)).fetchone()
        if ok:
            return "encounter", int(target[2:]), None
    if target.startswith("h:") and target[2:].isdigit():
        ok = conn.execute("SELECT 1 FROM shows WHERE id=? AND trip_id=?", (int(target[2:]), trip_id)).fetchone()
        if ok:
            return "show", int(target[2:]), None
    return "trip", trip_id, None


# ---------- routes ----------

def register_routes(app):

    @app.get("/health")
    def health():
        return "ok"

    @app.get("/")
    def home():
        conn = g.conn
        upd = updater.check() if not app.testing else {"available": False}
        s = config.load_settings()
        return render_template("home.html", stats=stats(conn),
                               new_notes=whatsnew.unseen(config.version(), s.get("seen_version", "")),
                               recent=trips_query(conn)[:6], on_this_day=on_this_day(conn),
                               update=upd, backup_problem=backup.external_problem())

    @app.post("/whatsnew/seen")
    def whatsnew_seen():
        s = config.load_settings()
        s["seen_version"] = config.version()
        config.save_settings(s)
        return redirect(url_for("home"))

    @app.get("/help")
    def help_page():
        return render_template("help.html", all_notes=whatsnew.NOTES)

    @app.get("/help/quickstart")
    def help_quickstart():
        return render_template("quickstart.html")

    @app.get("/search")
    def search_page():
        q = request.args.get("q", "").strip()
        res = search(g.conn, q) if q else None
        return render_template("search.html", q=q, res=res)

    # ----- trips -----

    @app.get("/trips")
    def trips():
        label = opt_id(request.args.get("label"))
        year = request.args.get("year", "").strip()
        sort = request.args.get("sort", "date_desc")
        to_scan = request.args.get("scan") == "todo"
        rows = trips_query(g.conn, label=label, year=year or None, sort=sort, to_scan=to_scan)
        years = [r[0] for r in g.conn.execute(
            "SELECT DISTINCT substr(start_date,1,4) y FROM trips WHERE start_date IS NOT NULL ORDER BY y DESC")]
        return render_template("trips.html", trips=rows, labels=db.labels(g.conn), label=label, year=year,
                               sort=sort, years=years, to_scan=to_scan)

    def render_trip_form(trip, items, highlights, trip_labels, scan=None, sugg=None, error=None):
        conn = g.conn
        kinds = db.kinds(conn, on_trip=True)
        lists = {k["key"]: db.item_choices(conn, k["key"]) for k in kinds}
        return render_template("trip_form.html", trip=trip, items=items, highlights=highlights,
                               trip_labels=trip_labels, kinds=kinds, lists=lists, labels=db.labels(conn),
                               scan=scan, sugg=sugg, error=error)

    @app.route("/trips/new", methods=["GET", "POST"])
    def trip_new():
        conn = g.conn
        scan_id = opt_id(request.values.get("from_scan"))
        scan = conn.execute("SELECT * FROM attachments WHERE id=?", (scan_id,)).fetchone() if scan_id else None
        if request.method == "POST":
            data, items, hl = trip_form_data(request.form, conn)
            if not data["title"]:
                return render_trip_form(data, items, "\n".join(hl), request.form.getlist("labels"), scan,
                                        error="Please give the trip a title.")
            tid = save_trip(conn, None, data, items, hl, request.form.getlist("labels"), request.form.get("new_label", ""))
            if scan:
                conn.execute("UPDATE attachments SET owner_type='trip', owner_id=? WHERE id=?", (tid, scan["id"]))
            add_uploads(conn, request.files.getlist("files"), "trip", tid)
            flash("Trip saved.")
            return redirect(url_for("trip_detail", trip_id=tid))
        trip, items, sugg = {"date_approx": 0}, {}, None
        travel = conn.execute("SELECT id FROM labels WHERE name='Travel'").fetchone()
        tl = [str(travel["id"])] if travel else []
        if scan:
            sugg = media.suggest(conn, scan["ocr_text"] or "")
            trip["start_date"] = sugg["start_date"]
            trip["days"] = sugg["days"]
            items = {k: v for k, v in sugg["items"].items() if k != "celebrity"}
        return render_trip_form(trip, items, "", tl, scan, sugg)

    @app.get("/trips/<int:trip_id>")
    def trip_detail(trip_id):
        conn = g.conn
        t = conn.execute("SELECT * FROM trips WHERE id=?", (trip_id,)).fetchone()
        if not t:
            abort(404)
        prev = conn.execute("SELECT id,title FROM trips WHERE (COALESCE(start_date,''), id) < (?, ?) ORDER BY COALESCE(start_date,'') DESC, id DESC LIMIT 1",
                            (t["start_date"] or "", t["id"])).fetchone()
        nxt = conn.execute("SELECT id,title FROM trips WHERE (COALESCE(start_date,''), id) > (?, ?) ORDER BY COALESCE(start_date,''), id LIMIT 1",
                           (t["start_date"] or "", t["id"])).fetchone()
        encs = conn.execute("SELECT e.*, i.name celeb, i.photo_id FROM encounters e JOIN items i ON i.id=e.celebrity_id "
                            "WHERE e.trip_id=? ORDER BY e.encounter_date", (trip_id,)).fetchall()
        shows = conn.execute("SELECT * FROM shows WHERE trip_id=? ORDER BY show_date", (trip_id,)).fetchall()
        return render_template("trip_detail.html", t=t, items=db.trip_items(conn, trip_id),
                               kinds=db.kinds(conn, on_trip=True), labels=db.trip_labels(conn, trip_id),
                               highlights=conn.execute("SELECT * FROM highlights WHERE trip_id=? ORDER BY sort", (trip_id,)).fetchall(),
                               atts=attachments_for(conn, "trip", trip_id), encs=encs, shows=shows,
                               sections=trip_sections(conn, trip_id), targets=move_targets(conn, trip_id),
                               end=db.end_date(t["start_date"], t["days"]) if t["start_date"] and t["days"] else None,
                               prev=prev, nxt=nxt)

    @app.route("/trips/<int:trip_id>/edit", methods=["GET", "POST"])
    def trip_edit(trip_id):
        conn = g.conn
        t = conn.execute("SELECT * FROM trips WHERE id=?", (trip_id,)).fetchone()
        if not t:
            abort(404)
        if request.method == "POST":
            data, items, hl = trip_form_data(request.form, conn)
            if not data["title"]:
                data["id"] = trip_id
                return render_trip_form(data, items, "\n".join(hl), request.form.getlist("labels"),
                                        error="Please give the trip a title.")
            save_trip(conn, trip_id, data, items, hl, request.form.getlist("labels"), request.form.get("new_label", ""))
            add_uploads(conn, request.files.getlist("files"), "trip", trip_id)
            flash("Changes saved.")
            return redirect(url_for("trip_detail", trip_id=trip_id))
        items = {k: [r["name"] for r in v] for k, v in db.trip_items(conn, trip_id).items()}
        hl = "\n".join(r["text"] for r in conn.execute("SELECT text FROM highlights WHERE trip_id=? ORDER BY sort", (trip_id,)))
        tl = [str(l["id"]) for l in db.trip_labels(conn, trip_id)]
        return render_trip_form(dict(t), items, hl, tl)

    @app.post("/trips/<int:trip_id>/delete")
    def trip_delete(trip_id):
        conn = g.conn
        backup.backup_now("before-delete")
        conn.execute("UPDATE attachments SET owner_type='inbox', owner_id=0 WHERE owner_type='trip' AND owner_id=?", (trip_id,))
        conn.execute("DELETE FROM trips WHERE id=?", (trip_id,))
        flash("Trip deleted. Its photos and scans were moved to the Scans inbox.")
        return redirect(url_for("trips"))

    # ----- attachments & scans -----

    @app.post("/upload")
    def upload():
        owner_type = request.form.get("owner_type", "inbox")
        owner_id = opt_id(request.form.get("owner_id")) or 0
        if owner_type not in ("trip", "show", "encounter", "inbox", "item"):
            abort(400)
        back = owner_url(owner_type, owner_id)
        section_id = None
        if owner_type == "trip":
            owner_type, owner_id, section_id = resolve_target(g.conn, request.form.get("target", ""),
                                                              request.form.get("new_section", ""), owner_id)
        n = add_uploads(g.conn, request.files.getlist("files"), owner_type, owner_id, request.form.get("caption", "").strip(),
                        section_id)
        flash(f"Added {n} file{'s' if n != 1 else ''}. Text recognition runs in the background.")
        return redirect(back)

    @app.post("/attachments/<int:att_id>/move")
    def attachment_move(att_id):
        conn = g.conn
        a = conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
        trip_id = opt_id(request.form.get("trip_id"))
        if not a or not trip_id or not conn.execute("SELECT 1 FROM trips WHERE id=?", (trip_id,)).fetchone():
            abort(400)
        target = request.form.get("target", "")
        if target == "new" and not request.form.get("new_section", "").strip():
            flash("Type a name for the new section.")
            return redirect(url_for("attachment", att_id=att_id, trip=trip_id) + "#move")
        owner_type, owner_id, section_id = resolve_target(conn, target, request.form.get("new_section", ""), trip_id)
        conn.execute("UPDATE attachments SET owner_type=?, owner_id=?, section_id=? WHERE id=?",
                     (owner_type, owner_id, section_id, att_id))
        flash("Moved.")
        return redirect(url_for("trip_detail", trip_id=trip_id) + "#files")

    @app.get("/scans")
    def scans():
        rows = g.conn.execute("SELECT * FROM attachments WHERE owner_type='inbox' ORDER BY id DESC").fetchall()
        return render_template("scans.html", scans=rows, engine=media.ocr_engine())

    @app.get("/attachments/<int:att_id>")
    def attachment(att_id):
        conn = g.conn
        a = conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
        if not a:
            abort(404)
        sugg = media.suggest(conn, a["ocr_text"]) if a["ocr_text"] else None
        owner = None
        if a["owner_type"] == "trip":
            owner = conn.execute("SELECT id, title FROM trips WHERE id=?", (a["owner_id"],)).fetchone()
        elif a["owner_type"] == "item":
            owner = conn.execute("SELECT id, name AS title FROM items WHERE id=?", (a["owner_id"],)).fetchone()
        ctx_trip = None
        if a["owner_type"] == "trip":
            ctx_trip = a["owner_id"]
        elif a["owner_type"] in ("encounter", "show"):
            tbl = "encounters" if a["owner_type"] == "encounter" else "shows"
            row = conn.execute(f"SELECT trip_id FROM {tbl} WHERE id=?", (a["owner_id"],)).fetchone()
            ctx_trip = row["trip_id"] if row else None
        return render_template("attachment.html", a=a, sugg=sugg, trips=db.trip_choices(conn), owner=owner,
                               ctx_trip=ctx_trip, targets=move_targets(conn, ctx_trip) if ctx_trip else None,
                               owner_link=owner_url(a["owner_type"], a["owner_id"]),
                               pic_for=picture_candidates(conn, a))

    @app.post("/attachments/<int:att_id>/main-picture")
    def attachment_main_picture(att_id):
        conn = g.conn
        a = conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
        item_id = opt_id(request.form.get("item_id"))
        allowed = {r["id"] for r in picture_candidates(conn, a)} if a else set()
        if not a or item_id not in allowed:
            abort(400)
        conn.execute("UPDATE items SET photo_id=? WHERE id=?", (att_id, item_id))
        name = conn.execute("SELECT name FROM items WHERE id=?", (item_id,)).fetchone()["name"]
        flash(f"This is now the main picture for {name}.")
        return redirect(url_for("item_detail", item_id=item_id))

    @app.get("/attachments/<int:att_id>/status")
    def attachment_status(att_id):
        a = g.conn.execute("SELECT ocr_status FROM attachments WHERE id=?", (att_id,)).fetchone()
        return jsonify(status=a["ocr_status"] if a else "missing")

    @app.post("/attachments/<int:att_id>/edit")
    def attachment_edit(att_id):
        conn = g.conn
        a = conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
        if not a:
            abort(404)
        conn.execute("UPDATE attachments SET caption=? WHERE id=?", (request.form.get("caption", "").strip(), att_id))
        move_trip = opt_id(request.form.get("move_to_trip"))
        if move_trip:
            conn.execute("UPDATE attachments SET owner_type='trip', owner_id=? WHERE id=?", (move_trip, att_id))
            flash("Attached to the trip.")
            return redirect(url_for("trip_detail", trip_id=move_trip))
        flash("Saved.")
        return redirect(url_for("attachment", att_id=att_id))

    @app.post("/attachments/<int:att_id>/reocr")
    def attachment_reocr(att_id):
        g.conn.execute("UPDATE attachments SET ocr_status='pending' WHERE id=?", (att_id,))
        g.conn.commit()
        media.worker.add(att_id)
        return redirect(url_for("attachment", att_id=att_id))

    @app.post("/attachments/<int:att_id>/delete")
    def attachment_delete(att_id):
        conn = g.conn
        a = conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
        if not a:
            abort(404)
        src = config.MEDIA_DIR / a["path"]
        if src.exists():
            dest = config.DELETED_DIR / a["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            src.rename(dest)
        media.thumb_path(att_id).unlink(missing_ok=True)
        conn.execute("UPDATE items SET photo_id=NULL WHERE photo_id=?", (att_id,))
        conn.execute("DELETE FROM attachments WHERE id=?", (att_id,))
        flash("Removed. (The file was kept in TravelLog/deleted in case you need it back.)")
        return redirect(owner_url(a["owner_type"], a["owner_id"]))

    @app.get("/media/<path:p>")
    def media_file(p):
        return send_from_directory(config.MEDIA_DIR, p)

    @app.get("/view/<int:att_id>")
    def view_file(att_id):
        a = g.conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
        if not a:
            abort(404)
        src = config.MEDIA_DIR / a["path"]
        if a["media_type"] == "image" and src.suffix.lower() in (".heic", ".heif", ".tif", ".tiff") and media.Image:
            out = config.THUMB_DIR / f"{att_id}-full.jpg"
            if not out.exists():
                im = media.ImageOps.exif_transpose(media.Image.open(src)).convert("RGB")
                im.save(out, "JPEG", quality=90)
            return send_file(out)
        return send_file(src)

    @app.get("/thumb/<int:att_id>")
    def thumb(att_id):
        p = media.thumb_path(att_id)
        if not p.exists():  # not made yet (or thumbs folder cleared): make it now
            a = g.conn.execute("SELECT * FROM attachments WHERE id=?", (att_id,)).fetchone()
            if a and a["media_type"] in ("image", "pdf"):
                media.make_thumb(a)
        if p.exists():
            return send_file(p)
        return send_from_directory(app.static_folder, "doc.svg")

    # ----- explore -----

    @app.get("/explore")
    def explore():
        conn = g.conn
        summary = []
        for k in db.kinds(conn):
            if k["key"] == "celebrity":
                n = conn.execute("SELECT COUNT(DISTINCT celebrity_id) FROM encounters").fetchone()[0]
            else:
                n = conn.execute("SELECT COUNT(DISTINCT ti.item_id) FROM trip_items ti JOIN items i ON i.id=ti.item_id "
                                 "WHERE i.kind=?", (k["key"],)).fetchone()[0]
            top = conn.execute("SELECT i.id, i.name, COUNT(*) n FROM trip_items ti JOIN items i ON i.id=ti.item_id "
                               "WHERE i.kind=? GROUP BY i.id ORDER BY n DESC, i.name LIMIT 3", (k["key"],)).fetchall()
            summary.append({"kind": k, "n": n, "top": top})
        return render_template("explore.html", summary=summary)

    @app.get("/explore/<kind_key>")
    def explore_kind(kind_key):
        if kind_key == "celebrity":
            return redirect(url_for("people_met"))
        k = db.kind(g.conn, kind_key)
        if not k:
            abort(404)
        show_all = request.args.get("all") == "1"
        nick = {}
        for r in g.conn.execute("SELECT item_id, alias FROM item_aliases WHERE kind=? ORDER BY alias", (kind_key,)):
            nick.setdefault(r["item_id"], []).append(r["alias"])
        return render_template("explore_kind.html", k=k, rows=kind_items(g.conn, kind_key, show_all), show_all=show_all,
                               nick=nick)

    @app.get("/items/<int:item_id>")
    def item_detail(item_id):
        conn = g.conn
        it = conn.execute("SELECT i.*, p.name parent_name FROM items i LEFT JOIN items p ON p.id=i.parent_id WHERE i.id=?",
                          (item_id,)).fetchone()
        if not it:
            abort(404)
        k = db.kind(conn, it["kind"])
        trip_ids = [r[0] for r in conn.execute("SELECT trip_id FROM trip_items WHERE item_id=?", (item_id,))]
        trips_ = trips_query(conn, ids=trip_ids)
        children = conn.execute(
            "SELECT i.*, (SELECT COUNT(*) FROM trip_items ti WHERE ti.item_id=i.id) n FROM items i WHERE parent_id=? "
            "ORDER BY n DESC, name", (item_id,)).fetchall()
        children = [c for c in children if c["n"] > 0 or c["kind"] not in ("state",)]
        parents = db.item_names(conn, k["parent_kind"]) if k["parent_kind"] else []
        same_kind = [r for r in conn.execute("SELECT id, name FROM items WHERE kind=? AND id!=? ORDER BY name", (it["kind"], item_id))]
        encs = conn.execute("SELECT e.*, t.title trip_title FROM encounters e LEFT JOIN trips t ON t.id=e.trip_id "
                            "WHERE celebrity_id=? ORDER BY encounter_date", (item_id,)).fetchall()
        photos = attachments_for(conn, "item", item_id)
        enc_photos = conn.execute(
            "SELECT a.* FROM attachments a JOIN encounters e ON a.owner_type='encounter' AND a.owner_id=e.id "
            "WHERE e.celebrity_id=? AND a.media_type='image' ORDER BY a.id", (item_id,)).fetchall()
        return render_template("item.html", it=it, k=k, trips=trips_, children=children, parents=parents,
                               same_kind=same_kind, encs=encs, nicknames=db.aliases(conn, item_id),
                               photos=photos, enc_photos=enc_photos)

    @app.post("/items/<int:item_id>/nickname")
    def item_nickname(item_id):
        if request.form.get("remove"):
            db.remove_alias(g.conn, item_id, request.form["remove"])
            flash("Nickname removed.")
        else:
            err = db.add_alias(g.conn, item_id, request.form.get("alias", ""))
            flash(err or "Nickname added.")
        return redirect(url_for("item_detail", item_id=item_id) + "#nicknames")

    @app.post("/items/<int:item_id>/edit")
    def item_edit(item_id):
        conn = g.conn
        it = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if not it:
            abort(404)
        k = db.kind(conn, it["kind"])
        name = " ".join(request.form.get("name", "").split()) or it["name"]
        clash = db.find_item(conn, it["kind"], name)
        if clash and clash["id"] != item_id:
            flash(f"There's already an entry named “{name}”. Use Merge below to combine them.")
            return redirect(url_for("item_detail", item_id=item_id))
        parent_id = it["parent_id"]
        pname = request.form.get("parent", "").strip()
        if k["parent_kind"]:
            parent_id = db.get_or_create_item(conn, k["parent_kind"], pname) if pname else None
        conn.execute("UPDATE items SET name=?, parent_id=?, detail=?, notes=? WHERE id=?",
                     (name, parent_id, request.form.get("detail", "").strip(), request.form.get("notes", "").strip(), item_id))
        if parent_id:
            db.link_parent_to_trips(conn, item_id)
        flash("Saved.")
        return redirect(url_for("item_detail", item_id=item_id))

    @app.post("/items/<int:item_id>/merge")
    def item_merge(item_id):
        target = opt_id(request.form.get("into"))
        if not target:
            return redirect(url_for("item_detail", item_id=item_id))
        backup.backup_now("before-merge")
        db.merge_items(g.conn, target, item_id)
        flash("Merged.")
        return redirect(url_for("item_detail", item_id=target))

    @app.post("/items/<int:item_id>/delete")
    def item_delete(item_id):
        conn = g.conn
        it = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        used = conn.execute("SELECT (SELECT COUNT(*) FROM trip_items WHERE item_id=?) + "
                            "(SELECT COUNT(*) FROM encounters WHERE celebrity_id=?)", (item_id, item_id)).fetchone()[0]
        if not it or used:
            flash("This entry is still used on trips, so it can't be deleted. Remove it from those trips or merge it.")
            return redirect(url_for("item_detail", item_id=item_id))
        conn.execute("DELETE FROM items WHERE id=?", (item_id,))
        flash("Deleted.")
        return redirect(url_for("explore_kind", kind_key=it["kind"]))

    # ----- celebrities -----

    @app.get("/people-met")
    def people_met():
        conn = g.conn
        rows = conn.execute(
            "SELECT e.*, i.name celeb, i.id celeb_id, i.photo_id, t.title trip_title, s.title show_title FROM encounters e "
            "JOIN items i ON i.id=e.celebrity_id LEFT JOIN trips t ON t.id=e.trip_id LEFT JOIN shows s ON s.id=e.show_id "
            "ORDER BY i.name COLLATE NOCASE, e.encounter_date").fetchall()
        people = {}
        for r in rows:
            p = people.setdefault(r["celeb_id"], {"name": r["celeb"], "id": r["celeb_id"], "encounters": [], "thumb": r["photo_id"]})
            p["encounters"].append(r)
            if not p["thumb"]:
                th = conn.execute("SELECT id FROM attachments WHERE owner_type='encounter' AND owner_id=? AND media_type='image' "
                                  "ORDER BY id LIMIT 1", (r["id"],)).fetchone()
                if th:
                    p["thumb"] = th["id"]
        return render_template("people_met.html", people=list(people.values()))

    @app.get("/people-met/find")
    def celeb_find():
        return render_template("celeb_find.html", groups=celebs.find_candidates(g.conn), hows=db.ENCOUNTER_HOW)

    @app.post("/people-met/find")
    def celeb_find_act():
        f = request.form
        tid = opt_id(f.get("trip_id"))
        action = f.get("action")
        if action == "add":
            name = " ".join(f.get("name", "").split())
            if celebs.accept(g.conn, tid, f.get("raw", ""), name, f.get("how")):
                flash(f"Added {name} to People We've Met.")
        elif action == "dismiss":
            celebs.dismiss(g.conn, tid, f.get("raw", ""))
        elif action == "dismiss_many":
            for raw in f.getlist("raws"):
                celebs.dismiss(g.conn, tid, raw)
        return redirect(url_for("celeb_find") + (f"#trip-{tid}" if tid else ""))

    @app.route("/import", methods=["GET", "POST"])
    def import_start():
        if request.method == "POST":
            f = request.files.get("workbook")
            if not f or not f.filename.lower().endswith((".xlsx", ".xlsm")):
                flash("Please choose an Excel workbook (.xlsx).")
                return redirect(url_for("import_start"))
            tmp = config.HOME / "import_tmp"
            tmp.mkdir(parents=True, exist_ok=True)
            path = tmp / "upload.xlsx"
            f.save(path)
            try:
                plan = importer.build_plan(g.conn, path)
            except Exception as e:
                flash(f"Couldn't read that workbook: {e}")
                return redirect(url_for("import_start"))
            finally:
                path.unlink(missing_ok=True)
            if not plan["trips"]:
                flash("No trips were found. The workbook needs a sheet named “Master” or “Master-N” with a Title and Sdate column.")
                return redirect(url_for("import_start"))
            return redirect(url_for("import_preview", token=importer.save_plan(plan)))
        return render_template("import_start.html")

    @app.get("/import/<token>")
    def import_preview(token):
        plan = importer.load_plan(token)
        if not plan:
            flash("That import preview has expired. Please upload the workbook again.")
            return redirect(url_for("import_start"))
        return render_template("import_preview.html", plan=plan, token=token, hows=db.ENCOUNTER_HOW,
                               new=sum(1 for t in plan["trips"] if not t["existing_id"]),
                               existing=sum(1 for t in plan["trips"] if t["existing_id"]))

    @app.post("/import/<token>")
    def import_apply(token):
        plan = importer.load_plan(token)
        if not plan:
            flash("That import preview has expired. Please upload the workbook again.")
            return redirect(url_for("import_start"))
        f = request.form
        chosen = []
        for i, c in enumerate(plan.get("celebs", [])):
            if f.get(f"celeb_{i}"):
                chosen.append({"date": c["date"], "name": f.get(f"celeb_name_{i}", c["name"]), "how": f.get(f"celeb_how_{i}", c["how"])})
        result = importer.apply(g.conn, plan, chosen)
        (config.HOME / "import_tmp" / f"{token}.json").unlink(missing_ok=True)
        return render_template("import_done.html", r=result)

    def render_encounter_form(e, error=None):
        conn = g.conn
        return render_template("encounter_form.html", e=e, celebs=db.item_names(conn, "celebrity"), hows=db.ENCOUNTER_HOW,
                               trips=db.trip_choices(conn),
                               shows=conn.execute("SELECT id,title,show_date FROM shows ORDER BY show_date DESC").fetchall(),
                               error=error)

    def save_encounter(enc_id):
        conn, f = g.conn, request.form
        name = " ".join(f.get("celebrity", "").split())
        if not name:
            return None, "Please enter who you met or saw."
        how = f.get("how", "")
        if how == "Other" and f.get("how_other", "").strip():
            how = f.get("how_other").strip()
        vals = (db.get_or_create_item(conn, "celebrity", name), how, parse_date(f.get("encounter_date")),
                f.get("place", "").strip(), opt_id(f.get("trip_id")), opt_id(f.get("show_id")), f.get("notes", "").strip())
        if enc_id:
            conn.execute("UPDATE encounters SET celebrity_id=?, how=?, encounter_date=?, place=?, trip_id=?, show_id=?, notes=? "
                         "WHERE id=?", vals + (enc_id,))
        else:
            enc_id = conn.execute("INSERT INTO encounters(celebrity_id,how,encounter_date,place,trip_id,show_id,notes,created_at) "
                                  "VALUES (?,?,?,?,?,?,?,?)", vals + (db.now(),)).lastrowid
        add_uploads(conn, request.files.getlist("files"), "encounter", enc_id)
        return enc_id, None

    @app.route("/encounters/new", methods=["GET", "POST"])
    def encounter_new():
        if request.method == "POST":
            enc_id, err = save_encounter(None)
            if err:
                return render_encounter_form(request.form.to_dict(), err)
            flash("Saved.")
            return redirect(url_for("encounter_detail", enc_id=enc_id))
        return render_encounter_form({"trip_id": request.args.get("trip_id", ""), "show_id": request.args.get("show_id", ""),
                                      "celebrity": request.args.get("celebrity", "")})

    @app.get("/encounters/<int:enc_id>")
    def encounter_detail(enc_id):
        conn = g.conn
        e = conn.execute("SELECT e.*, i.name celeb, t.title trip_title, s.title show_title FROM encounters e "
                         "JOIN items i ON i.id=e.celebrity_id LEFT JOIN trips t ON t.id=e.trip_id "
                         "LEFT JOIN shows s ON s.id=e.show_id WHERE e.id=?", (enc_id,)).fetchone()
        if not e:
            abort(404)
        return render_template("encounter_detail.html", e=e, atts=attachments_for(conn, "encounter", enc_id))

    @app.route("/encounters/<int:enc_id>/edit", methods=["GET", "POST"])
    def encounter_edit(enc_id):
        conn = g.conn
        e = conn.execute("SELECT e.*, i.name celebrity FROM encounters e JOIN items i ON i.id=e.celebrity_id WHERE e.id=?",
                         (enc_id,)).fetchone()
        if not e:
            abort(404)
        if request.method == "POST":
            _, err = save_encounter(enc_id)
            if err:
                d = request.form.to_dict()
                d["id"] = enc_id
                return render_encounter_form(d, err)
            flash("Saved.")
            return redirect(url_for("encounter_detail", enc_id=enc_id))
        return render_encounter_form(dict(e))

    @app.post("/encounters/<int:enc_id>/delete")
    def encounter_delete(enc_id):
        g.conn.execute("UPDATE attachments SET owner_type='inbox', owner_id=0 WHERE owner_type='encounter' AND owner_id=?", (enc_id,))
        g.conn.execute("DELETE FROM encounters WHERE id=?", (enc_id,))
        flash("Deleted.")
        return redirect(url_for("people_met"))

    # ----- shows -----

    @app.get("/shows")
    def shows():
        rows = g.conn.execute("SELECT s.*, t.title trip_title FROM shows s LEFT JOIN trips t ON t.id=s.trip_id "
                              "ORDER BY s.show_date DESC, s.title").fetchall()
        return render_template("shows.html", shows=rows)

    def render_show_form(s, error=None):
        return render_template("show_form.html", s=s, trips=db.trip_choices(g.conn), error=error)

    def save_show(show_id):
        conn, f = g.conn, request.form
        title = f.get("title", "").strip()
        if not title:
            return None, "Please enter the name of the show."
        vals = (title, f.get("venue", "").strip(), f.get("city", "").strip(), parse_date(f.get("show_date")),
                opt_id(f.get("trip_id")), f.get("notes", "").strip())
        if show_id:
            conn.execute("UPDATE shows SET title=?, venue=?, city=?, show_date=?, trip_id=?, notes=? WHERE id=?", vals + (show_id,))
        else:
            show_id = conn.execute("INSERT INTO shows(title,venue,city,show_date,trip_id,notes,created_at) VALUES (?,?,?,?,?,?,?)",
                                   vals + (db.now(),)).lastrowid
        add_uploads(conn, request.files.getlist("files"), "show", show_id)
        return show_id, None

    @app.route("/shows/new", methods=["GET", "POST"])
    def show_new():
        if request.method == "POST":
            sid, err = save_show(None)
            if err:
                return render_show_form(request.form.to_dict(), err)
            flash("Saved.")
            return redirect(url_for("show_detail", show_id=sid))
        return render_show_form({"trip_id": request.args.get("trip_id", "")})

    @app.get("/shows/<int:show_id>")
    def show_detail(show_id):
        conn = g.conn
        s = conn.execute("SELECT s.*, t.title trip_title FROM shows s LEFT JOIN trips t ON t.id=s.trip_id WHERE s.id=?",
                         (show_id,)).fetchone()
        if not s:
            abort(404)
        encs = conn.execute("SELECT e.*, i.name celeb FROM encounters e JOIN items i ON i.id=e.celebrity_id WHERE show_id=?",
                            (show_id,)).fetchall()
        return render_template("show_detail.html", s=s, encs=encs, atts=attachments_for(conn, "show", show_id))

    @app.route("/shows/<int:show_id>/edit", methods=["GET", "POST"])
    def show_edit(show_id):
        s = g.conn.execute("SELECT * FROM shows WHERE id=?", (show_id,)).fetchone()
        if not s:
            abort(404)
        if request.method == "POST":
            _, err = save_show(show_id)
            if err:
                d = request.form.to_dict()
                d["id"] = show_id
                return render_show_form(d, err)
            flash("Saved.")
            return redirect(url_for("show_detail", show_id=show_id))
        return render_show_form(dict(s))

    @app.post("/shows/<int:show_id>/delete")
    def show_delete(show_id):
        g.conn.execute("UPDATE attachments SET owner_type='inbox', owner_id=0 WHERE owner_type='show' AND owner_id=?", (show_id,))
        g.conn.execute("DELETE FROM shows WHERE id=?", (show_id,))
        flash("Deleted.")
        return redirect(url_for("shows"))

    # ----- settings, backups, updates -----

    @app.get("/settings")
    def settings():
        conn = g.conn
        labels = conn.execute("SELECT l.*, (SELECT COUNT(*) FROM trip_labels tl WHERE tl.label_id=l.id) n FROM labels l "
                              "ORDER BY name").fetchall()
        secs = conn.execute("SELECT s.*, (SELECT COUNT(*) FROM attachments a WHERE a.section_id=s.id) n FROM sections s "
                            "ORDER BY sort, name").fetchall()
        return render_template("settings.html", s=config.load_settings(), backups=backup.list_backups()[:30], sections=secs,
                               backup_problem=backup.external_problem(), update=updater.check(force=True),
                               labels=labels, home=str(config.HOME), engine=media.ocr_engine(),
                               previous=updater.previous_version())

    @app.post("/settings/backup")
    def settings_backup():
        s = config.load_settings()
        s["backup_folder"] = request.form.get("backup_folder", "").strip()
        s["copy_media_to_backup"] = bool(request.form.get("copy_media_to_backup"))
        if "help_contact" in request.form:
            s["help_contact"] = request.form.get("help_contact", "").strip()
        config.save_settings(s)
        if request.form.get("now"):
            backup.backup_now("manual")
            flash("Backup made.")
        else:
            flash("Backup settings saved.")
        return redirect(url_for("settings"))

    @app.post("/settings/restore")
    def settings_restore():
        name = request.form.get("name", "")
        if request.form.get("confirm") != "yes":
            flash("Restore cancelled.")
            return redirect(url_for("settings"))
        g.conn.close()
        g.pop("conn", None)
        backup.restore(name)
        flash(f"Restored from {name}. (The data from just before the restore was backed up first.)")
        return redirect(url_for("home"))

    @app.post("/settings/labels")
    def settings_labels():
        conn, f = g.conn, request.form
        action = f.get("action")
        if action == "add" and f.get("name", "").strip():
            conn.execute("INSERT OR IGNORE INTO labels(name) VALUES (?)", (f["name"].strip(),))
        elif action == "rename" and f.get("name", "").strip():
            try:
                conn.execute("UPDATE labels SET name=? WHERE id=?", (f["name"].strip(), opt_id(f.get("id"))))
            except Exception:
                flash("A label with that name already exists.")
        elif action == "delete":
            conn.execute("DELETE FROM labels WHERE id=?", (opt_id(f.get("id")),))
        return redirect(url_for("settings") + "#labels")

    @app.post("/settings/sections")
    def settings_sections():
        conn, f = g.conn, request.form
        action, sid = f.get("action"), opt_id(f.get("id"))
        if action == "add":
            db.get_or_create_section(conn, f.get("name", ""))
        elif action == "rename" and f.get("name", "").strip():
            try:
                conn.execute("UPDATE sections SET name=? WHERE id=?", (" ".join(f["name"].split()), sid))
            except Exception:
                flash("A section with that name already exists.")
        elif action == "delete":
            row = conn.execute("SELECT * FROM sections WHERE id=?", (sid,)).fetchone()
            if row and not row["builtin"]:
                conn.execute("UPDATE attachments SET section_id=NULL WHERE section_id=?", (sid,))  # back to automatic
                conn.execute("DELETE FROM sections WHERE id=?", (sid,))
                flash(f"Section “{row['name']}” removed. Its files went back to Photos or Documents.")
        elif action in ("up", "down"):
            rows = list(conn.execute("SELECT id, sort FROM sections ORDER BY sort, name"))
            ids = [r["id"] for r in rows]
            if sid in ids:
                i = ids.index(sid)
                j = i - 1 if action == "up" else i + 1
                if 0 <= j < len(ids):
                    ids[i], ids[j] = ids[j], ids[i]
                    for n, x in enumerate(ids):
                        conn.execute("UPDATE sections SET sort=? WHERE id=?", ((n + 1) * 10, x))
        return redirect(url_for("settings") + "#sections")

    @app.post("/update/install")
    def update_install():
        latest = (updater.check() or {}).get("latest") or ""
        page = render_template("restarting.html", new_version=latest)  # render BEFORE the code is swapped
        try:
            updater.install()
        except Exception as e:
            flash(f"The update couldn't be installed: {e}")
            return redirect(url_for("settings"))
        threading.Timer(1.5, lambda: os._exit(3)).start()  # launcher restarts us on exit code 3
        return page

    @app.post("/update/revert")
    def update_revert():
        prev = updater.previous_version()
        page = render_template("restarting.html", new_version=prev, going_back=True)
        try:
            updater.revert()
        except Exception as e:
            flash(f"Couldn't go back: {e}")
            return redirect(url_for("settings"))
        threading.Timer(1.5, lambda: os._exit(3)).start()
        return page

    @app.post("/quit")
    def quit_app():
        threading.Timer(1.0, lambda: os._exit(0)).start()
        return render_template("restarting.html", quitting=True)
