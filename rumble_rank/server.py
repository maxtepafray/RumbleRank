#!/usr/bin/env python3
"""Local Rumble Rank app + read-only JSON API.

Serves the UI, proxies Rumble (no Chrome extension required), and stores
snapshots for GET /api/latest and GET /api/stream.

  GET  /                UI
  GET  /proxy?url=      rumble.com fetch (localhost only)
  GET  /api/health
  GET  /api/version
  GET  /api/latest
  GET  /api/summary
  GET  /api/chat        live chat activity for the tracked stream
  GET  /api/history     viewers, rank and chat over time for one stream
  GET  /api/histories   every stream with a stored timeline
  GET  /api/climate     how much is live on Rumble, over time
  GET  /api/channels    channels being watched
  POST /api/channels    watch or unwatch a channel
  GET  /api/recording   what is being recorded headlessly
  POST /api/record      start recording a stream by URL
  GET  /api/history/export  one timeline as csv, json or jsonl
  GET  /api/stream      SSE
  POST /api/ingest

Run it with `python -m rumble_rank`; see rumble_rank/cli.py for options.
"""

from __future__ import annotations

import csv
import io
import json
import mimetypes
import ssl
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from rumble_rank import APP_NAME, __version__, agent
from rumble_rank._version import version_info
from rumble_rank.analytics import recording_report
from rumble_rank.chat import ChatWatcher
from rumble_rank import catalog
from rumble_rank.channels import Channels
from rumble_rank.channels import key as channel_key
from rumble_rank.climate import ClimateStore
from rumble_rank.climate import default_dir as climate_dir
from rumble_rank.history import HistoryStore, Sampler, latest_status
from rumble_rank.recorder import CHANNEL_EVERY, CLIMATE_EVERY, RANK_EVERY, Recorder

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

#: Web assets live beside this module so that a packaged build (AppImage, wheel,
#: zipapp) carries them along without a separate data path to configure.
WEB_ROOT = Path(__file__).resolve().parent / "web"

STATIC_NAMES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/app.js": "app.js",
    "/app.css": "app.css",
    "/favicon.ico": "icons/icon-32.png",
}
#: Anything under these prefixes is served straight from WEB_ROOT.
STATIC_DIRS = ("icons/",)
_SSL = ssl.create_default_context()

_lock = threading.Lock()
_write_lock = threading.Lock()
_latest: dict | None = None
_updated_at: str | None = None
_clients: list = []
#: A chat connection per recording, within reason: each is a live SSE stream
#: held open, so this is capped rather than unbounded.
MAX_CHAT_WATCHERS = 5
_chat_lock = threading.Lock()
_chats: dict[str, ChatWatcher] = {}
#: Which stream the UI is ranking — its chat is the one /api/chat answers about
#: by default, and the last one dropped when the cap bites.
_chat_primary: str | None = None
#: History: one store for every stream ever tracked, one sampler thread that
#: follows the current one. Both are created by build_server so that tests and
#: embedders can point them somewhere else, or switch them off entirely.
_history: HistoryStore | None = None
_sampler: Sampler | None = None
_recorder: Recorder | None = None
_climate: ClimateStore | None = None
_channels: Channels | None = None


def history_store() -> HistoryStore | None:
    return _history


def start_history(
    directory=None,
    *,
    persist: bool = True,
    every: int = None,
    headless: bool = True,
    rank_every: int = RANK_EVERY,
    climate_every: int = CLIMATE_EVERY,
    channel_every: int = CHANNEL_EVERY,
) -> HistoryStore:
    """Create the store and start the sampler. Idempotent."""
    global _history, _sampler, _recorder, _climate, _channels
    if _history is None:
        _history = HistoryStore(directory, persist=persist)
        # Beside the recordings, not among them: it describes this machine.
        agent.load(_history.dir.parent / "agent.json" if persist else None)
    if _sampler is None:
        kwargs = {"streams": _recording_ids, "chat_stats": _chat_stats_for_sampler}
        if every:
            kwargs["every"] = every
        _sampler = Sampler(_history, **kwargs)
        _sampler.start()
    if _climate is None:
        _climate = ClimateStore(climate_dir(_history.dir), persist=persist)
    if _channels is None:
        _channels = Channels(_history.dir.parent / "channels.json" if persist else None)
    if headless and _recorder is None:
        _recorder = Recorder(
            _history,
            every=rank_every,
            climate_every=climate_every,
            channel_every=channel_every,
            sampler=_sampler,
            climate_store=_climate,
            channels=_channels,
        )
        _recorder.start()
    return _history


