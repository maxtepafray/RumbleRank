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
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

WATCHING_NOW = "https://wn0.rumble.com/service.php?name=video.watching-now"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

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
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "rumble-rank" / "history"


def _now() -> float:
    return time.time()


def watching_now(video_id: int | str, opener=None) -> int | None:
    """Current viewers for a video, or None if the service will not say."""
    url = f"{WATCHING_NOW}&video_id={int(video_id)}"
    try:
        if opener is not None:
            payload = opener(url)
        else:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
    except (OSError, urllib.error.HTTPError, ValueError):
        return None
    data = (payload or {}).get("data") or {}
    count = data.get("num_watching_now", data.get("viewer_count"))
    try:
        return int(count)
    except (TypeError, ValueError):
        return None


class HistoryStore:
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
        if persist:
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                self.disabled = True

    # ---------------------------------------------------------------- files

    def _path(self, key: str) -> Path:
        return self.dir / f"{key}.jsonl"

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

    # --------------------------------------------------------------- record

    def record(self, video_id: object, point: dict) -> dict | None:
        """Store one sample. Keys with no value are dropped, not stored as null."""
        key = str(video_id or "").strip()
        if not key:
            return None
        entry = {"t": round(point.get("t") or _now(), 1)}
        for name in ("v", "r", "n", "e", "c", "m", "l", "s", "cp"):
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
        self, video_id: object, *, since: float | None = None, limit: int | None = None
    ) -> list[dict]:
        key = str(video_id or "").strip()
        if not key:
            return []
        with self._lock:
            if key not in self._loaded:
                self._points[key] = self._load(key)
                self._loaded.add(key)
            points = list(self._points.get(key) or [])
        if since:
            points = [p for p in points if p.get("t", 0) >= since]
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
        key = str(video_id or "").strip()
        if not key:
            return
        with self._lock:
            self._points.pop(key, None)
            self._loaded.discard(key)
        if not self.disabled:
            try:
                self._path(key).unlink(missing_ok=True)
            except OSError:
                pass


def thin(points: list[dict], limit: int) -> list[dict]:
    """Reduce to `limit` points without losing the sparse ones.

    Rank is only measured on a full rank, so those points are rare and carry
    the most information — evenly sampling the whole series would throw them
    away first. Keep every rank point, then spread the remaining budget over
    the viewer-only samples, always keeping the first and last.
    """
    if limit <= 0 or len(points) <= limit:
        return list(points)
    keep: dict[int, dict] = {}
    for i, point in enumerate(points):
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
    """Records viewers and chat for the tracked stream every SAMPLE_SECONDS.

    `chat_stats` is a callable so the sampler does not need to know how the chat
    watcher is wired up; `opener` and `clock` exist for tests.
    """

    def __init__(
        self,
        store: HistoryStore,
        *,
        every: int = SAMPLE_SECONDS,
        chat_stats=None,
        opener=None,
        clock=_now,
    ) -> None:
        super().__init__(daemon=True, name="history-sampler")
        self.store = store
        self.every = every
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

    def sample_once(self) -> dict | None:
        video_id = self.tracking
        if not video_id:
            return None
        viewers = watching_now(video_id, self._opener)
        point: dict = {"t": self._clock()}
        if viewers is not None:
            point["v"] = viewers
        stats = None
        if self._chat_stats is not None:
            try:
                stats = self._chat_stats()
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
