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
import subprocess
import sys
import time
from pathlib import Path

APP_ID = "rumble-rank"
WINDOWS = os.name == "nt"
#: How long to wait for a polite shutdown before insisting.
STOP_GRACE = 10.0


def _xdg(name: str, fallback: str) -> Path:
    value = os.environ.get(name)
    return Path(value) if value else Path.home() / fallback


def windows_dir() -> Path:
    """%LOCALAPPDATA%\\RumbleRank, where a Windows program keeps its state.

    Not %APPDATA%: that roams to a domain server at login, and a log file and a
    pid number are facts about this machine only.
    """
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    return (Path(base) if base else Path.home() / "AppData" / "Local") / "RumbleRank"


def runtime_dir() -> Path:
    """Where the pid file goes: cleared on logout, which is what we want.

    Windows has no such directory, so there the state directory does both jobs
    and a pid file outlives the reboot that made it meaningless — which is why
    the identity check below cannot be "does this pid exist".
    """
    if WINDOWS:
        return windows_dir()
    base = os.environ.get("XDG_RUNTIME_DIR")
    return Path(base) if base else _xdg("XDG_STATE_HOME", ".local/state") / APP_ID


def pid_file() -> Path:
    return runtime_dir() / f"{APP_ID}.pid"


def log_file() -> Path:
    if WINDOWS:
        return windows_dir() / f"{APP_ID}.log"
    return _xdg("XDG_STATE_HOME", ".local/state") / APP_ID / f"{APP_ID}.log"


#: Where Windows keeps per-user login entries. A registry value, not a file.
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "RumbleRank"


def autostart_file() -> Path:
    """Where the login entry lives, for saying so. On Windows it is a registry
    value and this path is a label, not something to open."""
    if WINDOWS:
        return Path(f"HKCU\\{RUN_KEY}\\{RUN_VALUE}")
    return _xdg("XDG_CONFIG_HOME", ".config") / "autostart" / f"{APP_ID}.desktop"


def _cmdline(pid: int) -> str:
    """What the kernel says that pid is running, or "" if it is not there."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()


def start_time(pid: int) -> int | None:
    """When this pid started, in whatever units the platform counts.

    The number means nothing on its own and is never compared across machines
    or reboots — only against the value recorded when the pid file was written.
    Two processes can share a pid over a machine's life; they cannot share a pid
    *and* a start time.
    """
    if WINDOWS:
        return _windows_start_time(pid)
    try:
        # Field 22 of /proc/<pid>/stat, in clock ticks since boot. The comm
        # field is parenthesised and may itself contain spaces and brackets, so
        # the split has to start after the last ')' rather than at the first.
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        fields = raw[raw.rindex(")") + 2 :].split()
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def _windows_start_time(pid: int) -> int | None:
    """The process's creation time, as a Windows FILETIME."""
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        created = wintypes.FILETIME()
        rest = (wintypes.FILETIME * 3)()
        if not kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(rest[0]),
            ctypes.byref(rest[1]), ctypes.byref(rest[2]),
        ):
            return None
        return (created.dwHighDateTime << 32) | created.dwLowDateTime
    finally:
        kernel32.CloseHandle(handle)


def _alive(pid: int) -> bool:
    if WINDOWS:
        return _windows_start_time(pid) is not None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Running, but not ours to signal — which is answer enough.
        return True


def is_ours(pid: int, marker: str = "rumble_rank", born: int | None = None) -> bool:
    """Is this pid actually us, rather than whatever inherited the number?

    Without this check a pid file left by a crash a reboot ago names some
    innocent process, and stop kills it.

    `born` is the start time recorded alongside the pid, and is the strong
    answer: a pid that has been reused since has a different one. It is also
    the only answer available on Windows, which has no /proc to read a command
    line out of — and being forced to write it made the check better than the
    string match it replaces.
    """
    if pid <= 0:
        return False
    if born is not None:
        # Necessary, not sufficient: this rules out a recycled pid, which is
        # what a stale file gives you.
        current = start_time(pid)
        if current is None or current != born:
            return False
    if WINDOWS:
        # No command line to read on Windows, so identity comes from something
        # only an instance has: the named stop event it armed for itself. An
        # unrelated process that happens to hold this pid has no such object.
        return born is not None and _has_stop_event(pid)
    line = _cmdline(pid)
    if not line:
        if Path("/proc").is_dir():
            return False
        return _alive(pid)
    # Both, so a pid file naming some innocent long-lived process is still
    # refused even if its start time were somehow made to match.
    return marker in line


