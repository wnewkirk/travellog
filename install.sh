#!/bin/bash
# TravelLog installer for macOS.
#
# From GitHub (normal):
#   curl -fsSL https://raw.githubusercontent.com/wnewkirk/travellog/main/install.sh | bash -s wnewkirk/travellog
# From a local copy of this folder (testing):
#   bash install.sh --from /path/to/travellog
#
# Safe to run again: data in ~/TravelLog/data, media, backups is never touched.
set -euo pipefail
TL_HOME="$HOME/TravelLog"
UV="$HOME/.local/bin/uv"

say() { printf "\n\033[1m%s\033[0m\n" "$*"; }

if [ "$(uname)" != "Darwin" ]; then echo "This installer is for macOS."; exit 1; fi

SRC_DIR=""; REPO=""
if [ "${1:-}" = "--from" ]; then SRC_DIR="$(cd "$2" && pwd)"; else REPO="${1:-}"; fi
if [ -z "$SRC_DIR" ] && [ -z "$REPO" ]; then echo "Usage: install.sh wnewkirk/travellog   or   install.sh --from DIR"; exit 1; fi

say "1/5  Checking for uv (manages Python for TravelLog)…"
if [ ! -x "$UV" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh
fi
"$UV" --version

say "2/5  Creating $TL_HOME …"
mkdir -p "$TL_HOME"/{data,media,thumbs,backups,deleted,logs}

say "3/5  Getting the TravelLog app…"
TMP="$(mktemp -d)"
if [ -n "$SRC_DIR" ]; then
  mkdir -p "$TMP/src"
  rsync -a --exclude '.git' --exclude '.venv' --exclude '__pycache__' --exclude 'tests/.tmp*' "$SRC_DIR/" "$TMP/src/"
  NEW="$TMP/src"
else
  curl -fsSL "https://github.com/$REPO/archive/refs/heads/main.zip" -o "$TMP/app.zip"
  unzip -q "$TMP/app.zip" -d "$TMP/unz"
  NEW="$(find "$TMP/unz" -mindepth 1 -maxdepth 1 -type d | head -1)"
fi
[ -f "$NEW/VERSION" ] || { echo "Download looks wrong (no VERSION file)."; exit 1; }

# Stop a running copy before swapping code.
if curl -fs -o /dev/null --max-time 2 http://127.0.0.1:8765/health; then
  curl -fs -X POST -o /dev/null http://127.0.0.1:8765/quit || true
  sleep 2
fi
if [ -d "$TL_HOME/app" ]; then rm -rf "$TL_HOME/app_prev"; mv "$TL_HOME/app" "$TL_HOME/app_prev"; fi
mv "$NEW" "$TL_HOME/app"
chmod 755 "$TL_HOME/app/launcher/"*
echo "Installed version $(cat "$TL_HOME/app/VERSION")"

say "4/5  Preparing Python and packages (first time takes a minute)…"
export UV_PROJECT_ENVIRONMENT="$TL_HOME/venv"
(cd "$TL_HOME/app" && "$UV" sync --quiet)

say "5/5  Creating TravelLog in your Applications folder…"
bash "$TL_HOME/app/launcher/make_app.sh"

say "Done! Opening TravelLog…"
open "$HOME/Applications/TravelLog.app"
echo "Tip: drag TravelLog from ~/Applications into the Dock."
