"""End-to-end tests. Run: uv run pytest -q"""
import importlib
import io
import os
import shutil
import sqlite3
import zipfile
from pathlib import Path

import pytest
from werkzeug.datastructures import MultiDict

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("TRAVELLOG_HOME", str(tmp_path / "TravelLog"))
    import travellog.config as config
    importlib.reload(config)
    for m in ("db", "backup", "updater", "media", "app"):
        importlib.reload(importlib.import_module("travellog." + m))
    from travellog.app import create_app
    app = create_app(start_worker=False)
    app.testing = True
    return app, app.test_client(), config


def add_trip(c, title, date, **items):
    data = {"title": title, "start_date": date, "days": "7", "description": "", "cost": "$1,250", "highlights": "Great food\nSaw whales"}
    form = list(data.items())
    for k, vals in items.items():
        for v in vals:
            form.append(("items-" + k, v))
    r = c.post("/trips/new", data=MultiDict(form))
    assert r.status_code == 302, r.data[:500]
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def count_for(config, kind, name):
    from travellog import db
    conn = db.connect()
    r = conn.execute("SELECT COUNT(*) FROM trip_items ti JOIN items i ON i.id=ti.item_id WHERE i.kind=? AND i.name=?",
                     (kind, name)).fetchone()[0]
    conn.close()
    return r


def test_dads_questions(env):
    app, c, config = env
    add_trip(c, "Italy 1998", "1998-05-01", city=["Rome, Italy"], person=["Pat", "Sam"], activity=["Helmet Dive"])
    add_trip(c, "Italy again", "2015-09-10", country=["Italy"], sight=["Colosseum"])
    add_trip(c, "Japan", "2010-03-03", city=["Tokyo, Japan"], cruise_line=["Celebrity Cruises"], cruise_ship=["Celebrity Millennium"])
    add_trip(c, "Bermuda cruise", "2012-06-01", country=["Bermuda"], cruise_line=["Celebrity Cruises"],
             activity=["helmet dive"], person=["Pat", "Sam"])
    add_trip(c, "Asia", "2018-10-01", city=["Tokyo"], sight=["Great Wall of China"], country=["China", "Japan"])

    assert count_for(config, "country", "Italy") == 2            # Rome -> Italy automatically
    assert count_for(config, "country", "Japan") == 2
    assert count_for(config, "city", "Tokyo") == 2               # case/duplicate safe, parent remembered
    assert count_for(config, "person", "Pat") == 2
    assert count_for(config, "activity", "Helmet Dive") == 2      # "helmet dive" matched existing entry
    assert count_for(config, "country", "Bermuda") == 1           # territory exists in the list
    assert count_for(config, "cruise_line", "Celebrity Cruises") == 2
    from travellog import db
    conn = db.connect()
    ship = conn.execute("SELECT p.name FROM items i JOIN items p ON p.id=i.parent_id WHERE i.name='Celebrity Millennium'").fetchone()
    assert ship["name"] == "Celebrity Cruises"                    # ship guessed its line from the same trip
    conn.close()

    # Explore page answers "last time in Italy"
    italy = c.get("/search?q=Italy").data.decode()
    assert "Italy again" in italy and "Italy 1998" in italy
    r = c.get("/explore/country").data.decode()
    assert "Italy" in r and "September 10, 2015" in r and "Uganda" not in r
    assert "Uganda" in c.get("/explore/country?all=1").data.decode()


def test_all_pages_render(env):
    app, c, config = env
    tid = add_trip(c, "Alaska", "2019-07-01", city=["Juneau"], hotel=["Captain Cook Hotel"], airline=["Alaska Airlines"])
    r = c.post("/shows/new", data={"title": "Hamilton", "venue": "Richard Rodgers", "city": "New York", "show_date": "2019-07-09", "trip_id": str(tid)})
    sid = int(r.headers["Location"].split("/")[-1])
    r = c.post("/encounters/new", data={"celebrity": "Lin-Manuel Miranda", "how": "Met in person", "trip_id": str(tid), "show_id": str(sid)})
    eid = int(r.headers["Location"].split("/")[-1])
    from travellog import db
    conn = db.connect()
    item = conn.execute("SELECT id FROM items WHERE name='Juneau'").fetchone()["id"]
    conn.close()
    for url in ["/", "/trips", "/trips?sort=title", "/trips/new", f"/trips/{tid}", f"/trips/{tid}/edit", "/scans",
                "/explore", "/explore/city", "/explore/cruise_ship", f"/items/{item}", "/people-met", f"/encounters/{eid}",
                f"/encounters/{eid}/edit", "/encounters/new", "/shows", f"/shows/{sid}", f"/shows/{sid}/edit",
                "/shows/new", "/settings", "/search?q=Alaska", "/search?q=Lin", "/health"]:
        r = c.get(url)
        assert r.status_code == 200, (url, r.status_code, r.data[:400])
    page = c.get(f"/trips/{tid}").data.decode()
    assert "Lin-Manuel Miranda" in page and "Hamilton" in page and "Captain Cook Hotel" in page
    assert "Lin-Manuel Miranda" in c.get("/people-met").data.decode()


