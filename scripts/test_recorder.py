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
        self.calls = {"watching": 0, "page": 0, "live": 0, "category": [], "channel": []}
        self.reachable = True
        #: What each channel has on: live, and waiting to start.
        self.channel_has = {
            "https://rumble.com/c/Watched": [
                {"video_id": 7, "title": "Live now", "url": "https://rumble.com/v7.html",
                 "slug": "v7", "livestream_status": 2, "is_live": True, "waiting": False,
                 "watching_now": 120, "scheduled_on": None},
                {"video_id": 8, "title": "Starting soon", "url": "https://rumble.com/v8.html",
                 "slug": "v8", "livestream_status": 1, "is_live": False, "waiting": True,
                 "watching_now": 3, "scheduled_on": "2026-08-23T02:00:00+00:00"},
            ]
        }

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

    def channel_streams(self, channel_url, opener=None):
        self.calls["channel"].append(channel_url)
        return list(self.channel_has.get(channel_url, []))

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
ok("no stray keys", set(point) <= {"t", "v", "r", "n", "l", "s", "cr", "cp", "st"}, sorted(point))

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

# --- a stream the service says is gone ------------------------------------------

s2b = store("gone")
fake2b = FakeCatalog()
fake2b.live = False
rec2b = Recorder(s2b, walker=fake2b, clock=lambda: NOW)
rec2b.track(STREAM)
rec2b.rank_once()
ok("a stream that is not live is retired", rec2b.tracking is None)
ok("...as ended", rec2b.finished_reason == "ended", rec2b.finished_reason)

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

# One stream answering must not reset the patience owed to another. Several
# recordings run at once, and with one clock between them a single live stream
# keeps every dead one alive.
s3b = store("mixed-silence")
fake3b = FakeCatalog()


def answer_for_one(video_id, opener=None):
    fake3b.calls["watching"] += 1
    if int(video_id) != 1:
        return None
    return {"video_id": 1, "viewers": 40, "livestream_status": 2,
            "is_live": True, "streamed_on_ts": NOW - 3600}


fake3b.watching_now = answer_for_one
clock3b = {"t": NOW}
rec3b = Recorder(s3b, walker=fake3b, clock=lambda: clock3b["t"])
rec3b.track({**STREAM, "video_id": 1})
rec3b.add({**STREAM, "video_id": 2, "slug": "v2", "url": "https://rumble.com/v2.html"})
for offset in (0, 60, 900, 3600):
    clock3b["t"] = NOW + offset
    rec3b.rank_once(stream={**STREAM, "video_id": 1})
    rec3b.rank_once(stream={**STREAM, "video_id": 2})
ids = {str(r["video_id"]) for r in rec3b.recordings()}
ok("the stream that answers keeps recording", "1" in ids, ids)
ok("...and the silent one is still let go", "2" not in ids, ids)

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


# --- one walk, three jobs -------------------------------------------------------
# The catalog walk is the expensive part of a cycle, so climate, watched channels
# and every recording's rank must come out of the same one.

from rumble_rank.channels import Channels  # noqa: E402
from rumble_rank.climate import ClimateStore  # noqa: E402


class CountingCatalog(FakeCatalog):
    def __init__(self, cards, **kw):
        super().__init__(**kw)
        self.cards = cards

    def live_catalog(self, opener=None, pause=0):
        self.calls["live"] += 1
        return list(self.cards)

    def climate(self, cards, now=None):
        from rumble_rank import catalog

        return catalog.climate(cards, now)


CARDS = [
    # The stream already being recorded.
    {"video_id": 443991722, "slug": "v7ein4w", "url": "https://rumble.com/v7ein4w-wheel.html",
     "watching_now": 40, "channel_url": "https://rumble.com/c/Cancel", "channel_name": "Cancel"},
    # Somebody else entirely.
    {"video_id": 5, "slug": "v5", "url": "https://rumble.com/v5.html", "watching_now": 900,
     "channel_url": "https://rumble.com/c/Someone", "channel_name": "Someone"},
    # A watched channel, live with a stream nobody asked for yet. Its URL carries
    # the tracking parameter Rumble puts on cards, which must not stop it matching.
    {"video_id": 7, "slug": "v7", "url": "https://rumble.com/v7.html", "watching_now": 120,
     "channel_url": "https://rumble.com/c/Watched?e9s=src_v1_cmd", "channel_name": "Watched"},
]