def stop_history() -> None:
    global _sampler, _recorder
    if _recorder is not None:
        _recorder.stop()
        _recorder = None
    if _sampler is not None:
        _sampler.stop()
        _sampler = None


def record_stream(url_or_id: str) -> dict:
    """Start recording a stream from its URL — no browser involved.

    Reads the stream page for the identity and categories the recorder needs,
    which is the same page the front end reads when you paste a URL.
    """
    if _history is None or _recorder is None:
        return {"ok": False, "error": "recording is off"}
    target = str(url_or_id or "").strip()
    if not target:
        return {"ok": False, "error": "give a rumble.com stream URL"}
    if target.isdigit():
        url = None
        video_id = int(target)
        page = {}
    else:
        url = target if target.startswith("http") else catalog.absolute_url(target)
        if not _allowed_rumble(url):
            return {"ok": False, "error": "url must be https://rumble.com/…"}
        status, html = catalog.fetch_text(url)
        if status != 200 or not html:
            return {"ok": False, "error": f"could not read that page (HTTP {status})"}
        page = catalog.parse_stream_page(html, url)
        video_id = page.get("video_id")
        if not video_id:
            return {"ok": False, "error": "that page has no livestream on it"}
    live = catalog.watching_now(video_id)
    if not live:
        return {"ok": False, "error": "the watching-now service would not answer"}
    waiting = live.get("livestream_status") == catalog.STATUS_WAITING
    if not live["is_live"] and not waiting:
        return {"ok": False, "error": "that stream is not live"}
    stream = {
        # Recording a stream that has not started is the point of asking early.
        "waiting": waiting,
        "livestream_status": live.get("livestream_status"),
        "chat_id": page.get("chat_id"),
        "chat_api": page.get("chat_api"),
        "video_id": video_id,
        "url": page.get("url") or url,
        "slug": page.get("slug"),
        "title": page.get("title"),
        "channel": page.get("channel_name"),
        "primary_category_slug": page.get("primary_category_slug"),
        "secondary_category_slug": page.get("secondary_category_slug"),
    }
    _recorder.track(stream, rank_now=True)
    if waiting:
        _history.note(video_id, {"title": page.get("title"), "url": stream["url"]})
    if page.get("chat_id"):
        _track_chat({"stream": {"chat_id": page["chat_id"], "chat_api": page.get("chat_api")}})
    return {"ok": True, "recording": _recorder.status(), "viewers": live["viewers"]}


def resume_recording() -> dict | None:
    """On startup, pick the newest recording back up if its stream is still live.

    A reboot or an update should not leave a hole in a 24/7 channel's timeline,
    and the machine may have no browser open at all.
    """
    if _history is None or _recorder is None:
        return None
    for entry in _history.streams_detail()[:5]:
        url = entry.get("url")
        if not url or entry.get("ended_at"):
            continue
        # Only something recorded recently is worth a request.
        if not entry.get("last_at") or time.time() - entry["last_at"] > 6 * 3600:
            continue
        live = catalog.watching_now(entry["video_id"])
        if not live or not live["is_live"]:
            continue
        _recorder.track(
            {
                "video_id": int(entry["video_id"]),
                "url": url,
                "slug": entry.get("slug"),
                "title": entry.get("title"),
                "channel": entry.get("channel"),
            },
            rank_now=True,
        )
        return _recorder.status()
    return None


def _latest_viewers() -> object:
    with _lock:
        return (_latest or {}).get("viewers")


