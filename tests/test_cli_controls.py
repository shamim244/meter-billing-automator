"""
test_cli_controls.py – Unit tests for configurable CLI hotkeys and clean Ctrl+C handling.
"""
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from smart_engine.cli_controls import (
    CLIController,
    DEFAULT_HOTKEYS,
    format_key_label,
    load_hotkeys,
    parse_key_spec,
)
from smart_engine.runner import SmartRunner


class TestCLIControls(unittest.TestCase):
    def test_parse_key_spec(self):
        self.assertEqual(parse_key_spec("ctrl+p"), b"\x10")
        self.assertEqual(parse_key_spec("CTRL+R"), b"\x12")
        self.assertEqual(parse_key_spec("ctrl+n"), b"\x0e")
        self.assertEqual(parse_key_spec("ctrl+x"), b"\x18")
        self.assertEqual(parse_key_spec("p"), b"p")
        self.assertIsNone(parse_key_spec(""))
        self.assertIsNone(parse_key_spec("ctrl+123"))
        self.assertIsNone(parse_key_spec("invalid"))

    def test_format_key_label(self):
        self.assertEqual(format_key_label("ctrl+p"), "Ctrl+P")
        self.assertEqual(format_key_label("q"), "Q")

    def test_load_custom_hotkeys_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "hotkeys.json")
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump({"pause": "ctrl+k", "resume": "ctrl+j", "skip": "ctrl+l", "stop": "ctrl+e"}, f)
            loaded = load_hotkeys(cfg)
            self.assertEqual(loaded["pause"], "ctrl+k")
            self.assertEqual(loaded["resume"], "ctrl+j")
            self.assertEqual(loaded["skip"], "ctrl+l")
            self.assertEqual(loaded["stop"], "ctrl+e")

    def test_reserved_and_duplicate_hotkeys_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_res = os.path.join(tmp, "reserved.json")
            with open(cfg_res, "w", encoding="utf-8") as f:
                json.dump({"pause": "ctrl+s", "stop": "ctrl+c"}, f)
            loaded = load_hotkeys(cfg_res)
            self.assertEqual(loaded["pause"], DEFAULT_HOTKEYS["pause"])
            self.assertEqual(loaded["stop"], DEFAULT_HOTKEYS["stop"])

            cfg_dup = os.path.join(tmp, "dup.json")
            with open(cfg_dup, "w", encoding="utf-8") as f:
                json.dump({"pause": "ctrl+k", "skip": "ctrl+k"}, f)
            loaded_dup = load_hotkeys(cfg_dup)
            self.assertEqual(loaded_dup, DEFAULT_HOTKEYS)

    def test_controller_state_transitions(self):
        ctrl = CLIController(enable_listener=False)
        self.assertEqual(ctrl.wait_if_paused(), "continue")

        # Pause then Resume
        self.assertEqual(ctrl.handle_raw_key(b"\x10"), "pause")  # ctrl+p
        self.assertTrue(ctrl.is_paused)
        self.assertEqual(ctrl.handle_raw_key(b"\x12"), "resume")  # ctrl+r
        self.assertFalse(ctrl.is_paused)

        # Skip clears pause and consumes cleanly once
        ctrl.handle_raw_key(b"\x10")
        self.assertEqual(ctrl.handle_raw_key(b"\x0e"), "skip")  # ctrl+n
        self.assertFalse(ctrl.is_paused)
        self.assertEqual(ctrl.wait_if_paused(), "skip")
        self.assertTrue(ctrl.consume_skip())
        self.assertFalse(ctrl.consume_skip())

        # Stop
        self.assertEqual(ctrl.handle_raw_key(b"\x18"), "stop")  # ctrl+x
        self.assertTrue(ctrl.should_stop())
        self.assertEqual(ctrl.wait_if_paused(), "stop")

    def test_prompt_suspend_flag(self):
        ctrl = CLIController(enable_listener=False)
        ctrl.pause_listener_for_prompt()
        self.assertTrue(ctrl._in_prompt.is_set())
        ctrl.resume_listener_after_prompt()
        self.assertFalse(ctrl._in_prompt.is_set())

    def test_runner_keyboard_interrupt_skip_and_stop(self):
        runner = SmartRunner(mru="15", cycle="DEC-2026", dry_run=True, final_submit=True)
        runner.client = MagicMock()
        runner.client.get_automation_queue.return_value = {
            "success": True,
            "consumers": [
                {"ca_number": "111", "consumer_name": "A", "suggested_reading": 100},
                {"ca_number": "222", "consumer_name": "B", "suggested_reading": 200},
                {"ca_number": "333", "consumer_name": "C", "suggested_reading": 300},
            ],
        }
        runner.client.submit_batch_sync.return_value = {"synced_count": 1}

        call_count = {"n": 0}

        def fake_process(ca, reading_kwh=0, meter_type="NORMAL"):
            call_count["n"] += 1
            if ca == "111":
                raise KeyboardInterrupt()
            if ca == "222":
                raise KeyboardInterrupt()
            return True, "submitted"

        runner.process_consumer = fake_process
        with patch("smart_engine.runner.prompt_interrupt_action", side_effect=["skip", "stop"]):
            result = runner.run_batch(limit=3)

        self.assertEqual(result["skipped"], 1)
        self.assertTrue(result["stopped"])
        self.assertEqual(result["processed"], 0)
        self.assertEqual(call_count["n"], 2)


if __name__ == "__main__":
    unittest.main()