s8 = store("cycle")
weather = ClimateStore(TMP / "cycle-climate")
watch = Channels(TMP / "cycle-channels.json")
counting = CountingCatalog(CARDS, viewers=40)
rec8 = Recorder(s8, walker=counting, climate_store=weather, channels=watch, clock=lambda: NOW)
rec8.track(STREAM)
rec8.cycle(weather=True)
ok("the catalog is walked once a cycle", counting.calls["live"] == 1, counting.calls)
ok("...and the climate written from it", len(weather.series_climate()) == 1)
reading = weather.series_climate()[0]
ok("climate counts the field", reading["n"] == 3 and reading["v"] == 1060, reading)
ok("...and how it is spread", reading["mx"] == 900 and reading["b"], reading)
ok("the recording still gets its rank", len(s8.series(STREAM["video_id"])) == 1,
   s8.series(STREAM["video_id"]))

# The weather is expensive and slow-moving, so a plain cycle leaves it alone.
counting.calls["live"] = 0
rec8.cycle()
ok("a plain cycle does not take the weather", len(weather.series_climate()) == 1,
   len(weather.series_climate()))

# --- watched channels ask the channel, not the catalog ----------------------------
# One small request per channel, and it is the only way to see a stream that has
# not started: something not yet live is in no catalog to be found in.

watch.add("https://rumble.com/c/Watched")
counting.calls["live"] = 0
rec8.poll_channels()
recorded = {str(r["video_id"]) for r in rec8.recordings()}
ok("a watched channel's live stream is picked up", "7" in recorded, recorded)
ok("...without walking the catalog at all", counting.calls["live"] == 0, counting.calls)
ok("...by asking the channel instead",
   counting.calls["channel"] == ["https://rumble.com/c/Watched"], counting.calls["channel"])
ok("...and noted on the channel", watch.all()[0].get("last_video_id") in ("7", "8"), watch.all())
ok("...marked as coming from it",
   any(r.get("from_channel") == "https://rumble.com/c/Watched" for r in rec8.recordings()),
   rec8.recordings())
ok("a stream already being recorded is not picked up twice",
   len([r for r in rec8.recordings() if str(r["video_id"]) == "443991722"]) == 1)
ok("a stream that has not started is picked up too",
   any(str(r["video_id"]) == "8" and r.get("waiting") for r in rec8.recordings()),
   rec8.recordings())

watch.add("https://rumble.com/c/NotStreaming")
rec8.poll_channels()
ok("a channel with nothing on starts nothing",
   all(r.get("from_channel") != "https://rumble.com/c/NotStreaming" for r in rec8.recordings()),
   rec8.recordings())

# --- several recordings at once ----------------------------------------------------

s9 = store("many")
counting9 = CountingCatalog(CARDS, viewers=40)
rec9 = Recorder(s9, walker=counting9, clock=lambda: NOW)
rec9.track(STREAM)
rec9.add({"video_id": 5, "url": "https://rumble.com/v5.html", "title": "Another"})
counting9.calls["live"] = 0
rec9.cycle()
ok("every recording gets a point", len(s9.series(STREAM["video_id"])) == 1 and len(s9.series(5)) == 1)
ok("...from one walk between them", counting9.calls["live"] == 1, counting9.calls)
ok("the primary is still the primary", str(rec9.tracking["video_id"]) == str(STREAM["video_id"]))
ok("...and both are listed", len(rec9.status()["recordings"]) == 2, rec9.status()["recordings"])

