#!/bin/sh
cd "$(dirname "$0")"
if command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
else
  echo "Python 3 is required."
  exit 1
fi
echo "Rumble Rank  http://127.0.0.1:8765"
(command -v xdg-open >/dev/null && xdg-open "http://127.0.0.1:8765/") >/dev/null 2>&1 || true
exec "$PY" api_server.py
