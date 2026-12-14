"""Simulated full-sequence regression tests; these never touch uinput or Azahar."""

import hashlib
import json
import tempfile
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from pokemon3ds_support.wild_gdb_owner import GDBObservationOwner
from pokemon3ds_support.wild_input_journal import DurableInputJournal
from pokemon3ds_support.wild_module_state import BATTLE_MODULE_UNLOADED_OR_REPLACED, BATTLE_MODULE_VERIFIED, GAME_IDENTITY_VERIFIED
from pokemon3ds_support.wild_supervised_sequence import SingleSessionSupervisedEscape


class _GDB:
    made = 0
    def __init__(self, timeout=3): type(self).made += 1
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def select(self): return {"execution_resumed": True}


class _Gate:
    def __init__(self, reject_call=None): self.reject_call = reject_call; self.calls = []
    def admit(self, first, second, expected, *, recorder):
        self.calls.append((first["observation_label"], expected, recorder["gdb_connection_count"]))
        allowed = self.reject_call != len(self.calls)
        return SimpleNamespace(allowed=allowed, reason="simulated gate refusal" if not allowed else "ok")


class _Controller:
    def __init__(self, state, *, mismatch=None, fail_after=None):
        self.state = state; self.mismatch = mismatch; self.fail_after = fail_after; self.presses = []
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def press(self, button, hold, before_keydown, journal, **kwargs):
        before_keydown()
        self.presses.append(button)
        journal("NO_INPUT_ATTEMPTED", button=button)
        journal("KEYDOWN_ATTEMPTED", button=button)
        journal("KEYDOWN_WRITE_RETURNED", button=button)
        if button == "DOWN": self.state["cursor"] = 2 if self.mismatch == "DOWN" else 1
        elif button == "RIGHT": self.state["cursor"] = 2 if self.mismatch == "RIGHT" else 3
        elif button == "A": self.state["mode"] = "battle" if self.mismatch == "FIELD" else "field"
        if button == self.fail_after:
            journal("INPUT_OUTCOME_UNKNOWN", button=button, error="simulated after-keydown failure")
            journal("KEY_RELEASED", button=button)
            raise RuntimeError("simulated after-keydown failure")
        journal("KEY_RELEASED", button=button)
        return {"button": button, "simulated": True, "released_monotonic": time.monotonic(),
                "focus_reused": kwargs.get("reuse_confirmed_focus", False)}


def _verify(manifest, root):
    failures = []
    for row in manifest["samples"]:
        for read in row["reads"]:
            payload = (root / read["file"]).read_bytes()
            if len(payload) != read["length"] or hashlib.sha256(payload).hexdigest() != read["sha256"]:
                failures.append(read["file"])
    return failures