def _record_snapshot(payload: dict) -> None:
    """Put a ranked snapshot on the timeline.

    This is the only place rank reaches the history: it costs a full catalog
    walk, so it is recorded when the ranker offers one rather than sampled.
    """
    if _history is None:
        return
    stream = payload.get("stream") or {}
    video_id = stream.get("video_id")
    if video_id is None:
        return
    cats = {}
    primary = None
    for cat in payload.get("category_ranks") or []:
        if cat.get("slug") and cat.get("rank") is not None:
            cats[cat["slug"]] = cat["rank"]
            if cat.get("role") == "primary":
                primary = cat["slug"]
    watching = payload.get("watching") or {}
    labels = {}
    for cat in payload.get("category_ranks") or []:
        if cat.get("slug"):
            labels[cat["slug"]] = cat.get("label") or cat["slug"]
    _history.note(
        video_id,
        {
            "title": stream.get("title"),
            "channel": stream.get("channel_name"),
            "url": stream.get("url"),
            "slug": stream.get("slug"),
            "categories": labels,
        },
    )
    chat = _chat_stats((payload.get("stream") or {}).get("video_id"), payload.get("viewers")) or {}
    # A watcher that has not connected yet reports zeros; recording those would
    # draw a chat outage at the start of every stream that never happened.
    if not chat.get("connected"):
        chat = {}
    _history.record(
        video_id,
        {
            "t": payload.get("fetched_at"),
            "v": payload.get("viewers"),
            "r": payload.get("rank"),
            "n": payload.get("catalog_size"),
            "l": stream.get("likes"),
            "e": chat.get("engagement_percent"),
            "c": chat.get("active_chatters"),
            "m": chat.get("messages_per_minute"),
            # When the stream went live, so a timeline reloaded from disk can
            # still say how far into the run each point is.
            "s": watching.get("streamed_on_ts") if watching.get("is_live") else None,
            "st": watching.get("livestream_status"),
            "cr": cats,
            # Which of those is the broad category rather than the game, so a
            # timeline can tell "Gaming" from whatever is being played.
            "cp": primary,
        },
    )


def _track_chat(payload: dict) -> None:
    """Watch the chat of the stream this snapshot is about.

    The stream being ranked becomes the primary — the one /api/chat answers
    about — but its watcher is one of several: everything being recorded gets
    chat of its own, so a timeline recorded headlessly is not missing half its
    metrics.
    """
    stream = payload.get("stream") or {}
    video_id = stream.get("video_id")
    chat_id = stream.get("chat_id") or video_id
    global _chat_primary
    if chat_id is None:
        return
    key = str(video_id or chat_id)
    with _chat_lock:
        _chat_primary = key
    _watch_chat(key, chat_id, stream.get("chat_api"))


def _watch_chat(key: str, chat_id: object, api_base: object = None) -> ChatWatcher | None:
    """Ensure a chat connection for this stream, retiring the oldest if full."""
    with _chat_lock:
        found = _chats.get(key)
        if found is not None and found.chat_id == str(chat_id):
            return found
        if found is not None:
            found.stop()
        if len(_chats) >= MAX_CHAT_WATCHERS:
            # Drop something that is not the stream being looked at.
            for other in list(_chats):
                if other != _chat_primary and other != key:
                    _chats.pop(other).stop()
                    break
            else:
                return None
        watcher = ChatWatcher(str(chat_id), api_base)
        _chats[key] = watcher
        watcher.start()
        return watcher


def _sync_chat_watchers() -> None:
    """Keep the pool matched to what is being recorded."""
    if _recorder is None:
        return
    recording = _recorder.recordings()
    wanted = {}
    for item in recording:
        key = str(item.get("video_id"))
        chat_id = item.get("chat_id") or item.get("video_id")
        if chat_id and not item.get("waiting"):
            wanted[key] = (chat_id, item.get("chat_api"))
    with _chat_lock:
        stale = [key for key in _chats if key not in wanted and key != _chat_primary]
    for key in stale:
        with _chat_lock:
            watcher = _chats.pop(key, None)
        if watcher is not None:
            watcher.stop()
    for key, (chat_id, api_base) in wanted.items():
        _watch_chat(key, chat_id, api_base)


def _recording_ids() -> list[str]:
    """What the sampler should be sampling: everything being recorded."""
    _sync_chat_watchers()
    if _recorder is not None:
        found = [str(item.get("video_id")) for item in _recorder.recordings() if item.get("video_id")]
        if found:
            return found
    tracked = _tracked_id()
    return [tracked] if tracked else []


def _chat_stats(video_id: object = None, viewers: object = None) -> dict | None:
    """Chat activity for one stream, or None when nothing is watching it.

    Defaults to the stream being ranked. Takes `viewers` rather than reading the
    snapshot itself: callers already hold _lock, which is not reentrant.
    """
    with _chat_lock:
        key = str(video_id) if video_id is not None else _chat_primary
        watcher = _chats.get(key) if key else None
    if watcher is None:
        return None
    return watcher.stats(viewers)