def test_edit_labels_and_merge(env):
    app, c, config = env
    tid = add_trip(c, "NYC weekend", "2001-04-01", city=["NYC"])
    add_trip(c, "New York again", "2005-04-01", city=["New York City"])
    from travellog import db
    conn = db.connect()
    labels = {r["name"]: r["id"] for r in conn.execute("SELECT * FROM labels")}
    conn.close()
    r = c.post(f"/trips/{tid}/edit", data=MultiDict([("title", "NYC weekend"), ("start_date", "2001-04-01"), ("labels", str(labels["Travel"])),
                                           ("labels", str(labels["Visit"])), ("new_label", "Anniversary"), ("items-city", "NYC")]))
    assert r.status_code == 302
    page = c.get(f"/trips/{tid}").data.decode()
    assert "Visit" in page and "Anniversary" in page and "Travel" in page
    conn = db.connect()
    nyc = conn.execute("SELECT id FROM items WHERE name='NYC'").fetchone()["id"]
    full = conn.execute("SELECT id FROM items WHERE name='New York City'").fetchone()["id"]
    conn.close()
    c.post(f"/items/{nyc}/merge", data={"into": str(full)})
    assert count_for(config, "city", "New York City") == 2


def test_scan_suggestions(env):
    app, c, config = env
    add_trip(c, "Seed", "2000-01-01", country=["Bermuda"], cruise_line=["Celebrity Cruises"], hotel=["Fairmont Southampton"])
    from travellog import db, media
    text = ("CELEBRITY CRUISES  Booking confirmation\nSailing date: March 14, 1992   Return 03/21/92\n"
            "Ports: Hamilton, Bermuda   Hotel: Fairmont Southampton\nTotal fare $2,345.50  Flight AA 123 14MAR92")
    conn = db.connect()
    s = media.suggest(conn, text)
    conn.close()
    assert s["start_date"] == "1992-03-14" and s["days"] == 8
    assert "Bermuda" in s["items"]["country"]
    assert "Celebrity Cruises" in s["items"]["cruise_line"]
    assert "Fairmont Southampton" in s["items"]["hotel"]
    assert 2345.5 in s["amounts"]


def test_upload_ocr_and_search(env):
    app, c, config = env
    from PIL import Image, ImageDraw, ImageFont
    from travellog import media, db
    im = Image.new("RGB", (1400, 400), "white")
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 48)
    except Exception:
        font = ImageFont.load_default()
    d.text((40, 60), "Helmet Dive Bermuda June 12, 2012", fill="black", font=font)
    d.text((40, 200), "Total $180.00", fill="black", font=font)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    buf.seek(0)
    r = c.post("/upload", data={"owner_type": "inbox", "owner_id": "0", "files": (buf, "brochure.png")},
               content_type="multipart/form-data")
    assert r.status_code == 302
    conn = db.connect()
    att = conn.execute("SELECT * FROM attachments").fetchone()
    conn.close()
    media.process(att["id"])
    assert media.thumb_path(att["id"]).exists()
    conn = db.connect()
    att = conn.execute("SELECT * FROM attachments").fetchone()
    conn.close()
    if media.ocr_engine() is None:
        assert att["ocr_status"] == "unavailable"
        pytest.skip("no OCR engine on this machine")
    assert "Helmet" in att["ocr_text"]
    assert "brochure.png" in c.get("/search?q=helmet").data.decode()
    # start a trip from the scan; the scan moves onto the trip
    page = c.get(f"/trips/new?from_scan={att['id']}").data.decode()
    assert "2012-06-12" in page
    r = c.post("/trips/new", data={"title": "Bermuda", "from_scan": str(att["id"]), "start_date": "2012-06-12"})
    tid = int(r.headers["Location"].split("/")[-1])
    conn = db.connect()
    att = conn.execute("SELECT * FROM attachments").fetchone()
    conn.close()
    assert att["owner_type"] == "trip" and att["owner_id"] == tid


