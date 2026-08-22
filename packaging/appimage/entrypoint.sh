#!/bin/bash
# python-appimage entrypoint: hand every argument to the rumble_rank package.
exec "$APPDIR/opt/python{{ python-version }}/bin/python{{ python-version }}" \
  -m rumble_rank "$@"
