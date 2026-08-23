#!/usr/bin/env python3
"""Tests for backgrounding: pid files, stopping, and the login entry.

The one that matters is `is_ours`. A pid file outlives the process that wrote
it — after a crash, after a reboot, after a kill -9 — and the number in it will
eventually belong to something else entirely. Everything here exists so that
`stop` never signals a process it cannot prove is ours.

    python3 scripts/test_daemon.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rumble_rank import daemon as D  # noqa: E402

FAILURES = 0
ROOT = Path(__file__).resolve().parent.parent


def ok(name: str, cond: bool, extra: object = None) -> None:
    global FAILURES
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or extra is None else f"  -> {extra!r}"))
    if not cond:
        FAILURES += 1


WIN = os.name == "nt"
HOME = Path(tempfile.mkdtemp(prefix="rr-daemon-"))
#: Scratch space for pid files, wherever this platform keeps such things.
RUNDIR = HOME / ("local" if os.name == "nt" else "run")
RUNDIR.mkdir(parents=True, exist_ok=True)

# --- where things go ------------------------------------------------------------

if WIN:
    os.environ["LOCALAPPDATA"] = str(HOME / "local")
    ok("the pid file lives under LOCALAPPDATA",
       D.pid_file() == HOME / "local" / "RumbleRank" / "rumble-rank.pid", D.pid_file())
    ok("the log sits beside it",
       D.log_file() == HOME / "local" / "RumbleRank" / "rumble-rank.log", D.log_file())
    ok("the login entry is a registry value, not a file",
       str(D.autostart_file()).startswith("HKCU"), D.autostart_file())
    # Roaming would carry a log file and a pid number to another machine, where
    # both are nonsense.
    ok("state is local, never roaming", "Local" in str(D.windows_dir()), D.windows_dir())
else:
    os.environ["XDG_RUNTIME_DIR"] = str(HOME / "run")
    os.environ["XDG_STATE_HOME"] = str(HOME / "state")
    os.environ["XDG_CONFIG_HOME"] = str(HOME / "config")
    ok("the pid file lives in the runtime dir", D.pid_file() == HOME / "run" / "rumble-rank.pid",
       D.pid_file())
    ok("the log lives in the state dir",
       D.log_file() == HOME / "state" / "rumble-rank" / "rumble-rank.log", D.log_file())
    ok("the login entry is an autostart desktop file",
       D.autostart_file() == HOME / "config" / "autostart" / "rumble-rank.desktop")

    os.environ.pop("XDG_RUNTIME_DIR")
    ok("with no runtime dir it falls back to state, not to /tmp",
       "state" in str(D.pid_file()), D.pid_file())
    os.environ["XDG_RUNTIME_DIR"] = str(HOME / "run")

# --- is this pid ours? ----------------------------------------------------------

ok("pid zero is nobody", D.is_ours(0) is False)
ok("a negative pid is nobody", D.is_ours(-1) is False)
# A pid that cannot exist: Linux caps at 4194304 by default and this is past it.
ok("a pid that is not running is not ours", D.is_ours(4_000_001) is False)

if WIN:
    # No command line to read, so identity is the stop event an instance arms
    # for itself. This process has not armed one, so it is not an instance.
    ok("a process that armed no stop event is not an instance",
       D.is_ours(os.getpid(), born=D.start_time(os.getpid())) is False)
    armed = D.listen_for_stop(lambda: None)
    ok("arming one starts a waiter", armed is not None)
    ok("...and now this process passes as an instance",
       D.is_ours(os.getpid(), born=D.start_time(os.getpid())) is True)
    ok("...but not with the wrong start time",
       D.is_ours(os.getpid(), born=D.start_time(os.getpid()) + 1) is False)
    # The System process is always pid 4 and has armed nothing.
    ok("a system process is refused", D.is_ours(4, born=D.start_time(4)) is False)
else:
    ok("our own pid is ours", D.is_ours(os.getpid(), marker="python") is True,
       D._cmdline(os.getpid()))
    ok("...and is not, under a marker that does not match",
       D.is_ours(os.getpid(), marker="definitely-not-this") is False)
    # pid 1 exists on every Linux box and is emphatically not us. This is the
    # exact shape of the accident being guarded against: a real, running,
    # innocent pid.
    ok("init is running but is not ours", D.is_ours(1) is False, D._cmdline(1))

# --- the pid file ---------------------------------------------------------------

pid_path = RUNDIR / "test.pid"
D.write_pid(pid_path)
ok("a pid file is written", pid_path.exists())
ok("...containing the pid", pid_path.read_text().split()[0] == str(os.getpid()))
# ...and, on a second line, when this process started. A pid on its own cannot
# be told apart from the next process to hold that number.
ok("...and when it started", len(pid_path.read_text().split()) == 2, pid_path.read_text())
ok("...matching what the system says", 
   int(pid_path.read_text().split()[1]) == D.start_time(os.getpid()))
ok("...with no leftover temp file", not list(pid_path.parent.glob("*.tmp")))
# And it still does not read back as a running instance, because this test is
# not one: read_pid asks what the pid is actually running, not merely whether
# something with that number exists. That is the whole safety property.
if not WIN:
    ok("...but a live pid that is not rumble_rank is still not an instance",
       D.read_pid(pid_path) is None, D._cmdline(os.getpid()))
D.write_pid(pid_path, pid=4_000_001)
ok("a pid can be written on another's behalf", pid_path.read_text().strip() == "4000001")

pid_path.write_text("4\n" if WIN else "1\n")
ok("a pid file naming someone else's process reads as not running",
   D.read_pid(pid_path) is None, D.read_pid(pid_path))
pid_path.write_text("4000001\n")
ok("a stale pid file reads as not running", D.read_pid(pid_path) is None)
pid_path.write_text("not a number\n")
ok("a corrupt pid file reads as not running", D.read_pid(pid_path) is None)
pid_path.write_text("")
ok("an empty pid file reads as not running", D.read_pid(pid_path) is None)
ok("a pid file that is not there reads as not running",
   D.read_pid(RUNDIR / "absent.pid") is None)

D.clear_pid(pid_path)
ok("clearing removes it", not pid_path.exists())
D.clear_pid(pid_path)
ok("...and clearing twice is not an error", True)

# --- stopping -------------------------------------------------------------------

stale = RUNDIR / "stale.pid"
stale.write_text("4000001\n")
stopped, why = D.stop(stale)
ok("stopping something that is not running says so", stopped is False and why == "not running",
   [stopped, why])
ok("...and tidies the stale file away", not stale.exists())

# The dangerous case, made explicit: a pid file naming init. Nothing may be
# sent to it, and the call must not hang waiting for init to die.
danger = RUNDIR / "danger.pid"
danger.write_text("4\n" if WIN else "1\n")
started = time.monotonic()
stopped, why = D.stop(danger, grace=1.0)
ok("a pid file naming a system process stops nothing",
   stopped is False and why == "not running", why)
ok("...and returns at once", time.monotonic() - started < 0.5)

# A real child, signalled and reaped for real.
child = subprocess.Popen(
    [sys.executable, "-c",
     "import time,sys; sys.stderr.write('rumble_rank\\n'); time.sleep(60)"],
)
time.sleep(0.4)
real = RUNDIR / "real.pid"
real.write_text(f"{child.pid}\n")
# The marker has to match how the child was actually started, which here is -c.
if WIN:
    # No command line to match on, so "running" is what a start time answers.
    ok("a running child is found", D.start_time(child.pid) is not None)
    ok("...and is not an instance, having armed no stop event",
       D.is_ours(child.pid, born=D.start_time(child.pid)) is False)
else:
    ok("a running child is found", D.is_ours(child.pid, marker="time.sleep") is True,
       D._cmdline(child.pid))
child.terminate()
child.wait(10)
if WIN:
    # Popen keeps a handle open, which keeps the pid queryable after exit — so
    # what is checked here is what actually matters: it is not an instance.
    ok("...and once it has gone, it is not",
       D.is_ours(child.pid, born=D.start_time(child.pid)) is False)
else:
    ok("...and once it has gone, it is not",
       D.is_ours(child.pid, marker="time.sleep") is False)
D.clear_pid(real)

# --- pid identity across a reuse ---------------------------------------------------

# The case the second line exists for: the same pid, a different process. Two
# short-lived children in a row will not reliably reuse a number, so this is
# checked directly — a pid file recording one start time is not satisfied by a
# process reporting another.
mine = os.getpid()
born = D.start_time(mine)
ok("a start time is available for a live process", born is not None)
ok("...and is stable when asked twice", D.start_time(mine) == born)
if not WIN:
    ok("a matching start time is accepted", D.is_ours(mine, marker="python", born=born) is True)
ok("a start time that does not match is refused",
   D.is_ours(mine, marker="python", born=born + 1) is False)
ok("...however right the pid is", D.is_ours(mine, marker="python", born=0) is False)
ok("a dead pid has no start time", D.start_time(4_000_001) is None)
ok("...and cannot match anything", D.is_ours(4_000_001, born=born) is False)
# Belt and braces: even a start time that somehow matched would not get init
# past the command-line check on POSIX.
if not WIN:
    ok("init is refused even with its own start time",
       D.is_ours(1, born=D.start_time(1)) is False, D._cmdline(1))

fake = RUNDIR / "twoline.pid"
fake.write_text(f"{mine}\n{born}\n")
# Whether this process passes as an instance depends on the platform's proof:
# a command line containing rumble_rank on POSIX, an armed stop event on
# Windows — which the Windows branch above armed for this very process.
expected = mine if (WIN or "rumble_rank" in D._cmdline(mine)) else None
ok("a pid file with a start time reads back", D.read_pid(fake) == expected,
   [D.read_pid(fake), expected])
fake.write_text(f"{mine}\n{born + 999}\n")
ok("...and is stale when the start time is wrong", D.read_pid(fake) is None)
fake.write_text(f"{mine}\nnot-a-number\n")
ok("a corrupt start time falls back rather than crashing", D.read_pid(fake) is None)
if not WIN:
    fake.write_text(f"1\n{D.start_time(1)}\n")
    ok("a pid file naming init is refused even so", D.read_pid(fake) is None)

# --- what Windows would use, checked for shape on any platform ---------------------

ok("the stop event is named per process",
   D.stop_event_name(10) != D.stop_event_name(11))
ok("...in the per-session namespace", D.stop_event_name(10).startswith("Local\\"),
   D.stop_event_name(10))
if not WIN:
    ok("arming a stop event does nothing off Windows", D.listen_for_stop(lambda: None) is None)
    ok("the windowless interpreter is the plain one off Windows",
       D.windowless_python() == sys.executable)
else:
    ok("the windowless interpreter avoids a console window",
       D.windowless_python().endswith("pythonw.exe"), D.windowless_python())
    ok("the login command quotes the interpreter",
       D.autostart_command(8765).startswith('"'), D.autostart_command(8765))

# --- the login entry -------------------------------------------------------------

ok("nothing starts at login to begin with", D.autostart_is_on() is False)
WRITABLE = True
if WIN:
    # guestcontrol logs on without loading the user hive, so HKCU is readable
    # and not writable. Everything up to the write is still exercised.
    import winreg

    try:
        winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, r"Software\RRProbe", 0,
                           winreg.KEY_READ | winreg.KEY_WRITE).Close()
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\RRProbe")
    except OSError as refused:
        WRITABLE = False
        print(f"     (HKCU is read-only for this logon: {refused} - "
              f"the login entry is not verified here)")

if not WRITABLE:
    ok("the login command is still well formed",
       "--daemon" in D.autostart_command(8800) and "--port 8800" in D.autostart_command(8800),
       D.autostart_command(8800))
    # Every path in it is quoted: the usual home for a Python is under
    # "Program Files", and one unquoted space there runs "C:\Program".
    written_command = D.autostart_command(8800)
    quoted = written_command.count('"')
    ok("...quoting every path against spaces",
       quoted >= 2 and quoted % 2 == 0, written_command)
    ok("...including the launcher it points at",
       '"' + str(D.windows_launcher(8800)) + '"' in written_command, written_command)
    written = None
else:
    written = D.autostart_on(8800)
if WRITABLE and not WIN:
    ok("turning it on writes the desktop file", written.exists())
    body = written.read_text()
    ok("...it is a desktop entry", body.startswith("[Desktop Entry]"))
    ok("...that does not want a terminal", "Terminal=false" in body)
    ok("...and runs in the background without a browser",
       "--daemon" in body and "--no-browser" in body, body)
    ok("...on the port it was told", "--port 8800" in body, body)
if WRITABLE:
    ok("...and it reads as on", D.autostart_is_on() is True)
# A login session's PATH is not a shell's, so the interpreter must be spelt
# out — quoted on Windows, where its path usually contains a space.
command = D.autostart_command(8800)
if WIN:
    ok("the command quotes the interpreter", command.startswith('"'), command)
else:
    # It may be prefixed with env, to carry the source tree; either way the
    # interpreter is named absolutely, never left to PATH.
    ok("the command names the interpreter by full path",
       f" {sys.executable} " in f" {command} ", command)
told = D.autostart_command(1, python="/usr/bin/python3")
ok("...and can be told a different one",
   ('"/usr/bin/python3"' if WIN else "/usr/bin/python3") in told, told)
ok("...never relying on PATH", " python3 -m" not in f" {command}", command)

if WRITABLE:
    # The test that matters, and the one whose absence let a broken login entry
    # ship: not "does the string look right" but "does this command run". A
    # source checkout is only importable because of where you started from, and
    # a login session starts somewhere else entirely.
    import shlex

    if WIN:
        launcher = D.windows_launcher(8800)
        ok("a launcher script is written", launcher.exists(), launcher)
        body = launcher.read_text()
        ok("...and it makes the package importable",
           "sys.path.insert" in body or D.source_root() is None, body)
        ok("...with the path written once, not doubled",
           "\\\\" not in body.replace("\\\\\\\\", ""), body)
        run_argv = [D.windowless_python().replace("pythonw.exe", "python.exe"),
                    str(launcher), "--version"]
    else:
        entry = written.read_text()
        directory = next(
            (line.split("=", 1)[1] for line in entry.splitlines()
             if line.startswith("Path=")), None)
        ok("the entry says where to run", bool(directory), entry)
        # --version is acted on while the arguments are parsed, so this runs
        # the real command and stops before it starts a server.
        run_argv = shlex.split(D.autostart_command(8800)) + ["--version"]

    # From a home directory, exactly as a login session would.
    proof = subprocess.run(run_argv, capture_output=True, text=True,
                           cwd=str(Path.home()), timeout=60)
    ok("the login command runs from a login session's directory",
       proof.returncode == 0, (proof.stdout + proof.stderr)[-200:])
    ok("...and is this program", "Rumble Rank" in proof.stdout, proof.stdout[:120])

    ok("turning it off removes it", D.autostart_off() is True)
    ok("...and it reads as off", D.autostart_is_on() is False)
    ok("turning it off twice is not an error", D.autostart_off() is False)

# Asking whether we start at login must never be what creates the key that
# would say so.
ok("asking does not create anything", D.autostart_is_on() is False)

# --- the whole thing, started and stopped for real --------------------------------

port = 8813
env = dict(os.environ, PYTHONPATH=str(ROOT))
run = subprocess.run(
    [sys.executable, "-m", "rumble_rank", "--daemon", "--no-browser", "--no-tray",
     "--no-headless", "--port", str(port), "--history-dir", str(HOME / "hist")],
    capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=60,
)
ok("the daemon command returns immediately", run.returncode == 0, run.stderr[-300:])
ok("...telling us where the log is", "log" in run.stdout, run.stdout)

deadline = time.time() + 15
pid = None
while time.time() < deadline and pid is None:
    pid = D.read_pid()
    if pid is None:
        time.sleep(0.2)
ok("...and a pid file appears", pid is not None, D.pid_file())

if pid:
    if not WIN:
        ok("the daemon is not attached to this terminal",
           os.getsid(pid) != os.getsid(os.getpid()),
           [os.getsid(pid), os.getsid(os.getpid())])
    ok("...and is not a child of ours", os.getppid() != pid)

    again = subprocess.run(
        [sys.executable, "-m", "rumble_rank", "--daemon", "--no-browser", "--port", str(port)],
        capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=30,
    )
    ok("a second daemon refuses to start", again.returncode == 1, again.returncode)
    ok("...naming the one already running", str(pid) in again.stderr, again.stderr)

    state = D.status()
    ok("status agrees it is running", state["running"] is True and state["pid"] == pid, state)

    stopped, why = D.stop()
    ok("stopping it works", stopped is True, why)
    ok("...gracefully, not by force", "killed" not in why, why)
    ok("...and the pid file goes with it", not D.pid_file().exists())
    ok("status agrees it has stopped", D.status()["running"] is False)

    log = D.log_file()
    ok("the log was written while it ran", log.exists() and log.stat().st_size > 0,
       log.read_text()[:200] if log.exists() else "missing")

print()
print("FAILED" if FAILURES else "all passed")
sys.exit(1 if FAILURES else 0)