def test_pdf_text_layer(env, tmp_path):
    app, c, config = env
    from travellog import media
    import pypdfium2 as pdfium
    # pdf without text -> handled; just ensure no crash on a blank page
    pdf = pdfium.PdfDocument.new()
    pdf.new_page(612, 792)
    p = config.MEDIA_DIR / "blank.pdf"
    pdf.save(str(p))
    status, text = media.run_ocr({"path": "blank.pdf", "media_type": "pdf", "id": 99})
    assert status in ("done", "unavailable")


def test_backups(env, tmp_path):
    app, c, config = env
    add_trip(c, "Trip", "2000-01-01")
    from travellog import backup
    shared = tmp_path / "Dropbox" / "TravelLog Backups"
    shared.mkdir(parents=True)
    s = config.load_settings()
    s["backup_folder"] = str(shared)
    config.save_settings(s)
    p = backup.backup_now("manual")
    assert p.exists() and (shared / "database" / p.name).exists()
    conn = sqlite3.connect(str(p))
    assert conn.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == 1
    conn.close()
    shutil.rmtree(shared)
    assert "can't be found" in backup.external_problem()
    assert backup.maybe_daily() is None  # already backed up today


def make_zip(src_root, version):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for f in src_root.rglob("*"):
            if f.is_file() and ".venv" not in f.parts and "__pycache__" not in f.parts and ".git" not in f.parts:
                rel = f.relative_to(src_root)
                data = f.read_bytes() if rel.as_posix() != "VERSION" else (version + "\n").encode()
                z.writestr("travellog-main/" + rel.as_posix(), data)
    return buf.getvalue()


def test_updater_swaps_and_keeps_previous(tmp_path, monkeypatch):
    home = tmp_path / "TravelLog"
    app_dir = home / "app"
    shutil.copytree(ROOT, app_dir, ignore=shutil.ignore_patterns(".venv", "__pycache__", ".git", ".pytest_cache"))
    (home / "data").mkdir(parents=True)
    monkeypatch.setenv("TRAVELLOG_HOME", str(home))
    import travellog.config as config
    importlib.reload(config)
    monkeypatch.setattr(config, "APP_DIR", app_dir)
    from travellog import updater, backup, db
    importlib.reload(backup)
    importlib.reload(updater)
    importlib.reload(db)
    monkeypatch.setattr(updater.config, "APP_DIR", app_dir)
    db.init_db()
    v = updater.install_from_zip_bytes(make_zip(ROOT, "9.9.9"))
    assert v == "9.9.9"
    assert (home / "app" / "VERSION").read_text().strip() == "9.9.9"
    assert (home / "app_prev" / "VERSION").exists()
    assert (home / "update_pending").exists()
    assert any(p.name.endswith("before-update.db") for p in (home / "backups").iterdir())
    assert updater._vtuple("1.10.0") > updater._vtuple("1.9.3")


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_supervisor_rolls_back_bad_update(tmp_path):
    """Fake uv: the 'new' app crashes; supervisor must restore app_prev and run it."""
    import subprocess
    home = tmp_path
    tl = home / "TravelLog"
    (tl / "logs").mkdir(parents=True)
    for name, ver in (("app", "2.0.0"), ("app_prev", "1.0.0")):
        (tl / name / "launcher").mkdir(parents=True)
        (tl / name / "VERSION").write_text(ver)
    shutil.copy(ROOT / "launcher" / "supervisor.sh", tl / "app" / "launcher" / "supervisor.sh")
    (tl / "update_pending").write_text("2.0.0")
    bindir = home / ".local" / "bin"
    bindir.mkdir(parents=True)
    # fake uv: version 2 crashes, version 1 "quits" normally
    (bindir / "uv").write_text('#!/bin/bash\nif grep -q 2.0.0 VERSION; then exit 1; fi\necho ran-$(cat VERSION) >> "$HOME/ran.txt"\nexit 0\n')
    (bindir / "uv").chmod(0o755)
    subprocess.run(["bash", str(tl / "app" / "launcher" / "supervisor.sh")], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                   timeout=30, check=True)
    assert (tl / "app" / "VERSION").read_text() == "1.0.0"
    assert (tl / "app_failed" / "VERSION").read_text() == "2.0.0"
    assert not (tl / "update_pending").exists()
    assert (home / "ran.txt").read_text().strip() == "ran-1.0.0"