def _has_stop_event(pid: int) -> bool:
    """Windows: can we open the stop event this pid would have armed?"""
    import ctypes

    EVENT_MODIFY_STATE = 0x0002
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, stop_event_name(pid))
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True


def read_pid(path: Path | None = None) -> int | None:
    """The pid of a running instance, or None — including for a stale file."""
    path = path or pid_file()
    try:
        lines = path.read_text(encoding="utf-8").split()
        pid = int(lines[0])
    except (OSError, ValueError, IndexError):
        return None
    # Line two, when present, is the start time this pid had when it was
    # written. Older pid files have only the number and fall back to the
    # weaker check rather than being treated as stale.
    born = None
    if len(lines) > 1:
        try:
            born = int(lines[1])
        except ValueError:
            born = None
    return pid if is_ours(pid, born=born) else None


def write_pid(path: Path | None = None, pid: int | None = None) -> None:
    """Record who is running, and enough to tell it apart from its successor."""
    path = path or pid_file()
    pid = pid or os.getpid()
    path.parent.mkdir(parents=True, exist_ok=True)
    born = start_time(pid)
    tmp = path.with_suffix(".pid.tmp")
    tmp.write_text(f"{pid}\n{born}\n" if born is not None else f"{pid}\n",
                   encoding="utf-8")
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


#: Windows has no signals worth the name, so a stop is a named event the
#: running instance waits on. Per pid, so two instances never hear each other.
def stop_event_name(pid: int) -> str:
    return f"Local\\RumbleRank-stop-{pid}"


def _ask_to_stop(pid: int) -> bool:
    """Ask politely. True if the request was delivered."""
    if not WINDOWS:
        try:
            os.kill(pid, signal.SIGTERM)
            return True
        except OSError:
            return False
    import ctypes

    EVENT_MODIFY_STATE = 0x0002
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, stop_event_name(pid))
    if not handle:
        # Nothing listening — an older build, or a process that never got as
        # far as arming it. The caller falls through to insisting.
        return True
    try:
        return bool(kernel32.SetEvent(handle))
    finally:
        kernel32.CloseHandle(handle)


def _force_stop(pid: int) -> None:
    """Insist. Nothing is lost: the store appends as it records."""
    if not WINDOWS:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        return
    import ctypes

    PROCESS_TERMINATE = 0x0001
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not handle:
        return
    try:
        kernel32.TerminateProcess(handle, 1)
    finally:
        kernel32.CloseHandle(handle)


def listen_for_stop(on_stop) -> object | None:
    """Arm the stop event, and call `on_stop` when someone sets it.

    Windows only; on POSIX the signal handler already does this job. Returns
    the thread so a caller can hold it, or None when there is nothing to arm.
    """
    if not WINDOWS:
        return None
    import ctypes
    import threading

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateEventW(None, True, False, stop_event_name(os.getpid()))
    if not handle:
        return None

    def wait() -> None:
        INFINITE = 0xFFFFFFFF
        kernel32.WaitForSingleObject(handle, INFINITE)
        on_stop()

    thread = threading.Thread(target=wait, name="stop-event", daemon=True)
    thread.start()
    return thread


def spawn_detached(argv: list[str], log: Path | None = None) -> int:
    """Start a detached copy of ourselves. Windows' answer to the double fork.

    There is no fork here, so the process re-runs itself with the same
    arguments and a flag saying it is the child. DETACHED_PROCESS gives it no
    console to be killed with, and CREATE_NEW_PROCESS_GROUP keeps a Ctrl+C in
    the launching terminal from reaching it.
    """
    log = log or log_file()
    log.parent.mkdir(parents=True, exist_ok=True)
    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    CREATE_NO_WINDOW = 0x08000000
    handle = open(log, "ab", buffering=0)
    try:
        child = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL, stdout=handle, stderr=handle,
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
            close_fds=True,
            cwd=str(Path.home()),
        )
    finally:
        handle.close()
    return child.pid


def windowless_python() -> str:
    """pythonw.exe when there is one: python.exe flashes a console window even
    detached, and a background service should not blink at you on login."""
    if not WINDOWS:
        return sys.executable
    candidate = Path(sys.executable).with_name("pythonw.exe")
    return str(candidate) if candidate.exists() else sys.executable


