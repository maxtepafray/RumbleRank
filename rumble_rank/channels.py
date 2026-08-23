#!/usr/bin/env python3
"""Channels to keep an eye on, so their streams record themselves.

Watching a channel costs nothing extra: every recording cycle already walks the
whole live catalog, and each card says which channel it belongs to. So a watched
channel is spotted in a walk that was happening anyway — no polling of channel
pages, no request per channel.

The list lives in one small JSON file beside the recordings.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

#: Rumble writes a channel as /c/Name or /user/Name.
CHANNEL_PATH = re.compile(r"^/(c|user)/([A-Za-z0-9_.-]{1,80})$")
MAX_CHANNELS = 50


def normalise(url: object) -> str | None:
    """A channel URL reduced to something two spellings of it agree on.

    Cards carry tracking parameters and mixed case; a URL typed by hand has
    neither. Compared raw, the same channel never matches itself.
    """
    text = str(url or "").strip()
    if not text:
        return None
    if not text.startswith("http"):
        # Either a host someone left the scheme off, or a path off the site.
        bare = text.lstrip("/")
        if bare.lower().startswith(("rumble.com/", "www.rumble.com/")):
            text = f"https://{bare}"
        else:
            text = f"https://rumble.com/{bare}"
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host not in {"rumble.com", "www.rumble.com"}:
        return None
    found = CHANNEL_PATH.match(parts.path.rstrip("/"))
    if not found:
        return None
    return f"https://rumble.com/{found.group(1)}/{found.group(2)}"


def key(url: object) -> str | None:
    """Case-folded, for comparing. Rumble treats channel names case-insensitively."""
    normalised = normalise(url)
    return normalised.lower() if normalised else None


class Channels:
    """The watch list. Every disk failure degrades to memory, as elsewhere."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        for item in loaded if isinstance(loaded, list) else []:
            if not isinstance(item, dict):
                continue
            item_key = key(item.get("url"))
            if item_key:
                self._items[item_key] = {**item, "url": normalise(item.get("url"))}

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(list(self._items.values()), ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            tmp.replace(self.path)
        except OSError:
            pass

    def add(self, url: object, name: object = None) -> dict | None:
        item_key = key(url)
        if not item_key:
            return None
        with self._lock:
            if item_key not in self._items and len(self._items) >= MAX_CHANNELS:
                return None
            entry = self._items.get(item_key) or {
                "url": normalise(url),
                "added_at": round(time.time(), 1),
            }
            if name:
                entry["name"] = str(name)
            self._items[item_key] = entry
            self._save()
            return dict(entry)

    def remove(self, url: object) -> bool:
        item_key = key(url)
        with self._lock:
            if not item_key or item_key not in self._items:
                return False
            del self._items[item_key]
            self._save()
            return True

    def all(self) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self._items.values()]

    def seen(self, url: object, video_id: object, title: object = None, name: object = None) -> None:
        """Note that this channel was live, and with what."""
        item_key = key(url)
        with self._lock:
            entry = self._items.get(item_key)
            if not entry:
                return
            entry["last_live_at"] = round(time.time(), 1)
            entry["last_video_id"] = str(video_id)
            if title:
                entry["last_title"] = str(title)
            # A channel added by URL has no name until it is seen streaming.
            if name and not entry.get("name"):
                entry["name"] = str(name)
            self._save()

    def live_now(self, cards: list[dict]) -> list[dict]:
        """Which watched channels appear in this walk, and with which stream."""
        with self._lock:
            watching = dict(self._items)
        if not watching:
            return []
        found = []
        for card in cards or []:
            card_key = key(card.get("channel_url"))
            if card_key and card_key in watching:
                found.append({**watching[card_key], "card": card})
        return found