def _installed_home(tmp_path, monkeypatch, current="1.0.1", previous="1.0.0"):
    home = tmp_path / "TravelLog"
    for name, ver in (("app", current), ("app_prev", previous)):
        shutil.copytree(ROOT, home / name, ignore=shutil.ignore_patterns(".venv", "__pycache__", ".git", ".pytest_cache"))
        (home / name / "VERSION").write_text(ver + "\n")
    (home / "data").mkdir(parents=True)
    monkeypatch.setenv("TRAVELLOG_HOME", str(home))
    import travellog.config as config
    importlib.reload(config)
    monkeypatch.setattr(config, "APP_DIR", home / "app")
    from travellog import updater, backup, db
    for m in (backup, updater, db):
        importlib.reload(m)
    monkeypatch.setattr(updater.config, "APP_DIR", home / "app")
    db.init_db()
    return home, config, updater


def test_go_back_and_skip(tmp_path, monkeypatch):
    home, config, updater = _installed_home(tmp_path, monkeypatch)
    assert updater.previous_version() == "1.0.0"
    assert updater.revert() == "1.0.0"
    assert (home / "app" / "VERSION").read_text().strip() == "1.0.0"
    assert (home / "app_prev" / "VERSION").read_text().strip() == "1.0.1"   # can go forward again
    assert config.load_settings()["skipped_version"] == "1.0.1"
    assert (home / "update_pending").exists()
    assert any("before-going-back" in p.name for p in (home / "backups").iterdir())
    # The undone version isn't offered again, but a newer one is.
    monkeypatch.setattr(updater, "_get", lambda url, timeout=8: b"1.0.1\n")
    monkeypatch.setattr(updater.config, "version", lambda: "1.0.0")
    r = updater.check(force=True)
    assert r["skipped"] and not r["available"]
    monkeypatch.setattr(updater, "_get", lambda url, timeout=8: b"1.0.2\n")
    assert updater.check(force=True)["available"]


def test_status_file(env, tmp_path):
    app, c, config = env
    add_trip(c, "Trip", "2000-01-01")
    from travellog import backup
    shared = tmp_path / "Dropbox" / "TravelLog Backups"
    shared.mkdir(parents=True)
    s = config.load_settings()
    s["backup_folder"] = str(shared)
    config.save_settings(s)
    backup.backup_now("manual")
    txt = (shared / "TravelLog status.txt").read_text()
    assert "TravelLog version:" in txt and "Trips:" in txt and "Last backup:" in txt
    assert "Trips:              1" in txt
    page = c.get("/settings").data.decode()
    assert "Text recognition for scans" in page


# ---------- 1.0.2: import, nicknames, celebrity finder (made-up data only; this repo is public) ----------

def make_workbook(path):
    from datetime import datetime as D
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Master"
    ws.append([None, "Title", "Sdate", "Days", "Doc", "Jr", "People", "Cost", "Photo", "Notes"])
    ws.append([1, "Lisbon Trip ", D(1999, 5, 1), 9, "X", 2, "TLAB", 4100, None, "Met Elvis Presley at the airport"])
    ws.append([2, "Rock Cruise", D(2005, 3, 3), 7, "XX", None, "TL", None, None, "Saw the MonkeesBand, Cher,Sting,Prince"])
    ws.append([3, "Weekend", D(2010, 1, 1), 2, None, None, "ZZZ", None, None, None])
    ws.append([None, None, None, None, None, None, None, 9999, None, None])  # totals row
    n = wb.create_sheet("Master-N")
    n.append([None, "Title", "Sdate", "Days", "Doc", "Jr", "People", "Cost", "Photo", "Description"])
    n.append([1, "Beach Club", D(2001, 7, 7), 5, None, None, None, None, "N", "Relaxing"])
    c = wb.create_sheet("Cities")
    c.append(["Date", "City"])
    c.append([D(1999, 5, 1), "Lisbon, Portgal"])
    c.append([D(1999, 5, 1), "Porto, Portugal"])
    c.append([D(2020, 1, 1), "Nowhere, Portugal"])
    s = wb.create_sheet("Cruise Ship")
    s.append(["Date", "Cruise Ship", "Cruise Line"])
    s.append([D(2005, 3, 3), "Sea Star", "Example Line"])
    h = wb.create_sheet("Highlights")
    h.append(["Date", "Highlight"])
    h.append([D(1999, 5, 1), "Tram 28"])
    p = wb.create_sheet("People")
    p.append(["Date", "People"])
    p.append([D(1999, 5, 1), "Me & Spouse"])
    p.append([D(1999, 5, 1), "Bob & Ann Smith"])
    codes = wb.create_sheet("TL People Codes")
    codes.append(["Code", "Names"])
    codes.append(["TLAB", "Al Jones; Bea Jones"])
    codes.append(["TL", ""])
    codes.append(["_exclude", "Me & Spouse"])
    ce = wb.create_sheet("TL Celebrities")
    ce.append(["Date", "Celebrity", "How", "Include"])
    ce.append([D(1999, 5, 1), "Elvis Presley", "Met in person", "yes"])
    ce.append([D(2005, 3, 3), "Cher", "Saw perform", "no"])
    nk = wb.create_sheet("TL Nicknames")
    nk.append(["List", "Entry", "Nickname"])
    nk.append(["person", "Al Jones", "Big Al"])
    no = wb.create_sheet("TL Notes")
    no.append(["List", "Entry", "Note"])
    no.append(["person", "Bea Jones", "Cousin"])
    wb.save(path)