# When one ends, the others carry on and the primary moves.
counting9.live = False
rec9.cycle()
ok("an ended stream drops out", rec9.recordings() == [], rec9.recordings())

s10 = store("survivor")
counting10 = CountingCatalog(CARDS, viewers=40)
rec10 = Recorder(s10, walker=counting10, clock=lambda: NOW)
rec10.track(STREAM)
rec10.add({"video_id": 5, "url": "https://rumble.com/v5.html", "title": "Another"})
rec10.finish("ended", STREAM["video_id"])
ok("finishing the primary promotes another", str((rec10.tracking or {}).get("video_id")) == "5",
   rec10.tracking)
ok("...and it keeps recording", len(rec10.recordings()) == 1)


# --- a walk that stopped early must not become a rank -----------------------------
# Ranking against a fifth of the field would read as five times better than the
# truth, and nothing about the number would look wrong.

class TruncatedCatalog(FakeCatalog):
    def live_catalog(self, opener=None, pause=0):
        self.calls["live"] += 1
        from rumble_rank.catalog import Catalog

        partial = Catalog(self.rank_field)
        partial.complete = False
        return partial


s13 = store("truncated")
cut = TruncatedCatalog(viewers=40)
rec13 = Recorder(s13, walker=cut, clock=lambda: NOW)
rec13.track(STREAM)
point = rec13.rank_once()
ok("a partial walk records no rank", point is not None and "r" not in point, point)
ok("...nor a field size", "n" not in point, point)
ok("...but keeps the viewers", point["v"] == 40, point)
ok("...and says why", "stopped early" in (rec13.last_error or ""), rec13.last_error)

# --- a stream recorded before it starts -------------------------------------------
# The wait is worth measuring: how many people are sitting in the pre-stream, and
# the moment it turns into a real one.

class WaitingCatalog(FakeCatalog):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.status = 1  # waiting

    def watching_now(self, video_id, opener=None):
        self.calls["watching"] += 1
        return {
            "video_id": int(video_id),
            "viewers": self.viewers,
            "livestream_status": self.status,
            "is_live": self.status == 2,
            "streamed_on_ts": NOW - 60 if self.status == 2 else None,
            "scheduled_on_ts": NOW + 600,
        }


s11 = store("prestream")
pre = WaitingCatalog(viewers=12)
rec11 = Recorder(s11, walker=pre, clock=lambda: NOW)
rec11.track({**STREAM, "waiting": True})
point = rec11.rank_once()
ok("a waiting stream is recorded", point is not None, point)
ok("...with who is waiting", point["v"] == 12, point)
ok("...marked as not started", point["st"] == 1, point)
ok("...and when it is due", point["sc"] == NOW + 600, point)
ok("...and is not ranked", "r" not in point, point)
ok("...so the catalog is left alone", pre.calls["live"] == 0, pre.calls)
ok("a waiting stream is not treated as ended", rec11.tracking is not None)

pre.status = 2  # it starts
point = rec11.rank_once()
# 12 viewers sits behind both streams in the fake field, so #3 of 3.
ok("once live it ranks normally", point.get("r") == 3 and point.get("n") == 3, point)
ok("...and is explicitly marked live", point.get("st") == 2, point)
ok("...with the moment it started written down",
   s11.meta(STREAM["video_id"]).get("went_live_at") == NOW, s11.meta(STREAM["video_id"]))
ok("...and the stream no longer waiting", rec11.tracking.get("waiting") is False, rec11.tracking)

# A cycle skips the walk entirely when everything it holds is still waiting.
s12 = store("all-waiting")
pre2 = WaitingCatalog(viewers=4)
rec12 = Recorder(s12, walker=pre2, clock=lambda: NOW)
rec12.track({**STREAM, "waiting": True})
rec12.cycle()
ok("a cycle of nothing-but-waiting walks nothing", pre2.calls["live"] == 0, pre2.calls)
ok("...but still records the wait", len(s12.series(STREAM["video_id"])) == 1)

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
