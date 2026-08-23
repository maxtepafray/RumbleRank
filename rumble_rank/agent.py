#!/usr/bin/env python3
"""Which browser this machine says it is, for the requests made on its behalf.

With a page open, Rumble is read by that browser and looks like it. Headless,
the server reads Rumble itself — and a hardcoded user agent starts out a
plausible lie and becomes an implausible one as the string ages past every real
browser. So the first time the UI is loaded, the server keeps the browser's own
`User-Agent` and `Accept-Language` and uses them from then on, including after a
restart with nothing open.

Only a real page load counts: the UI and its assets, from something that calls
itself a browser. curl, scripts and the JSON API do not get a vote, or the first
`curl /api/summary` in a shell would have the server introducing itself to
Rumble as curl.

This never leaves the machine except in requests to Rumble, which is where it
came from.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

#: Used until a browser tells us better.
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
DEFAULT_LANGUAGE = "en-US,en;q=0.9"
#: Long enough to be real, short enough not to be a payload.
MAX_AGENT_LENGTH = 400

_lock = threading.Lock()
_state = {
    "user_agent": DEFAULT_USER_AGENT,
    "accept_language": DEFAULT_LANGUAGE,
    "source": "default",
}
_path: Path | None = None


def looks_like_a_browser(user_agent: object) -> bool:
    """A real browser's UA, not a tool's and not something's idea of a joke."""
    text = str(user_agent or "").strip()
    if not text or len(text) > MAX_AGENT_LENGTH:
        return False
    if "\n" in text or "\r" in text:
        return False
    if not text.startswith("Mozilla/"):
        return False
    lowered = text.lower()
    tools = ("curl", "wget", "python-urllib", "python-requests", "httpie", "postman", "insomnia")
    return not any(tool in lowered for tool in tools)


def load(path: Path | None) -> dict:
    """Remember where to keep this, and read what was kept."""
    global _path
    with _lock:
        _path = Path(path) if path else None
        if _path and _path.exists():
            try:
                stored = json.loads(_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                stored = None
            if isinstance(stored, dict) and looks_like_a_browser(stored.get("user_agent")):
                _state.update(
                    {
                        "user_agent": stored["user_agent"],
                        "accept_language": str(stored.get("accept_language") or DEFAULT_LANGUAGE),
                        "source": "browser",
                    }
                )
        return dict(_state)


def remember(user_agent: object, accept_language: object = None) -> bool:
    """Take a browser's headers as ours. True when something changed."""
    if not looks_like_a_browser(user_agent):
        return False
    text = str(user_agent).strip()
    language = str(accept_language or "").strip()[:120] or DEFAULT_LANGUAGE
    with _lock:
        if _state["user_agent"] == text and _state["accept_language"] == language:
            return False
        _state.update({"user_agent": text, "accept_language": language, "source": "browser"})
        target = _path
        payload = dict(_state)
    if target:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(target)
        except OSError:
            pass  # a read-only home is not a reason to stop recording
    return True


def current() -> dict:
    with _lock:
        return dict(_state)


def headers(accept: str = "text/html,application/json;q=0.9,*/*;q=0.8") -> dict:
    """Request headers for reading Rumble as this machine's browser."""
    with _lock:
        return {
            "User-Agent": _state["user_agent"],
            "Accept": accept,
            "Accept-Language": _state["accept_language"],
        }
