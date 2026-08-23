#!/usr/bin/env python3
"""Tests for recording a stream with nothing open. No network: the catalog is a
stand-in that answers whatever the test wants.

    python3 scripts/test_recorder.py
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rumble_rank.history import HistoryStore  # noqa: E402
from rumble_rank.recorder import Recorder  # noqa: E402

FAILURES = 0


def ok(name: str, cond: bool, extra: object = None) -> None:
    global FAILURES
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or extra is None else f"  -> {extra!r}"))
    if not cond:
        FAILURES += 1


NOW = float(int(time.time()))
TMP = Path(tempfile.mkdtemp(prefix="rr-rec-"))
STREAM = {
    "video_id": 443991722,
    "url": "https://rumble.com/v7ein4w-wheel.html",
    "slug": "v7ein4w",
    "title": "WHEEL SPIN",
}
PAGE = """
<link rel="canonical" href="https://rumble.com/v7ein4w-wheel.html">
video_id: 443991722
<h1 class="h1">WHEEL SPIN SATURDAYS</h1>
<div class="media-heading-name">Cancel This Podcast</div>
<span data-js="rumbles_up_votes"> 402 </span>
<a href=/category/gaming class="video-category-tag video-category-tag-primary"> Gaming
<a href=/category/sea-of-stars class="video-category-tag video-category-tag-secondary"> Sea of Stars
"""


class FakeCatalog:
    """Stands in for catalog.py, counting what the recorder asks for."""

    def __init__(self, viewers=40, live=True, rank_field=None, category_field=None):
        self.viewers = viewers
        self.live = live
        self.rank_field = rank_field if rank_field is not None else [
            {"video_id": 1, "watching_now": 900},
            {"video_id": 2, "watching_now": 100},
        ]
        self.category_field = category_field if category_field is not None else [
            {"video_id": 9, "watching_now": 80}
        ]
        self.calls = {"watching": 0, "page": 0, "live": 0, "category": []}
        self.reachable = True

    def watching_now(self, video_id, opener=None):
        self.calls["watching"] += 1
        if not self.reachable:
            return None
        return {
            "video_id": int(video_id),
            "viewers": self.viewers,
            "livestream_status": 2 if self.live else 0,
            "is_live": self.live,
            "streamed_on_ts": NOW - 3600,
        }

    def fetch_text(self, url, opener=None):
        self.calls["page"] += 1
        return 200, PAGE

    def parse_stream_page(self, html, url=""):
        from rumble_rank import catalog

        return catalog.parse_stream_page(html, url)

    def live_catalog(self, opener=None, pause=0):
        self.calls["live"] += 1
        return list(self.rank_field)

    def category_catalog(self, slug, opener=None, pause=0):
        self.calls["category"].append(slug)
        return list(self.category_field)

    def rank_in(self, cards, video_id, viewers):
        from rumble_rank import catalog

        return catalog.rank_in(cards, video_id, viewers)


def store(name: str) -> HistoryStore:
    return HistoryStore(TMP / name)


# --- a headless rank looks like an ingested one -------------------------------

s = store("rank")
fake = FakeCatalog(viewers=500)
rec = Recorder(s, walker=fake, clock=lambda: NOW)
rec.track(STREAM)
point = rec.rank_once()
ok("a point is stored", point is not None, point)
ok("viewers come from watching-now", point["v"] == 500, point)
ok("global rank is worked out", point["r"] == 2, point)
ok("...against the whole field", point["n"] == 3, point)
ok("the stream start rides along", point["s"] == NOW - 3600, point)
ok("likes come off the page", point["l"] == 402, point)
ok("category ranks are recorded", point["cr"] == {"gaming": 1, "sea-of-stars": 1}, point.get("cr"))
ok("...and which is primary", point["cp"] == "gaming", point)
ok("both categories were walked", fake.calls["category"] == ["gaming", "sea-of-stars"], fake.calls)
ok("one catalog walk per cycle", fake.calls["live"] == 1, fake.calls)

meta = s.meta(STREAM["video_id"])
ok("identity is recorded too", meta.get("title") == "WHEEL SPIN SATURDAYS", meta)
ok("...with the channel", meta.get("channel") == "Cancel This Podcast", meta)
ok("...and category names", meta.get("categories") == {"gaming": "Gaming", "sea-of-stars": "Sea of Stars"},
   meta.get("categories"))

# A headless point must be shaped like one the browser would have ingested.
ok("no stray keys", set(point) <= {"t", "v", "r", "n", "l", "s", "cr", "cp"}, sorted(point))

# --- stopping when the stream does ---------------------------------------------

s2 = store("ended")
fake2 = FakeCatalog(live=False)
finished = []
rec2 = Recorder(s2, walker=fake2, clock=lambda: NOW, on_finish=lambda st, why: finished.append(why))
rec2.track(STREAM)
ok("an ended stream records nothing", rec2.rank_once() is None)
ok("...and is retired", rec2.tracking is None)
ok("...for the stated reason", finished == ["ended"], finished)
ok("...which is written down", s2.meta(STREAM["video_id"]).get("ended_because") == "ended",
   s2.meta(STREAM["video_id"]))
ok("...and does not walk the catalog", fake2.calls["live"] == 0, fake2.calls)

# --- a stream that will not answer ----------------------------------------------

s3 = store("silent")
fake3 = FakeCatalog()
fake3.reachable = False
clock = {"t": NOW}
rec3 = Recorder(s3, walker=fake3, clock=lambda: clock["t"])
rec3.track(STREAM)
rec3.rank_once()
ok("silence is not death", rec3.tracking is not None)
ok("...but it is noted", "did not answer" in (rec3.last_error or ""), rec3.last_error)
clock["t"] = NOW + 60
rec3.rank_once()
ok("a brief outage is tolerated", rec3.tracking is not None)
clock["t"] = NOW + 3600
rec3.rank_once()
ok("a long one gives up", rec3.tracking is None)
ok("...for a different reason", rec3.finished_reason == "unreachable", rec3.finished_reason)

# Recovering before the deadline resets the patience.
s4 = store("recovers")
fake4 = FakeCatalog()
clock4 = {"t": NOW}
rec4 = Recorder(s4, walker=fake4, clock=lambda: clock4["t"])
rec4.track(STREAM)
fake4.reachable = False
rec4.rank_once()
fake4.reachable = True
clock4["t"] = NOW + 60
rec4.rank_once()
fake4.reachable = False
clock4["t"] = NOW + 1000
rec4.rank_once()
ok("answering again resets the clock", rec4.tracking is not None, rec4.finished_reason)

# --- the sampler follows the recorder --------------------------------------------

class FakeSampler:
    def __init__(self):
        self.tracked = "unset"

    def track(self, video_id):
        self.tracked = video_id


sampler = FakeSampler()
s5 = store("sampler")
rec5 = Recorder(s5, walker=FakeCatalog(), sampler=sampler, clock=lambda: NOW)
rec5.track(STREAM)
ok("tracking points the sampler too", sampler.tracked == STREAM["video_id"], sampler.tracked)
rec5.track(None)
ok("...and untracking stops it", sampler.tracked is None, sampler.tracked)

# --- status ------------------------------------------------------------------------

s6 = store("status")
rec6 = Recorder(s6, walker=FakeCatalog(), every=120, clock=lambda: NOW)
ok("idle status says so", rec6.status()["recording"] is False)
rec6.track(STREAM)
rec6.rank_once()
status = rec6.status()
ok("status names the stream", status["video_id"] == STREAM["video_id"], status)
ok("...counts the ranks", status["ranks"] == 1, status)
ok("...and says when the next one is due", status["next_rank_at"] == NOW + 120, status)

# --- the thread ----------------------------------------------------------------------

s7 = store("thread")
fake7 = FakeCatalog()
live = Recorder(s7, walker=fake7, every=0.05, clock=time.time)
live.start()
live.track(STREAM, rank_now=True)
deadline = time.time() + 5
while time.time() < deadline and live.ranks < 2:
    time.sleep(0.02)
ok("the thread ranks on its own", live.ranks >= 2, live.ranks)
fake7.live = False
deadline = time.time() + 5
while time.time() < deadline and live.tracking:
    time.sleep(0.02)
ok("...and notices the stream end", live.tracking is None)
live.stop()
live.join(timeout=5)
ok("...and stops when asked", not live.is_alive())

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
