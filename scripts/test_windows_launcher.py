#!/usr/bin/env python3
"""Desktop-launch lifecycle tests; no Windows process or user profile needed."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rumble_rank import cli, daemon, history, windows_launcher as W


class DesktopLaunch(unittest.TestCase):
    def test_existing_app_opens_without_starting_again(self):
        with patch.object(W, "app_is_running", return_value=True), patch.object(W.webbrowser, "open_new_tab") as browser, patch.object(cli, "main") as start:
            self.assertEqual(W.run([]), 0)
            browser.assert_called_once_with("http://127.0.0.1:8765/")
            start.assert_not_called()

    def test_no_browser_when_already_running(self):
        with patch.object(W, "app_is_running", return_value=True), patch.object(W.webbrowser, "open_new_tab") as browser:
            self.assertEqual(W.run(["--no-browser"]), 0)
            browser.assert_not_called()

    def test_first_start_registers_and_cleans_up_own_pid(self):
        with patch.object(W, "app_is_running", return_value=False), patch.object(W, "startup_lock", return_value=contextlib.nullcontext(True)), patch.object(cli, "_port_in_use", return_value=None), patch.object(daemon, "write_pid") as write, patch.object(daemon, "clear_pid") as clear, patch.object(cli, "main", return_value=0) as start:
            self.assertEqual(W.run(["--port", "19865", "--no-browser"]), 0)
            write.assert_called_once()
            clear.assert_called_once()
            self.assertIn("--no-browser", start.call_args.args[0])
            self.assertIn("19865", start.call_args.args[0])

    def test_double_click_waits_for_first_launch(self):
        with patch.object(W, "app_is_running", side_effect=[False, False, True]), patch.object(W, "startup_lock", return_value=contextlib.nullcontext(False)), patch.object(W.time, "sleep"), patch.object(W.webbrowser, "open_new_tab") as browser, patch.object(cli, "main") as start:
            self.assertEqual(W.run([]), 0)
            browser.assert_called_once()
            start.assert_not_called()

    def test_occupied_port_does_not_overwrite_pid(self):
        with patch.object(W, "app_is_running", return_value=False), patch.object(W, "startup_lock", return_value=contextlib.nullcontext(True)), patch.object(cli, "_port_in_use", return_value="Another app uses this port"), patch.object(daemon, "write_pid") as write:
            with self.assertRaisesRegex(RuntimeError, "Another app"):
                W.run([])
            write.assert_not_called()

    def test_unrelated_service_is_not_an_existing_instance(self):
        response = io.BytesIO(json.dumps({"name": "Something else"}).encode())
        with patch.object(W.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = response
            self.assertFalse(W.app_is_running("http://127.0.0.1:8765/"))

    def test_stop_when_already_stopped_succeeds(self):
        with patch.object(daemon, "read_pid", return_value=None), patch.object(daemon, "stop") as stop:
            self.assertEqual(W.run(["--stop"]), 0)
            stop.assert_not_called()

    def test_failed_stop_blocks_installer(self):
        with patch.object(daemon, "read_pid", return_value=123), patch.object(daemon, "stop", return_value=(False, "could not signal")):
            with self.assertRaisesRegex(RuntimeError, "could not signal"):
                W.run(["--stop"])

    def test_failure_is_logged_and_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "logs" / "app.log"
            with patch.object(daemon, "log_file", return_value=log), patch.object(W, "run", side_effect=RuntimeError("Cannot start")), patch.object(W, "notify_error") as error:
                self.assertEqual(W.main([]), 1)
                self.assertIn("Cannot start", log.read_text())
                self.assertIn(str(log), error.call_args.args[0])

    def test_windows_data_location_keeps_legacy_recordings(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            local = home / "Local" / "RumbleRank"
            legacy = home / ".local" / "share" / "rumble-rank" / "history"
            # Explicit PosixPath allows simulating os.name without a Windows host.
            with patch.object(history, "Path", type(home)), patch.object(type(home), "home", return_value=home), patch.object(history.os, "name", "nt"), patch.dict(history.os.environ, {"RUMBLE_RANK_DATA": "", "XDG_DATA_HOME": ""}), patch.object(daemon, "windows_dir", return_value=local):
                self.assertEqual(history.default_dir(), local / "history")
                legacy.mkdir(parents=True)
                self.assertEqual(history.default_dir(), legacy)

    def test_windows_honors_explicit_data_locations(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            with patch.object(history, "Path", type(home)), patch.object(history.os, "name", "nt"), patch.dict(history.os.environ, {"RUMBLE_RANK_DATA": "", "XDG_DATA_HOME": tmp}):
                self.assertEqual(history.default_dir(), home / "rumble-rank" / "history")
                with patch.dict(history.os.environ, {"RUMBLE_RANK_DATA": str(home / "custom")}):
                    self.assertEqual(history.default_dir(), home / "custom" / "history")


if __name__ == "__main__":
    unittest.main()
