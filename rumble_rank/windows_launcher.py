"""Windowless desktop startup, with visible failures and safe repeat launches."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import json
import time
import traceback
import urllib.request
import webbrowser

from rumble_rank import APP_NAME, daemon


def app_is_running(url: str) -> bool:
    """Do not open an unrelated service just because it occupies our port."""
    try:
        # A local app should never pass through the user's HTTP proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url + "api/version", timeout=1) as response:
            return json.loads(response.read(8192)).get("name") == APP_NAME
    except (OSError, ValueError, AttributeError):
        return False


@contextmanager
def startup_lock(port: int):
    """Serialize double-clicks, including the interval before HTTP is ready."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateMutexW(None, False, f"Local\\RumbleRank.Desktop.{port}")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    acquired = kernel.WaitForSingleObject(handle, 0) in (0, 0x80)
    try:
        yield acquired
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def notify_error(message: str) -> None:
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x10)


def run(argv: list[str] | None = None) -> int:
    from rumble_rank import cli

    parser = argparse.ArgumentParser(description="Open Rumble Rank in your browser.")
    parser.add_argument("--stop", action="store_true", help="stop the background app")
    parser.add_argument("--no-browser", action="store_true", help="start without opening a tab")
    parser.add_argument("--port", type=int, default=cli._env_int("RUMBLE_RANK_PORT", 8765))
    args = parser.parse_args(argv)
    if args.stop:
        if daemon.read_pid() is None:
            return 0
        stopped, message = daemon.stop()
        if not stopped:
            raise RuntimeError(message)
        return 0
    if not 1 <= args.port <= 65535:
        raise ValueError("The port must be between 1 and 65535.")
    url = f"http://127.0.0.1:{args.port}/"
    if app_is_running(url):
        if not args.no_browser:
            webbrowser.open_new_tab(url)
        return 0
    with startup_lock(args.port) as acquired:
        if not acquired:
            for _ in range(80):
                if app_is_running(url):
                    if not args.no_browser:
                        webbrowser.open_new_tab(url)
                    return 0
                time.sleep(0.25)
            raise RuntimeError("Rumble Rank is still starting. Try opening it again shortly.")
        # Another launch can finish between the first check and the mutex.
        if app_is_running(url):
            if not args.no_browser:
                webbrowser.open_new_tab(url)
            return 0
        taken = cli._port_in_use("127.0.0.1", args.port)
        if taken:
            raise RuntimeError(taken)
        daemon.write_pid()
        try:
            options = ["--host", "127.0.0.1", "--port", str(args.port), "--quiet"]
            if args.no_browser:
                options.append("--no-browser")
            result = cli.main(options)
            if result:
                raise RuntimeError("Rumble Rank could not start. See the log for details.")
            return 0
        finally:
            daemon.clear_pid()


def main(argv: list[str] | None = None) -> int:
    log = daemon.log_file()
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8", buffering=1) as handle:
            with redirect_stdout(handle), redirect_stderr(handle):
                try:
                    return run(argv)
                except Exception:
                    traceback.print_exc()
                    raise
    except Exception as exc:
        notify_error(f"{exc}\n\nDetails: {log}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
