#!/usr/bin/env python3
"""Live chat activity for the stream being tracked.

Rumble serves each stream's chat as Server-Sent Events at
``{api_base}/chat/{chat_id}/stream`` — an ``init`` event carrying a backlog of
recent messages plus their authors, then one ``messages`` event per new message.
No key or login is needed, but the endpoint rejects any browser Origin that is
not rumble.com, so the connection has to be held here rather than in the page.

One watcher runs at a time, for the stream the UI last ranked. It keeps a rolling
window of (timestamp, user) pairs and reports how many distinct people are
actually talking — a number the viewer count cannot tell you.
"""

from __future__ import annotations

import json
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone

#: Every stream page seen so far points at web7; parsed from the page anyway.
DEFAULT_CHAT_API = "https://web7.rumble.com/chat/api"
#: "Active" means: posted at least once this many seconds ago or less.
WINDOW_SECONDS = 300
#: Ceilings so a busy chat left running overnight cannot grow without bound.
MAX_WINDOW_EVENTS = 20_000
MAX_SEEN_IDS = 5_000
MAX_SESSION_CHATTERS = 100_000
#: A quiet chat sends nothing for minutes; only treat silence as death after this.
READ_TIMEOUT = 90
RECONNECT_MIN = 2.0
RECONNECT_MAX = 60.0

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_SSL = ssl.create_default_context()


