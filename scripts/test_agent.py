#!/usr/bin/env python3
"""Tests for remembering which browser this machine is.

    python3 scripts/test_agent.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rumble_rank import agent as A  # noqa: E402

FAILURES = 0


def ok(name: str, cond: bool, extra: object = None) -> None:
    global FAILURES
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or extra is None else f"  -> {extra!r}"))
    if not cond:
        FAILURES += 1


CHROME = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/141.0.0.0 Safari/537.36")
FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0"

# --- who counts as a browser --------------------------------------------------

ok("chrome counts", A.looks_like_a_browser(CHROME))
ok("firefox counts", A.looks_like_a_browser(FIREFOX))
ok("curl does not", A.looks_like_a_browser("curl/8.5.0") is False)
ok("wget does not", A.looks_like_a_browser("Wget/1.21") is False)
ok("urllib does not", A.looks_like_a_browser("Python-urllib/3.12") is False)
ok("a fake curl in a browser string does not",
   A.looks_like_a_browser("Mozilla/5.0 curl/8.5.0") is False)
ok("nothing does not", A.looks_like_a_browser("") is False and A.looks_like_a_browser(None) is False)
ok("a header injection does not", A.looks_like_a_browser("Mozilla/5.0\r\nX-Evil: 1") is False)
ok("an absurdly long one does not", A.looks_like_a_browser("Mozilla/5.0 " + "x" * 500) is False)

# --- remembering ---------------------------------------------------------------

TMP = Path(tempfile.mkdtemp(prefix="rr-agent-"))
path = TMP / "agent.json"
A.load(path)
ok("starts as the built-in", A.current()["source"] == "default")
ok("...and headers use it", A.headers()["User-Agent"] == A.DEFAULT_USER_AGENT)

ok("a browser is taken", A.remember(CHROME, "en-GB,en;q=0.8") is True)
ok("...and used", A.headers()["User-Agent"] == CHROME)
ok("...with its language", A.headers()["Accept-Language"] == "en-GB,en;q=0.8")
ok("...and marked as such", A.current()["source"] == "browser")
ok("the same browser again is not a change", A.remember(CHROME, "en-GB,en;q=0.8") is False)
ok("a different browser is", A.remember(FIREFOX) is True)
ok("curl is refused", A.remember("curl/8.5.0") is False)
ok("...and changes nothing", A.headers()["User-Agent"] == FIREFOX)

ok("it was written down", path.exists())
stored = json.loads(path.read_text())
ok("...as what the browser said", stored["user_agent"] == FIREFOX, stored)

# --- across a restart ------------------------------------------------------------

A._state.update({"user_agent": A.DEFAULT_USER_AGENT, "accept_language": A.DEFAULT_LANGUAGE, "source": "default"})
A.load(path)
ok("a restart reads it back", A.headers()["User-Agent"] == FIREFOX)
ok("...and knows it came from a browser", A.current()["source"] == "browser")

junk = TMP / "junk.json"
junk.write_text("{not json")
A._state.update({"user_agent": A.DEFAULT_USER_AGENT, "source": "default"})
A.load(junk)
ok("a corrupt file falls back to the default", A.headers()["User-Agent"] == A.DEFAULT_USER_AGENT)
A.load(None)
ok("no path at all is fine", A.headers()["User-Agent"] == A.DEFAULT_USER_AGENT)
ok("...and remembering without one does not throw", A.remember(CHROME) is True)

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