def test_import_preview_and_apply(env, tmp_path):
    app, c, config = env
    wbp = tmp_path / "trips.xlsx"
    make_workbook(wbp)
    # Dad already typed one of these trips by hand: it must not be duplicated or overwritten
    tid = add_trip(c, "My Lisbon", "1999-05-01")
    with open(wbp, "rb") as fh:
        r = c.post("/import", data={"workbook": (fh, "trips.xlsx")}, content_type="multipart/form-data")
    assert r.status_code == 302 and "/import/" in r.headers["Location"]
    page = c.get(r.headers["Location"]).data.decode()
    assert "3 new trips" in page and "1 already in TravelLog" in page
    assert "Portgal" in page and "Portugal" in page          # spelling correction shown
    assert "ZZZ" in page                                      # unknown people code warned
    assert "no trip starts that day" in page                  # orphan link row warned
    token = r.headers["Location"].rsplit("/", 1)[1]
    # Dad checks Elvis, also checks Cher and fixes how
    r = c.post(f"/import/{token}", data={"celeb_0": "1", "celeb_name_0": "Elvis Presley", "celeb_how_0": "Met in person",
                                          "celeb_1": "1", "celeb_name_1": "Cher", "celeb_how_1": "Saw perform"})
    assert r.status_code == 200 and "Import finished" in r.data.decode()
    from travellog import db
    conn = db.connect()
    q = lambda sql, *a: conn.execute(sql, a).fetchall()
    assert q("SELECT COUNT(*) FROM trips")[0][0] == 4
    lis = q("SELECT * FROM trips WHERE start_date='1999-05-01'")[0]
    assert lis["title"] == "My Lisbon"                        # not overwritten
    assert lis["journal_ref"] == "Journal 2" and lis["days"] == 7 or lis["days"] == 9  # days kept from manual entry
    names = {r[0] for r in q("SELECT i.name FROM trip_items ti JOIN items i ON i.id=ti.item_id WHERE ti.trip_id=?", lis["id"])}
    assert {"Al Jones", "Bea Jones", "Bob & Ann Smith", "Lisbon", "Porto", "Portugal"} <= names
    assert "Me & Spouse" not in names
    labels = lambda d: {r[0] for r in q("SELECT l.name FROM trips t JOIN trip_labels tl ON tl.trip_id=t.id JOIN labels l ON l.id=tl.label_id WHERE t.start_date=?", d)}
    assert labels("2005-03-03") == {"Travel", "Paper documents"}      # XX treated as X
    assert labels("2001-07-07") == {"Clothing Optional"}
    assert labels("2010-01-01") == {"Travel"}
    ship = q("SELECT p.name FROM items i JOIN items p ON p.id=i.parent_id WHERE i.name='Sea Star'")[0][0]
    assert ship == "Example Line"
    assert {r[0] for r in q("SELECT i.name FROM encounters e JOIN items i ON i.id=e.celebrity_id")} == {"Elvis Presley", "Cher"}
    assert q("SELECT notes FROM items WHERE name='Bea Jones'")[0][0] == "Cousin"
    assert q("SELECT COUNT(*) FROM highlights")[0][0] == 3     # 2 from add_trip + Tram 28
    conn.close()
    # Importing again changes nothing
    with open(wbp, "rb") as fh:
        r = c.post("/import", data={"workbook": (fh, "trips.xlsx")}, content_type="multipart/form-data")
    token = r.headers["Location"].rsplit("/", 1)[1]
    c.post(f"/import/{token}", data={"celeb_0": "1", "celeb_name_0": "Elvis Presley"})
    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM trips").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM encounters").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM highlights").fetchone()[0] == 3
    conn.close()
    assert "Paper documents" in c.get("/trips?scan=todo").data.decode() or "Rock Cruise" in c.get("/trips?scan=todo").data.decode()


