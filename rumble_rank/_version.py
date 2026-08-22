"""Where the running code actually came from.

`__version__` is the release number a human maintains. It cannot tell you which
commit an AppImage was cut from, or whether the tree was dirty at the time —
which is exactly what you want to know when a bug report arrives for a build
that is "0.9.1" but three commits past the tag.

So the build string is resolved in three steps, most authoritative first:

1. ``rumble_rank/_build.py`` — stamped by the build scripts at package time.
   Packaged builds carry no ``.git``, so this is the only record they have.
2. ``git describe`` — a source checkout describes itself, live, so a dev run
   always reports the commit in front of it (and marks a dirty tree).
3. ``__version__`` alone, when there is neither.

Nothing here raises: a missing git, a shallow clone with no tags, or a
read-only filesystem all fall through to the next step.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from rumble_rank import __version__

#: Release tags, both spellings the repo has used — v0.8 and 0.9. Matching
#: both keeps describe anchored to the newest release rather than skipping
#: back to whichever tag happens to fit one pattern.
TAG_GLOBS = ("v[0-9]*", "[0-9]*")
GIT_TIMEOUT = 3

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _from_stamp() -> dict | None:
    try:
        from rumble_rank import _build  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - absent in a source checkout, by design
        return None
    build = getattr(_build, "BUILD", None)
    if not build:
        return None
    return {
        "build": str(build),
        "commit": getattr(_build, "COMMIT", None),
        "built_at": getattr(_build, "BUILT_AT", None),
        "source": "build",
    }


def _git(*args: str) -> str | None:
    if not (_REPO_ROOT / ".git").exists():
        return None
    try:
        out = subprocess.run(
            ("git", *args),
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    value = out.stdout.strip()
    return value or None


def describe() -> str | None:
    """``git describe`` for a source checkout, else None.

    ``--always`` keeps this useful in a clone with no tags: a bare short hash
    still identifies the commit.
    """
    match = [arg for glob in TAG_GLOBS for arg in ("--match", glob)]
    return _git("describe", "--tags", "--always", "--dirty", *match)


def commit() -> str | None:
    return _git("rev-parse", "--short", "HEAD")


def version_info() -> dict:
    """Everything known about this build, for /api/version and the footer."""
    info = {
        "version": __version__,
        "build": __version__,
        "commit": None,
        "built_at": None,
        "source": "static",
    }
    stamp = _from_stamp()
    if stamp:
        info.update(stamp)
        return info
    described = describe()
    if described:
        info.update({"build": described, "commit": commit(), "source": "git"})
    return info


def build_version() -> str:
    """The most specific version string available, e.g. v0.9.1-3-gabc1234."""
    return version_info()["build"]


def stamp_text(build: str, commit_sha: str | None, built_at: str) -> str:
    """The contents of _build.py, written by the build scripts."""
    return (
        '"""Stamped at build time by scripts/build-*.sh. Not checked in."""\n\n'
        f"BUILD = {build!r}\n"
        f"COMMIT = {commit_sha!r}\n"
        f"BUILT_AT = {built_at!r}\n"
    )
