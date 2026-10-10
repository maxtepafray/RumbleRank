#!/usr/bin/env python3
"""Tests for the stream history store and sampler. No network, no home dir.

    python3 scripts/test_history.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rumble_rank import history as H  # noqa: E402

FAILURES = 0


def ok(name: str, cond: bool, extra: object = None) -> None:
    global FAILURES
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or extra is None else f"  -> {extra!r}"))
    if not cond:
        FAILURES += 1


# Real wall-clock, because retention prunes anything older than MAX_AGE.
NOW = time.time()
ANCIENT = 1_700_000_000.0
TMP = Path(tempfile.mkdtemp(prefix="rr-history-"))


def store(name: str, **kw) -> H.HistoryStore:
    return H.HistoryStore(TMP / name, **kw)


# --- recording --------------------------------------------------------------

s = store("record")
s.record(443, {"t": NOW, "v": 100, "r": 5, "n": 900})
s.record(443, {"t": NOW + 30, "v": 120})
points = s.series(443)
ok("records what it is given", len(points) == 2, points)
ok("keeps sparse rank points sparse", "r" in points[0] and "r" not in points[1], points)
ok("drops absent values instead of storing null", set(points[1]) == {"t", "v"}, points[1])
ok("nothing measured is not recorded", s.record(443, {"t": NOW + 60}) is None)
ok("a blank id is refused", s.record("", {"v": 1}) is None)
ok("category ranks ride along", s.record(443, {"v": 1, "cr": {"gaming": 3}})["cr"] == {"gaming": 3})
# The stream's start time rides along too, so a timeline reloaded from disk can
# still say how far into the run a point is.
ok("stream start is recorded", s.record(443, {"v": 2, "s": 1787422116})["s"] == 1787422116)

# --- persistence ------------------------------------------------------------

# Four of the five record() calls above stored something; the bare timestamp
# did not.
again = H.HistoryStore(TMP / "record")
ok("a new store reads the file back", len(again.series(443)) == 4, again.series(443))
raw = (TMP / "record" / "443.jsonl").read_text().strip().splitlines()
ok("one json object per line", len(raw) == 4 and json.loads(raw[0])["v"] == 100)
ok("streams are listable", "443" in again.streams(), again.streams())

# --- separate streams -------------------------------------------------------

s = store("many")
s.record(1, {"v": 10})
s.record(2, {"v": 20})
ok("streams do not mix", [p["v"] for p in s.series(1)] == [10], s.series(1))
ok("...either way", [p["v"] for p in s.series(2)] == [20], s.series(2))
ok("an unknown stream is empty, not an error", s.series(999) == [])

# --- retention --------------------------------------------------------------

old = store("old")
old.record(7, {"t": ANCIENT, "v": 1})  # years past MAX_AGE
old.record(7, {"t": NOW, "v": 2})
reloaded = H.HistoryStore(TMP / "old")
kept = reloaded.series(7)
ok("points past MAX_AGE are pruned on load", [p["v"] for p in kept] == [2], kept)
ok("...and the file is rewritten", len((TMP / "old" / "7.jsonl").read_text().strip().splitlines()) == 1)

capped = store("capped")
for i in range(H.MAX_POINTS + 50):
    capped.record(8, {"t": NOW + i, "v": i})
ok("memory is capped at MAX_POINTS", len(capped.series(8)) == H.MAX_POINTS, len(capped.series(8)))
ok("...keeping the newest", capped.series(8)[-1]["v"] == H.MAX_POINTS + 49)

# Points do not always arrive in time order: a rank is stamped when its catalog
# walk finished, while the 30s sampler keeps writing throughout it.
jumbled = store("jumbled")
jumbled.record(20, {"t": NOW + 60, "v": 3})
jumbled.record(20, {"t": NOW, "v": 1, "r": 5})
jumbled.record(20, {"t": NOW + 30, "v": 2})
ok("a series comes back in time order", [p["v"] for p in jumbled.series(20)] == [1, 2, 3],
   [p["v"] for p in jumbled.series(20)])
ok("...however they arrived", [p["t"] for p in jumbled.series(20)] == sorted(p["t"] for p in jumbled.series(20)))

# --- since / limit ----------------------------------------------------------

# Whole seconds: stored timestamps round to 0.1s, so a `since` taken from an
# unrounded float can land either side of a point by a few milliseconds.
BASE = float(int(NOW))
s = store("window")
for i in range(100):
    s.record(9, {"t": BASE + i, "v": i})
ok("since= trims the front", len(s.series(9, since=BASE + 90)) == 10, len(s.series(9, since=BASE + 90)))
ok("limit thins", len(s.series(9, limit=10)) <= 10, len(s.series(9, limit=10)))

# --- thinning keeps the rank points -----------------------------------------

points = [{"t": NOW + i, "v": i} for i in range(200)]
points[50]["r"] = 3
points[150]["r"] = 4
thin = H.thin(points, 20)
ok("thinning respects the budget", len(thin) <= 20, len(thin))
ok("thinning keeps every rank point", sum(1 for p in thin if "r" in p) == 2, thin)
ok("thinning keeps the ends", thin[0]["t"] == points[0]["t"] and thin[-1]["t"] == points[-1]["t"])
ok("a short series is untouched", H.thin(points[:5], 20) == points[:5])

# --- degrading ---------------------------------------------------------------

mem = store("mem", persist=False)
mem.record(11, {"v": 5})
ok("persist=False still serves from memory", [p["v"] for p in mem.series(11)] == [5])
ok("...and writes nothing", not (TMP / "mem").exists())

junk = TMP / "junk"
junk.mkdir()
(junk / "12.jsonl").write_text('{"t":1,"v":1}\n{ this is not json\n\n{"t":' + str(NOW) + ',"v":2}\n')
recovered = H.HistoryStore(junk)
ok("a torn line is skipped, good ones survive", [p["v"] for p in recovered.series(12)] == [2],
   recovered.series(12))

# --- watching_now parsing ----------------------------------------------------

ok("viewers parsed", H.watching_now(1, lambda url: {"data": {"num_watching_now": 42}}) == 42)
ok("legacy key parsed", H.watching_now(1, lambda url: {"data": {"viewer_count": 7}}) == 7)
ok("empty payload -> None", H.watching_now(1, lambda url: {}) is None)
ok("junk payload -> None", H.watching_now(1, lambda url: {"data": {"num_watching_now": "lots"}}) is None)


def boom(url: str):
    raise OSError("network down")


ok("a failed fetch -> None, not a crash", H.watching_now(1, boom) is None)

# --- sampler ------------------------------------------------------------------

s = store("sampler")
chat = {"connected": True, "active_chatters": 12, "engagement_percent": 1.5, "messages_per_minute": 9.0}
sampler = H.Sampler(s, every=1, chat_stats=lambda video_id, viewers=None: chat, opener=lambda url: {"data": {"num_watching_now": 300}})
ok("idle sampler records nothing", sampler.sample_once() is None)
sampler.track(55)
point = sampler.sample_once()
ok("sampler records viewers", point and point["v"] == 300, point)
ok("...and chat alongside", point.get("c") == 12 and point.get("e") == 1.5, point)
ok("...but never rank", "r" not in point, point)
sampler.track(None)
ok("untracking stops it recording", sampler.sample_once() is None)


def angry_chat(video_id, viewers=None):
    raise RuntimeError("chat exploded")


sampler.track(56)
sampler._chat_stats = angry_chat
point = sampler.sample_once()
ok("a broken chat read still leaves a viewer point", point and point["v"] == 300, point)

# A watcher still connecting reports zeros; they must not reach the timeline.
sampler.track(59)
sampler._chat_stats = lambda video_id, viewers=None: {"connected": False, "active_chatters": 0, "engagement_percent": 0.0}
point = sampler.sample_once()
ok("an unconnected chat watcher contributes nothing", point and "c" not in point, point)

sampler.track(57)
sampler._chat_stats = lambda video_id, viewers=None: chat
sampler._opener = boom
point = sampler.sample_once()
ok("chat alone is still worth a point", point and "v" not in point and point["c"] == 12, point)

asked = []
withViewers = H.Sampler(
    s,
    every=1,
    chat_stats=lambda video_id, viewers=None: (asked.append(viewers) or chat),
    opener=lambda url: {"data": {"num_watching_now": 250}},
)
withViewers.track(77)
withViewers.sample_once()
ok("chat is asked with the viewer count just fetched", asked == [250], asked)

many = H.Sampler(
    s,
    every=1,
    streams=lambda: [81, 82, 83],
    chat_stats=lambda video_id, viewers=None: chat,
    opener=lambda url: {"data": {"num_watching_now": 9}},
)
many.sample_once()
ok("every recorded stream is sampled, not just one",
   all(len(s.series(i)) == 1 for i in (81, 82, 83)),
   [len(s.series(i)) for i in (81, 82, 83)])
ok("...and a stream list beats a single tracked id", many.targets() == ["81", "82", "83"], many.targets())
many.track(99)
ok("...even when one is tracked", many.targets() == ["81", "82", "83"], many.targets())
empty = H.Sampler(s, streams=lambda: [], chat_stats=lambda video_id, viewers=None: chat)
empty.track(55)
ok("an empty list falls back to the tracked stream", empty.targets() == ["55"], empty.targets())

live = H.Sampler(s, every=0.05, chat_stats=lambda video_id, viewers=None: chat, opener=lambda url: {"data": {"num_watching_now": 5}})
live.track(58)
live.start()
deadline = time.time() + 5
while time.time() < deadline and live.samples < 2:
    time.sleep(0.02)
live.stop()
live.join(timeout=5)
ok("the thread samples on a timer", live.samples >= 2, live.samples)
ok("...and stops when asked", not live.is_alive())

# The frequent sampler must not erase the state from the periodic recorder.
waiting_store = store("upcoming")
state = {"num_watching_now": 12, "livestream_status": 1, "ls_streamed_on_ts": NOW + 86400}
waiting_sampler = H.Sampler(waiting_store, opener=lambda url: {"data": state}, clock=lambda: NOW)
waiting_sample = waiting_sampler.sample_one("987")
ok("sampler preserves upcoming status with an audience", waiting_sample.get("st") == 1 and waiting_sample["v"] == 12)
ok("scheduled start is not stored as actual start", "s" not in waiting_sample)
state["livestream_status"] = 2
state["ls_streamed_on_ts"] = NOW - 10
live_sample = waiting_sampler.sample_one("987")
ok("sampler explicitly records the transition to live", live_sample.get("st") == 2 and live_sample.get("s") == NOW - 10)
unknown_sample = {"t": NOW + 30, "v": 20}
ok("unmarked legacy samples do not override waiting", H.latest_status([waiting_sample, unknown_sample]) == 1)
transition_points = [{"t":NOW+i*30,"v":i,"st":1 if i<50 else 2} for i in range(100)]
reduced = H.thin(transition_points, 5)
ok("thinning preserves the first live observation", any(p["t"] == NOW+1500 and p["st"]==2 for p in reduced))

live_summary = H.summarize([{"t":NOW,"v":4,"st":1}, {"t":NOW+86400,"v":5}, {"t":NOW+86430,"v":10,"st":2}, {"t":NOW+87000,"st":0}])
ok("live bounds start at confirmed broadcast and stop at confirmed end", live_summary["live_started_at"] == NOW+86430 and live_summary["live_ended_at"] == NOW+87000)
ok("waiting-only recording has no live start", H.summarize([{"t":NOW,"st":1},{"t":NOW+30,"v":5}])["live_started_at"] is None)

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
