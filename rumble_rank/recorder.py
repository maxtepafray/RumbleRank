#!/usr/bin/env python3
"""Recording a stream with nothing open.

The sampler in history.py has always kept viewers and chat coming with the
browser shut, but rank needed the page: walking the live catalog was something
only the front end could do. So a timeline recorded overnight had a viewer line
and a rank that stopped the moment the tab closed.

This closes that. On its own cadence the recorder walks the catalog itself
(catalog.py), works out where the stream sits globally and in each of its
categories, and stores a point exactly like the one an ingest would have
stored — so a headless stretch is indistinguishable from a watched one, and
opening the app later shows one continuous run.

It also knows when to stop. Nothing else did: told about a stream once, the
sampler would go on asking about it every thirty seconds long after it ended.
The recorder checks whether the stream is still live at the top of every cycle
and retires itself when it is not.
"""

from __future__ import annotations

import threading
import time

from rumble_rank import catalog

#: How often to walk the catalog for a recording's rank. A walk is many page
#: fetches, so this is deliberately slower than the 30s viewer sampling; the
#: page's own auto-refresh defaults to the same five minutes.
RANK_EVERY = 300
#: How often to write down the state of the whole site. Far rarer than a rank:
#: the field moves slowly, and this is the most expensive thing here when
#: nothing is being recorded to piggyback on.
CLIMATE_EVERY = 1800
#: How often to ask a watched channel what it has on. One small request per
#: channel, so it can be frequent — this is what catches a stream in the minutes
#: before it starts.
CHANNEL_EVERY = 120
#: How often the loop wakes to see what is due.
TICK = 15
#: Give up on a stream that has not answered for this long — a stream that ended
#: while the network was down should not be recorded forever.
UNREACHABLE_GIVE_UP = 1800


