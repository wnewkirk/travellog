"""Start TravelLog: `uv run python -m travellog` (the Mac launcher does this)."""
import shutil
import sys
import threading
import time
from pathlib import Path

from . import backup, config


def refresh_launcher():
    """Keep ~/Applications/TravelLog.app's script in step with the app version."""
    if sys.platform != "darwin":
        return
    src = config.APP_DIR / "launcher" / "TravelLog"
    dst = Path.home() / "Applications" / "TravelLog.app" / "Contents" / "MacOS" / "TravelLog"
    try:
        if dst.exists() and src.exists() and dst.read_bytes() != src.read_bytes():
            shutil.copy2(src, dst)
            dst.chmod(0o755)
    except Exception:
        pass


def hourly_backups():
    while True:
        time.sleep(3600)
        try:
            backup.maybe_daily()
        except Exception:
            pass


def main():
    from .app import create_app
    app = create_app()
    # Startup worked, so a just-installed update is good: clear the rollback marker.
    config.UPDATE_MARKER.unlink(missing_ok=True)
    try:
        backup.maybe_daily()
    except Exception as e:
        print("backup failed:", e)
    backup.write_status("Started.")

    def check_then_report():
        try:
            from . import updater
            updater.check(force=True)
            backup.write_status("Started.")
        except Exception:
            pass
    threading.Thread(target=check_then_report, daemon=True).start()
    refresh_launcher()
    threading.Thread(target=hourly_backups, daemon=True).start()
    from waitress import serve
    print(f"TravelLog {config.version()} running at http://127.0.0.1:{config.PORT}/  (data: {config.HOME})", flush=True)
    serve(app, host="127.0.0.1", port=config.PORT, threads=8)


if __name__ == "__main__":
    main()
