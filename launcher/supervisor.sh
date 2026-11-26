#!/bin/bash
# Keeps TravelLog running in the background.
#  - exit code 3  = an update was installed -> restart
#  - crash right after an update -> roll back to the previous version and restart
#  - exit code 0  = user chose Quit -> stop
TL_HOME="$HOME/TravelLog"
UV="$HOME/.local/bin/uv"
export PATH="$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export UV_PROJECT_ENVIRONMENT="$TL_HOME/venv"
export PYTHONUNBUFFERED=1
LOG="$TL_HOME/logs/app.log"

crashes=0
while true; do
  cd "$TL_HOME/app" || exit 1
  echo "=== $(date) starting TravelLog $(cat VERSION 2>/dev/null)" >> "$LOG"
  "$UV" run --quiet python -m travellog >> "$LOG" 2>&1
  code=$?
  echo "=== $(date) TravelLog exited with code $code" >> "$LOG"

  if [ $code -eq 3 ]; then crashes=0; continue; fi
  if [ $code -eq 0 ]; then exit 0; fi

  if [ -f "$TL_HOME/update_pending" ] && [ -d "$TL_HOME/app_prev" ]; then
    echo "=== $(date) new version failed to start; rolling back" >> "$LOG"
    rm -rf "$TL_HOME/app_failed"
    mv "$TL_HOME/app" "$TL_HOME/app_failed"
    mv "$TL_HOME/app_prev" "$TL_HOME/app"
    rm -f "$TL_HOME/update_pending"
    continue
  fi

  crashes=$((crashes + 1))
  if [ $crashes -ge 3 ]; then
    echo "=== $(date) giving up after repeated crashes" >> "$LOG"
    exit 1
  fi
  sleep 2
done
