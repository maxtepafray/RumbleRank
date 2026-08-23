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

#: How often to walk the catalog. A walk is many page fetches, so this is
#: deliberately slower than the 30s viewer sampling; the page's own auto-refresh
#: defaults to the same five minutes.
RANK_EVERY = 300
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
        sampler=None,
        on_track=None,
        on_finish=None,
        walker=catalog,
        clock=time.time,
    ) -> None:
        super().__init__(daemon=True, name="recorder")
        self.store = store
        self.every = every
        self.sampler = sampler
        self._on_track = on_track
        self._on_finish = on_finish
        self.walk = walker
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._stream: dict | None = None
        self.ranks = 0
        self.last_rank_at: float | None = None
        self.last_error: str | None = None
        self.finished_reason: str | None = None
        self._unreachable_since: float | None = None

    # ------------------------------------------------------------- lifecycle

    def track(self, stream: dict | None, *, rank_now: bool = False) -> None:
        """Record this stream from now on, or nothing when given None.

        `rank_now` wakes the cycle immediately. Off by default because the usual
        caller is an ingest — the browser has just walked the catalog, and
        walking it again a second later would be the same answer at twice the
        cost.
        """
        with self._lock:
            self._stream = dict(stream) if stream else None
            self._unreachable_since = None
            self.finished_reason = None
        if self.sampler is not None:
            self.sampler.track((stream or {}).get("video_id"))
        if stream and self._on_track:
            self._on_track(dict(stream))
        if rank_now or not stream:
            self._wake.set()

    @property
    def tracking(self) -> dict | None:
        with self._lock:
            return dict(self._stream) if self._stream else None

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def finish(self, reason: str) -> None:
        """Retire the current stream: it ended, or it will not answer."""
        stream = self.tracking
        with self._lock:
            self._stream = None
            self.finished_reason = reason
        if self.sampler is not None:
            self.sampler.track(None)
        if stream:
            self.store.note(stream.get("video_id"), {"ended_at": round(self._clock(), 1), "ended_because": reason})
            if self._on_finish:
                self._on_finish(stream, reason)

    def status(self) -> dict:
        stream = self.tracking
        return {
            "recording": bool(stream),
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

    def rank_once(self) -> dict | None:
        """One cycle: is it still live, where does it sit, write that down."""
        stream = self.tracking
        if not stream:
            return None
        video_id = stream.get("video_id")

        live = self.walk.watching_now(video_id)
        now = self._clock()
        if live is None:
            # Unreachable is not the same as ended; give the network a while.
            with self._lock:
                if self._unreachable_since is None:
                    self._unreachable_since = now
                since = self._unreachable_since
            self.last_error = "watching-now did not answer"
            if now - since > UNREACHABLE_GIVE_UP:
                self.finish("unreachable")
            return None
        with self._lock:
            self._unreachable_since = None
        if not live["is_live"]:
            self.finish("ended")
            return None

        # Stamped at the end of the cycle, not the start: a catalog walk takes
        # the best part of a minute, and a rank belongs to the moment the field
        # was read, not to the moment we set out to read it. It also keeps
        # points arriving in order, since the 30s sampler writes in between.
        point = {"v": live["viewers"], "s": live.get("streamed_on_ts")}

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

        cards = self.walk.live_catalog()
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
        stored = self.store.record(video_id, point)
        if stored:
            self.ranks += 1
            self.last_rank_at = finished
            self.last_error = None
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
                    # It is live right now, whatever an earlier run concluded.
                    "ended_at": None,
                    "ended_because": None,
                },
            )
        return stored

    def run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(self.every)
            self._wake.clear()
            if self._stop.is_set():
                return
            if not self.tracking:
                continue
            try:
                self.rank_once()
            except Exception as exc:  # noqa: BLE001 - a bad cycle must not end the thread
                self.last_error = str(exc) or exc.__class__.__name__
