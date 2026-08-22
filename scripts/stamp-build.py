#!/usr/bin/env python3
"""Write (or remove) rumble_rank/_build.py, the build-time version stamp.

Used by the build scripts, which need the stamp present while the wheel or the
staged tree is assembled and gone again afterwards:

    python3 scripts/stamp-build.py write   # stamp, then print the build string
    python3 scripts/stamp-build.py clean   # remove the stamp

It also refuses to build a tree whose three hand-maintained version strings
have drifted apart — __init__.py, web/app.js and web/manifest.json — because
that mismatch is invisible until someone reports the wrong version.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from rumble_rank import __version__  # noqa: E402
from rumble_rank._version import commit, describe, stamp_text  # noqa: E402

STAMP = ROOT / "rumble_rank" / "_build.py"


def check_versions() -> None:
    """The three places a version is written must agree."""
    app_js = (ROOT / "rumble_rank" / "web" / "app.js").read_text(encoding="utf-8")
    found = re.search(r'const VERSION = "([^"]+)"', app_js)
    js_version = found.group(1) if found else None
    manifest = json.loads((ROOT / "rumble_rank" / "web" / "manifest.json").read_text())
    mf_version = manifest.get("version")

    problems = []
    if js_version != __version__:
        problems.append(f"web/app.js says {js_version!r}")
    if mf_version != __version__:
        problems.append(f"web/manifest.json says {mf_version!r}")
    if problems:
        raise SystemExit(
            f"version mismatch: rumble_rank/__init__.py says {__version__!r}, but "
            + ", ".join(problems)
        )


def write() -> str:
    check_versions()
    build = describe() or __version__
    STAMP.write_text(
        stamp_text(build, commit(), datetime.now(timezone.utc).isoformat(timespec="seconds")),
        encoding="utf-8",
    )
    return build


def clean() -> None:
    STAMP.unlink(missing_ok=True)


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "write"
    if action == "write":
        print(write())
    elif action == "clean":
        clean()
    elif action == "check":
        check_versions()
        print(f"versions agree: {__version__}")
    else:
        raise SystemExit(f"unknown action {action!r} (write|clean|check)")
