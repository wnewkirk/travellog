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
    add_trip(c, "Italy 1998", "1998-05-01", city=["Rome, Italy"], person=["Larry", "Marilyn"], activity=["Helmet Dive"])
    add_trip(c, "Italy again", "2015-09-10", country=["Italy"], sight=["Colosseum"])
    add_trip(c, "Japan", "2010-03-03", city=["Tokyo, Japan"], cruise_line=["Celebrity Cruises"], cruise_ship=["Celebrity Millennium"])
    add_trip(c, "Bermuda cruise", "2012-06-01", country=["Bermuda"], cruise_line=["Celebrity Cruises"],
             activity=["helmet dive"], person=["Larry", "Marilyn"])
    add_trip(c, "Asia", "2018-10-01", city=["Tokyo"], sight=["Great Wall of China"], country=["China", "Japan"])

    assert count_for(config, "country", "Italy") == 2            # Rome -> Italy automatically
    assert count_for(config, "country", "Japan") == 2
    assert count_for(config, "city", "Tokyo") == 2               # case/duplicate safe, parent remembered
    assert count_for(config, "person", "Larry") == 2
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
