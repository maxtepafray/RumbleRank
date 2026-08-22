#!/bin/sh
# Run Rumble Rank from a source checkout, no install required.
# For a packaged build, see scripts/build-appimage.sh.
set -e
cd "$(dirname "$0")/.."

if command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
else
  echo "Python 3.9 or newer is required." >&2
  exit 1
fi

exec "$PY" -m rumble_rank "$@"
