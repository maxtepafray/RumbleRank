#!/usr/bin/env python3
"""Running in the background, and being found again afterwards.

A recorder is only useful if it outlives the terminal that started it, so this
detaches the process from the session properly — the double fork that stops it
ever acquiring a controlling terminal again — and leaves a pid file behind so a
later `stop` knows what to stop.

The one rule everything here is built around: **never signal a pid we cannot
prove is ours.** Pids are recycled, a stale pid file is normal after a crash or
a reboot, and `kill` on a number read out of a file is how a program ends up
killing an unrelated process. Every pid is checked against the command line the
kernel reports for it before it is sent anything.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

APP_ID = "rumble-rank"
#: How long to wait for a polite shutdown before insisting.
STOP_GRACE = 10.0


def _xdg(name: str, fallback: str) -> Path:
    value = os.environ.get(name)
    return Path(value) if value else Path.home() / fallback


def runtime_dir() -> Path:
    """Where the pid file goes: cleared on logout, which is what we want."""
    base = os.environ.get("XDG_RUNTIME_DIR")
    return Path(base) if base else _xdg("XDG_STATE_HOME", ".local/state") / APP_ID


def pid_file() -> Path:
    return runtime_dir() / f"{APP_ID}.pid"


def log_file() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state") / APP_ID / f"{APP_ID}.log"


def autostart_file() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config") / "autostart" / f"{APP_ID}.desktop"


def _cmdline(pid: int) -> str:
    """What the kernel says that pid is running, or "" if it is not there."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()


def is_ours(pid: int, marker: str = "rumble_rank") -> bool:
    """Is this pid actually us, rather than whatever inherited the number?

    Without this check a pid file left by a crash a reboot ago names some
    innocent process, and stop kills it.
    """
    if pid <= 0:
        return False
    line = _cmdline(pid)
    if not line:
        # No /proc on this platform is not proof of anything, so fall back to
        # asking whether the pid exists at all and accept the weaker answer.
        if Path("/proc").is_dir():
            return False
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    return marker in line


def read_pid(path: Path | None = None) -> int | None:
    """The pid of a running instance, or None — including for a stale file."""
    path = path or pid_file()
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return pid if is_ours(pid) else None


def write_pid(path: Path | None = None, pid: int | None = None) -> None:
    path = path or pid_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".pid.tmp")
    tmp.write_text(f"{pid or os.getpid()}\n", encoding="utf-8")
    tmp.replace(path)


def clear_pid(path: Path | None = None) -> None:
    try:
        (path or pid_file()).unlink()
    except OSError:
        pass


def daemonise(log: Path | None = None) -> None:
    """Detach from the terminal for good.

    Two forks, not one: after the first fork and setsid the process leads a new
    session, and the second fork makes sure the thing that survives is not a
    session leader — so it can never acquire a controlling terminal by opening
    one. The parent leaves by _exit, which skips the atexit handlers and buffer
    flushes that belong to the child alone.
    """
    if os.fork() > 0:
        os._exit(0)
    os.setsid()
    if os.fork() > 0:
        os._exit(0)

    os.chdir("/")
    os.umask(0o077)

    log = log or log_file()
    log.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout.flush()
    sys.stderr.flush()
    with open(os.devnull, "rb") as devnull:
        os.dup2(devnull.fileno(), sys.stdin.fileno())
    handle = open(log, "ab", buffering=0)
    os.dup2(handle.fileno(), sys.stdout.fileno())
    os.dup2(handle.fileno(), sys.stderr.fileno())
    # Python decided how to buffer stdout when it started, looking at what fd 1
    # was then. Redirecting the fd underneath it does not revisit that, so a
    # process started from a pipe keeps block-buffering and the log stays empty
    # until something happens to flush it — which is no use at all for the one
    # output a background process has.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except (AttributeError, ValueError):
            pass


def stop(path: Path | None = None, *, grace: float = STOP_GRACE) -> tuple[bool, str]:
    """Ask a running instance to stop, and wait for it to actually go."""
    path = path or pid_file()
    pid = read_pid(path)
    if pid is None:
        clear_pid(path)
        return False, "not running"
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as failure:
        return False, f"could not signal {pid}: {failure}"

    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not is_ours(pid):
            clear_pid(path)
            return True, f"stopped {pid}"
        time.sleep(0.1)

    # It had its chance. A recording in progress is already on disk — the
    # store appends as it goes — so nothing is lost by insisting.
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
    time.sleep(0.2)
    clear_pid(path)
    return True, f"killed {pid} after {grace:.0f}s"


def status(path: Path | None = None) -> dict:
    pid = read_pid(path)
    return {
        "running": pid is not None,
        "pid": pid,
        "pid_file": str(path or pid_file()),
        "log": str(log_file()),
    }


DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=Rumble Rank
Comment=Rank Rumble livestreams, and keep recording them
Exec={command}
Terminal=false
X-GNOME-Autostart-enabled=true
"""


def autostart_command(port: int, *, python: str | None = None) -> str:
    """The command a desktop session should run at login.

    The interpreter is spelt out rather than relying on a `rumble-rank` on
    PATH, because a login session's PATH is not the shell's and a venv is not
    on it at all.
    """
    return f"{python or sys.executable} -m rumble_rank --daemon --no-browser --port {port}"


def autostart_on(port: int, path: Path | None = None) -> Path:
    path = path or autostart_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DESKTOP_ENTRY.format(command=autostart_command(port)), encoding="utf-8")
    return path


def autostart_off(path: Path | None = None) -> bool:
    path = path or autostart_file()
    try:
        path.unlink()
        return True
    except OSError:
        return False


def autostart_is_on(path: Path | None = None) -> bool:
    return (path or autostart_file()).exists()