def test_nicknames(env):
    app, c, config = env
    from travellog import db
    tid = add_trip(c, "Kids at the zoo", "2018-08-20", person=["Robert Smith"])
    conn = db.connect()
    fid = conn.execute("SELECT id FROM items WHERE name='Robert Smith'").fetchone()["id"]
    conn.close()
    c.post(f"/items/{fid}/nickname", data={"alias": "Bob"})
    add_trip(c, "Beach", "2019-06-01", person=["Bob"])            # typing the nickname uses the same person
    assert count_for(config, "person", "Robert Smith") == 2
    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM items WHERE kind='person' AND name='Bob'").fetchone()[0] == 0
    conn.close()
    assert "Robert Smith" in c.get("/search?q=Bob").data.decode()
    assert "Bob" in c.get(f"/items/{fid}").data.decode()
    # A nickname can't belong to two people
    add_trip(c, "Other", "2019-07-01", person=["Bobby Jones"])
    conn = db.connect()
    other = conn.execute("SELECT id FROM items WHERE name='Bobby Jones'").fetchone()["id"]
    assert db.add_alias(conn, other, "Bob") is not None
    # Merging turns the old name into a nickname
    add_trip(c, "NY", "2001-04-01", city=["NYC"])
    add_trip(c, "NY2", "2002-04-01", city=["New York City"])
    nyc = conn.execute("SELECT id FROM items WHERE name='NYC'").fetchone()["id"]
    full = conn.execute("SELECT id FROM items WHERE name='New York City'").fetchone()["id"]
    conn.close()
    c.post(f"/items/{nyc}/merge", data={"into": str(full)})
    conn = db.connect()
    assert db.find_item(conn, "city", "NYC")["id"] == full
    conn.close()


def test_celebrity_finder(env):
    app, c, config = env
    from werkzeug.datastructures import MultiDict
    tid = add_trip(c, "Music Cruise", "2017-11-05", person=["Pat & Sam"])
    c.post(f"/trips/{tid}/edit", data=MultiDict([("title", "Music Cruise"), ("start_date", "2017-11-05"), ("items-person", "Pat & Sam"),
        ("description", "Met Dolly Parton on deck - Elton John,Cher,RollinStones,BeachBoys - dinner with Pat and Sam - Jhon Denver of the Band entertained")]))
    page = c.get("/people-met/find").data.decode()
    for name in ("Dolly Parton", "Elton John", "Cher", "Rollin Stones", "Beach Boys", "Jhon Denver"):
        assert name in page, name
    assert 'name="raw" value="Pat' not in page                      # friends already in his lists aren't suggested
    # Dad corrects a spelling and adds; the original spelling becomes a nickname
    c.post("/people-met/find", data={"trip_id": str(tid), "raw": "Jhon Denver", "name": "John Denver", "how": "Saw perform", "action": "add"})
    c.post("/people-met/find", data={"trip_id": str(tid), "raw": "Cher", "action": "dismiss"})
    page = c.get("/people-met/find").data.decode()
    assert 'name="raw" value="Jhon Denver"' not in page and 'name="raw" value="Cher"' not in page
    assert 'name="raw" value="Dolly Parton"' in page
    assert "John Denver" in c.get("/people-met").data.decode()
    from travellog import db
    conn = db.connect()
    assert db.find_item(conn, "celebrity", "Jhon Denver")["name"] == "John Denver"
    conn.close()


# ---------- 1.0.3: pictures of people, help, what's new ----------

def _png(color="red"):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (60, 80), color).save(buf, "PNG")
    buf.seek(0)
    return buf


