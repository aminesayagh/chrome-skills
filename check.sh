#!/bin/sh
# Runs the self-check of every script that has one (invented data only). Needs Python 3 with Playwright, Chrome, ffmpeg, and the skills video-script and filmcraft-bookmarks.
cd "$(dirname "$0")" && export PYTHONDONTWRITEBYTECODE=1 || exit 1
for f in $(grep -l -e '--check' skills/*/scripts/*.py); do
  printf '%s: ' "$f"; python3 "$f" --check || exit 1
done