def _chat_stats_for_sampler(video_id: object, viewers: object = None) -> dict | None:
    """What the sampler asks, per stream it is sampling."""
    return _chat_stats(video_id, viewers)


def stop_chat() -> None:
    """Retire every chat watcher."""
    global _chat_primary
    with _chat_lock:
        watchers = list(_chats.values())
        _chats.clear()
        _chat_primary = None
    for watcher in watchers:
        watcher.stop()


def _write_sse(handler: BaseHTTPRequestHandler, blob: bytes) -> None:
    with _write_lock:
        handler.wfile.write(blob)
        handler.wfile.flush()


def _allowed_rumble(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host == "rumble.com" or host.endswith(".rumble.com")


def _proxy_fetch(url: str) -> tuple[int, str, bytes, str]:
    req = urllib.request.Request(url, headers=agent.headers())
    try:
        with urllib.request.urlopen(req, timeout=25, context=_SSL) as resp:
            return resp.status, resp.geturl(), resp.read(), resp.headers.get_content_type()
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp else b""
        ctype = "text/html; charset=utf-8"
        if exc.headers:
            ctype = exc.headers.get("Content-Type") or ctype
        return exc.code, url, body, ctype


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _summary(payload: dict) -> dict:
    cats = []
    for c in payload.get("category_ranks") or []:
        cats.append(
            {
                "label": c.get("label"),
                "slug": c.get("slug"),
                "rank": c.get("rank"),
                "catalog_size": c.get("catalog_size"),
                "estimated": c.get("estimated"),
                "viewer_share": c.get("viewer_share"),
                "likes": c.get("likes"),
                "like_rank": c.get("like_rank"),
                "like_catalog_size": c.get("like_catalog_size"),
                "like_share": c.get("like_share"),
            }
        )
    return {
        "updated_at": _updated_at,
        "chat": _chat_stats((payload.get("stream") or {}).get("video_id"), payload.get("viewers")),
        "stream": payload.get("stream"),
        "watching": payload.get("watching"),
        "viewers": payload.get("viewers"),
        "rank": payload.get("rank"),
        "catalog_size": payload.get("catalog_size"),
        "estimated": payload.get("estimated"),
        "viewer_share": payload.get("viewer_share"),
        "category_ranks": cats,
        "fetched_at": payload.get("fetched_at"),
        "editor_picks": (
            {
                "listed": (payload.get("editor_picks") or {}).get("listed"),
                "beaten": (payload.get("editor_picks") or {}).get("beaten"),
                "others": (payload.get("editor_picks") or {}).get("others"),
                "total_live": (payload.get("editor_picks") or {}).get("total_live"),
            }
            if payload.get("editor_picks")
            else None
        ),
    }


def _number(query: dict, name: str, fallback: float) -> float:
    try:
        return float((query.get(name) or [""])[0])
    except (TypeError, ValueError):
        return fallback


def _tracked_id() -> str:
    with _lock:
        return str(((_latest or {}).get("stream") or {}).get("video_id") or "")


def _tracked_start() -> object:
    with _lock:
        return ((_latest or {}).get("watching") or {}).get("streamed_on_ts")


def category_switches(points: list[dict]) -> list[dict]:
    """Where the stream changed what it was filed under — swapping games,
    usually. Derived from the points rather than stored separately: each ranked
    point carries the categories it was ranked in."""
    switches = []
    previous = None
    for point in points:
        cats = point.get("cr")
        if not isinstance(cats, dict):
            continue
        slugs = sorted(cats)
        if previous is not None and slugs != previous:
            switches.append(
                {
                    "t": point["t"],
                    "added": [s for s in slugs if s not in previous],
                    "removed": [s for s in previous if s not in slugs],
                }
            )
        previous = slugs
    return switches


def history_payload(
    store,
    video_id: str,
    *,
    since: float = 0,
    until: float = 0,
    points: int = 600,
    tracked: str = "",
    latest_start: object = None,
    sample_seconds: object = None,
) -> dict:
    """One stream's timeline, as /api/history serves it."""
    series = store.series(video_id, since=since or None, until=until or None, limit=points or None)
    started_at = None
    for point in reversed(series):
        if point.get("s"):
            started_at = point["s"]
            break
    # Only the tracked stream may borrow the live snapshot's start; a past
    # recording that did so would be drawn against a run it was never part of.
    if started_at is None and tracked and str(video_id) == str(tracked):
        started_at = latest_start
    return {
        "video_id": str(video_id),
        "tracked": bool(tracked) and str(video_id) == str(tracked),
        "stream": store.meta(video_id),
        "started_at": started_at,
        "report": recording_report(store.series(video_id), sample_seconds or 30),
        "category_switches": category_switches(series),
        "livestream_status": latest_status(series),
        "points": series,
        "count": len(series),
        "sample_seconds": sample_seconds,
        "persisted": bool(store and not store.disabled),
        "first_at": series[0]["t"] if series else None,
        "last_at": series[-1]["t"] if series else None,
    }


def history_index(
    store, *, tracked: str = "", sample_seconds: object = None, recording: dict | None = None
) -> dict:
    """Every recording on disk, newest first, for the Recordings tab.

    `recording` says which of them are being written to right now, which is the
    difference between a timeline you can read and one you can watch.
    """
    live = recording or {}
    streams = []
    for entry in store.streams_detail():
        key = str(entry.get("video_id"))
        entry["tracked"] = bool(tracked) and key == str(tracked)
        entry["recording"] = key in live
        state = entry.get("livestream_status")
        if state is None and key in live:
            state = live[key].get("livestream_status")
            if state is None and live[key].get("waiting") is True:
                state = 1
        entry["livestream_status"] = state
        entry["waiting"] = state == 1
        if key in live and live[key].get("from_channel"):
            entry["from_channel"] = live[key]["from_channel"]
        streams.append(entry)
    return {
        "tracked": tracked or None,
        "sample_seconds": sample_seconds,
        "persisted": bool(store and not store.disabled),
        "count": len(streams),
        "streams": streams,
    }


#: Fixed columns, in the order a spreadsheet reads best.
CSV_COLUMNS = (
    ("t", "t"),
    ("v", "viewers"),
    ("r", "rank"),
    ("n", "catalog_size"),
    ("l", "likes"),
    ("c", "chatters"),
    ("e", "engagement_percent"),
    ("m", "messages_per_min"),
    ("cp", "primary_category"),
)


def history_csv(points: list[dict]) -> str:
    """A series as CSV: the fixed columns, then one per category seen.

    A column per slug rather than "primary/sub" columns, because deciding which
    is which lives in the chart's own logic; splitting them here would mean a
    second copy of that judgement drifting out of step with the first.
    """
    slugs = []
    for point in points:
        for slug in sorted(point.get("cr") or {}):
            if slug not in slugs:
                slugs.append(slug)
    started = None
    for point in points:
        if point.get("s"):
            started = point["s"]
            break
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["t", "iso", "elapsed_seconds"]
        + [name for _, name in CSV_COLUMNS if name != "t"]
        + [f"rank:{slug}" for slug in slugs]
    )
    for point in points:
        when = point.get("t")
        row = [
            when,
            datetime.fromtimestamp(when, timezone.utc).isoformat() if when else "",
            round(when - started, 1) if (when and started) else "",
        ]
        row += [point.get(key, "") for key, name in CSV_COLUMNS if name != "t"]
        cats = point.get("cr") or {}
        row += [cats.get(slug, "") for slug in slugs]
        writer.writerow(row)
    return buffer.getvalue()


