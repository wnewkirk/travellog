"""Updates from GitHub.

On launch the app checks https://raw.githubusercontent.com/<owner/repo>/main/VERSION.
If it's newer, Settings and the home page show an "Install update" button.
Installing:
  1. backs up the database,
  2. downloads the repo zip,
  3. moves the current app to ~/TravelLog/app_prev and the new one into place,
  4. writes ~/TravelLog/update_pending and exits with code 3.
The launcher's supervisor restarts the app on code 3. If the NEW version fails
to start while update_pending exists, the supervisor rolls back to app_prev.
"""
import io
import shutil
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

from . import backup, config

_cache = {"t": 0, "result": None}


def _vtuple(v):
    out = []
    for part in v.strip().split("."):
        num = "".join(ch for ch in part if ch.isdigit())
        out.append(int(num) if num else 0)
    return tuple(out)


def _get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "TravelLog", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def check(force=False):
    if not force and _cache["result"] and time.time() - _cache["t"] < 3600:
        return _cache["result"]
    src = config.update_source()
    current = config.version()
    result = {"current": current, "latest": None, "available": False, "error": None, "source": src}
    if not src or "/" not in src or src.startswith("OWNER"):
        result["error"] = "Update source not configured."
    else:
        try:
            latest = _get(f"https://raw.githubusercontent.com/{src}/main/VERSION?t={int(time.time())}").decode().strip()
            result["latest"] = latest
            skipped = config.load_settings().get("skipped_version", "")
            result["skipped"] = bool(skipped) and latest == skipped
            result["available"] = _vtuple(latest) > _vtuple(current) and not result["skipped"]
        except Exception as e:
            result["error"] = f"Couldn't check for updates ({e.__class__.__name__}). Is the internet connected?"
    _cache.update(t=time.time(), result=result)
    return result


def previous_version():
    """Version number of the copy kept in ~/TravelLog/app_prev, or None."""
    p = config.HOME / "app_prev" / "VERSION"
    try:
        return p.read_text().strip()
    except Exception:
        return None


def revert():
    """Swap back to the previous version (app_prev). Clicking again swaps forward.
    The version we leave is marked 'skipped' so the update banner doesn't offer
    it again; a newer release clears that automatically."""
    app = config.APP_DIR
    home_app = config.HOME / "app"
    prev = config.HOME / "app_prev"
    if app.resolve() != home_app.resolve():
        raise RuntimeError(f"Not an installed copy ({app}); refusing to change it")
    if not (prev / "VERSION").exists() or not (prev / "travellog" / "__init__.py").exists():
        raise RuntimeError("There is no previous version to go back to.")
    leaving = config.version()
    going_to = previous_version()
    backup.backup_now("before-going-back")
    tmp = config.HOME / "app_swap"
    if tmp.exists():
        shutil.rmtree(tmp)
    home_app.rename(tmp)
    prev.rename(home_app)
    tmp.rename(prev)
    for sh in (home_app / "launcher").glob("*"):
        sh.chmod(0o755)
    s = config.load_settings()
    s["skipped_version"] = leaving if _vtuple(leaving) > _vtuple(going_to) else ""
    config.save_settings(s)
    config.UPDATE_MARKER.write_text(going_to)  # if the old one won't start, the supervisor swaps forward again
    _cache["result"] = None
    return going_to


def install():
    src = config.update_source()
    data = _get(f"https://github.com/{src}/archive/refs/heads/main.zip", timeout=60)
    return install_from_zip_bytes(data)


def install_from_zip_bytes(data):
    tmp = Path(tempfile.mkdtemp(prefix="travellog-update-"))
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(tmp)
    roots = [p for p in tmp.iterdir() if p.is_dir()]
    if len(roots) != 1:
        raise RuntimeError("Unexpected update package layout")
    new = roots[0]
    if not (new / "VERSION").exists() or not (new / "travellog" / "__init__.py").exists():
        raise RuntimeError("Update package is missing files; not installing")
    app = config.APP_DIR
    if app.resolve() != (config.HOME / "app").resolve():
        raise RuntimeError(f"Not an installed copy ({app}); refusing to replace it")
    backup.backup_now("before-update")
    prev = config.HOME / "app_prev"
    if prev.exists():
        shutil.rmtree(prev)
    app.rename(prev)
    shutil.move(str(new), str(app))
    for sh in (app / "launcher").glob("*"):
        sh.chmod(0o755)
    config.UPDATE_MARKER.write_text((app / "VERSION").read_text())
    s = config.load_settings()
    s["skipped_version"] = ""
    config.save_settings(s)
    _cache["result"] = None
    return (app / "VERSION").read_text().strip()
