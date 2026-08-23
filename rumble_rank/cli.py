"""Command line front end: parse options, start the server, open a browser."""

from __future__ import annotations

import argparse
import errno
import os
import signal
import sys
import threading
import webbrowser

from rumble_rank import APP_NAME, __version__
from rumble_rank.history import default_dir
from rumble_rank.recorder import CHANNEL_EVERY, CLIMATE_EVERY, RANK_EVERY
from rumble_rank.server import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    build_server,
    record_stream,
    stop_history,
)


def _env_int(name: str, fallback: int) -> int:
    raw = os.environ.get(name)
    if not raw:
        return fallback
    try:
        return int(raw)
    except ValueError:
        return fallback


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="rumble-rank",
        description=f"{APP_NAME} — local app and read-only JSON API.",
    )
    p.add_argument(
        "--host",
        default=os.environ.get("RUMBLE_RANK_HOST", DEFAULT_HOST),
        help="interface to bind (default: %(default)s)",
    )
    p.add_argument(
        "--port",
        type=int,
        default=_env_int("RUMBLE_RANK_PORT", DEFAULT_PORT),
        help="port to bind (default: %(default)s)",
    )
    p.add_argument(
        "--no-browser",
        dest="browser",
        action="store_false",
        help="do not open a browser tab on start (implied when not on a desktop)",
    )
    p.add_argument(
        "--no-history",
        dest="history",
        action="store_false",
        help="do not record or store a timeline for the tracked stream",
    )
    p.add_argument(
        "--history-dir",
        default=os.environ.get("RUMBLE_RANK_HISTORY_DIR"),
        help=f"where timelines are stored (default: {default_dir()})",
    )
    p.add_argument(
        "--no-headless",
        dest="headless",
        action="store_false",
        help="do not keep recording rank when no browser is open",
    )
    p.add_argument(
        "--rank-every",
        type=int,
        default=_env_int("RUMBLE_RANK_RANK_EVERY", RANK_EVERY),
        help="seconds between headless catalog walks (default: %(default)s)",
    )
    p.add_argument(
        "--climate-every",
        type=int,
        default=_env_int("RUMBLE_RANK_CLIMATE_EVERY", CLIMATE_EVERY),
        help="seconds between readings of the whole site (default: %(default)s)",
    )
    p.add_argument(
        "--channel-every",
        type=int,
        default=_env_int("RUMBLE_RANK_CHANNEL_EVERY", CHANNEL_EVERY),
        help="seconds between asking watched channels what is on (default: %(default)s)",
    )
    p.add_argument(
        "--watch",
        metavar="CHANNEL_URL",
        action="append",
        help="watch a channel and record its streams when it goes live (repeatable)",
    )
    p.add_argument(
        "--record",
        metavar="URL",
        help="start recording this stream immediately, browser or not",
    )
    p.add_argument(
        "--quiet",
        action="store_true",
        help="only log errors, not every request",
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"{APP_NAME} {__version__}",
    )
    return p


def _headless() -> bool:
    """True when there is no desktop to open a browser on.

    Only Unix-likes advertise a display through the environment; Windows and
    macOS always have one, so checking DISPLAY there would wrongly suppress the
    browser on every launch.
    """
    if sys.platform.startswith(("win", "darwin", "cygwin")):
        return False
    return not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _open_browser(url: str) -> None:
    def go() -> None:
        try:
            webbrowser.open_new_tab(url)
        except Exception:  # a missing browser must never take the server down
            pass

    threading.Timer(0.4, go).start()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    try:
        httpd = build_server(
            args.host,
            args.port,
            quiet=args.quiet,
            history=args.history,
            history_dir=args.history_dir,
            headless=args.headless,
            rank_every=args.rank_every,
            climate_every=args.climate_every,
            channel_every=args.channel_every,
        )
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(
                f"Port {args.port} is already in use — {APP_NAME} may be running "
                f"already at http://{args.host}:{args.port}/\n"
                f"Use --port to pick another one.",
                file=sys.stderr,
            )
            return 1
        print(f"Cannot bind {args.host}:{args.port} — {exc}", file=sys.stderr)
        return 1

    shown = "localhost" if args.host in {"127.0.0.1", "0.0.0.0", "::1"} else args.host
    url = f"http://{shown}:{args.port}/"

    print(f"{APP_NAME} {__version__}")
    print(f"  app  {url}")
    print(f"  api  {url}api/summary  {url}api/latest  {url}api/stream")
    if args.history:
        print(f"  data  {args.history_dir or default_dir()}")
    print("  stop  Ctrl+C")

    for channel in args.watch or []:
        from rumble_rank.server import _channels

        added = _channels.add(channel) if _channels else None
        print(f"  watch {added['url']}" if added else f"  watch not a channel URL: {channel}",
              file=sys.stdout if added else sys.stderr)

    if args.record:
        started = record_stream(args.record)
        if started.get("ok"):
            recording = started["recording"]
            print(f"  rec  {recording.get('title') or recording.get('video_id')}"
                  f" · every {recording['rank_every']}s")
        else:
            print(f"  rec  not recording: {started.get('error')}", file=sys.stderr)

    if args.browser and not _headless():
        _open_browser(url)

    stop = threading.Event()

    def shutdown(_signum: int, _frame: object) -> None:
        stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, shutdown)
        except (ValueError, OSError):  # not on the main thread, or unsupported
            pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_history()
        httpd.server_close()

    print("\nStopped.")
    return 0
