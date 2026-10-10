#!/usr/bin/env python3
"""How a stream did over its own run — viewers, rank and chat, on a timeline.

The rest of the app answers "where does this stream sit right now?". This
answers "what has it been doing?", which needs samples taken over time rather
than one expensive scan.

Two cadences, because the two numbers cost wildly different amounts:

* **Viewers and chat** are cheap — one watching-now call and a read of the chat
  watcher already running — so a sampler thread takes them every SAMPLE_SECONDS
  whether or not a browser is open. That is what makes the line smooth for a
  stream left running for hours.
* **Rank** needs a full catalog walk, so it is only recorded when the ranker
  ingests a snapshot. Rank points are therefore sparse, and a reader must treat
  a point with no ``r`` as "not measured then", not "fell off the chart".

Points land in one JSONL file per stream under the data directory, so a 24/7
stream keeps its curve across restarts. Keys are short because these files are
appended to every thirty seconds for as long as a stream runs.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from rumble_rank import agent

WATCHING_NOW = "https://wn0.rumble.com/service.php?name=video.watching-now"

#: A stream key becomes a filename, so it may only be what a video id can be.
SAFE_KEY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

#: How often the sampler records viewers and chat for the tracked stream.
SAMPLE_SECONDS = 30
#: Retention. A stream sampled every 30s makes 2,880 points a day.
MAX_POINTS = 20_000
MAX_AGE_SECONDS = 7 * 24 * 3600
#: Old streams are dropped oldest-first once this many files pile up.
MAX_STREAMS = 60
FETCH_TIMEOUT = 15


def default_dir() -> Path:
    """Where histories live, honouring XDG and an explicit override."""
    override = os.environ.get("RUMBLE_RANK_DATA")
    if override:
        return Path(override).expanduser() / "history"
    if os.name == "nt" and not os.environ.get("XDG_DATA_HOME"):
        legacy = Path.home() / ".local" / "share" / "rumble-rank" / "history"
        if legacy.exists():
            return legacy
        from rumble_rank.daemon import windows_dir
        return windows_dir() / "history"
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "rumble-rank" / "history"


def _now() -> float:
    return time.time()


def _safe_key(video_id: object) -> str | None:
    """A stream id fit to be part of a path, or None.

    Ids arrive from a query string and end up interpolated into a filename, so
    anything that could climb out of the data directory is refused outright
    rather than sanitised into something that still resolves.
    """
    key = str(video_id if video_id is not None else "").strip()
    return key if SAFE_KEY.match(key) else None


def watching_state(video_id: int | str, opener=None) -> dict:
    """Preserve the service state alongside viewers; audience does not imply live."""
    url = f"{WATCHING_NOW}&video_id={int(video_id)}"
    try:
        if opener is not None:
            payload = opener(url)
        else:
            req = urllib.request.Request(url, headers=agent.headers("application/json"))
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
    except (OSError, urllib.error.HTTPError, ValueError):
        return {}
    data = (payload or {}).get("data") or {}
    count = data.get("num_watching_now", data.get("viewer_count"))
    point = {}
    try:
        point["v"] = int(count)
    except (TypeError, ValueError):
        pass
    status = data.get("livestream_status")
    if status in (0, 1, 2):
        point["st"] = status
    if status == 2 and data.get("ls_streamed_on_ts"):
        point["s"] = data["ls_streamed_on_ts"]
    return point


def watching_now(video_id: int | str, opener=None) -> int | None:
    return watching_state(video_id, opener).get("v")


def point_status(point: dict) -> int | None:
    if point.get("st") in (0, 1, 2):
        return point["st"]
    # Legacy live rank samples carry the actual start timestamp. Ordinary
    # viewer/chat samples omit status and are not evidence of a transition.
    if isinstance(point.get("s"), (int, float)) and 0 < point["s"] <= point["t"]:
        return 2
    return None


def latest_status(points: list[dict]) -> int | None:
    return next((status for p in reversed(points) if (status := point_status(p)) is not None), None)


class HistoryStore:
    #: Which keys a point may carry. Subclasses record other kinds of series.
    #: st is the observed service state: 0 ended, 1 upcoming, 2 live.
    #: Missing st is unknown (including legacy samples); sc is scheduled time.
    POINT_FIELDS = ("v", "r", "n", "e", "c", "m", "l", "s", "cp", "st", "sc")

    """Per-stream timelines, in memory and mirrored to JSONL on disk.

    Every disk operation degrades to memory-only rather than raising: a
    read-only home directory or a corrupt line must not cost you the ranking
    app. `disabled` says whether anything is reaching the filesystem.
    """

    def __init__(self, directory: Path | None = None, *, persist: bool = True) -> None:
        self.dir = Path(directory) if directory else default_dir()
        self.persist = persist
        self.disabled = not persist
        self._lock = threading.Lock()
        self._points: dict[str, list[dict]] = {}
        self._loaded: set[str] = set()
        self._meta: dict[str, dict] = {}
        self._meta_loaded: set[str] = set()
        self._digests: dict[str, tuple] = {}
        if persist:
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                self.disabled = True

    # ---------------------------------------------------------------- files

    def _path(self, key: str) -> Path:
        return self.dir / f"{key}.jsonl"

    def _meta_path(self, key: str) -> Path:
        return self.dir / f"{key}.meta.json"

    def _load(self, key: str) -> list[dict]:
        """Read a stream's file once per process, pruning as it goes."""
        points: list[dict] = []
        if not self.disabled:
            try:
                with self._path(key).open(encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            point = json.loads(line)
                        except json.JSONDecodeError:
                            continue  # a torn last line after a hard kill
                        if isinstance(point, dict) and isinstance(point.get("t"), (int, float)):
                            points.append(point)
            except OSError:
                points = []
        kept = self._prune(points)
        if not self.disabled and len(kept) != len(points):
            self._rewrite(key, kept)
        return kept

    def _prune(self, points: list[dict]) -> list[dict]:
        cutoff = _now() - MAX_AGE_SECONDS
        kept = [p for p in points if p.get("t", 0) >= cutoff]
        if len(kept) > MAX_POINTS:
            kept = kept[-MAX_POINTS:]
        return kept

    def _rewrite(self, key: str, points: list[dict]) -> None:
        tmp = self._path(key).with_suffix(".jsonl.tmp")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                for point in points:
                    fh.write(json.dumps(point, separators=(",", ":")) + "\n")
            tmp.replace(self._path(key))
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def _append(self, key: str, point: dict) -> None:
        if self.disabled:
            return
        try:
            with self._path(key).open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(point, separators=(",", ":")) + "\n")
        except OSError:
            self.disabled = True  # the disk said no; keep serving from memory

    def _sweep_streams(self) -> None:
        """Keep the newest MAX_STREAMS files, drop the rest."""
        if self.disabled:
            return
        try:
            files = sorted(self.dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
        except OSError:
            return
        for stale in files[:-MAX_STREAMS] if len(files) > MAX_STREAMS else []:
            try:
                stale.unlink()
            except OSError:
                pass
            try:  # its name goes with it
                self._meta_path(stale.stem).unlink(missing_ok=True)
            except OSError:
                pass

    # --------------------------------------------------------------- record

    def record(self, video_id: object, point: dict) -> dict | None:
        """Store one sample. Keys with no value are dropped, not stored as null."""
        key = _safe_key(video_id)
        if not key:
            return None
        entry = {"t": round(point.get("t") or _now(), 1)}
        for name in self.POINT_FIELDS:
            value = point.get(name)
            if value is not None:
                entry[name] = value
        cats = point.get("cr")
        if isinstance(cats, dict) and cats:
            entry["cr"] = {str(k): v for k, v in cats.items() if v is not None}
        if len(entry) == 1:
            return None  # a timestamp and nothing measured is not worth keeping
        with self._lock:
            if key not in self._loaded:
                self._points[key] = self._load(key)
                self._loaded.add(key)
                self._sweep_streams()
            series = self._points.setdefault(key, [])
            series.append(entry)
            if len(series) > MAX_POINTS:
                del series[: len(series) - MAX_POINTS]
            self._append(key, entry)
        return entry

    # ----------------------------------------------------------------- read

    def series(
        self,
        video_id: object,
        *,
        since: float | None = None,
        until: float | None = None,
        limit: int | None = None,
    ) -> list[dict]:
        key = _safe_key(video_id)
        if not key:
            return []
        with self._lock:
            if key not in self._loaded:
                self._points[key] = self._load(key)
                self._loaded.add(key)
            points = list(self._points.get(key) or [])
        # A rank point is stamped when its catalog walk finished, and the 30s
        # sampler writes while that walk is running, so arrival order is not
        # time order. Everything downstream — charts, exports, switch detection
        # — assumes it is.
        points.sort(key=lambda p: p.get("t", 0))
        if since:
            points = [p for p in points if p.get("t", 0) >= since]
        if until:
            points = [p for p in points if p.get("t", 0) <= until]
        if limit and len(points) > limit:
            points = thin(points, limit)
        return points

    def streams(self) -> list[str]:
        """Ids with a stored history, newest file first."""
        keys = list(self._points.keys())
        if self.disabled:
            return keys
        try:
            files = sorted(
                self.dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True
            )
        except OSError:
            return keys
        ordered = [f.stem for f in files]
        known = set(ordered)
        return ordered + [k for k in keys if k not in known]

    def forget(self, video_id: object) -> None:
        key = _safe_key(video_id)
        if not key:
            return
        with self._lock:
            self._points.pop(key, None)
            self._loaded.discard(key)
        with self._lock:
            self._meta.pop(key, None)
            self._meta_loaded.discard(key)
            self._digests.pop(key, None)
        if not self.disabled:
            try:
                self._path(key).unlink(missing_ok=True)
                self._meta_path(key).unlink(missing_ok=True)
            except OSError:
                pass


    # ------------------------------------------------------------- identity

    #: What a recording is allowed to remember about itself.
    META_FIELDS = ("title", "channel", "channel_url", "url", "slug", "ended_because")
    #: Same, but kept as numbers rather than text.
    META_NUMBERS = ("ended_at", "went_live_at")

    def note(self, video_id: object, meta: dict) -> dict:
        """Remember what a stream is called, so a recording is not just an id.

        Called on every ingest, so it only writes when something actually
        changed — a title is stable for hours and the disk should not be
        touched every thirty seconds to say so. Categories accumulate rather
        than replace: a game the stream has since left keeps its proper name.
        """
        key = _safe_key(video_id)
        if not key:
            return {}
        with self._lock:
            if key not in self._meta_loaded:
                self._meta[key] = self._load_meta(key)
                self._meta_loaded.add(key)
            current = dict(self._meta.get(key) or {})
            merged = dict(current)
            merged["video_id"] = key
            for field in self.META_FIELDS + self.META_NUMBERS:
                if field not in meta:
                    continue
                value = meta[field]
                # An explicit None clears — a stream that came back is not ended.
                if value is None:
                    merged.pop(field, None)
                elif field in self.META_NUMBERS:
                    merged[field] = value
                elif value:
                    merged[field] = str(value)
            cats = dict(current.get("categories") or {})
            for slug, label in (meta.get("categories") or {}).items():
                if slug and label:
                    cats[str(slug)] = str(label)
            if cats:
                merged["categories"] = cats
            unchanged = {k: v for k, v in current.items() if k != "updated_at"} == {
                k: v for k, v in merged.items() if k != "updated_at"
            }
            if unchanged and current:
                return dict(current)
            merged["updated_at"] = round(_now(), 1)
            self._meta[key] = merged
            self._write_meta(key, merged)
            return dict(merged)

    def meta(self, video_id: object) -> dict:
        """What this stream is called, or {} for a recording made before names."""
        key = _safe_key(video_id)
        if not key:
            return {}
        with self._lock:
            if key not in self._meta_loaded:
                self._meta[key] = self._load_meta(key)
                self._meta_loaded.add(key)
            return dict(self._meta.get(key) or {})

    def _load_meta(self, key: str) -> dict:
        if self.disabled:
            return {}
        try:
            with self._meta_path(key).open(encoding="utf-8") as fh:
                loaded = json.load(fh)
        except (OSError, json.JSONDecodeError):
            return {}
        return loaded if isinstance(loaded, dict) else {}

    def _write_meta(self, key: str, meta: dict) -> None:
        if self.disabled:
            return
        tmp = self._meta_path(key).with_suffix(".json.tmp")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False)
            tmp.replace(self._meta_path(key))
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    # -------------------------------------------------------------- digests

    def summary(self, video_id: object) -> dict:
        """What a recording amounts to, for listing it without drawing it."""
        key = _safe_key(video_id)
        if not key:
            return {}
        points = self.series(key)
        stamp = (len(points), points[-1]["t"] if points else 0)
        cached = self._digests.get(key)
        if cached and cached[0] == stamp:
            return dict(cached[1])
        digest = summarize(points)
        self._digests[key] = (stamp, digest)
        return dict(digest)

    def streams_detail(self) -> list[dict]:
        """Every recording, newest first, named where we know the name.

        Deliberately outside the lock: series() and meta() take it themselves,
        and it is not reentrant.
        """
        out = []
        for key in self.streams():
            entry = {"video_id": key}
            entry.update(self.meta(key))
            entry.update(self.summary(key))
            entry["video_id"] = key
            out.append(entry)
        return out