def _broadcast(payload: dict) -> None:
    line = f"event: rank\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
    blob = line.encode("utf-8")
    dead = []
    with _lock:
        clients = list(_clients)
    for handler in clients:
        try:
            _write_sse(handler, blob)
        except OSError:
            dead.append(handler)
    if dead:
        with _lock:
            for handler in dead:
                if handler in _clients:
                    _clients.remove(handler)


class Handler(BaseHTTPRequestHandler):
    server_version = f"rumble-rank/{__version__}"
    quiet = False

    def log_message(self, fmt: str, *args: object) -> None:
        if not self.quiet:
            print(f"{self.client_address[0]}  {fmt % args}")

    def log_error(self, fmt: str, *args: object) -> None:
        print(f"{self.client_address[0]}  {fmt % args}")

    def _local(self) -> bool:
        return self.client_address[0] in {"127.0.0.1", "::1"}

    def _send(
        self, status: int, body: bytes, content_type: str, headers: dict | None = None
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/proxy":
            return self._proxy(parsed)
        if path in STATIC_NAMES:
            return self._static(STATIC_NAMES[path])
        if path.startswith("/") and any(
            path[1:].startswith(prefix) for prefix in STATIC_DIRS
        ):
            return self._static(path[1:])
        if path == "/api/version":
            return self._json(200, {"name": APP_NAME, **version_info()})
        if path == "/api/health":
            with _lock:
                has = _latest is not None
                when = _updated_at
            return self._json(200, {"ok": True, "has_snapshot": has, "updated_at": when})
        if path == "/api/latest":
            with _lock:
                if _latest is None:
                    return self._json(404, {"error": "no snapshot yet"})
                return self._json(200, {"updated_at": _updated_at, **_latest})
        if path == "/api/summary":
            with _lock:
                if _latest is None:
                    return self._json(404, {"error": "no snapshot yet"})
                return self._json(200, _summary(_latest))
        if path == "/api/chat":
            asked = (parse_qs(parsed.query).get("video_id") or [""])[0].strip()
            with _lock:
                viewers = (_latest or {}).get("viewers")
            stats = _chat_stats(asked or None, viewers)
            if stats is None:
                return self._json(404, {"error": "no stream tracked yet"})
            return self._json(200, stats)
        if path == "/api/history":
            return self._history(parsed)
        if path == "/api/histories":
            return self._histories(parsed)
        if path == "/api/climate":
            if _climate is None:
                return self._json(404, {"error": "recording is off"})
            query = parse_qs(parsed.query)
            window = _number(query, "minutes", 0)
            since = _number(query, "since", 0) or (time.time() - window * 60 if window else 0)
            points = _climate.series_climate(
                since=since or None, limit=int(_number(query, "points", 600)) or None
            )
            return self._json(
                200,
                {
                    "points": points,
                    "count": len(points),
                    "buckets": [
                        {"min": low, "max": high} for low, high in catalog.CLIMATE_BUCKETS
                    ],
                    "sample_seconds": _recorder.every if _recorder else None,
                    "first_at": points[0]["t"] if points else None,
                    "last_at": points[-1]["t"] if points else None,
                    "persisted": bool(_climate and not _climate.disabled),
                },
            )
        if path == "/api/channels":
            if _channels is None:
                return self._json(404, {"error": "recording is off"})
            watching = _channels.all()
            live = _recorder.recordings() if _recorder else []
            by_channel = {}
            for item in live:
                for known in (item.get("from_channel"), item.get("channel_url")):
                    if known:
                        by_channel[channel_key(known) or ""] = item.get("video_id")
            being_recorded = {str(item.get("video_id")) for item in live}
            for item in watching:
                # Either this channel's stream was picked up from the watch
                # list, or it is being recorded for some other reason — resumed
                # on startup, say — and is still this channel's stream.
                item["recording_now"] = by_channel.get(channel_key(item.get("url")) or "") or (
                    item.get("last_video_id")
                    if str(item.get("last_video_id")) in being_recorded
                    else None
                )
                if item["recording_now"]:
                    active = next((r for r in live if str(r.get("video_id")) == str(item["recording_now"])), {})
                    state = (_history.summary(item["recording_now"]) if _history else {}).get("livestream_status")
                    if state is None:
                        state = active.get("livestream_status")
                        if state is None and active.get("waiting"):
                            state = 1
                    item["livestream_status"] = state
                    item["waiting"] = state == 1
            return self._json(
                200,
                {
                    "channels": watching,
                    "count": len(watching),
                    # Watching is done by the recorder. Without one, a watch
                    # list is a list and nothing more, and saying so beats
                    # leaving someone waiting for a stream to be noticed.
                    "watching": _recorder is not None,
                    "channel_every": _recorder.channel_every if _recorder else None,
                },
            )
        if path == "/api/recording":
            if _recorder is None:
                return self._json(404, {"error": "recording is off"})
            return self._json(200, _recorder.status())
        if path == "/api/history/export":
            return self._export(parsed)
        if path == "/api/stream":
            return self._sse()
        self._json(404, {"error": "not found"})

    def _history(self, parsed) -> None:
        if _history is None:
            return self._json(404, {"error": "history is off"})
        query = parse_qs(parsed.query)
        video_id = (query.get("video_id") or [""])[0].strip() or _tracked_id()
        if not video_id:
            return self._json(404, {"error": "no stream tracked yet"})
        window = _number(query, "minutes", 0)
        payload = history_payload(
            _history,
            video_id,
            since=_number(query, "since", 0) or (time.time() - window * 60 if window else 0),
            until=_number(query, "until", 0),
            points=int(_number(query, "points", 600)),
            tracked=_tracked_id(),
            latest_start=_tracked_start(),
            sample_seconds=_sampler.every if _sampler else None,
        )
        self._json(200, payload)

    def _histories(self, parsed) -> None:
        if _history is None:
            return self._json(404, {"error": "history is off"})
        self._json(
            200,
            history_index(
                _history,
                tracked=_tracked_id(),
                sample_seconds=_sampler.every if _sampler else None,
                recording={
                    str(item.get("video_id")): item
                    for item in (_recorder.recordings() if _recorder else [])
                },
            ),
        )

    def _export(self, parsed) -> None:
        if _history is None:
            return self._json(404, {"error": "history is off"})
        query = parse_qs(parsed.query)
        video_id = (query.get("video_id") or [""])[0].strip() or _tracked_id()
        if not video_id:
            return self._json(404, {"error": "no stream tracked yet"})
        shape = ((query.get("format") or ["csv"])[0]).strip().lower()
        if shape not in {"csv", "json", "jsonl"}:
            return self._json(400, {"error": "format must be csv, json or jsonl"})
        window = _number(query, "minutes", 0)
        since = _number(query, "since", 0) or (time.time() - window * 60 if window else 0)
        until = _number(query, "until", 0)
        # An export is not a chart: no thinning unless it is asked for.
        limit = int(_number(query, "points", 0))
        points = _history.series(video_id, since=since or None, until=until or None, limit=limit or None)
        if not points:
            return self._json(404, {"error": "nothing recorded for that stream"})
        meta = _history.meta(video_id)
        stem = str(meta.get("slug") or video_id)
        when = datetime.fromtimestamp(points[-1]["t"], timezone.utc).strftime("%Y%m%d-%H%M")
        name = f"rumble-rank-{stem}-{when}.{shape}"
        if shape == "csv":
            body = history_csv(points).encode("utf-8")
            ctype = "text/csv; charset=utf-8"
        elif shape == "jsonl":
            body = ("\n".join(json.dumps(p, separators=(",", ":")) for p in points) + "\n").encode(
                "utf-8"
            )
            ctype = "application/x-ndjson; charset=utf-8"
        else:
            payload = history_payload(
                _history,
                video_id,
                since=since,
                until=until,
                points=limit,
                tracked=_tracked_id(),
                latest_start=_tracked_start(),
                sample_seconds=_sampler.every if _sampler else None,
            )
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            ctype = "application/json; charset=utf-8"
        self._send(200, body, ctype, {"Content-Disposition": f'attachment; filename="{name}"'})

    def _static(self, name: str) -> None:
        """Serve a UI asset — and take the browser's word for who it is.

        The requests this server makes on the user's behalf should look like the
        browser sitting in front of it, not like a user agent frozen at whatever
        Chrome was current when this was written. Only real page loads count:
        the API is full of curl.
        """
        agent.remember(self.headers.get("User-Agent"), self.headers.get("Accept-Language"))
        file_path = (WEB_ROOT / name).resolve()
        if not file_path.is_relative_to(WEB_ROOT) or not file_path.is_file():
            return self._json(404, {"error": f"missing {name}"})
        data = file_path.read_bytes()
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if name.endswith(".js"):
            mime = "text/javascript; charset=utf-8"
        elif name.endswith(".css"):
            mime = "text/css; charset=utf-8"
        elif name.endswith(".html"):
            mime = "text/html; charset=utf-8"
        self._send(200, data, mime)

    def _proxy(self, parsed) -> None:
        if not self._local():
            return self._json(403, {"error": "proxy is localhost only"})
        target = (parse_qs(parsed.query).get("url") or [""])[0]
        if not _allowed_rumble(target):
            return self._json(400, {"error": "url must be https://rumble.com/…"})
        status, final, body, ctype = _proxy_fetch(target)
        self.send_response(status)
        self.send_header("Content-Type", ctype or "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("X-Final-Url", final)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/record":
            return self._record()
        if path == "/api/channels":
            return self._channels()
        if path != "/api/ingest":
            return self._json(404, {"error": "not found"})
        if not self._local():
            return self._json(403, {"error": "ingest is localhost only"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 20_000_000:
            return self._json(400, {"error": "invalid body"})
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return self._json(400, {"error": "invalid json"})
        if not isinstance(payload, dict):
            return self._json(400, {"error": "expected an object"})
        when = _now()
        with _lock:
            global _latest, _updated_at
            _latest = payload
            _updated_at = when
        _track_chat(payload)
        _record_snapshot(payload)
        stream = payload.get("stream") or {}
        if _recorder is not None and stream.get("video_id"):
            # The browser has just walked the catalog; the recorder picks up
            # from its own cadence rather than repeating that work now.
            _recorder.track(
                {
                    "video_id": stream.get("video_id"),
                    "url": stream.get("url"),
                    "slug": stream.get("slug"),
                    "title": stream.get("title"),
                    "channel": stream.get("channel_name"),
                    "primary_category_slug": stream.get("primary_category_slug"),
                    "secondary_category_slug": stream.get("secondary_category_slug"),
                }
            )
        elif _sampler is not None:
            _sampler.track(stream.get("video_id"))
        _broadcast({"updated_at": when, **payload})
        self._json(200, {"ok": True, "updated_at": when})

    def _record(self) -> None:
        """Start recording a stream by URL, with no browser involved."""
        if not self._local():
            return self._json(403, {"error": "recording is localhost only"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 8_000:
            return self._json(400, {"error": "expected {\"url\": \"https://rumble.com/…\"}"})
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._json(400, {"error": "invalid json"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "expected an object"})
        result = record_stream(body.get("url") or body.get("video_id") or "")
        return self._json(200 if result.get("ok") else 400, result)

    def _channels(self) -> None:
        """Add or remove a watched channel. Localhost only, like ingest."""
        if not self._local():
            return self._json(403, {"error": "watching is localhost only"})
        if _channels is None:
            return self._json(404, {"error": "recording is off"})
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 8_000:
            return self._json(400, {"error": 'expected {"url": "https://rumble.com/c/…"}'})
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._json(400, {"error": "invalid json"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "expected an object"})
        url = body.get("url")
        if body.get("remove"):
            removed = _channels.remove(url)
            return self._json(200 if removed else 404, {"ok": removed, "channels": _channels.all()})
        added = _channels.add(url, body.get("name"))
        if not added:
            return self._json(
                400, {"error": "give a channel URL like https://rumble.com/c/Name"}
            )
        return self._json(200, {"ok": True, "channel": added, "channels": _channels.all()})

    def _sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        with _lock:
            _clients.append(self)
            snapshot = None
            if _latest is not None:
                snapshot = {"updated_at": _updated_at, **_latest}
        try:
            _write_sse(self, b": connected\n\n")
            if snapshot:
                line = f"event: rank\ndata: {json.dumps(snapshot, ensure_ascii=False)}\n\n"
                _write_sse(self, line.encode("utf-8"))
            while True:
                time.sleep(15)
                _write_sse(self, b": keepalive\n\n")
        except OSError:
            pass
        finally:
            with _lock:
                if self in _clients:
                    _clients.remove(self)


def tray_status() -> dict:
    """What the tray icon needs to know, without it reaching into the recorder."""
    if not _recorder:
        return {"recordings": [], "tracking": None}
    return {
        "recordings": _recorder.recordings(),
        "tracking": _recorder.tracking,
    }


def build_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    quiet: bool = False,
    history: bool = True,
    history_dir=None,
    headless: bool = True,
    rank_every: int = RANK_EVERY,
    climate_every: int = CLIMATE_EVERY,
    channel_every: int = CHANNEL_EVERY,
) -> ThreadingHTTPServer:
    """Bind and return the server. Raises OSError if the port is unavailable."""
    handler = type("Handler", (Handler,), {"quiet": quiet})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    if history:
        start_history(
            history_dir,
            headless=headless,
            rank_every=rank_every,
            climate_every=climate_every,
            channel_every=channel_every,
        )
        if headless:
            # A reboot or an update should not leave a hole in a timeline.
            threading.Thread(target=resume_recording, daemon=True).start()
    return httpd


def main() -> int:
    from rumble_rank.cli import main as cli_main

    return cli_main()


if __name__ == "__main__":
    raise SystemExit(main())
