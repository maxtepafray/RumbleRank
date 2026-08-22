#!/usr/bin/env bash
# Build a self-contained Rumble Rank package for Windows — from Linux.
#
# Uses the official python.org Windows embeddable distribution, so the result
# runs on Windows 10/11 x64 with no Python installed, no admin rights, and no
# compilation. Because nothing is compiled, this cross-builds happily.
#
#   scripts/build-windows.sh
#   PYTHON_VERSION=3.12.8 scripts/build-windows.sh
#
# Output: dist/RumbleRank-<version>-win64.zip

set -euo pipefail

PYTHON_VERSION="${PYTHON_VERSION:-3.12.8}"
# SHA256 of the pinned embeddable package. Only checked when PYTHON_VERSION is
# the pinned default — a supply-chain guard on a download we do not control.
PINNED_VERSION="3.12.8"
PINNED_SHA256="8d3f33be9eb810f23c102f08475af2854e50484b8e4e06275e937be61ce3d2fb"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="$REPO_ROOT/dist"
BUILD="$REPO_ROOT/build/windows"
CACHE="$REPO_ROOT/build/cache"

cd "$REPO_ROOT"

VERSION="$(python3 -c 'import re,pathlib; print(re.search(r"__version__ = \"([^\"]+)\"", pathlib.Path("rumble_rank/__init__.py").read_text()).group(1))')"
echo "==> Rumble Rank $VERSION for Windows x64 (embedded Python $PYTHON_VERSION)"

# --- build stamp -------------------------------------------------------------
# git describe goes into the package as rumble_rank/_build.py, so the artifact
# can say which commit it came from; a packaged build has no .git to ask.
# Removed again on exit, however this script ends — it must not linger in the
# working tree and get committed.
cleanup_stamp() { python3 "$REPO_ROOT/scripts/stamp-build.py" clean; }
trap cleanup_stamp EXIT
BUILD_ID="$(python3 "$REPO_ROOT/scripts/stamp-build.py" write)"
# An artifact built off an exact release tag keeps the clean name; anything else
# carries the describe string so two dev builds can never be confused.
SUFFIX="$VERSION"
if [ "$BUILD_ID" != "v$VERSION" ] && [ "$BUILD_ID" != "$VERSION" ]; then
  SUFFIX="$BUILD_ID"
fi
echo "==> Build $BUILD_ID"

command -v unzip >/dev/null || { echo "unzip is required." >&2; exit 1; }
command -v zip   >/dev/null || { echo "zip is required." >&2; exit 1; }

# --- fetch the embeddable interpreter ----------------------------------------
EMBED_ZIP="$CACHE/python-${PYTHON_VERSION}-embed-amd64.zip"
mkdir -p "$CACHE"
if [ ! -f "$EMBED_ZIP" ]; then
  URL="https://www.python.org/ftp/python/${PYTHON_VERSION}/python-${PYTHON_VERSION}-embed-amd64.zip"
  echo "==> Downloading $URL"
  wget -q --show-progress -O "$EMBED_ZIP.part" "$URL"
  mv "$EMBED_ZIP.part" "$EMBED_ZIP"
fi

if [ "$PYTHON_VERSION" = "$PINNED_VERSION" ]; then
  echo "==> Verifying checksum"
  echo "$PINNED_SHA256  $EMBED_ZIP" | sha256sum --check --status \
    || { echo "Checksum mismatch for $EMBED_ZIP — refusing to build." >&2; exit 1; }
else
  echo "!!  PYTHON_VERSION is not the pinned $PINNED_VERSION; skipping checksum verification."
fi

# --- lay out the package -----------------------------------------------------
STAGE="$BUILD/RumbleRank-${SUFFIX}-win64"
rm -rf "$BUILD"
mkdir -p "$STAGE/python" "$DIST"

echo "==> Unpacking interpreter"
unzip -q "$EMBED_ZIP" -d "$STAGE/python"

# The embeddable ._pth is the entire sys.path. It already lists "." (the python
# directory); add ".." so the rumble_rank package one level up is importable
# without touching PYTHONPATH at runtime.
PTH="$(find "$STAGE/python" -maxdepth 1 -name 'python*._pth' | head -n1)"
[ -n "$PTH" ] || { echo "No ._pth in the embeddable package." >&2; exit 1; }
printf '..\n' >> "$PTH"

echo "==> Copying application"
cp -r rumble_rank "$STAGE/rumble_rank"
find "$STAGE/rumble_rank" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$STAGE/rumble_rank" -name '*.py[co]' -delete
cp LICENSE "$STAGE/LICENSE.txt"

# --- launcher ----------------------------------------------------------------
# CRLF line endings so Notepad and cmd.exe both behave.
cat > "$STAGE/Rumble Rank.bat" <<'BATEOF'
@echo off
title Rumble Rank
cd /d "%~dp0"
set PYTHONSAFEPATH=1
python\python.exe -m rumble_rank %*
if errorlevel 1 (
  echo.
  echo Rumble Rank exited with an error.
  pause
)
BATEOF
sed -i 's/$/\r/' "$STAGE/Rumble Rank.bat"

cat > "$STAGE/README.txt" <<TXTEOF
Rumble Rank $VERSION ($BUILD_ID)
====================

Double-click "Rumble Rank.bat".

Your browser opens at http://127.0.0.1:8765 — paste a Rumble livestream URL
and click "Rank it". Leave the black console window open while you use it;
closing it stops the app.

Python is bundled in the python\\ folder. You do not need to install anything.

Command line options:
  "Rumble Rank.bat" --port 9000     use a different port
  "Rumble Rank.bat" --no-browser    do not open a browser tab
  "Rumble Rank.bat" --help          all options

Source and issues: https://github.com/maxtepafray/RumbleRank
Licensed MIT, see LICENSE.txt. Not affiliated with Rumble.
TXTEOF
sed -i 's/$/\r/' "$STAGE/README.txt"

# --- zip ---------------------------------------------------------------------
FINAL="$DIST/RumbleRank-${SUFFIX}-win64.zip"
rm -f "$FINAL"
echo "==> Zipping"
(cd "$BUILD" && zip -qr "$FINAL" "RumbleRank-${SUFFIX}-win64")

echo
echo "==> $FINAL"
echo "    $(du -h "$FINAL" | cut -f1)"
