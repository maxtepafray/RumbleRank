#!/bin/bash
# python-appimage entrypoint: hand every argument to the rumble_rank package.
#
# PYTHONSAFEPATH keeps the working directory off sys.path. Without it, `-m`
# prepends the cwd, so launching this AppImage from a directory that happens to
# hold a rumble_rank/ package (a source checkout, say) silently runs that code
# instead of the bundled build.
export PYTHONSAFEPATH=1
exec "$APPDIR/opt/python{{ python-version }}/bin/python{{ python-version }}" \
  -m rumble_rank "$@"
