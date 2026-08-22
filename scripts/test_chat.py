#!/usr/bin/env python3
"""Tests for the chat watcher. No network: the SSE feed is canned.

    python3 scripts/test_chat.py
"""

from __future__ import annotations

import io
import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rumble_rank.chat import ChatWatcher, _parse_time  # noqa: E402

FAILURES = 0


def ok(name: str, cond: bool, extra: object = None) -> None:
    global FAILURES
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or extra is None else f"  -> {extra!r}"))
    if not cond:
        FAILURES += 1


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def sse(*events: dict) -> bytes:
    out = [b": connected\n\n"]
    for event in events:
        out.append(f"data: {json.dumps(event)}\n\n".encode("utf-8"))
    return b"".join(out)


def message(mid: str, user: str, when: float, text: str = "hi") -> dict:
    return {"id": mid, "time": iso(when), "user_id": user, "text": text, "type": "regular"}


def init(messages: list, users: list | None = None) -> dict:
    return {
        "type": "init",
        "data": {
            "chat": {"id": "443066798"},
            "messages": messages,
            "users": users or [],
            "channels": [],
        },
    }


def batch(messages: list, users: list | None = None) -> dict:
    return {"type": "messages", "data": {"messages": messages, "users": users or []}}


def drain(watcher: ChatWatcher, blob: bytes) -> None:
    """Feed one connection's worth of SSE through the parser."""
    watcher._consume(io.BytesIO(blob))


NOW = 1_700_000_000.0


def watcher(now: float = NOW, window: int = 300) -> ChatWatcher:
    clock = lambda: now  # noqa: E731 - frozen clock keeps the arithmetic checkable
    w = ChatWatcher("443066798", "https://web7.rumble.com/chat/api", window=window, clock=clock)
    return w


# --- parsing ----------------------------------------------------------------

w = watcher()
ok("stream url", w.url == "https://web7.rumble.com/chat/api/chat/443066798/stream", w.url)
ok("api base default", ChatWatcher("1").url.startswith("https://web7.rumble.com/chat/api/chat/1"))
ok("trailing slash trimmed", ChatWatcher("1", "https://web7.rumble.com/chat/api/").url.count("api//") == 0)

EXPECTED = datetime(2026, 8, 22, 19, 57, 49, tzinfo=timezone.utc).timestamp()
ok("iso time parses", _parse_time("2026-08-22T19:57:49+00:00") == EXPECTED)
ok("Z suffix parses", _parse_time("2026-08-22T19:57:49Z") == _parse_time("2026-08-22T19:57:49+00:00"))
ok("junk time is None", _parse_time("not a time") is None)
ok("missing time is None", _parse_time(None) is None)

# --- counting ---------------------------------------------------------------

w = watcher()
drain(
    w,
    sse(
        init(
            [message("1", "alice", NOW - 60), message("2", "bob", NOW - 30)],
            [{"id": "alice", "username": "Alice"}, {"id": "bob", "username": "Bob"}],
        ),
        batch([message("3", "alice", NOW - 10)]),
        batch([message("4", "carol", NOW - 5)]),
    ),
)
st = w.stats(viewers=1000)
ok("distinct chatters, not messages", st["active_chatters"] == 3, st["active_chatters"])
ok("messages counted", st["messages_in_window"] == 4, st["messages_in_window"])
ok("session totals", (st["session_chatters"], st["session_messages"]) == (3, 4), st)
ok("usernames captured", st["known_usernames"] == 2, st["known_usernames"])
# 3 chatters of 1000 watching = 0.3% of the audience talking
ok("engagement percent", st["engagement_percent"] == 0.3, st["engagement_percent"])
ok("no viewers -> no rate", w.stats(viewers=0)["engagement_percent"] is None)
ok("junk viewers -> no rate", w.stats(viewers="many")["engagement_percent"] is None)
ok("last message tracked", st["last_message_at"] == iso(NOW - 5), st["last_message_at"])

# messages/min is over the span actually covered (60s of backlog), not the window
ok("rate uses covered span", st["messages_per_minute"] == 4.0, st["messages_per_minute"])
ok("warming up until the window is covered", st["warming_up"] is True)

