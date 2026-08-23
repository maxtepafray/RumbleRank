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

from rumble_rank import APP_NAME, __version__
from rumble_rank._version import version_info
from rumble_rank.chat import ChatWatcher
from rumble_rank.history import HistoryStore, Sampler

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
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_SSL = ssl.create_default_context()

_lock = threading.Lock()
_write_lock = threading.Lock()
_latest: dict | None = None
_updated_at: str | None = None
_clients: list = []
#: At most one chat watcher runs, following whichever stream was ranked last.
_chat_lock = threading.Lock()
_chat: ChatWatcher | None = None
#: History: one store for every stream ever tracked, one sampler thread that
#: follows the current one. Both are created by build_server so that tests and
#: embedders can point them somewhere else, or switch them off entirely.
_history: HistoryStore | None = None
_sampler: Sampler | None = None


def history_store() -> HistoryStore | None:
    return _history


def start_history(directory=None, *, persist: bool = True, every: int = None) -> HistoryStore:
    """Create the store and start the sampler. Idempotent."""
    global _history, _sampler
    if _history is None:
        _history = HistoryStore(directory, persist=persist)
    if _sampler is None:
        kwargs = {"chat_stats": lambda: _chat_stats(_latest_viewers())}
        if every:
            kwargs["every"] = every
        _sampler = Sampler(_history, **kwargs)
        _sampler.start()
    return _history


def stop_history() -> None:
    global _sampler
    if _sampler is not None:
        _sampler.stop()
        _sampler = None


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
    chat = _chat_stats(payload.get("viewers")) or {}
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
            "s": watching.get("streamed_on_ts"),
            "cr": cats,
            # Which of those is the broad category rather than the game, so a
            # timeline can tell "Gaming" from whatever is being played.
            "cp": primary,
        },
    )


def _track_chat(payload: dict) -> None:
    """Point the chat watcher at the stream this snapshot is about.

    The ranker sends the chat id it read off the stream page. Re-ranking the
    same stream keeps the watcher (and its rolling window) alive; ranking a
    different one retires the old watcher, since only the tracked stream's chat
    is ever measured.
    """
    stream = payload.get("stream") or {}
    chat_id = stream.get("chat_id") or stream.get("video_id")
    api_base = stream.get("chat_api") or None
    global _chat
    with _chat_lock:
        if chat_id is None:
            if _chat is not None:
                _chat.stop()
                _chat = None
            return
        chat_id = str(chat_id)
        if _chat is not None and _chat.chat_id == chat_id:
            return
        if _chat is not None:
            _chat.stop()
        _chat = ChatWatcher(chat_id, api_base)
        _chat.start()


def _chat_stats(viewers: object = None) -> dict | None:
    """Chat activity, or None when nothing is being watched.

    Takes `viewers` rather than reading the snapshot itself: callers already
    hold _lock, which is not reentrant.
    """
    with _chat_lock:
        watcher = _chat
    if watcher is None:
        return None
    return watcher.stats(viewers)


def stop_chat() -> None:
    """Retire the chat watcher, if one is running."""
    global _chat
    with _chat_lock:
        if _chat is not None:
            _chat.stop()
            _chat = None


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
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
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
        "chat": _chat_stats(payload.get("viewers")),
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
    series = store.series(video_id, since=since or None, limit=points or None)
    if until:
        series = [p for p in series if p.get("t", 0) <= until]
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
        "category_switches": category_switches(series),
        "points": series,
        "count": len(series),
        "sample_seconds": sample_seconds,
        "persisted": bool(store and not store.disabled),
        "first_at": series[0]["t"] if series else None,
        "last_at": series[-1]["t"] if series else None,
    }


def history_index(store, *, tracked: str = "", sample_seconds: object = None) -> dict:
    """Every recording on disk, newest first, for the Recordings tab."""
    streams = []
    for entry in store.streams_detail():
        entry["tracked"] = bool(tracked) and str(entry.get("video_id")) == str(tracked)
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
            with _lock:
                viewers = (_latest or {}).get("viewers")
            stats = _chat_stats(viewers)
            if stats is None:
                return self._json(404, {"error": "no stream tracked yet"})
            return self._json(200, stats)
        if path == "/api/history":
            return self._history(parsed)
        if path == "/api/histories":
            return self._histories(parsed)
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
        points = _history.series(video_id, since=since or None, limit=limit or None)
        if until:
            points = [p for p in points if p.get("t", 0) <= until]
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
        if urlparse(self.path).path != "/api/ingest":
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
        if _sampler is not None:
            _sampler.track((payload.get("stream") or {}).get("video_id"))
        _broadcast({"updated_at": when, **payload})
        self._json(200, {"ok": True, "updated_at": when})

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


def build_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    quiet: bool = False,
    history: bool = True,
    history_dir=None,
) -> ThreadingHTTPServer:
    """Bind and return the server. Raises OSError if the port is unavailable."""
    handler = type("Handler", (Handler,), {"quiet": quiet})
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    if history:
        start_history(history_dir)
    return httpd


def main() -> int:
    from rumble_rank.cli import main as cli_main

    return cli_main()


if __name__ == "__main__":
    raise SystemExit(main())