class SequenceTests(unittest.TestCase):
    def make(self, temp, *, mismatch=None, reject_call=None, fail_index=None,
             fail_when_field=False, settle_timeout=.15, fast=False):
        state = {"cursor": 0, "mode": "battle"}
        def sample(gdb, identity, run, phase, index, **kwargs):
            if fail_index == index or (fail_when_field and state["mode"] == "field"):
                raise OSError("simulated GDB disconnect")
            directory = run / phase / f"{index:03d}"; directory.mkdir(parents=True, exist_ok=False)
            raw = f"sample-{index}".encode(); path = directory / "raw.bin"; path.write_bytes(raw)
            if state["mode"] == "field":
                result = {"game_identity": {"status": GAME_IDENTITY_VERIFIED},
                          "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED,
                                             "points": [{"field_match": True}, {"field_match": True}]},
                          "session_root": "0x0", "application": "0x0", "ui_owner": "0x0",
                          "action_select": "0x0", "navigation_child": "0x0", "cursor_valid": False,
                          "session_provenance": {"window_id": "w"}, "emulator_process": [{"pid": 1}],}
            else:
                result = {"game_identity": {"status": GAME_IDENTITY_VERIFIED},
                          "battle_module": {"status": BATTLE_MODULE_VERIFIED},
                          "session_root": "0x1", "application": "0x2", "ui_owner": "0x3",
                          "action_select": "0x4", "navigation_child": "0x5", "cursor_valid": True,
                          "navigation_index": state["cursor"]}
            result.update({"sample": index, "ended": time.time(), "reads": [
                {"file": str(path.relative_to(kwargs["storage_base"])), "length": len(raw),
                 "sha256": hashlib.sha256(raw).hexdigest(), "persisted_verified": True,
                 "name": "root_global" if state["mode"] == "field" else "sample"}]})
            return result
        _GDB.made = 0
        root = Path(temp)
        owner = GDBObservationOwner(run_dir=root / "run", phase="ESCAPE", sample_fn=sample,
                                    identity_fn=lambda: {"profile": "XY_Y_1.5"}, storage_base=root,
                                    interval=.05, timeout=10, gdb_factory=_GDB,
                                    lock_factory=lambda timeout: nullcontext(), verify_fn=_verify)
        gate = _Gate(reject_call=reject_call)
        controller = _Controller(state, mismatch=mismatch,
                                 fail_after="A" if mismatch == "A_WRITE" else None)
        journal = DurableInputJournal(root / "run" / "input_events.jsonl")
        runner = SingleSessionSupervisedEscape(owner=owner, gate=gate,
                                                controller_factory=lambda: controller, journal=journal,
                                                sleep=lambda _: time.sleep(.001), settle_timeout=settle_timeout,
                                                fast=fast, fast_burst=fast)
        return runner, owner, controller, root

    def test_fast_burst_has_no_guest_reads_between_directional_events(self):
        with tempfile.TemporaryDirectory() as temp:
            runner, owner, controller, root = self.make(temp, fast=True)
            report = runner.run()
            self.assertEqual(report["status"], "ESCAPE_TRANSITION_VERIFIED")
            labels = [row["observation_label"] for row in owner.samples]
            down = next(i for i, row in enumerate(owner.samples)
                        if row["observation_label"] == "PRE_BURST_FIRST")
            field = next(i for i, row in enumerate(owner.samples)
                         if row["observation_label"] == "POST_A_OVERWORLD_FIRST")
            self.assertEqual([row["button"] for row in report["input_journal"]["events"]
                              if row.get("status") == "KEYDOWN_ATTEMPTED"], ["DOWN", "RIGHT", "A"])
            self.assertLess(down, field)
            self.assertTrue(all("POST_DOWN_FIRST" not in label and "POST_RIGHT_FIRST" not in label
                                for label in labels))
            self.assertFalse(report["steps"][0]["input_event"]["focus_reused"])
            self.assertTrue(report["steps"][1]["input_event"]["focus_reused"])
            self.assertTrue(report["steps"][2]["input_event"]["focus_reused"])
            self.assertIsInstance(report["field_teardown_seconds"], float)
            self.assertIsInstance(report["first_positive_field_monotonic"], float)
            self.assertIsInstance(report["a_to_first_positive_field_seconds"], float)
            self.assertIsInstance(report["a_to_second_positive_field_seconds"], float)
            self.assertGreaterEqual(report["a_to_second_positive_field_seconds"],
                                    report["a_to_first_positive_field_seconds"])

    def test_one_gdb_connection_records_entire_three_button_sequence(self):
        with tempfile.TemporaryDirectory() as temp:
            runner, owner, controller, root = self.make(temp)
            report = runner.run()
            self.assertEqual(report["status"], "ESCAPE_TRANSITION_VERIFIED")
            self.assertEqual(controller.presses, ["DOWN", "RIGHT", "A"])
            self.assertEqual(_GDB.made, 1)
            self.assertEqual(report["gdb_connection_count_final"], 1)
            self.assertEqual(report["input_status"], "KEY_RELEASED")
            self.assertEqual(report["input_journal"]["attempted_buttons"], ["DOWN", "RIGHT", "A"])
            labels = [row["observation_label"] for row in owner.samples]
            self.assertIn("PRE_DOWN_FIRST", labels); self.assertIn("KEYDOWN_RIGHT_FIRST", labels)
            self.assertIn("POST_A_OVERWORLD_FIRST", labels)
            self.assertTrue(all("continuous_after" in step for step in report["steps"]))

    def test_after_a_switches_owner_to_lightweight_teardown_mode(self):
        with tempfile.TemporaryDirectory() as temp:
            modes=[]
            runner, owner, controller, root = self.make(temp)
            runner.after_input=lambda button: modes.append(button)
            report=runner.run()
            self.assertEqual(report["status"], "ESCAPE_TRANSITION_VERIFIED")
            self.assertEqual(modes, ["DOWN", "RIGHT", "A"])

    def test_verified_escape_can_leave_owner_open_for_next_wild_cycle(self):
        with tempfile.TemporaryDirectory() as temp:
            runner, owner, controller, root = self.make(temp, fast=True)
            runner.keep_owner_open = True
            report = runner.run()
            self.assertEqual(report["status"], "ESCAPE_TRANSITION_VERIFIED")
            self.assertFalse(owner.done.is_set())
            self.assertEqual(owner.connection_count, 1)
            owner.cancel("ABORTED")

    def test_live_cursor_derived_recovery_plan_can_send_only_a(self):
        """A recovery at RUN must not blindly replay DOWN/RIGHT."""
        with tempfile.TemporaryDirectory() as temp:
            runner, owner, controller, root = self.make(temp, fast=True)
            runner.initial_cursor_index = 3
            runner.escape_plan = ("A",)
            runner._burst_admitted = False
            controller.state["cursor"] = 3
            report = runner.run()
            self.assertEqual(report["status"], "ESCAPE_TRANSITION_VERIFIED")
            self.assertEqual(controller.presses, ["A"])
            self.assertEqual(report["input_journal"]["attempted_buttons"], ["A"])

    def test_cursor_mismatch_stops_before_later_buttons(self):
        with tempfile.TemporaryDirectory() as temp:
            runner, owner, controller, root = self.make(temp, mismatch="DOWN")
            report = runner.run()
            self.assertEqual(report["status"], "STOPPED_UNCERTAIN")
            self.assertEqual(controller.presses, ["DOWN"])
            self.assertFalse(any(row.get("button") == "A" for row in report["input_journal"]["events"]))

    def test_pre_keydown_failure_sends_no_input(self):
        with tempfile.TemporaryDirectory() as temp:
            runner, owner, controller, root = self.make(temp, reject_call=2)
            report = runner.run()
            self.assertEqual(report["status"], "STOPPED_UNCERTAIN")
            self.assertEqual(report["input_status"], "NO_INPUT_ATTEMPTED")
            self.assertEqual(controller.presses, [])

    def test_exception_after_a_and_post_a_failure_are_input_result_unknown_without_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            runner, owner, controller, root = self.make(temp, mismatch="A_WRITE")
            report = runner.run()
            self.assertEqual(report["status"], "INPUT_SENT_RESULT_UNKNOWN")
            self.assertEqual(controller.presses, ["DOWN", "RIGHT", "A"])
            self.assertEqual(report["input_status"], "INPUT_OUTCOME_UNKNOWN")
        # A successful host A followed by a recorder failure is also unknown.
        with tempfile.TemporaryDirectory() as temp:
            # The field transition begins only after the A write.  Fail the
            # first resulting post-A observation by state, not a fragile
            # hard-coded recorder index that changes as health samples grow.
            runner, owner, controller, root = self.make(temp, fail_when_field=True)
            report = runner.run()
            self.assertEqual(report["status"], "INPUT_SENT_RESULT_UNKNOWN")
            self.assertEqual(controller.presses, ["DOWN", "RIGHT", "A"])
            self.assertTrue(report["gameplay_input_sent"])

    def test_disconnect_and_unsettled_field_stop_without_extra_a(self):
        with tempfile.TemporaryDirectory() as temp:
            runner, owner, controller, root = self.make(temp, fail_index=3)
            report = runner.run()
            self.assertEqual(report["status"], "STOPPED_UNCERTAIN")
            self.assertEqual(controller.presses, [])
        with tempfile.TemporaryDirectory() as temp:
            runner, owner, controller, root = self.make(temp, mismatch="FIELD", settle_timeout=.02)
            report = runner.run()
            self.assertEqual(report["status"], "INPUT_SENT_RESULT_UNKNOWN")
            self.assertEqual(controller.presses, ["DOWN", "RIGHT", "A"])
