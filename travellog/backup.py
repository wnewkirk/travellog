"""Backups.

1. Every day the app is used, a dated copy of the database goes to
   ~/TravelLog/backups (last 30 kept).
2. If a backup folder is set in Settings (e.g. a Dropbox folder shared with
   Bill), the same copy is placed there too.
3. Optionally, photos/scans are mirrored to that folder (new files only).
Time Machine covers the whole Mac on top of this.
"""
import platform
import shutil
import socket
import sqlite3
from datetime import datetime
from pathlib import Path

from . import config


def _prune(folder: Path, keep: int):
    files = sorted(folder.glob("travel-*.db"))
    for f in files[:-keep] if keep > 0 else []:
        try:
            f.unlink()
        except Exception:
            pass


def external_folder():
    s = config.load_settings()
    p = s.get("backup_folder", "").strip()
    return Path(p).expanduser() if p else None


def external_problem():
    """Return a warning string if the shared backup folder is set but missing."""
    f = external_folder()
    if f is None:
        return "No shared backup folder is set yet (Settings)."
    if not f.exists():
        return f"The backup folder {f} can't be found. Was it moved or renamed?"
    return None


def backup_now(reason="daily"):
    config.ensure_dirs()
    if not config.DB_PATH.exists():
        return None
    s = config.load_settings()
    keep = int(s.get("keep_backups", 30) or 30)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    dest = config.BACKUP_DIR / f"travel-{stamp}-{reason}.db"
    src = sqlite3.connect(str(config.DB_PATH))
    dst = sqlite3.connect(str(dest))
    with dst:
        src.backup(dst)  # safe even while the app is running
    dst.close()
    src.close()
    _prune(config.BACKUP_DIR, keep)

    ext = external_folder()
    if ext and ext.exists():
        try:
            target = ext / "database"
            target.mkdir(exist_ok=True)
            shutil.copy2(dest, target / dest.name)
            _prune(target, keep)
            if s.get("copy_media_to_backup"):
                mirror_media(ext / "media")
        except Exception as e:  # never let a backup problem stop the app
            (config.LOG_DIR / "backup_errors.log").open("a").write(f"{datetime.now()} {e}\n")
    s["last_backup"] = datetime.now().isoformat(timespec="seconds")
    config.save_settings(s)
    write_status()
    return dest


def mirror_media(target: Path):
    for f in config.MEDIA_DIR.rglob("*"):
        if f.is_file():
            out = target / f.relative_to(config.MEDIA_DIR)
            if not out.exists() or out.stat().st_size != f.stat().st_size:
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, out)


def maybe_daily():
    s = config.load_settings()
    last = s.get("last_backup", "")
    if not last or last[:10] != datetime.now().date().isoformat():
        return backup_now("daily")
    return None


def list_backups():
    return sorted(config.BACKUP_DIR.glob("travel-*.db"), reverse=True)


def restore(name):
    """Replace the live database with a backup (after backing up the current one)."""
    src = config.BACKUP_DIR / Path(name).name
    if not src.exists():
        raise FileNotFoundError(name)
    backup_now("before-restore")
    s_conn = sqlite3.connect(str(src))
    d_conn = sqlite3.connect(str(config.DB_PATH))
    with d_conn:
        s_conn.backup(d_conn)
    s_conn.close()
    d_conn.close()


STATUS_NAME = "TravelLog status.txt"


def write_status(note=""):
    """Write a small, human-readable status file into the shared backup folder,
    so Bill can see from afar which version is running and whether backups work.
    Contains counts only - no trip details."""
    ext = external_folder()
    if not ext or not ext.exists():
        return None
    try:
        from . import media, updater
        s = config.load_settings()
        conn = sqlite3.connect(str(config.DB_PATH))
        q = lambda sql: conn.execute(sql).fetchone()[0]
        counts = {
            "Trips": q("SELECT COUNT(*) FROM trips"),
            "Photos & scans": q("SELECT COUNT(*) FROM attachments WHERE owner_type!='inbox'"),
            "Scans waiting to be filed": q("SELECT COUNT(*) FROM attachments WHERE owner_type='inbox'"),
            "Celebrity encounters": q("SELECT COUNT(*) FROM encounters"),
            "Shows": q("SELECT COUNT(*) FROM shows"),
        }
        conn.close()
        upd = updater._cache.get("result") or {}
        lines = [
            "TravelLog status (written automatically - safe to read, no need to edit)",
            "",
            f"Updated:            {datetime.now().strftime('%Y-%m-%d %H:%M')}",
            f"Computer:           {socket.gethostname()}  (macOS {platform.mac_ver()[0] or platform.release()})",
            f"TravelLog version:  {config.version()}",
            f"Previous version:   {updater.previous_version() or '-'}",
            f"Newer on GitHub:    {upd.get('latest') if upd.get('available') else 'no' if upd.get('latest') else 'not checked'}",
            f"Last backup:        {s.get('last_backup') or 'never'}",
            f"Text recognition:   {media.ocr_engine() or 'not available'}",
            "",
        ] + [f"{k + ':':<20}{v}" for k, v in counts.items()]
        if note:
            lines += ["", note]
        out = ext / STATUS_NAME
        tmp = ext / (STATUS_NAME + ".tmp")
        tmp.write_text("\n".join(lines) + "\n")
        tmp.replace(out)
        return out
    except Exception as e:
        (config.LOG_DIR / "backup_errors.log").open("a").write(f"{datetime.now()} status: {e}\n")
        return None
