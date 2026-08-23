"""Command line front end: parse options, start the server, open a browser."""

from __future__ import annotations

import argparse
import atexit
import errno
import os
import socket
import signal
import sys
import threading
import time
import webbrowser

from rumble_rank import APP_NAME, __version__, daemon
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
        "--daemon",
        action="store_true",
        help="detach and keep running in the background",
    )
    p.add_argument(
        "--no-tray",
        dest="tray",
        action="store_false",
        help="do not put an icon in the system tray",
    )
    p.add_argument(
        "command",
        nargs="?",
        choices=("start", "stop", "restart", "status", "autostart"),
        help="start (the default), stop or ask after a background instance; "
             "autostart writes or removes the login entry (with --off)",
    )
    p.add_argument(
        "--off",
        action="store_true",
        help="with autostart: remove the login entry instead of writing it",
    )
    p.add_argument(
        # Windows cannot fork, so --daemon re-runs this program detached and
        # the copy that is already detached is told so with this.
        "--detached-child",
        action="store_true",
        help=argparse.SUPPRESS,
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


#: Options that carry a value, for rebuilding the command line for the child.
_VALUE_FLAGS = (
    "--host", "--port", "--history-dir", "--rank-every", "--climate-every",
    "--channel-every", "--record",
)


def _child_argv(args) -> list[str]:
    """This same command, aimed at the detached copy.

    Rebuilt from the parsed arguments rather than copied from sys.argv, so that
    a value given as --port=8765 and one given as --port 8765 produce the same
    child, and nothing arrives twice.
    """
    argv = [daemon.windowless_python(), "-m", "rumble_rank", "--detached-child",
            "--no-browser", "--host", args.host, "--port", str(args.port),
            "--rank-every", str(args.rank_every),
            "--climate-every", str(args.climate_every),
            "--channel-every", str(args.channel_every)]
    if args.history_dir:
        argv += ["--history-dir", str(args.history_dir)]
    if not args.history:
        argv.append("--no-history")
    if not args.headless:
        argv.append("--no-headless")
    if not args.tray:
        argv.append("--no-tray")
    if args.quiet:
        argv.append("--quiet")
    if args.record:
        argv += ["--record", args.record]
    for channel in args.watch or []:
        argv += ["--watch", channel]
    return argv


def _port_in_use(host: str, port: int) -> str | None:
    """A message if the port is taken, None if it is free right now."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind((host, port))
    except OSError as failure:
        if failure.errno == errno.EADDRINUSE:
            return (f"Port {port} is already in use — {APP_NAME} may be running "
                    f"already at http://{host}:{port}/")
        return f"Cannot bind {host}:{port} — {failure}"
    finally:
        probe.close()
    return None


def _control(args) -> int | None:
    """The commands that talk to an instance instead of being one.

    None means "carry on and be the server"; anything else is an exit code.
    """
    command = args.command or "start"
    if command == "status":
        state = daemon.status()
        if state["running"]:
            print(f"{APP_NAME} is running — pid {state['pid']}")
            print(f"  log  {state['log']}")
        else:
            print(f"{APP_NAME} is not running")
        print(f"  login  {'on' if daemon.autostart_is_on() else 'off'}"
              f" ({daemon.autostart_file()})")
        return 0 if state["running"] else 1
    if command == "autostart":
        # Writing the entry can be refused — a locked-down profile, a policy, a
        # registry hive that is not loaded — and that is worth saying rather
        # than raising through as a traceback.
        try:
            if args.off:
                removed = daemon.autostart_off()
                print("Removed from login." if removed else "Was not set to start at login.")
                return 0
            written = daemon.autostart_on(args.port)
        except OSError as refused:
            print(f"Could not change the login entry: {refused}", file=sys.stderr)
            print(f"  wanted: {daemon.autostart_file()}", file=sys.stderr)
            return 1
        print(f"Will start at login: {written}")
        print(f"  {daemon.autostart_command(args.port)}")
        return 0
    if command in ("stop", "restart"):
        stopped, why = daemon.stop()
        print(f"{APP_NAME}: {why}")
        if command == "stop":
            return 0 if stopped else 1
        # restart falls through and becomes the new instance
        args.daemon = True
    return None


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    handled = _control(args)
    if handled is not None:
        return handled

    if args.detached_child:
        # Already detached by the parent; stdout is the log file it opened.
        daemon.write_pid()
        atexit.register(daemon.clear_pid)
        try:
            sys.stdout.reconfigure(line_buffering=True)
            sys.stderr.reconfigure(line_buffering=True)
        except (AttributeError, ValueError):
            pass
        args.daemon = True

    if args.daemon and not args.detached_child:
        running = daemon.read_pid()
        if running:
            print(f"{APP_NAME} is already running — pid {running}", file=sys.stderr)
            return 1
        # Find out about the port here, where there is still a terminal to say
        # it to, and then let it go: the fork has to happen before the recorder
        # has threads, because a forked child keeps only the thread that forked
        # and would come up with no recorder at all.
        taken = _port_in_use(args.host, args.port)
        if taken:
            print(taken, file=sys.stderr)
            return 1
        shown = "localhost" if args.host in {"127.0.0.1", "0.0.0.0", "::1"} else args.host
        print(f"{APP_NAME} {__version__} starting in the background")
        print(f"  app  http://{shown}:{args.port}/")
        print(f"  log  {daemon.log_file()}")
        print("  stop  rumble-rank stop")
        if daemon.WINDOWS:
            # No fork: run ourselves again, detached, and let that copy be the
            # server. The child writes its own pid file, because only it knows
            # its own start time — and that is what makes the pid file readable
            # later rather than merely present.
            child = daemon.spawn_detached(_child_argv(args))
            for _ in range(60):
                if daemon.read_pid():
                    break
                time.sleep(0.25)
            running = daemon.read_pid()
            if not running:
                print(f"  the background copy (pid {child}) did not come up — "
                      f"see {daemon.log_file()}", file=sys.stderr)
                return 1
            return 0
        daemon.daemonise()
        daemon.write_pid()
        atexit.register(daemon.clear_pid)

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
    print("  stop  rumble-rank stop" if args.daemon else "  stop  Ctrl+C")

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

    def shutdown(_signum: int = 0, _frame: object = None) -> None:
        stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    icon = None
    if args.tray and not _headless():
        from rumble_rank.server import tray_status

        if daemon.WINDOWS:
            from rumble_rank.wintray import WinTray as Tray
        else:
            from rumble_rank.tray import Tray

        icon = Tray(url, status=tray_status, on_quit=shutdown)
        if icon.start():
            print("  tray  in the system tray")
        else:
            # A missing tray is a fact about the desktop, not a failure to
            # start: say so once and carry on serving.
            print(f"  tray  no icon — {icon.failed}")
            icon = None

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, shutdown)
        except (ValueError, OSError):  # not on the main thread, or unsupported
            pass
    # On Windows SIGTERM does not arrive from another process at all, so a
    # stop is a named event this instance waits on. Armed after the signal
    # handlers so both routes lead to the same shutdown.
    daemon.listen_for_stop(shutdown)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if icon:
            icon.stop()
        stop_history()
        httpd.server_close()
        if args.daemon:
            daemon.clear_pid()

    print("\nStopped.")
    return 0
