#!/usr/bin/env bash
# Build a self-contained Rumble Rank AppImage.
#
# Bundles a manylinux CPython via python-appimage, so the result runs on any
# glibc 2.17+ x86_64 Linux without Python installed.
#
#   scripts/build-appimage.sh              # default Python, x86_64
#   PYTHON_VERSION=3.11 scripts/build-appimage.sh
#
# Output: dist/Rumble_Rank-<version>-x86_64.AppImage

set -euo pipefail

PYTHON_VERSION="${PYTHON_VERSION:-3.12}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="$REPO_ROOT/dist"
BUILD="$REPO_ROOT/build/appimage"

cd "$REPO_ROOT"

VERSION="$(python3 -c 'import re,pathlib; print(re.search(r"__version__ = \"([^\"]+)\"", pathlib.Path("rumble_rank/__init__.py").read_text()).group(1))')"
echo "==> Rumble Rank $VERSION (Python $PYTHON_VERSION)"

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

command -v python3 >/dev/null || { echo "python3 is required." >&2; exit 1; }

# --- isolated build venv -----------------------------------------------------
VENV="$BUILD/venv"
rm -rf "$BUILD"
mkdir -p "$BUILD" "$DIST"
python3 -m venv "$VENV"
"$VENV/bin/pip" install --quiet --upgrade pip build python-appimage

# --- wheel -------------------------------------------------------------------
echo "==> Building wheel"
"$VENV/bin/python" -m build --wheel --outdir "$BUILD/wheel" >/dev/null
WHEEL="$(ls "$BUILD"/wheel/*.whl | head -n1)"
echo "    $(basename "$WHEEL")"

# --- staged recipe -----------------------------------------------------------
# python-appimage expects a directory holding requirements.txt, entrypoint.sh,
# <name>.desktop and <name>.png. We stage it so requirements.txt can name the
# freshly built wheel by absolute path.
RECIPE="$BUILD/recipe"
mkdir -p "$RECIPE"
cp packaging/appimage/entrypoint.sh "$RECIPE/"
cp packaging/appimage/rumble-rank.desktop "$RECIPE/"
cp rumble_rank/web/icons/icon-256.png "$RECIPE/rumble-rank.png"
echo "$WHEEL" > "$RECIPE/requirements.txt"

# --- AppDir -----------------------------------------------------------------
# python-appimage names its own output from the desktop file's `Name=`, which
# contains a space and breaks its packaging step. Build an AppDir instead and
# run appimagetool ourselves, so the menu entry stays "Rumble Rank" while the
# file gets a sane name.
echo "==> Building AppDir"
(cd "$BUILD" && "$VENV/bin/python-appimage" build app --no-packaging -p "$PYTHON_VERSION" "$RECIPE")

APPDIR="$(find "$BUILD" -maxdepth 1 -type d -name '*-x86_64' | head -n1)"
[ -n "$APPDIR" ] || { echo "AppDir was not produced." >&2; exit 1; }

# --- package -----------------------------------------------------------------
# python-appimage caches an extracted appimagetool; reuse it so the build needs
# no FUSE and no second download.
APPIMAGETOOL="$(find "$HOME/.cache/python-appimage/bin" -name appimagetool -type f 2>/dev/null | head -n1)"
if [ -z "$APPIMAGETOOL" ]; then
  echo "==> Fetching appimagetool"
  TOOL_DIR="$BUILD/appimagetool"
  mkdir -p "$TOOL_DIR"
  wget -qO "$TOOL_DIR/appimagetool" \
    "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
  chmod +x "$TOOL_DIR/appimagetool"
  (cd "$TOOL_DIR" && ./appimagetool --appimage-extract >/dev/null)
  APPIMAGETOOL="$TOOL_DIR/squashfs-root/usr/bin/appimagetool"
fi

FINAL="$DIST/Rumble_Rank-${SUFFIX}-x86_64.AppImage"
echo "==> Packaging AppImage"
ARCH=x86_64 "$APPIMAGETOOL" --no-appstream "$APPDIR" "$FINAL" 2>&1 | grep -vi "^$" | tail -5
chmod +x "$FINAL"

echo
echo "==> $FINAL"
echo "    $(du -h "$FINAL" | cut -f1)"
echo "    run it:  $FINAL"
