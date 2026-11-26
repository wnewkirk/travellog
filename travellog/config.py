"""Where TravelLog keeps things.

Everything personal (database, photos, scans, backups) lives in ~/TravelLog,
OUTSIDE the app folder, so app updates never touch Dad's data.

    ~/TravelLog/
        app/        <- this code (replaced by updates)
        app_prev/   <- previous version, kept for automatic rollback
        venv/       <- Python packages (managed by uv)
        data/       <- travel.db (the database)
        media/      <- photos and scans, as ordinary files
        thumbs/     <- small preview images (safe to delete; rebuilt)
        backups/    <- daily copies of the database
        deleted/    <- attachments removed in the app (recoverable)
        logs/
        settings.json
"""
import json
import os
from pathlib import Path

HOME = Path(os.environ.get("TRAVELLOG_HOME", str(Path.home() / "TravelLog")))
APP_DIR = Path(__file__).resolve().parent.parent

DATA_DIR = HOME / "data"
MEDIA_DIR = HOME / "media"
THUMB_DIR = HOME / "thumbs"
BACKUP_DIR = HOME / "backups"
DELETED_DIR = HOME / "deleted"
LOG_DIR = HOME / "logs"
DB_PATH = DATA_DIR / "travel.db"
SETTINGS_PATH = HOME / "settings.json"
UPDATE_MARKER = HOME / "update_pending"

PORT = int(os.environ.get("TRAVELLOG_PORT", "8765"))

DEFAULT_SETTINGS = {
    "backup_folder": "",          # e.g. ~/Dropbox/TravelLog Backups (shared with Bill)
    "copy_media_to_backup": False,
    "last_backup": "",
    "keep_backups": 30,
}


def ensure_dirs():
    for d in (DATA_DIR, MEDIA_DIR, THUMB_DIR, BACKUP_DIR, DELETED_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    if SETTINGS_PATH.exists():
        try:
            s.update(json.loads(SETTINGS_PATH.read_text()))
        except Exception:
            pass
    return s


def save_settings(s):
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2))
    tmp.replace(SETTINGS_PATH)


def version():
    try:
        return (APP_DIR / "VERSION").read_text().strip()
    except Exception:
        return "0.0.0"


def update_source():
    """GitHub 'owner/repo' that updates come from."""
    try:
        return (APP_DIR / "update_source.txt").read_text().strip()
    except Exception:
        return ""