class Recorder(threading.Thread):
    """Keeps one stream's rank up to date, and stops when the stream does.

    `walker` and `clock` exist for tests: the first stands in for the catalog
    functions, the second for the passage of time.
    """

    def __init__(
        self,
        store,
        *,
        every: int = RANK_EVERY,
        climate_every: int = CLIMATE_EVERY,
        channel_every: int = CHANNEL_EVERY,
        sampler=None,
        climate_store=None,
        channels=None,
        on_track=None,
        on_finish=None,
        walker=catalog,
        clock=time.time,
    ) -> None:
        super().__init__(daemon=True, name="recorder")
        self.store = store
        self.every = every
        self.climate_every = climate_every
        self.channel_every = channel_every
        self.sampler = sampler
        self.climate_store = climate_store
        self.channels = channels
        self._on_track = on_track
        self._on_finish = on_finish
        self.walk = walker
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        #: Everything being recorded, keyed by video id. The primary is the one
        #: the 30s sampler and the chat watcher follow — they can only follow
        #: one — while the rest get a rank each cycle off the same walk.
        self._streams: dict[str, dict] = {}
        self._primary: str | None = None
        self.ranks = 0
        self.cycles = 0
        self.last_climate: dict | None = None
        self.last_climate_at: float | None = None
        self.last_channel_at: float | None = None
        self.last_rank_cycle_at: float | None = None
        self.last_rank_at: float | None = None
        self.last_error: str | None = None
        self.finished_reason: str | None = None
        #: Per stream: with one clock for all of them, a single live stream
        #: answering resets the give-up timer for every stream that is not.
        self._unreachable_since: dict[str, float] = {}

    # ------------------------------------------------------------- lifecycle

    def track(self, stream: dict | None, *, rank_now: bool = False) -> None:
        """Record this stream from now on, or nothing when given None.

        `rank_now` wakes the cycle immediately. Off by default because the usual
        caller is an ingest — the browser has just walked the catalog, and
        walking it again a second later would be the same answer at twice the
        cost.
        """
        with self._lock:
            if stream:
                key = str(stream.get("video_id"))
                self._streams[key] = dict(stream)
                self._primary = key
            else:
                self._primary = None
            self._unreachable_since.pop(str((stream or {}).get("video_id")), None)
            self.finished_reason = None
        if self.sampler is not None:
            self.sampler.track((stream or {}).get("video_id"))
        if stream and self._on_track:
            self._on_track(dict(stream))
        if rank_now or not stream:
            self._wake.set()

    def add(self, stream: dict) -> None:
        """Record this too, without taking the sampler off the primary."""
        if not stream or not stream.get("video_id"):
            return
        with self._lock:
            key = str(stream["video_id"])
            if key in self._streams:
                return
            self._streams[key] = dict(stream)
            if self._primary is None:
                self._primary = key
        if self._on_track:
            self._on_track(dict(stream))

    def recordings(self) -> list[dict]:
        with self._lock:
            return [dict(stream) for stream in self._streams.values()]

    @property
    def tracking(self) -> dict | None:
        """The primary recording — what the sampler and chat watcher follow."""
        with self._lock:
            if self._primary is None:
                return None
            found = self._streams.get(self._primary)
            return dict(found) if found else None

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def finish(self, reason: str, video_id: object = None) -> None:
        """Retire a stream: it ended, or it will not answer."""
        with self._lock:
            key = str(video_id) if video_id is not None else self._primary
            stream = self._streams.pop(key, None) if key else None
            if key:
                self._unreachable_since.pop(key, None)
            self.finished_reason = reason
            was_primary = key == self._primary
            if was_primary:
                self._primary = next(iter(self._streams), None)
        if was_primary and self.sampler is not None:
            self.sampler.track(int(self._primary) if self._primary else None)
        if stream:
            self.store.note(stream.get("video_id"), {"ended_at": round(self._clock(), 1), "ended_because": reason})
            if self._on_finish:
                self._on_finish(stream, reason)

    def status(self) -> dict:
        stream = self.tracking
        return {
            "recording": bool(stream),
            "recordings": [
                {
                    "video_id": item.get("video_id"),
                    "title": item.get("title"),
                    "url": item.get("url"),
                    "from_channel": item.get("from_channel"),
                    "waiting": item.get("waiting"),
                    "livestream_status": item.get("livestream_status"),
                    "primary": str(item.get("video_id")) == str((stream or {}).get("video_id")),
                }
                for item in self.recordings()
            ],
            "cycles": self.cycles,
            "climate": self.last_climate,
            "video_id": (stream or {}).get("video_id"),
            "title": (stream or {}).get("title"),
            "url": (stream or {}).get("url"),
            "rank_every": self.every,
            "ranks": self.ranks,
            "last_rank_at": self.last_rank_at,
            "next_rank_at": (self.last_rank_at + self.every) if self.last_rank_at else None,
            "last_error": self.last_error,
            "finished_reason": self.finished_reason,
        }

    # ----------------------------------------------------------------- work

    def rank_once(self, stream: dict | None = None, cards: list | None = None) -> dict | None:
        """Rank one stream: is it still live, where does it sit, write that down.

        `cards` is the live catalog if the caller already walked it — one walk
        serves every recording, and the climate, in the same cycle.
        """
        stream = stream or self.tracking
        if not stream:
            return None
        video_id = stream.get("video_id")

        live = self.walk.watching_now(video_id)
        now = self._clock()
        key = str(video_id)
        if live is None:
            # Unreachable is not the same as ended; give the network a while.
            with self._lock:
                since = self._unreachable_since.setdefault(key, now)
            self.last_error = "watching-now did not answer"
            if now - since > UNREACHABLE_GIVE_UP:
                self.finish("unreachable", video_id)
            return None
        with self._lock:
            self._unreachable_since.pop(key, None)

        waiting = live.get("livestream_status") == catalog.STATUS_WAITING
        if not live["is_live"] and not waiting:
            self.finish("ended", video_id)
            return None

        # A stream that has not started yet is worth recording anyway: how many
        # people are sitting in the pre-stream, and how that builds towards the
        # moment it goes live. It has no rank — it is in no catalog — so this
        # is all there is to record until it starts.
        if waiting:
            with self._lock:
                held = self._streams.get(key)
                if held is not None:
                    held["waiting"] = True
                    held["livestream_status"] = catalog.STATUS_WAITING
            point = {
                "t": self._clock(),
                "v": live["viewers"],
                "st": catalog.STATUS_WAITING,
            }
            if live.get("scheduled_on_ts"):
                point["sc"] = live["scheduled_on_ts"]
            stored = self.store.record(video_id, point)
            if stored:
                self.last_error = None
            return stored

        with self._lock:
            held = self._streams.get(key)
            if held is not None:
                held["livestream_status"] = catalog.STATUS_LIVE
        if stream.get("waiting"):
            # It just started. Say so on the timeline: the wait is over and
            # everything after this point means something different.
            with self._lock:
                held = self._streams.get(str(video_id))
                if held is not None:
                    held["waiting"] = False
                    held["went_live_at"] = self._clock()
            self.store.note(video_id, {"went_live_at": round(self._clock(), 1)})
            if self.channels is not None and stream.get("from_channel"):
                self.channels.seen(stream["from_channel"], video_id, stream.get("title"))

        # Stamped at the end of the cycle, not the start: a catalog walk takes
        # the best part of a minute, and a rank belongs to the moment the field
        # was read, not to the moment we set out to read it. It also keeps
        # points arriving in order, since the 30s sampler writes in between.
        point = {"v": live["viewers"], "s": live.get("streamed_on_ts"), "st": catalog.STATUS_LIVE}

        # The stream page says what it is filed under *now*, which is the whole
        # reason category switches are visible at all.
        page = {}
        url = stream.get("url")
        if url:
            status, html = self.walk.fetch_text(url)
            if status == 200 and html:
                page = self.walk.parse_stream_page(html, url)
        if page.get("likes") is not None:
            point["l"] = page["likes"]

        if cards is None:
            cards = self.walk.live_catalog()
        # A walk that stopped early describes a field smaller than the real one,
        # which would record a rank better than the truth. Skip the rank; the
        # viewers and chat in this point are still worth keeping.
        truncated = None
        if cards is not None and not getattr(cards, "complete", True):
            truncated = f"catalog walk stopped early at {len(cards)} streams"
            cards = None
        if cards:
            placed = self.walk.rank_in(cards, video_id, live["viewers"])
            if placed["rank"]:
                point["r"] = placed["rank"]
                point["n"] = placed["catalog_size"]

        cats = {}
        primary = page.get("primary_category_slug") or stream.get("primary_category_slug")
        secondary = page.get("secondary_category_slug") or stream.get("secondary_category_slug")
        for slug in (primary, secondary):
            if not slug:
                continue
            grid = self.walk.category_catalog(slug)
            if not grid:
                continue
            placed = self.walk.rank_in(grid, video_id, live["viewers"])
            if placed["rank"]:
                cats[slug] = placed["rank"]
        if cats:
            point["cr"] = cats
        if primary:
            point["cp"] = primary

        finished = self._clock()
        point["t"] = finished
        # The page carries what a chat connection needs, and it has just been
        # read for the categories anyway.
        learned = {
            key: page.get(key)
            for key in ("channel_url", "chat_id", "chat_api")
            if page.get(key) and not stream.get(key)
        }
        if learned:
            with self._lock:
                held = self._streams.get(str(video_id))
                if held is not None:
                    held.update(learned)
        stored = self.store.record(video_id, point)
        if stored:
            self.ranks += 1
            self.last_rank_at = finished
            # A point was stored, but a truncated walk is still worth saying:
            # this one has no rank in it.
            self.last_error = truncated
            labels = {}
            for slug, label in (
                (primary, page.get("primary_category")),
                (secondary, page.get("secondary_category")),
            ):
                if slug:
                    labels[slug] = label or slug
            self.store.note(
                video_id,
                {
                    "title": page.get("title") or stream.get("title"),
                    "channel": page.get("channel_name") or stream.get("channel"),
                    "url": url,
                    "slug": page.get("slug") or stream.get("slug"),
                    "categories": labels,
                    "channel_url": page.get("channel_url"),
                    # It is live right now, whatever an earlier run concluded.
                    "ended_at": None,
                    "ended_because": None,
                },
            )
        return stored

    def cycle(self, *, ranks: bool = True, weather: bool = False) -> dict | None:
        """Rank what is being recorded, and take the weather if it is due.

        The catalog walk is the expensive part — dozens of page fetches — so it
        happens once and is used for both, and only when something actually
        wants it.
        """
        self.cycles += 1
        recordings = self.recordings()
        # A stream that has not started has no rank: it is not in the catalog,
        # because it is not live. Nothing to walk for.
        needs_rank = ranks and any(not item.get("waiting") for item in recordings)
        cards = self.walk.live_catalog() if (needs_rank or weather) else None

        if cards and weather:
            reading = self.walk.climate(cards, self._clock())
            self.climate_store.record_climate(reading)
            self.last_climate = reading
            self.last_climate_at = self._clock()

        primary_point = None
        if ranks:
            primary_id = str((self.tracking or {}).get("video_id") or "")
            for stream in self.recordings():
                point = self.rank_once(stream, cards)
                if point and str(stream.get("video_id")) == primary_id:
                    primary_point = point
            self.last_rank_cycle_at = self._clock()
        return primary_point

    def poll_channels(self) -> list[dict]:
        """Ask each watched channel what it has on, live or lined up.

        One small request per channel, which is why this can run often — and it
        is the only way to see a stream before it starts, since something that
        has not gone live is in no catalog to be found in.
        """
        if self.channels is None:
            return []
        self.last_channel_at = self._clock()
        started = []
        already = {str(item.get("video_id")) for item in self.recordings()}
        for channel in self.channels.all():
            url = channel.get("url")
            if not url:
                continue
            try:
                found = self.walk.channel_streams(url)
            except Exception as exc:  # noqa: BLE001 - one bad channel is not fatal
                self.last_error = str(exc) or exc.__class__.__name__
                continue
            for stream in found:
                video_id = str(stream["video_id"])
                if video_id in already:
                    continue
                self.channels.seen(url, video_id, stream.get("title"), channel.get("name"), waiting=stream.get("waiting", False))
                self.add(
                    {
                        "video_id": stream["video_id"],
                        "url": stream.get("url"),
                        "slug": stream.get("slug"),
                        "title": stream.get("title") or channel.get("name"),
                        "channel": channel.get("name"),
                        "channel_url": url,
                        "from_channel": url,
                        # Recorded before it begins: the wait is worth having.
                        "waiting": stream.get("waiting", False),
                        "livestream_status": stream.get("livestream_status"),
                        "scheduled_on": stream.get("scheduled_on"),
                    }
                )
                already.add(video_id)
                started.append(stream)
        return started

    def run(self) -> None:
        """Wake often, do only what is due.

        Three jobs on three clocks: channels are cheap and frequent, ranks are
        expensive and periodic, the weather is expensive and rare.
        """
        while not self._stop.is_set():
            # Never sleep past the soonest thing due — which also lets a test
            # run the whole machine on cadences measured in milliseconds.
            nap = min(TICK, self.every, self.channel_every, self.climate_every)
            woken = self._wake.wait(max(0.01, nap))
            self._wake.clear()
            if self._stop.is_set():
                return
            now = self._clock()
            try:
                if self.channels is not None and (
                    self.last_channel_at is None
                    or now - self.last_channel_at >= self.channel_every
                ):
                    self.poll_channels()
                weather_due = self.climate_store is not None and (
                    self.last_climate_at is None
                    or now - self.last_climate_at >= self.climate_every
                )
                ranks_due = woken or (
                    self.last_rank_cycle_at is None
                    or now - self.last_rank_cycle_at >= self.every
                )
                if ranks_due or weather_due:
                    self.cycle(ranks=ranks_due, weather=weather_due)
            except Exception as exc:  # noqa: BLE001 - a bad cycle must not end the thread
                self.last_error = str(exc) or exc.__class__.__name__
