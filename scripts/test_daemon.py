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


HOME = Path(tempfile.mkdtemp(prefix="rr-daemon-"))

# --- where things go ------------------------------------------------------------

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

ok("our own pid is ours", D.is_ours(os.getpid(), marker="python") is True, D._cmdline(os.getpid()))
ok("...and is not, under a marker that does not match",
   D.is_ours(os.getpid(), marker="definitely-not-this") is False)
ok("pid zero is nobody", D.is_ours(0) is False)
ok("a negative pid is nobody", D.is_ours(-1) is False)
# A pid that cannot exist: Linux caps at 4194304 by default and this is past it.
ok("a pid that is not running is not ours", D.is_ours(4_000_001) is False)

# pid 1 exists on every Linux box and is emphatically not us. This is the exact
# shape of the accident being guarded against: a real, running, innocent pid.
ok("init is running but is not ours", D.is_ours(1) is False, D._cmdline(1))

# --- the pid file ---------------------------------------------------------------

pid_path = HOME / "run" / "test.pid"
D.write_pid(pid_path)
ok("a pid file is written", pid_path.exists())
ok("...containing the pid", pid_path.read_text().strip() == str(os.getpid()))
ok("...with no leftover temp file", not list(pid_path.parent.glob("*.tmp")))
# And it still does not read back as a running instance, because this test is
# not one: read_pid asks what the pid is actually running, not merely whether
# something with that number exists. That is the whole safety property.
ok("...but a live pid that is not rumble_rank is still not an instance",
   D.read_pid(pid_path) is None, D._cmdline(os.getpid()))
D.write_pid(pid_path, pid=4_000_001)
ok("a pid can be written on another's behalf", pid_path.read_text().strip() == "4000001")

pid_path.write_text("1\n")
ok("a pid file naming someone else's process reads as not running",
   D.read_pid(pid_path) is None, D.read_pid(pid_path))
pid_path.write_text("4000001\n")
ok("a stale pid file reads as not running", D.read_pid(pid_path) is None)
pid_path.write_text("not a number\n")
ok("a corrupt pid file reads as not running", D.read_pid(pid_path) is None)
pid_path.write_text("")
ok("an empty pid file reads as not running", D.read_pid(pid_path) is None)
ok("a pid file that is not there reads as not running",
   D.read_pid(HOME / "run" / "absent.pid") is None)

D.clear_pid(pid_path)
ok("clearing removes it", not pid_path.exists())
D.clear_pid(pid_path)
ok("...and clearing twice is not an error", True)

# --- stopping -------------------------------------------------------------------

stale = HOME / "run" / "stale.pid"
stale.write_text("4000001\n")
stopped, why = D.stop(stale)
ok("stopping something that is not running says so", stopped is False and why == "not running",
   [stopped, why])
ok("...and tidies the stale file away", not stale.exists())

# The dangerous case, made explicit: a pid file naming init. Nothing may be
# sent to it, and the call must not hang waiting for init to die.
danger = HOME / "run" / "danger.pid"
danger.write_text("1\n")
started = time.monotonic()
stopped, why = D.stop(danger, grace=1.0)
ok("a pid file naming init stops nothing", stopped is False and why == "not running", why)
ok("...and returns at once", time.monotonic() - started < 0.5)

# A real child, signalled and reaped for real.
child = subprocess.Popen(
    [sys.executable, "-c",
     "import time,sys; sys.stderr.write('rumble_rank\\n'); time.sleep(60)"],
)
time.sleep(0.4)
real = HOME / "run" / "real.pid"
real.write_text(f"{child.pid}\n")
# The marker has to match how the child was actually started, which here is -c.
ok("a running child is found", D.is_ours(child.pid, marker="time.sleep") is True,
   D._cmdline(child.pid))
child.terminate()
child.wait(10)
ok("...and once it has gone, it is not", D.is_ours(child.pid, marker="time.sleep") is False)
D.clear_pid(real)

# --- the login entry -------------------------------------------------------------

ok("nothing starts at login to begin with", D.autostart_is_on() is False)
written = D.autostart_on(8800)
ok("turning it on writes the desktop file", written.exists())
ok("...and it reads as on", D.autostart_is_on() is True)
body = written.read_text()
ok("...it is a desktop entry", body.startswith("[Desktop Entry]"))
ok("...that does not want a terminal", "Terminal=false" in body)
ok("...and runs in the background without a browser",
   "--daemon" in body and "--no-browser" in body, body)
ok("...on the port it was told", "--port 8800" in body, body)
# A login session's PATH is not a shell's, so the interpreter must be spelt out.
ok("the command names the interpreter by full path",
   D.autostart_command(8800).startswith("/"), D.autostart_command(8800))
ok("...and can be told a different one",
   D.autostart_command(1, python="/usr/bin/python3").startswith("/usr/bin/python3"))

ok("turning it off removes it", D.autostart_off() is True)
ok("...and it reads as off", D.autostart_is_on() is False)
ok("turning it off twice is not an error", D.autostart_off() is False)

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
    ok("the daemon is not attached to this terminal",
       os.getsid(pid) != os.getsid(os.getpid()), [os.getsid(pid), os.getsid(os.getpid())])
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