def summarize(points: list[dict]) -> dict:
    """Digest a series: how long it ran, how high it got, how often it moved."""
    viewers = [p["v"] for p in points if p.get("v") is not None]
    ranks = [p["r"] for p in points if p.get("r") is not None]
    started = None
    for point in reversed(points):
        if point.get("s"):
            started = point["s"]
            break
    live_start = None
    live_end = None
    for point in points:
        state = point_status(point)
        if live_start is None and state == 2:
            reported = point.get("s")
            live_start = reported if isinstance(reported, (int, float)) and 0 < reported <= point["t"] else point["t"]
        elif live_start is not None and state == 0:
            live_end = point["t"]
            break
    switches = 0
    previous = None
    for point in points:
        cats = point.get("cr")
        if not isinstance(cats, dict):
            continue
        slugs = sorted(cats)
        if previous is not None and slugs != previous:
            switches += 1
        previous = slugs
    first = points[0]["t"] if points else None
    last = points[-1]["t"] if points else None
    return {
        "samples": len(points),
        "ranked_samples": len(ranks),
        "first_at": first,
        "last_at": last,
        "started_at": started,
        "live_started_at": live_start,
        "live_ended_at": live_end,
        "livestream_status": latest_status(points),
        "duration_seconds": round(last - first, 1) if points else None,
        "peak_viewers": max(viewers) if viewers else None,
        "best_rank": min(ranks) if ranks else None,
        "category_switches": switches,
    }