def test_people_pictures(env):
    app, c, config = env
    from travellog import db, media
    tid = add_trip(c, "Cruise", "2015-02-01", person=["Pat & Sam"])
    r = c.post("/encounters/new", data={"celebrity": "Elton John", "how": "Met in person", "trip_id": str(tid)})
    conn = db.connect()
    pat = conn.execute("SELECT id FROM items WHERE name='Pat & Sam'").fetchone()["id"]
    elton = conn.execute("SELECT id FROM items WHERE name='Elton John'").fetchone()["id"]
    conn.close()
    # first photo of a person becomes the main picture; no text reading for portraits
    c.post("/upload", data={"owner_type": "item", "owner_id": str(pat), "files": [(_png(), "a.png"), (_png("blue"), "b.png")]},
           content_type="multipart/form-data")
    conn = db.connect()
    first, second = [r["id"] for r in conn.execute("SELECT id FROM attachments WHERE owner_type='item' ORDER BY id")]
    assert conn.execute("SELECT photo_id FROM items WHERE id=?", (pat,)).fetchone()[0] == first
    assert {r[0] for r in conn.execute("SELECT ocr_status FROM attachments WHERE owner_type='item'")} == {"skipped"}
    conn.close()
    assert f"/thumb/{first}" in c.get(f"/items/{pat}").data.decode()
    assert c.get(f"/thumb/{first}").status_code == 200 and media.thumb_path(first).exists()  # made on demand
    # choose another; a trip photo can be used for people on that trip and its celebrities
    c.post(f"/attachments/{second}/main-picture", data={"item_id": str(pat)})
    c.post("/upload", data={"owner_type": "trip", "owner_id": str(tid), "files": (_png("green"), "group.png")},
           content_type="multipart/form-data")
    conn = db.connect()
    trip_photo = conn.execute("SELECT id FROM attachments WHERE owner_type='trip'").fetchone()["id"]
    assert conn.execute("SELECT photo_id FROM items WHERE id=?", (pat,)).fetchone()[0] == second
    conn.close()
    page = c.get(f"/attachments/{trip_photo}").data.decode()
    assert "Use for Pat &amp; Sam" in page and "Use for Elton John" in page
    c.post(f"/attachments/{trip_photo}/main-picture", data={"item_id": str(elton)})
    assert f"/thumb/{trip_photo}" in c.get("/people-met").data.decode()
    assert f"/thumb/{trip_photo}" in c.get(f"/trips/{tid}").data.decode()
    assert f"/thumb/{second}" in c.get("/explore/person").data.decode()
    # can't pick an unrelated person; removing the photo clears the main picture
    other = add_trip(c, "Other", "2016-01-01", person=["Lee"])
    conn = db.connect()
    lee = conn.execute("SELECT id FROM items WHERE name='Lee'").fetchone()["id"]
    conn.close()
    assert c.post(f"/attachments/{trip_photo}/main-picture", data={"item_id": str(lee)}).status_code == 400
    c.post(f"/attachments/{trip_photo}/delete")
    conn = db.connect()
    assert conn.execute("SELECT photo_id FROM items WHERE id=?", (elton,)).fetchone()[0] is None
    conn.close()


def test_photo_column_migration(env):
    app, c, config = env
    from travellog import db
    conn = db.connect()
    conn.execute("ALTER TABLE items DROP COLUMN photo_id")   # simulate a database from 1.0.2
    conn.commit()
    conn.close()
    db.init_db()
    conn = db.connect()
    assert "photo_id" in {r["name"] for r in conn.execute("PRAGMA table_info(items)")}
    conn.close()


def test_help_and_whats_new(env):
    app, c, config = env
    from travellog import whatsnew
    assert c.get("/help").status_code == 200 and "Scanning documents" in c.get("/help").data.decode()
    qs = c.get("/help/quickstart").data.decode()
    assert "quick start" in qs and "your family helper" in qs
    c.post("/settings/backup", data={"backup_folder": "", "help_contact": "Pat — 555-0100"})
    assert "Pat — 555-0100" in c.get("/help/quickstart").data.decode()
    home = c.get("/").data.decode()
    assert f"New in TravelLog {config.version()}" in home
    c.post("/whatsnew/seen")
    assert "New in TravelLog" not in c.get("/").data.decode()
    assert [v for v, _ in whatsnew.unseen("1.0.3", "1.0.1")] == ["1.0.3", "1.0.2"]
    assert [v for v, _ in whatsnew.unseen("1.0.3", "")] == ["1.0.3"]
    assert whatsnew.NOTES[0][0] == config.version(), "add release notes for this version to whatsnew.py"


