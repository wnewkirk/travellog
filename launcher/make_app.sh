#!/bin/bash
# Builds ~/Applications/TravelLog.app (a tiny wrapper around launcher/TravelLog).
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/Applications/TravelLog.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$SRC/TravelLog" "$APP/Contents/MacOS/TravelLog"
chmod 755 "$APP/Contents/MacOS/TravelLog"
cp "$SRC/Info.plist" "$APP/Contents/Info.plist"
if [ -d "$SRC/TravelLog.iconset" ] && command -v iconutil >/dev/null; then
  iconutil -c icns "$SRC/TravelLog.iconset" -o "$APP/Contents/Resources/TravelLog.icns" || true
fi
xattr -dr com.apple.quarantine "$APP" 2>/dev/null || true
touch "$APP"
echo "Created $APP"
