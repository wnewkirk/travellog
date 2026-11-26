# TravelLog

Dad's travel database. A small local web app (Python + SQLite) that runs on his Mac
and opens in his browser at http://127.0.0.1:8765. Nothing is online except the
update check; no AI service is used by the app.

## Where things live on Dad's Mac

| Path | What |
|------|------|
| `~/Applications/TravelLog.app` | What he clicks (put it in the Dock) |
| `~/TravelLog/app` | This code. Replaced by updates. |
| `~/TravelLog/data/travel.db` | **The database** (one SQLite file) |
| `~/TravelLog/media` | Photos & scans as ordinary files |
| `~/TravelLog/backups` | Daily DB copies (last 30) |
| `~/TravelLog/logs` | `app.log`, `supervisor.log` — look here first when something's wrong |
| shared backup folder (Settings) | Daily DB copy goes here too (Dropbox, shared with Bill) |

Never put `~/TravelLog/data` inside Dropbox/iCloud: sync can corrupt a live database.

## Releasing an update (Bill)

1. Make the change (with Claude) and run the tests: `uv run pytest -q`
2. Bump the number in `VERSION` (e.g. `1.0.0` → `1.0.1`). **No bump = no update.**
   Add a short plain-language entry for the new version at the top of `travellog/whatsnew.py`
   (Dad sees it on the home page after updating; a test fails if you forget).
3. Commit and push to `main` on GitHub.
4. Next time Dad opens TravelLog, Settings and the home page show **Install update**.
   It backs up the database, swaps the code, and restarts. If the new version fails
   to start, it rolls back to the previous one automatically (`~/TravelLog/app_prev`).

**Undoing an update:** Settings → "Go back to version X" swaps back to the previous
copy (click again to go forward). The undone version isn't offered again; the next
higher VERSION is.

**Checking on Dad's Mac from afar:** the shared backup folder contains
`TravelLog status.txt` (version, last backup, counts), rewritten on every start and backup.

Adding a Python package: add it to `pyproject.toml`, run `uv lock`, commit `uv.lock`.

## First install on a Mac

```
curl -fsSL https://raw.githubusercontent.com/wnewkirk/travellog/main/install.sh | bash -s wnewkirk/travellog
```
or from a local copy: `bash install.sh --from /path/to/travellog`.
Re-running is safe; it never touches data.

## Developing

```
uv sync
TRAVELLOG_HOME=/tmp/tl-dev uv run python -m travellog    # dev data stays out of ~/TravelLog
uv run pytest -q
```

## Design notes

- `travellog/db.py` — schema. Reusable lists (countries, cities, hotels, cruise lines,
  activities, sights, cemeteries, people, celebrities) are all rows in `items` with a
  `kind`; kinds are rows in `kinds`. A new list = a new `kinds` row. Items can have a
  parent (city→country, ship→cruise line); linking an item to a trip links its parents.
- Celebrity encounters and shows are separate tables that optionally point to a trip.
- Labels (Travel, Clothing Optional, Visit, + his own) are many-to-many with trips.
- `travellog/media.py` — uploads, thumbnails, OCR (Apple Vision via `ocrmac` on macOS;
  Tesseract elsewhere), and rule-based suggestions (dates, $ amounts, names already in
  his lists). No AI.
- `travellog/updater.py` + `launcher/supervisor.sh` — update + rollback.
- `travellog/backup.py` — daily SQLite backups via the online backup API.

## Importing a spreadsheet (1.0.2)

Settings or Trips → "Import from a spreadsheet". See `travellog/importer.py` for the
expected sheets. Family-specific details (people codes, celebrity suggestions, nicknames,
relationship notes) live in extra "TL …" sheets of a PRIVATE workbook kept outside this
repo — never commit personal data here; this repo is public. Trips match on start date;
existing trips are only filled in, never overwritten, so re-importing is safe.

## Nicknames & celebrity finder (1.0.2)

- Any list entry can have nicknames ("Bob" → Robert Smith). Typing a nickname resolves to
  the entry; merged duplicates keep the old name as a nickname.
- People We've Met → "Look for celebrities in trip notes": rule-based suggestions (known names,
  cue words, run-together names, comma lists). Never adds anything without a click; dismissals
  are remembered per trip; spelling fixes are saved as nicknames.

## Ideas / not yet built

Slideshow · map · timeline · custom fields ·
"Ideas" page · printable trip book · plain-English questions (optional, outside core).