# --- window expiry ----------------------------------------------------------

old = watcher()
drain(old, sse(init([message("1", "alice", NOW - 900), message("2", "bob", NOW - 30)])))
st = old.stats()
ok("stale messages leave the window", st["active_chatters"] == 1, st["active_chatters"])
ok("...but stay in the session total", st["session_chatters"] == 2, st["session_chatters"])

# --- reconnect replay -------------------------------------------------------

w = watcher()
backlog = sse(init([message("1", "alice", NOW - 60), message("2", "bob", NOW - 30)]))
drain(w, backlog)
drain(w, backlog)  # a dropped connection replays the same backlog
st = w.stats()
ok("replayed messages are not double counted", st["messages_in_window"] == 2, st["messages_in_window"])
ok("...and chatters stay right", st["active_chatters"] == 2, st["active_chatters"])

# an id-less message cannot be deduped, but must still count once per delivery
w = watcher()
drain(w, sse(batch([{"time": iso(NOW - 5), "user_id": "dave"}])))
ok("message without an id still counts", w.stats()["active_chatters"] == 1)

# --- malformed input --------------------------------------------------------

w = watcher()
drain(
    w,
    b": keepalive\n\n"
    b"event: ping\n\n"
    b"data: {not json\n\n"
    b'data: {"type":"messages","data":null}\n\n'
    b'data: {"type":"messages","data":{"messages":"nope"}}\n\n'
    b'data: {"type":"messages","data":{"messages":[{"text":"no user"}]}}\n\n'
    b'data: []\n\n'
    + sse(batch([message("9", "erin", NOW - 5)])),
)
st = w.stats()
ok("garbage lines are skipped, good ones still land", st["active_chatters"] == 1, st)
ok("no crash on malformed events", st["session_messages"] == 1, st["session_messages"])

# --- an empty chat ----------------------------------------------------------

w = watcher()
drain(w, sse(init([])))
st = w.stats(viewers=500)
ok("empty chat reports zeros", (st["active_chatters"], st["messages_in_window"]) == (0, 0), st)
ok("empty chat rate is zero", st["messages_per_minute"] == 0.0, st["messages_per_minute"])
ok("empty chat engagement is zero", st["engagement_percent"] == 0.0, st["engagement_percent"])

# --- memory ceilings --------------------------------------------------------

w = watcher(window=10_000_000)
drain(w, sse(batch([message(str(i), f"u{i}", NOW - 1) for i in range(6000)])))
ok("seen-id set is capped", len(w._seen) <= 5000, len(w._seen))
ok("all 6000 still counted", w.stats()["messages_in_window"] == 6000, w.stats()["messages_in_window"])

# --- lifecycle --------------------------------------------------------------

attempts = []


def flaky_opener(url: str):
    attempts.append(url)
    if len(attempts) == 1:
        raise OSError("connection reset")
    return io.BytesIO(sse(batch([message("1", "alice", time.time())])))


live = ChatWatcher("1", window=300, opener=flaky_opener)
live.start()
deadline = time.time() + 10
while time.time() < deadline and live.stats()["session_messages"] < 1:
    time.sleep(0.05)
st = live.stats()
live.stop()
ok("reconnects after a dropped connection", len(attempts) >= 2, attempts)
ok("counts messages from the retry", st["session_messages"] == 1, st["session_messages"])
live.join(timeout=5)
ok("thread stops when asked", not live.is_alive())


# stop() must interrupt a read blocked on a quiet chat, not wait for READ_TIMEOUT.


class SlowStream(io.RawIOBase):
    """Blocks like a live connection with nothing to say, until closed."""

    def __init__(self) -> None:
        self.released = threading.Event()

    def __iter__(self):
        self.released.wait(30)
        return iter(())

    def close(self) -> None:
        self.released.set()


slow = SlowStream()
quiet = ChatWatcher("1", opener=lambda url: slow)
quiet.start()
time.sleep(0.3)
started = time.time()
quiet.stop()
quiet.join(timeout=5)
ok("stop() interrupts a blocked read", not quiet.is_alive(), time.time() - started)
ok("...promptly", time.time() - started < 3, time.time() - started)

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
