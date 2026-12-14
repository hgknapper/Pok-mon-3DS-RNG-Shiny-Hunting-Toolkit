import threading
import unittest
from unittest.mock import Mock, patch

from pokemon3ds_support.shiny_autocatch_handoff import (
    AUTO_CATCH, RESUMING_HUNT, STOPPED, ShinyAutoCatchLifecycle,
    extract_verified_single_shiny, extract_verified_single_target, same_target,
)


def shiny_report(*, classification="SINGLE", status="SHINY_FOUND"):
    opponent = {"slot": 0, "raw_sha256": "a" * 64,
                "pokemon": {"species": 676, "pid": 0x12345678,
                            "ec": 0x87654321, "shiny": True, "shiny_xor": 3}}
    return {"capture_directory": "/tmp/wild", "result": {
        "status": status, "last_cycle": {"run": "cycle_001", "five_slot_decision": {
            "classification": classification, "current_opponents": [opponent]}}}}


class ShinyAutoCatchHandoffTests(unittest.TestCase):
    def test_single_shiny_extracts_exact_identity(self):
        target, reason = extract_verified_single_shiny(shiny_report())
        self.assertEqual(reason, "VERIFIED_SINGLE_SHINY")
        self.assertEqual(target["species"], 676)
        self.assertEqual(target["pid"], 0x12345678)
        self.assertEqual(target["ec"], 0x87654321)
        self.assertEqual(target["encounter_type"], "SINGLE")

    def test_horde_is_blocked_before_any_catch(self):
        target, reason = extract_verified_single_shiny(shiny_report(classification="HORDE"))
        self.assertIsNone(target)
        self.assertEqual(reason, "AUTO_CATCH_HORDE_UNSUPPORTED")

    def test_explicit_catch_every_target_accepts_a_verified_nonshiny_single(self):
        report = shiny_report(status="TARGET_FOUND")
        report["result"]["last_cycle"]["five_slot_decision"]["current_opponents"][0]["pokemon"]["shiny"] = False
        target, reason = extract_verified_single_target(report, require_shiny=False)
        self.assertEqual(reason, "VERIFIED_SINGLE_CATCH_EVERY_TARGET")
        self.assertEqual((target["species"], target["pid"], target["ec"]),
                         (676, 0x12345678, 0x87654321))

    def test_catch_every_orchestrator_handoffs_target_found(self):
        from pokemon3ds_support.gui import Dashboard
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_owner_lock = threading.RLock(); dashboard.wild_test_owner = None
        dashboard.wild_test_stop = threading.Event(); dashboard._autocatch_run_options = None
        dashboard._queue_wild_event = lambda event: None
        report = shiny_report(status="TARGET_FOUND")
        report["result"]["last_cycle"]["five_slot_decision"]["current_opponents"][0]["pokemon"]["shiny"] = False
        dashboard._run_one_unified_wild_segment = Mock(side_effect=[report, {"result": {"status": "USER_STOPPED"}}])
        dashboard._legacy_autocatch_test_worker = Mock(return_value={"status": "COMPLETE", "post_capture_complete": True})
        dashboard._run_unified_hunt_with_autocatch_handoff({
            "mode": "CONTINUOUS_SHINY_HUNT", "auto_catch_handoff": {
                "enabled": True, "catch_every_test": True, "max_throws": 5}})
        self.assertEqual(dashboard._legacy_autocatch_test_worker.call_count, 1)
        self.assertFalse(dashboard._autocatch_run_options is not None)

    def test_iv_target_orchestrator_handoffs_verified_nonshiny_single(self):
        from pokemon3ds_support.gui import Dashboard
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_owner_lock = threading.RLock(); dashboard.wild_test_owner = None
        dashboard.wild_test_stop = threading.Event(); dashboard._autocatch_run_options = None
        dashboard._queue_wild_event = lambda event: None
        target_report = shiny_report(status="TARGET_FOUND")
        target_report["result"]["last_cycle"]["five_slot_decision"]["current_opponents"][0]["pokemon"]["shiny"] = False
        dashboard._run_one_unified_wild_segment = Mock(side_effect=[target_report, {"result": {"status": "USER_STOPPED"}}])
        dashboard._legacy_autocatch_test_worker = Mock(return_value={"status": "COMPLETE", "post_capture_complete": True})
        dashboard._run_unified_hunt_with_autocatch_handoff({
            "mode": "CONTINUOUS_SHINY_HUNT", "auto_catch_handoff": {
                "enabled": True, "iv_target_handoff": True, "max_throws": 5}})
        dashboard._legacy_autocatch_test_worker.assert_called_once()

    def test_pre_catch_save_shortcut_precedes_the_catch_worker(self):
        from pokemon3ds_support.gui import Dashboard
        from pokemon3ds_support.wild_encounter import WildEncounterConfig
        from unittest.mock import patch
        dashboard=Dashboard.__new__(Dashboard)
        dashboard.wild_test_owner_lock=threading.RLock();dashboard.wild_test_owner=None
        dashboard.wild_test_stop=threading.Event();dashboard._autocatch_run_options=None
        dashboard._queue_wild_event=lambda event: None
        dashboard._run_one_unified_wild_segment=Mock(side_effect=[
            shiny_report(),{'result':{'status':'USER_STOPPED'}}])
        calls=[]
        dashboard._legacy_autocatch_test_worker=lambda **_: (
            calls.append('catch') or {'status':'COMPLETE','post_capture_complete':True})
        plan={'mode':'CONTINUOUS_SHINY_HUNT',
              'catch_config':WildEncounterConfig(create_pre_catch_state=True),
              'auto_catch_handoff':{'enabled':True,'max_throws':5}}
        with patch('pokemon3ds_support.azahar_save_state_hotkey.AzaharSaveStateHotkey.create',
                   side_effect=lambda: (calls.append('save') or {'status':'SAVE_STATE_SHORTCUT_DELIVERED_UNVERIFIED'})):
            dashboard._run_unified_hunt_with_autocatch_handoff(plan)
        self.assertEqual(calls,['save','catch'])

    def test_verified_shiny_segment_defers_legacy_autocatch_to_gui_handoff(self):
        """A shiny segment must return SHINY_FOUND for the GUI handoff owner.

        The low-level X/Y CatchController does not have verified ball/catch
        signals.  Passing auto_catch=True here used to stop the hunt with
        AUTO_CATCH_UNAVAILABLE before the save-state and proven handoff ran.
        """
        from pokemon3ds_support.gui import Dashboard
        from pokemon3ds_support.wild_encounter import WildEncounterConfig
        import pokemon3ds_support.wild_fast_hunt as fast
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_stop = threading.Event()
        dashboard._queue_wild_event = lambda event: None
        dashboard._set_wild_test_owner = lambda owner: None
        original = WildEncounterConfig(auto_catch=True, catch_every_encounter=False)
        plan = {
            "mode": "FAST_CONTINUOUS_SHINY_HUNT",
            "direction": "Horizontal",
            "sprint": False,
            "catch_config": original,
            "auto_catch_handoff": {"enabled": True},
        }
        seen = []
        with patch.object(fast, "run_fast_unified_wild_hunt",
                          side_effect=lambda **kwargs: seen.append(kwargs) or {"result": {"status": "SHINY_FOUND"}}):
            result = dashboard._run_one_unified_wild_segment(plan)
        self.assertEqual(result["result"]["status"], "SHINY_FOUND")
        self.assertEqual(len(seen), 1)
        self.assertFalse(seen[0]["catch_config"].auto_catch)
        self.assertTrue(original.auto_catch)

    def test_iv_target_handoff_also_defers_legacy_autocatch(self):
        from pokemon3ds_support.gui import Dashboard
        from pokemon3ds_support.wild_encounter import WildEncounterConfig
        import pokemon3ds_support.wild_fast_hunt as fast
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_stop = threading.Event()
        dashboard._queue_wild_event = lambda event: None
        dashboard._set_wild_test_owner = lambda owner: None
        original = WildEncounterConfig(auto_catch=True, minimum_iv_total=180)
        plan = {
            "mode": "FAST_CONTINUOUS_SHINY_HUNT", "direction": "Horizontal",
            "sprint": False, "catch_config": original,
            "auto_catch_handoff": {"enabled": True, "iv_target_handoff": True},
        }
        seen = []
        with patch.object(fast, "run_fast_unified_wild_hunt",
                          side_effect=lambda **kwargs: seen.append(kwargs) or {"result": {"status": "TARGET_FOUND"}}):
            dashboard._run_one_unified_wild_segment(plan)
        self.assertFalse(seen[0]["catch_config"].auto_catch)

    def test_catch_every_handoff_also_defers_legacy_autocatch(self):
        from pokemon3ds_support.gui import Dashboard
        from pokemon3ds_support.wild_encounter import WildEncounterConfig
        import pokemon3ds_support.wild_fast_hunt as fast
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_stop = threading.Event()
        dashboard._queue_wild_event = lambda event: None
        dashboard._set_wild_test_owner = lambda owner: None
        original = WildEncounterConfig(auto_catch=True, catch_every_encounter=True)
        plan = {
            "mode": "FAST_CONTINUOUS_SHINY_HUNT", "direction": "Horizontal",
            "sprint": False, "catch_config": original,
            "auto_catch_handoff": {"enabled": True, "catch_every_test": True},
        }
        seen = []
        with patch.object(fast, "run_fast_unified_wild_hunt",
                          side_effect=lambda **kwargs: seen.append(kwargs) or {"result": {"status": "TARGET_FOUND"}}):
            dashboard._run_one_unified_wild_segment(plan)
        self.assertFalse(seen[0]["catch_config"].auto_catch)

    def test_target_mismatch_is_not_equal(self):
        target, _ = extract_verified_single_shiny(shiny_report())
        self.assertTrue(same_target(target, dict(target)))
        self.assertFalse(same_target(target, {**target, "pid": 1}))

    def test_only_complete_field_verified_authorizes_resume(self):
        target, _ = extract_verified_single_shiny(shiny_report())
        lifecycle = ShinyAutoCatchLifecycle("FAST_CONTINUOUS_SHINY_HUNT", {"mode": "FAST"})
        lifecycle.begin_handoff(target); lifecycle.catch_started()
        self.assertEqual(lifecycle.state, AUTO_CATCH)
        self.assertFalse(lifecycle.catch_complete({"status": "COMPLETE", "post_capture_complete": False}))
        self.assertEqual(lifecycle.state, STOPPED)
        lifecycle = ShinyAutoCatchLifecycle("CONTINUOUS_SHINY_HUNT", {})
        lifecycle.begin_handoff(target); lifecycle.catch_started()
        self.assertTrue(lifecycle.catch_complete({"status": "COMPLETE", "post_capture_complete": True}))
        self.assertEqual(lifecycle.state, RESUMING_HUNT)

    def test_gui_orchestrator_reuses_worker_then_restarts_frozen_mode(self):
        from pokemon3ds_support.gui import Dashboard
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_owner_lock = threading.RLock()
        dashboard.wild_test_owner = None
        dashboard.wild_test_stop = threading.Event()
        dashboard._autocatch_run_options = None
        events = []
        dashboard._queue_wild_event = events.append
        reports = [
            shiny_report(),
            {"result": {"status": "USER_STOPPED", "completed_cycles": 4}},
        ]
        dashboard._run_one_unified_wild_segment = Mock(side_effect=reports)
        seen = []
        def catch_worker(*, publish_result):
            self.assertFalse(publish_result)
            seen.append(dict(dashboard._autocatch_run_options))
            return {"status": "COMPLETE", "post_capture_complete": True}
        dashboard._legacy_autocatch_test_worker = catch_worker
        plan = {"mode": "FAST_CONTINUOUS_SHINY_HUNT", "auto_catch_handoff": {
            "enabled": True, "max_throws": 5,
            "ball_priority": ("Quick Ball", "Ultra Ball"),
            "source_mode": "FAST_CONTINUOUS_SHINY_HUNT"}}
        report = dashboard._run_unified_hunt_with_autocatch_handoff(plan)
        self.assertEqual(dashboard._run_one_unified_wild_segment.call_count, 2)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["verified_shiny_handoff_target"]["pid"], 0x12345678)
        self.assertEqual(report["shiny_autocatch_handoff"]["caught_shinies"], 1)
        self.assertTrue(any(row["unified_wild_progress"]["stage"] == "HUNT_RESUMED" for row in events))

    def test_gui_orchestrator_does_not_restart_incomplete_catch(self):
        from pokemon3ds_support.gui import Dashboard
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_owner_lock = threading.RLock()
        dashboard.wild_test_owner = None
        dashboard.wild_test_stop = threading.Event()
        dashboard._autocatch_run_options = None
        dashboard._queue_wild_event = lambda event: None
        dashboard._run_one_unified_wild_segment = Mock(return_value=shiny_report())
        dashboard._legacy_autocatch_test_worker = lambda **kwargs: {"status": "UNKNOWN", "post_capture_complete": False}
        plan = {"mode": "CONTINUOUS_SHINY_HUNT", "auto_catch_handoff": {
            "enabled": True, "max_throws": 5, "ball_priority": ("Quick Ball",)}}
        report = dashboard._run_unified_hunt_with_autocatch_handoff(plan)
        self.assertEqual(dashboard._run_one_unified_wild_segment.call_count, 1)
        self.assertFalse(report["shiny_autocatch_handoff"]["resumed"])
        self.assertEqual(report["shiny_autocatch_handoff"]["stop_reason"], "AUTO_CATCH_INCOMPLETE")

    def test_checkbox_off_preserves_shiny_without_starting_catch(self):
        from pokemon3ds_support.gui import Dashboard
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_owner_lock = threading.RLock(); dashboard.wild_test_owner = None
        dashboard.wild_test_stop = threading.Event(); dashboard._autocatch_run_options = None
        dashboard._queue_wild_event = lambda event: None
        dashboard._run_one_unified_wild_segment = Mock(return_value=shiny_report())
        dashboard._legacy_autocatch_test_worker = Mock()
        report = dashboard._run_unified_hunt_with_autocatch_handoff({
            "mode": "CONTINUOUS_SHINY_HUNT", "auto_catch_handoff": {"enabled": False}})
        self.assertEqual(dashboard._run_one_unified_wild_segment.call_count, 1)
        dashboard._legacy_autocatch_test_worker.assert_not_called()
        self.assertFalse(report["shiny_autocatch_handoff"]["enabled"])

    def test_horde_shiny_is_stopped_without_catch_or_resume(self):
        from pokemon3ds_support.gui import Dashboard
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_owner_lock = threading.RLock(); dashboard.wild_test_owner = None
        dashboard.wild_test_stop = threading.Event(); dashboard._autocatch_run_options = None
        dashboard._queue_wild_event = lambda event: None
        dashboard._run_one_unified_wild_segment = Mock(return_value=shiny_report(classification="HORDE"))
        dashboard._legacy_autocatch_test_worker = Mock()
        report = dashboard._run_unified_hunt_with_autocatch_handoff({
            "mode": "CONTINUOUS_SHINY_HUNT", "auto_catch_handoff": {"enabled": True}})
        dashboard._legacy_autocatch_test_worker.assert_not_called()
        self.assertEqual(report["shiny_autocatch_handoff"]["stop_reason"], "AUTO_CATCH_HORDE_UNSUPPORTED")

    def test_catch_every_is_retained_as_an_explicit_handoff_test_mode(self):
        """Catch Every deliberately exercises guarded Auto Catch on singles."""
        from pokemon3ds_support.gui import Dashboard
        from pokemon3ds_support.wild_encounter import WildEncounterConfig
        class V:
            def __init__(self, value=None): self.value = value
            def get(self): return self.value
            def set(self, value): self.value = value
        dashboard = Dashboard.__new__(Dashboard)
        dashboard.wild_test_worker = None
        dashboard._wild_config_changed = lambda: None
        dashboard.wild_config_error = None
        dashboard.wild_test_stop = threading.Event(); dashboard.wild_stop_event = threading.Event()
        dashboard.wild_status = V(); dashboard.wild_test_mode = V(); dashboard.wild_test_result = V()
        dashboard.wild_test_state = V(); dashboard.wild_test_encounters = V(); dashboard.wild_test_completed = V()
        dashboard.wild_test_battles = V(); dashboard.wild_test_shinies = V(); dashboard.wild_test_pokemon = V()
        dashboard.wild_test_rate = V(); dashboard.wild_sprint = V(True); dashboard.wild_direction = V("Horizontal — 4 Left → 4 Right")
        dashboard.wild_speed_target = V("Unchanged — existing speed (legacy working hunt)")
        dashboard.wild_max_throws = V("5"); dashboard.detect_status = lambda: {
            "title_id": "Y", "profile": "XY_X_1.5"
        }
        dashboard.update_wild_diag_controls = lambda: None
        dashboard.wild_backend_config = WildEncounterConfig(
            auto_catch=True, catch_every_encounter=True,
            minimum_iv_per_stat=30, minimum_iv_total=180)
        plans = []
        class Thread:
            def __init__(self, *, target, args, daemon): plans.append(args[0])
            def start(self): pass
        import pokemon3ds_support.gui as gui
        old = gui.threading.Thread; gui.threading.Thread = Thread
        try:
            dashboard._start_wild_run("CONTINUOUS_SHINY_HUNT", "starting")
        finally:
            gui.threading.Thread = old
        effective = plans[0]["catch_config"]
        self.assertTrue(effective.auto_catch)
        self.assertTrue(effective.catch_every_encounter)
        self.assertEqual(effective.minimum_iv_per_stat, 30)
        self.assertEqual(effective.minimum_iv_total, 180)
        self.assertTrue(plans[0]['auto_catch_handoff']['catch_every_test'])
        self.assertTrue(plans[0]['auto_catch_handoff']['iv_target_handoff'])