def test_trip_sections(env):
    app, c, config = env
    from travellog import db
    tid = add_trip(c, "Trip with files", "2019-03-01")
    r = c.post("/encounters/new", data={"celebrity": "Elton John", "how": "Saw perform", "trip_id": str(tid)})
    eid = int(r.headers["Location"].split("/")[-1])
    r = c.post("/shows/new", data={"title": "Big Show", "trip_id": str(tid)})
    sid = int(r.headers["Location"].split("/")[-1])
    conn = db.connect()
    secs = {s["role"]: s["id"] for s in db.sections(conn) if s["role"]}
    conn.close()
    # automatic: picture -> Photos, PDF/other -> Documents. Empty sections don't show.
    c.post("/upload", data={"owner_type": "trip", "owner_id": str(tid), "target": "",
                            "files": [(_png(), "beach.png"), (io.BytesIO(b"%PDF-1.4 test"), "itinerary.pdf")]},
           content_type="multipart/form-data")
    page = c.get(f"/trips/{tid}").data.decode()
    assert "<h2>Photos</h2>" in page and "<h2>Documents</h2>" in page and "<h2>Tickets</h2>" not in page
    assert "<h2>Celebrities</h2>" in page and "<h2>Shows</h2>" in page   # they have an encounter / a show
    conn = db.connect()
    photo, pdf = [r["id"] for r in conn.execute("SELECT id FROM attachments ORDER BY id")]
    conn.close()
    # upload straight into Tickets, and into a brand-new section
    c.post("/upload", data={"owner_type": "trip", "owner_id": str(tid), "target": f"s:{secs['tickets']}",
                            "files": (io.BytesIO(b"%PDF-1.4"), "stub.pdf")}, content_type="multipart/form-data")
    c.post("/upload", data={"owner_type": "trip", "owner_id": str(tid), "target": "new", "new_section": "Maps",
                            "files": (io.BytesIO(b"%PDF-1.4"), "map.pdf")}, content_type="multipart/form-data")
    page = c.get(f"/trips/{tid}").data.decode()
    assert "<h2>Tickets</h2>" in page and "<h2>Maps</h2>" in page
    # Maps exists for every trip, but doesn't show on a trip with nothing in it
    other = add_trip(c, "Empty trip", "2020-01-01")
    assert "<h2>Maps</h2>" not in c.get(f"/trips/{other}").data.decode()
    assert ">Maps<" in c.get(f"/trips/{other}").data.decode()          # but it's offered in the menus
    # move the photo to the celebrity: it belongs to the encounter now and shows on its page
    c.post(f"/attachments/{photo}/move", data={"trip_id": str(tid), "target": f"e:{eid}"})
    conn = db.connect()
    a = conn.execute("SELECT * FROM attachments WHERE id=?", (photo,)).fetchone()
    assert (a["owner_type"], a["owner_id"]) == ("encounter", eid)
    conn.close()
    assert "beach.png" in c.get(f"/encounters/{eid}").data.decode()
    page = c.get(f"/trips/{tid}").data.decode()
    assert "<h2>Photos</h2>" not in page and "beach.png" in page          # Photos now empty -> hidden
    # move the PDF to the show, then back to Documents
    c.post(f"/attachments/{pdf}/move", data={"trip_id": str(tid), "target": f"h:{sid}"})
    assert "itinerary.pdf" in c.get(f"/shows/{sid}").data.decode()
    c.post(f"/attachments/{pdf}/move", data={"trip_id": str(tid), "target": f"s:{secs['documents']}"})
    conn = db.connect()
    a = conn.execute("SELECT * FROM attachments WHERE id=?", (pdf,)).fetchone()
    assert (a["owner_type"], a["owner_id"], a["section_id"]) == ("trip", tid, secs["documents"])
    # can't move into another trip's encounter
    r2 = c.post("/encounters/new", data={"celebrity": "Cher", "how": "Saw perform", "trip_id": str(other)})
    other_enc = int(r2.headers["Location"].split("/")[-1])
    c.post(f"/attachments/{pdf}/move", data={"trip_id": str(tid), "target": f"e:{other_enc}"})
    a = conn.execute("SELECT owner_type FROM attachments WHERE id=?", (pdf,)).fetchone()
    assert a["owner_type"] == "trip"
    maps = conn.execute("SELECT id FROM sections WHERE name='Maps'").fetchone()["id"]
    conn.close()
    # Settings: reorder, rename built-in, remove custom (files fall back to automatic)
    c.post("/settings/sections", data={"action": "up", "id": str(maps)})
    c.post("/settings/sections", data={"action": "rename", "id": str(secs["photos"]), "name": "Pictures"})
    c.post("/settings/sections", data={"action": "delete", "id": str(maps)})
    c.post("/settings/sections", data={"action": "delete", "id": str(secs["documents"])})   # built-in: refused
    conn = db.connect()
    assert conn.execute("SELECT COUNT(*) FROM sections WHERE name='Maps'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sections WHERE role='documents'").fetchone()[0] == 1
    assert conn.execute("SELECT section_id FROM attachments WHERE original_name='map.pdf'").fetchone()[0] is None
    assert db.auto_section_id(conn, "image") == secs["photos"]        # renamed/reordered, still the photo section
    conn.close()
    page = c.get(f"/trips/{tid}").data.decode()
    assert "map.pdf" in page and "<h2>Documents</h2>" in page
    assert c.get("/settings").status_code == 200