def thin(points: list[dict], limit: int) -> list[dict]:
    """Reduce to `limit` points without losing the sparse ones.

    Rank is only measured on a full rank, so those points are rare and carry
    the most information — evenly sampling the whole series would throw them
    away first. Keep every rank point and observed status transition, then
    spread the remaining budget over the other samples, always keeping the
    first and last.
    """
    if limit <= 0 or len(points) <= limit:
        return list(points)
    keep: dict[int, dict] = {}
    previous_status = None
    for i, point in enumerate(points):
        state = point_status(point)
        if state is not None and state != previous_status:
            keep[i] = point
            previous_status = state
        if "r" in point:
            keep[i] = point
    keep[0] = points[0]
    keep[len(points) - 1] = points[-1]
    budget = limit - len(keep)
    rest = [i for i in range(len(points)) if i not in keep]
    if budget > 0 and rest:
        step = len(rest) / float(budget)
        for n in range(budget):
            index = rest[min(len(rest) - 1, int(n * step))]
            keep[index] = points[index]
    return [keep[i] for i in sorted(keep)]


class Sampler(threading.Thread):
    """Records viewers and chat every SAMPLE_SECONDS, for everything recorded.

    `streams` and `chat_stats` are callables so the sampler needs to know
    nothing about how recording or chat are wired up; `opener` and `clock`
    exist for tests.
    """

    def __init__(
        self,
        store: HistoryStore,
        *,
        every: int = SAMPLE_SECONDS,
        streams=None,
        chat_stats=None,
        opener=None,
        clock=_now,
    ) -> None:
        super().__init__(daemon=True, name="history-sampler")
        self.store = store
        self.every = every
        #: Everything to sample, asked for each tick. Without it only the one
        #: stream given to track() is sampled — several are recorded at once,
        #: and a dense viewer line is worth having for all of them, not just
        #: whichever the browser happens to be looking at.
        self._streams = streams
        self._chat_stats = chat_stats
        self._opener = opener
        self._clock = clock
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._video_id: str | None = None
        self.samples = 0
        self.last_error: str | None = None

    def track(self, video_id: object) -> None:
        """Follow this stream from now on, or nothing when given None."""
        key = str(video_id).strip() if video_id is not None else ""
        with self._lock:
            self._video_id = key or None

    @property
    def tracking(self) -> str | None:
        with self._lock:
            return self._video_id

    def stop(self) -> None:
        self._stop.set()

    def targets(self) -> list[str]:
        """Everything to sample this tick."""
        if self._streams is not None:
            try:
                found = [str(item) for item in (self._streams() or []) if item]
            except Exception as exc:  # noqa: BLE001 - a bad provider is not fatal
                self.last_error = str(exc) or exc.__class__.__name__
                found = []
            if found:
                return found
        one = self.tracking
        return [one] if one else []

    def sample_one(self, video_id: str) -> dict | None:
        reading = watching_state(video_id, self._opener)
        viewers = reading.get("v")
        point: dict = {"t": self._clock(), **reading}
        stats = None
        if self._chat_stats is not None:
            try:
                # Hand over the count just fetched: engagement is chatters as a
                # share of viewers, and without it the share cannot be worked
                # out at all.
                stats = self._chat_stats(video_id, viewers)
            except Exception as exc:  # noqa: BLE001 - chat must not break sampling
                self.last_error = str(exc)
        if isinstance(stats, dict) and stats.get("connected"):
            if stats.get("active_chatters") is not None:
                point["c"] = stats["active_chatters"]
            if stats.get("engagement_percent") is not None:
                point["e"] = stats["engagement_percent"]
            if stats.get("messages_per_minute") is not None:
                point["m"] = stats["messages_per_minute"]
        stored = self.store.record(video_id, point)
        if stored:
            self.samples += 1
        return stored

    def sample_once(self) -> dict | None:
        """Sample everything being recorded; return the first stream's point."""
        first = None
        for video_id in self.targets():
            stored = self.sample_one(video_id)
            if first is None:
                first = stored
        return first

    def run(self) -> None:
        while not self._stop.is_set():
            # Wait first: an ingest has just recorded a far better point, with
            # the rank included, so there is nothing to add for another cycle.
            if self._stop.wait(self.every):
                return
            try:
                self.sample_once()
            except Exception as exc:  # noqa: BLE001 - keep the thread alive
                self.last_error = str(exc) or exc.__class__.__name__