def stop(path: Path | None = None, *, grace: float = STOP_GRACE) -> tuple[bool, str]:
    """Ask a running instance to stop, and wait for it to actually go."""
    path = path or pid_file()
    pid = read_pid(path)
    if pid is None:
        clear_pid(path)
        return False, "not running"
    born = start_time(pid)
    if not _ask_to_stop(pid):
        return False, f"could not signal {pid}"

    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not is_ours(pid, born=born):
            clear_pid(path)
            return True, f"stopped {pid}"
        time.sleep(0.1)

    # It had its chance. A recording in progress is already on disk — the
    # store appends as it goes — so nothing is lost by insisting.
    _force_stop(pid)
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
Path={directory}
Terminal=false
X-GNOME-Autostart-enabled=true
"""


def source_root() -> Path | None:
    """The directory that has to be importable, or None when it already is.

    Run from a checkout, `python -m rumble_rank` only works because the current
    directory happens to be the checkout. A login session's current directory
    is the home directory, so the entry written from a source tree has to say
    where the code is — the alternative is a login item that fails silently
    every boot, which is worse than not offering one.
    """
    if getattr(sys, "frozen", False):
        return None
    root = Path(__file__).resolve().parent.parent
    # Asking sys.path is the obvious check and the wrong one: it always
    # contains wherever the process was started from, so a checkout looks
    # installed exactly when the question is being asked from inside it.
    # Where the package actually sits does not move.
    if {"site-packages", "dist-packages"} & set(root.parts):
        return None
    return root


def frozen_launcher() -> str | None:
    """The packaged build's own path, when running from one."""
    appimage = os.environ.get("APPIMAGE")
    if appimage and Path(appimage).exists():
        return appimage
    if getattr(sys, "frozen", False):
        return sys.executable
    return None


def windows_launcher(port: int) -> Path:
    r"""A tiny script beside the state, so the registry value stays readable.

    The Run value is a command line with nowhere to put a working directory,
    and quoting a -c bootstrap into the registry is unreadable and fragile.
    A two-line launcher says the same thing and can be looked at.
    """
    path = windows_dir() / "start.pyw"
    path.parent.mkdir(parents=True, exist_ok=True)
    root = source_root()
    lines = ["import sys"]
    if root:
        # repr already escapes the separators; an r-prefix on top of it would
        # double them again.
        lines.append(f"sys.path.insert(0, {str(root)!r})")
    lines += ["from rumble_rank.cli import main", "sys.exit(main())"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def autostart_command(port: int, *, python: str | None = None) -> str:
    r"""The command a desktop session should run at login.

    The interpreter is spelt out rather than relying on a `rumble-rank` on
    PATH, because a login session's PATH is not the shell's and a venv is not
    on it at all. On Windows it is quoted, because the usual place for a Python
    is under "Program Files" and an unquoted space there runs "C:\Program".
    """
    flags = f"--daemon --no-browser --port {port}"
    packaged = frozen_launcher()
    if packaged and not python:
        return f'"{packaged}" {flags}' if WINDOWS else f"{packaged} {flags}"
    interpreter = python or (windowless_python() if WINDOWS else sys.executable)
    if WINDOWS:
        return f'"{interpreter}" "{windows_launcher(port)}" {flags}'
    # Path= in the entry says the same thing, but only a launcher that honours
    # it would hear — and a login item that works everywhere beats one that
    # works wherever it happens to be started.
    root = source_root()
    if root:
        return f"env PYTHONPATH={root} {interpreter} -m rumble_rank {flags}"
    return f"{interpreter} -m rumble_rank {flags}"


def _run_key():
    """The per-user Run key, created if this profile has never had one.

    A fresh Windows account does not necessarily have it: nothing has ever
    asked to start at login, so the key was never made. OpenKey raises there,
    which turned "enable autostart" into a crash on exactly the machines most
    likely to be a clean install.
    """
    import winreg

    return winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                              winreg.KEY_READ | winreg.KEY_WRITE)


def autostart_on(port: int, path: Path | None = None) -> Path:
    if WINDOWS:
        import winreg

        with _run_key() as key:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, autostart_command(port))
        return autostart_file()
    path = path or autostart_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        DESKTOP_ENTRY.format(
            command=autostart_command(port),
            directory=source_root() or Path.home(),
        ),
        encoding="utf-8",
    )
    return path


def autostart_off(path: Path | None = None) -> bool:
    if WINDOWS:
        import winreg

        try:
            with _run_key() as key:
                winreg.DeleteValue(key, RUN_VALUE)
            return True
        except OSError:
            return False
    path = path or autostart_file()
    try:
        path.unlink()
        return True
    except OSError:
        return False


def autostart_is_on(path: Path | None = None) -> bool:
    if WINDOWS:
        import winreg

        try:
            # Read-only, and OpenKey rather than CreateKeyEx: merely asking
            # whether we start at login should not make the key that says so.
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_READ) as key:
                winreg.QueryValueEx(key, RUN_VALUE)
            return True
        except OSError:
            return False
    return (path or autostart_file()).exists()