def _parse_time(value: object) -> float | None:
    """Epoch seconds from a chat message's ISO-8601 ``time`` field."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def _iso(epoch: float | None) -> str | None:
    if not epoch:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def _open_stream(url: str):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/event-stream",
            "Cache-Control": "no-cache",
        },
    )
    return urllib.request.urlopen(req, timeout=READ_TIMEOUT, context=_SSL)


class ChatWatcher(threading.Thread):
    """Holds one chat connection and counts who is talking.

    `opener` exists for tests: it takes the stream URL and returns a file-like
    of SSE bytes, so the parsing and the arithmetic can be exercised without
    touching the network.
    """

    def __init__(
        self,
        chat_id: str,
        api_base: str | None = None,
        *,
        window: int = WINDOW_SECONDS,
        opener=None,
        clock=time.time,
    ) -> None:
        super().__init__(daemon=True, name=f"chat-{chat_id}")
        self.chat_id = str(chat_id)
        self.api_base = (api_base or DEFAULT_CHAT_API).rstrip("/")
        self.window = window
        self._opener = opener or _open_stream
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._events: deque[tuple[float, str]] = deque()
        self._seen_ids: deque[str] = deque()
        self._seen: set[str] = set()
        self._session_chatters: set[str] = set()
        self._session_messages = 0
        self._names: dict[str, str] = {}
        self._started_at = clock()
        self._connected = False
        self._last_message_at: float | None = None
        self._error: str | None = None
        self._stream = None

    @property
    def url(self) -> str:
        return f"{self.api_base}/chat/{self.chat_id}/stream"

    def stop(self) -> None:
        """Ask the watcher to finish. Closes the live response as well: a read
        blocked on a quiet chat would otherwise hold the connection open until
        READ_TIMEOUT, long after the UI moved to another stream."""
        self._stop.set()
        with self._lock:
            stream = self._stream
            self._stream = None
        if stream is not None:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ read

    def run(self) -> None:
        delay = RECONNECT_MIN
        while not self._stop.is_set():
            try:
                stream = self._opener(self.url)
            except urllib.error.HTTPError as exc:
                # 403/404 here means chat is off or restricted for this stream;
                # keep retrying slowly rather than dying, the stream may open it.
                self._fail(f"HTTP {exc.code}")
                delay = self._sleep(delay)
                continue
            except Exception as exc:  # noqa: BLE001 - any transport failure retries
                self._fail(str(exc) or exc.__class__.__name__)
                delay = self._sleep(delay)
                continue
            with self._lock:
                self._connected = True
                self._error = None
                self._stream = stream
            delay = RECONNECT_MIN
            try:
                self._consume(stream)
            except Exception as exc:  # noqa: BLE001 - a dropped read reconnects
                self._fail(str(exc) or exc.__class__.__name__)
            finally:
                with self._lock:
                    self._connected = False
                    self._stream = None
                try:
                    stream.close()
                except Exception:  # noqa: BLE001
                    pass
            if not self._stop.is_set():
                delay = self._sleep(delay)

    def _sleep(self, delay: float) -> float:
        self._stop.wait(delay)
        return min(RECONNECT_MAX, delay * 2)

    def _fail(self, message: str) -> None:
        with self._lock:
            self._connected = False
            self._error = message

    def _consume(self, stream) -> None:
        for raw in stream:
            if self._stop.is_set():
                return
            line = raw.decode("utf-8", "replace").strip()
            if not line or line.startswith(":"):
                continue  # keepalive comment
            if not line.startswith("data:"):
                continue  # id:/event: lines carry nothing we need
            try:
                event = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            self._ingest(event)

    # ----------------------------------------------------------------- count

    def _ingest(self, event: object) -> None:
        if not isinstance(event, dict):
            return
        data = event.get("data")
        if not isinstance(data, dict):
            return
        for user in data.get("users") or []:
            if isinstance(user, dict) and user.get("id"):
                name = user.get("username")
                if name:
                    self._names[str(user["id"])] = str(name)
        messages = data.get("messages")
        if not isinstance(messages, list):
            return
        for message in messages:
            if isinstance(message, dict):
                self._record(message)

    def _record(self, message: dict) -> None:
        user_id = message.get("user_id")
        if user_id is None:
            return
        user_id = str(user_id)
        # A reconnect replays the backlog; message ids keep it from double-counting.
        msg_id = message.get("id")
        msg_id = str(msg_id) if msg_id is not None else None
        when = _parse_time(message.get("time")) or self._clock()
        with self._lock:
            if msg_id is not None:
                if msg_id in self._seen:
                    return
                self._seen.add(msg_id)
                self._seen_ids.append(msg_id)
                while len(self._seen_ids) > MAX_SEEN_IDS:
                    self._seen.discard(self._seen_ids.popleft())
            self._events.append((when, user_id))
            while len(self._events) > MAX_WINDOW_EVENTS:
                self._events.popleft()
            self._session_messages += 1
            if len(self._session_chatters) < MAX_SESSION_CHATTERS:
                self._session_chatters.add(user_id)
            if self._last_message_at is None or when > self._last_message_at:
                self._last_message_at = when

    def _trim(self, now: float) -> None:
        cutoff = now - self.window
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()

    def stats(self, viewers: object = None) -> dict:
        """A snapshot of chat activity. `viewers` enables the per-1k rate."""
        now = self._clock()
        with self._lock:
            self._trim(now)
            events = list(self._events)
            connected = self._connected
            error = self._error
            started_at = self._started_at
            last_message_at = self._last_message_at
            session_messages = self._session_messages
            session_chatters = len(self._session_chatters)
            names = len(self._names)

        chatters = {user for _, user in events}
        # How much of the window we can actually speak for: how long we have been
        # listening, extended by however far back the replayed backlog reaches.
        covered = now - started_at
        if events:
            covered = max(covered, now - events[0][0])
        span = max(min(self.window, covered), 30.0)
        per_minute = round(len(events) * 60.0 / span, 2)

        active = len(chatters)
        # Chat engagement: what share of the audience is actually talking.
        # None rather than 0 when the viewer count is unknown — no viewers to
        # divide by is a different thing from nobody talking.
        engagement = None
        try:
            count = int(viewers)
        except (TypeError, ValueError):
            count = 0
        if count > 0:
            engagement = round(active * 100.0 / count, 2)

        return {
            "chat_id": self.chat_id,
            "connected": connected,
            "error": error,
            "window_seconds": self.window,
            "active_chatters": active,
            "messages_in_window": len(events),
            "messages_per_minute": per_minute,
            "engagement_percent": engagement,
            "session_chatters": session_chatters,
            "session_messages": session_messages,
            "known_usernames": names,
            "tracking_since": _iso(started_at),
            "tracked_seconds": round(now - started_at, 1),
            # True until the window is genuinely covered, so a reader knows the
            # rolling figures are still filling in.
            "warming_up": covered < self.window,
            "last_message_at": _iso(last_message_at),
        }
