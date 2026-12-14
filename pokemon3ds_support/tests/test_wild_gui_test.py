"""No-input contracts for the bounded GUI Wild Encounter test."""

import inspect
import json
import tempfile
import threading
import hashlib
from pathlib import Path
import unittest
import struct
import time
from unittest import mock

from pokemon3ds_support.gui import Dashboard
from pokemon3ds_support.wild_gui_test import (
    BATTLE_ESCAPE,
    OVERWORLD_ENCOUNTER,
    READ_ONLY_ONLY,
    plan_from_recheck,
    SingleEncounterGenerationTest,
    _field_sample,
    _battle_transition_candidate,
    _battle_menu_ready,
    _valid_slot0,
    _review_context_matches,
    _merge_escape_observations,
    _stable_inspection_matches_fresh_menu,
    _escape_plan_from_live_cursor,
    _fresh_window_provenance_required,
    _reacquire_prepared_walking_focus,
    WildHuntSession,
    capture_gui_test_recheck,
    _pulse_gap_stats,
    MAX_ESCAPE_ATTEMPTS,
)
from pokemon3ds_support.wild_horde_runner import timing_report
from pokemon3ds_support.research.v34_phase_recorder import sample_menu_probe
from pokemon3ds_support.wild_module_state import (
    BATTLE_MODULE_UNLOADED_OR_REPLACED,
    BATTLE_MODULE_VERIFIED,
)
from pokemon3ds_support.wild_supervised_escape import SupervisedEscapeGate
from pokemon3ds_support.wild_supervised_sequence import settled_overworld
from pokemon3ds_support.wild_gui_test import run_combined_cycle
from pokemon3ds_support.wild_gui_test import run_repeating_hunt


def report(*, module, matches=False, stable=False, index=None):
    return {
        "matches_v35_current_battle_identity": matches,
        "stable_across_two_reads": stable,
        "screenshot": "fresh/screen.png",
        "observed": {"cursor": {"index": index},
                     "slot0": {"species": 10, "shiny": False}},
        "lifecycle": {"module_state": module},
    }


class WildGuiTestContracts(unittest.TestCase):
    def test_release_to_next_keydown_statistics_are_exact_and_distinct_from_keydown_intervals(self):
        stats=_pulse_gap_stats([.50,.40,.60,.45])
        self.assertEqual(stats['count'],4)
        self.assertAlmostEqual(stats['average'],.4875)
        self.assertAlmostEqual(stats['median'],.475)
        self.assertAlmostEqual(stats['maximum'],.60)
        self.assertIsNotNone(stats['p95'])
    def test_walking_hold_profile_is_explicit_and_unthrottled_can_be_shorter(self):
        seen=[]
        def cycle(**kwargs):
            seen.append(kwargs.get('walking_hold_seconds'))
            return {'status':'STOPPED_UNCERTAIN','reason':'fixture stop',
                    'timing':{},'input_journal':{'status':'NO_INPUT_ATTEMPTED'}}
        with tempfile.TemporaryDirectory() as temp, mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle',side_effect=cycle):
            run_repeating_hunt(capture_root=temp,run_prefix='cadence',sprint=False,
                               direction='Horizontal — 1 Left → 1 Right',cancel=lambda:False,
                               max_encounters=1,walking_hold_seconds=.06)
            run_repeating_hunt(capture_root=temp,run_prefix='cadence_legacy',sprint=False,
                               direction='Horizontal — 1 Left → 1 Right',cancel=lambda:False,
                               max_encounters=1,walking_hold_seconds=.10)
        self.assertEqual(seen,[.06,.10])

    def test_timing_report_keeps_cycle_stage_statistics_and_excludes_missing_values(self):
        records=[
            {'status':'ESCAPE_TRANSITION_VERIFIED','cycle_elapsed_seconds':10.0,
             'five_slot_decision':{'classification':'SINGLE'},
             'timing':{'start_to_first_walking_keydown_seconds':1.0,
                       'walking_to_encounter_seconds':2.0,
                       'encounter_to_inspection_seconds':3.0,
                       'inspection_to_first_down_seconds':1.0,
                       'a_to_verified_field_seconds':3.0}},
            {'status':'ESCAPE_TRANSITION_VERIFIED','cycle_elapsed_seconds':20.0,
             'five_slot_decision':{'classification':'HORDE'},
             'timing':{'start_to_first_walking_keydown_seconds':2.0,
                       'walking_to_encounter_seconds':4.0,
                       'encounter_to_inspection_seconds':6.0,
                       'inspection_to_first_down_seconds':2.0,
                       'a_to_verified_field_seconds':6.0}},
        ]
        report=timing_report(records)
        self.assertEqual(report['combined']['sample_count'],2)
        self.assertEqual(report['singles']['sample_count'],1)
        self.assertEqual(report['hordes']['sample_count'],1)
        self.assertEqual(report['combined']['stages']['walk_to_encounter']['median'],3.0)
        self.assertEqual(report['combined']['stages']['cycle_total']['maximum'],20.0)
    def test_recovery_routes_are_derived_from_the_current_live_cursor(self):
        self.assertEqual(_escape_plan_from_live_cursor(0), ("DOWN", "RIGHT", "A"))
        self.assertEqual(_escape_plan_from_live_cursor(1), ("RIGHT", "A"))
        self.assertEqual(_escape_plan_from_live_cursor(2), ("RIGHT", "A"))
        self.assertEqual(_escape_plan_from_live_cursor(3), ("A",))
        self.assertIsNone(_escape_plan_from_live_cursor(None))
        self.assertIsNone(_escape_plan_from_live_cursor(4))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_twelfth_cycle_failure_fixture_was_live_battle_not_field(self):
        """Regression for the evidence that authorises a menu-only recovery probe."""
        root = Path(__file__).parents[1] / "captures/gui_wild_test"
        manifest = json.loads((root / "gui_20260928T100859_11696dbf_session" /
                               "CONTINUOUS_WILD_SESSION" / "manifest.json").read_text())
        post_a = [row for row in manifest["samples"]
                  if row.get("sample", -1) >= 240
                  and str(row.get("observation_label", "")).startswith("POST_A_OVERWORLD")]
        self.assertTrue(post_a)
        for row in post_a:
            points = row["battle_module"]["points"]
            self.assertTrue(all(point.get("battle_match") is True for point in points[:2]))
            self.assertFalse(any(point.get("field_match") is True for point in points[:2]))
            self.assertEqual(row["application"], "0x83e60b8")
            self.assertEqual(row["ui_owner"], "0x8515904")
            self.assertFalse(row["read_errors"])

    def test_transient_prepared_focus_loss_reacquires_then_requires_fresh_field(self):
        field = {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                 "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED,
                                   "points": [{"field_match": True}, {"field_match": True}]},
                 "session_root": "0x0", "application": "0x0", "ui_owner": "0x0",
                 "action_select": "0x0", "navigation_child": "0x0", "cursor_valid": False,
                 "read_errors": [], "reads": [{"name": "root_global", "persisted_verified": True}]}
        class Controller:
            def __init__(self): self.begun = 0
            def _walking_focus(self): raise RuntimeError("Game focus changed during walking")
            def begin_walking(self, **unused): self.begun += 1
        controller = Controller(); reads = []
        row = _reacquire_prepared_walking_focus(controller, lambda: reads.append(True) or field, lambda: False)
        self.assertIs(row, field); self.assertEqual(controller.begun, 1); self.assertEqual(reads, [True])
        with self.assertRaisesRegex(RuntimeError, "Field state changed"):
            _reacquire_prepared_walking_focus(controller, lambda: {}, lambda: False)

    def test_prepared_window_identity_change_is_not_reacquired(self):
        class Controller:
            def __init__(self): self.begun = 0
            def _walking_focus(self): raise RuntimeError("Game window identity changed during walking")
            def begin_walking(self, **unused): self.begun += 1
        controller = Controller()
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            _reacquire_prepared_walking_focus(controller, lambda: {}, lambda: False)
        self.assertEqual(controller.begun, 0)

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_long_run_cycle_38_field_fixture_uses_live_field_bytes_not_stale_loader(self):
        manifest_path = (Path(__file__).parents[1] / "captures/gui_wild_test" /
                         "gui_20260928T155934_3f17174f_session" /
                         "CONTINUOUS_WILD_SESSION" / "manifest.json")
        rows = json.loads(manifest_path.read_text())["samples"]
        sample = next(row for row in rows if row.get("sample") == 769)
        self.assertEqual(sample["battle_module"]["status"], "MODULE_STATE_UNKNOWN")
        self.assertTrue(all(point.get("field_match") is True
                            for point in sample["battle_module"]["points"][:2]))
        self.assertTrue(_field_sample(sample))
        bad = dict(sample)
        bad["battle_module"] = {"status": "MODULE_STATE_UNKNOWN", "points": []}
        self.assertFalse(_field_sample(bad))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_cycle_50_recovery_fixture_has_stable_new_raw_hash_and_same_ec_pid(self):
        manifest_path = (Path(__file__).parents[1] / "captures/gui_wild_test" /
                         "gui_20260928T161137_efdf0831_session" /
                         "CONTINUOUS_WILD_SESSION" / "manifest.json")
        rows = json.loads(manifest_path.read_text())["samples"]
        original = next(row for row in rows if row.get("sample") == 922)["slots"][0]
        first = next(row for row in rows if row.get("sample") == 967)["slots"][0]
        second = next(row for row in rows if row.get("sample") == 968)["slots"][0]
        self.assertNotEqual(original["raw_sha256"], first["raw_sha256"])
        self.assertEqual(first["raw_sha256"], second["raw_sha256"])
        for field in ("species", "ec", "pid"):
            self.assertEqual(original["decoded"][field], first["decoded"][field])
            self.assertEqual(first["decoded"][field], second["decoded"][field])
        self.assertIs(first["decoded"]["shiny"], False)
        self.assertIs(second["decoded"]["shiny"], False)

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_fletchling_unknown_loader_passes_gate_only_with_live_signatures(self):
        root = Path(__file__).parents[1] / "captures/gui_wild_test/gui_20260926T211451_f46bb6d5"
        rows = json.loads((root / "COMBINED_CYCLE/manifest.json").read_text())["samples"]
        base = next(row for row in rows if row.get("slots"))
        first = dict(base); second = dict(base)
        for row in (first, second):
            row.update({"cursor_valid": True, "navigation_index": 0, "navigation_previous": 0,
                        "action_select_secondary": row["action_select"],
                        "owner_action_7c": row["action_select"], "owner_action_88": row["action_select"]})
        identity = {"species": 661, "ec": base["slots"][0]["decoded"]["ec"],
                    "pid": base["slots"][0]["decoded"]["pid"],
                    "raw_sha256": base["slots"][0]["raw_sha256"]}
        preflight = {"current_encounter_identity": identity, "current_encounter_ready": True,
                     "run_preconditions": {"ready": True},
                     "current_chain": {key: base[key] for key in ("session_root", "application", "ui_owner", "action_select", "navigation_child")},
                     "current_provenance": base["session_provenance"],
                     "emulator_process_after": base["emulator_process"],
                     "review_binding": {"ordinary_single": True, "menu_visible": True}}
        gate = SupervisedEscapeGate(preflight)
        recorder = {"status": "RECORDING", "samples": 1, "last_success_time": time.time()}
        self.assertTrue(gate.admit(first, second, 0, recorder=recorder).allowed)
        bad = dict(first); bad["read_errors"] = [{"error": "probe"}]
        self.assertFalse(gate.admit(bad, second, 0, recorder=recorder).allowed)

    def test_settled_overworld_requires_positive_field_and_persisted_root(self):
        sample = {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                  "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED,
                                     "points": [{"field_match": True}, {"field_match": True}]},
                  "reads": [{"name": "root_global", "persisted_verified": True}],
                  "session_provenance": {"window_id": "w"}, "emulator_process": [{"pid": 1}],
                  "session_root": "0x0", "application": "0x0", "ui_owner": "0x0",
                  "action_select": "0x0", "navigation_child": "0x0", "cursor_valid": False}
        self.assertTrue(settled_overworld(sample))
        sample["battle_module"]["points"][0]["field_match"] = False
        self.assertFalse(settled_overworld(sample))

    def test_post_a_lightweight_samples_require_fresh_window_provenance(self):
        self.assertTrue(_fresh_window_provenance_required("OVERWORLD_LIGHTWEIGHT", "POST_A_OVERWORLD_FIRST"))
        self.assertFalse(_fresh_window_provenance_required("FAST_WALK", "POST_A_OVERWORLD_FIRST"))
        self.assertFalse(_fresh_window_provenance_required("OVERWORLD_LIGHTWEIGHT", "CONTINUOUS_INITIAL"))
        # Shape of the V37.28.1 failure: every RAM Field predicate passed,
        # but the optimized sampler supplied no current window list.
        sample = {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                  "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED,
                                    "points": [{"field_match": True}, {"field_match": True}]},
                  "reads": [{"name": "root_global", "persisted_verified": True}],
                  "session_provenance": None, "emulator_process": [{"pid": 1}],
                  "session_root": "0x0", "application": "0x0", "ui_owner": "0x0",
                  "action_select": "0x0", "navigation_child": "0x0", "cursor_valid": False}
        self.assertFalse(settled_overworld(sample))
        sample["session_provenance"] = {"window_id": "fresh-window"}
        self.assertTrue(settled_overworld(sample))

    def test_escape_probe_errors_from_either_reader_are_retained(self):
        full = {"read_errors": [{"name": "pk6", "error": "short"}], "reads": []}
        probe = {"read_errors": [{"name": "cursor", "error": "timeout"}], "reads": []}
        merged = _merge_escape_observations(full, probe)
        self.assertEqual(len(merged["read_errors"]), 2)

    def test_stable_pk6_cannot_be_merged_into_a_changed_menu_context(self):
        base = {"session_root": "0x1", "application": "0x2", "ui_owner": "0x3",
                "action_select": "0x4", "action_select_secondary": "0x4",
                "owner_action_7c": "0x4", "owner_action_88": "0x4",
                "navigation_child": "0x5", "session_provenance": {"window_id": "w"},
                "emulator_process": [{"pid": 1, "start_ticks": 2}],
                "gdb_owner_binding": {"owner": {"pid": 8, "start_ticks": 9},
                                      "selection": {"thread": 1}, "connection_count": 1}}
        self.assertTrue(_stable_inspection_matches_fresh_menu(base, dict(base))[0])
        changed = dict(base); changed["application"] = "0x6"
        self.assertFalse(_stable_inspection_matches_fresh_menu(base, changed)[0])
        changed = dict(base); changed["emulator_process"] = [{"pid": 2, "start_ticks": 3}]
        self.assertFalse(_stable_inspection_matches_fresh_menu(base, changed)[0])

    def test_repeating_progress_counts_only_verified_teardowns_and_keeps_last_result(self):
        records = [
            {"status": "ESCAPE_TRANSITION_VERIFIED", "slot0": {"decoded": {"species": 16, "shiny": False}},
             "shiny": False, "input_journal": {"status": "KEY_RELEASED"}, "timing": {"walking_seconds": 1.0}},
            {"status": "ESCAPE_TRANSITION_VERIFIED", "slot0": {"decoded": {"species": 659, "shiny": False}},
             "shiny": False, "input_journal": {"status": "KEY_RELEASED"}, "timing": {"walking_seconds": 2.0}},
            {"status": "ESCAPE_TRANSITION_VERIFIED", "slot0": {"decoded": {"species": 661, "shiny": False}},
             "shiny": False, "input_journal": {"status": "KEY_RELEASED"}, "timing": {"walking_seconds": 3.0}},
        ]
        events = []
        with mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle', side_effect=records):
            result = run_repeating_hunt(capture_root='/tmp', run_prefix='repeat', sprint=False,
                                        direction='Horizontal — 4 Left → 4 Right', cancel=lambda: False,
                                        progress_sink=events.append)
        self.assertEqual(result['status'], 'BOUNDED_COMPLETE')
        self.assertEqual(result['encounters'], 3)
        self.assertEqual(result['slot0']['decoded']['species'], 661)
        self.assertEqual(result['input_journal']['status'], 'KEY_RELEASED')
        self.assertEqual(result['timing']['walking_seconds'], 3.0)
        self.assertEqual([event['encounters'] for event in events if event['stage'] == 'OVERWORLD'], [1, 2, 3])
        self.assertEqual([event['timing']['walking_seconds'] for event in events if event['stage'] == 'OVERWORLD'], [1.0, 2.0, 3.0])

    def test_repeating_hunt_reuses_only_wild_owned_controller_and_closes_at_end(self):
        class Controller:
            made = 0
            def __init__(self, **unused): type(self).made += 1; self.releases = 0; self.closed = False
            def release_all(self): self.releases += 1
            def close(self): self.closed = True
        controller = []
        def make_controller(**kwargs):
            value = Controller(**kwargs); controller.append(value); return value
        def cycle(**kwargs):
            with kwargs['controller_context_factory']() as first:
                with kwargs['controller_context_factory']() as second:
                    self.assertIs(first, second)
            return {'status': 'ESCAPE_TRANSITION_VERIFIED',
                    'escape': {'field_verified_monotonic': time.monotonic()},
                    'timing': {'walking_seconds': 1.0},
                    'slot0': {'decoded': {'species': 16, 'shiny': False}},
                    'shiny': False, 'input_journal': {'status': 'KEY_RELEASED'}}
        with mock.patch('pokemon3ds_support.wild_gui_test.KeyboardController', side_effect=make_controller), \
             mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle', side_effect=cycle):
            result = run_repeating_hunt(capture_root='/tmp', run_prefix='reuse', sprint=False,
                                        direction='Horizontal — 1 Left → 1 Right', cancel=lambda: False,
                                        max_encounters=3)
        self.assertEqual(result['status'], 'BOUNDED_COMPLETE')
        self.assertEqual(len(controller), 1)
        self.assertTrue(controller[0].closed)
        self.assertGreaterEqual(controller[0].releases, 7)

    def test_repeating_hunt_keeps_one_prepared_owner_and_controller_for_three_cycles(self):
        class Session:
            def __init__(self):
                self.binds = 0; self.contexts = 0; self.closed = []; self.owner = object()
            def bind_cycle(self): self.binds += 1
            def controller_context(self):
                self.contexts += 1
                class Lease:
                    def __enter__(inner): return inner
                    def __exit__(inner, *unused): return False
                return Lease()
            def fresh_field_admission(self):
                return {"session_provenance": {"window_id": "fresh"}}
            def finish_cycle(self, result): pass
            def close(self, *, complete=False): self.closed.append(complete); return {"status": "COMPLETE"}
        session = Session()
        seen = []
        def cycle(**kwargs):
            seen.append(kwargs["persistent_session"])
            self.assertIs(kwargs["controller_context_factory"].__self__, session)
            return {"status": "ESCAPE_TRANSITION_VERIFIED",
                    "escape": {"field_verified_monotonic": time.monotonic()},
                    "timing": {"walking_seconds": 1.0},
                    "slot0": {"decoded": {"species": 16, "shiny": False}},
                    "shiny": False, "input_journal": {"status": "KEY_RELEASED"}}
        with mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle', side_effect=cycle):
            result = run_repeating_hunt(capture_root='/tmp', run_prefix='session', sprint=False,
                                        direction='Horizontal — 4 Left → 4 Right', cancel=lambda: False,
                                        max_encounters=3, persistent_session=session)
        self.assertEqual(result["status"], "BOUNDED_COMPLETE")
        self.assertEqual(seen, [session, session, session])
        self.assertEqual(session.closed, [True])

    def test_continuous_hunt_runs_beyond_three_and_counts_each_inspected_encounter(self):
        calls = []
        with tempfile.TemporaryDirectory() as temp:
            def cancel():
                return len(calls) >= 4
            def cycle(**kwargs):
                calls.append(kwargs['run_id'])
                # The same identity is deliberately used twice: encounter
                # counting is scoped to the observed lifecycle, not globally
                # deduplicated by a coincidentally reused PK6 identity.
                identity = {'species': 16, 'ec': 1, 'pid': 2, 'raw_sha256': 'a' * 64}
                kwargs['progress_sink']({'stage': 'INSPECTED', 'encounter_identity': identity,
                                        'pokemon': dict(identity, shiny=False), 'shiny': False})
                return {'status': 'ESCAPE_TRANSITION_VERIFIED',
                        'escape': {'field_verified_monotonic': time.monotonic()},
                        'timing': {'walking_seconds': 1.0},
                        'slot0': {'decoded': {'species': 16, 'shiny': False}},
                        'shiny': False, 'input_journal': {'status': 'KEY_RELEASED'}}
            with mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle', side_effect=cycle):
                result = run_repeating_hunt(capture_root=temp, run_prefix='continuous', sprint=False,
                                            direction='Horizontal — 1 Left → 1 Right', cancel=cancel,
                                            continuous=True, max_encounters=None)
        self.assertEqual(result['status'], 'USER_STOPPED')
        self.assertEqual(len(calls), 4)
        self.assertEqual(result['completed_cycles'], 4)
        self.assertEqual(result['pokemon_found'], 4)

    def test_continuous_shiny_is_terminal_success_without_escape_or_next_cycle(self):
        calls = []
        events = []
        with tempfile.TemporaryDirectory() as temp:
            def cycle(**kwargs):
                calls.append(kwargs['run_id'])
                identity = {'species': 661, 'ec': 11, 'pid': 22, 'raw_sha256': 'b' * 64}
                kwargs['progress_sink']({'stage': 'INSPECTED', 'encounter_identity': identity,
                                        'pokemon': dict(identity, shiny=True, shiny_xor=0, nature='Bold', ivs={}),
                                        'shiny': True})
                return {'status': 'SHINY_FOUND', 'combined_status': 'SHINY_OR_UNKNOWN_PRESERVED',
                        'reason': 'shiny encounter preserved',
                        'slot0': {'decoded': dict(identity, shiny=True, shiny_xor=0, nature='Bold', ivs={})},
                        'shiny': True, 'input_journal': {'status': 'NO_INPUT_ATTEMPTED'}}
            with mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle', side_effect=cycle):
                result = run_repeating_hunt(capture_root=temp, run_prefix='shiny', sprint=False,
                                            direction='Horizontal — 1 Left → 1 Right', cancel=lambda: False,
                                            continuous=True, max_encounters=None, progress_sink=events.append)
        self.assertEqual(result['status'], 'SHINY_FOUND')
        self.assertEqual(result['pokemon_found'], 1)
        self.assertEqual(result['shinies_found'], 1)
        self.assertEqual(result['completed_cycles'], 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result['input_journal']['status'], 'NO_INPUT_ATTEMPTED')
        self.assertEqual([event['stage'] for event in events][-1], 'SHINY_FOUND')

    def test_continuous_unknown_stops_without_counting_or_escape(self):
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle', return_value={
                 'status': 'STOPPED_UNCERTAIN', 'reason': 'shiny status is UNKNOWN; battle preserved',
                 'slot0': {'decoded': {'species': 10, 'shiny': None}},
                 'input_journal': {'status': 'NO_INPUT_ATTEMPTED'}}) as cycle:
            result = run_repeating_hunt(capture_root=temp, run_prefix='unknown', sprint=False,
                                        direction='Horizontal — 1 Left → 1 Right', cancel=lambda: False,
                                        continuous=True, max_encounters=None)
        self.assertEqual(result['status'], 'STOPPED_UNCERTAIN')
        self.assertEqual(result['pokemon_found'], 0)
        self.assertEqual(result['completed_cycles'], 0)
        self.assertEqual(cycle.call_count, 1)

    def test_bounded_mode_retains_exact_three_cycle_limit(self):
        records = [{'status': 'ESCAPE_TRANSITION_VERIFIED',
                    'escape': {'field_verified_monotonic': time.monotonic()},
                    'timing': {}, 'slot0': {'decoded': {'species': 16, 'shiny': False}},
                    'input_journal': {'status': 'KEY_RELEASED'}}] * 3
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle', side_effect=records) as cycle:
            result = run_repeating_hunt(capture_root=temp, run_prefix='bounded', sprint=False,
                                        direction='Horizontal — 4 Left → 4 Right', cancel=lambda: False)
        self.assertEqual(result['status'], 'BOUNDED_COMPLETE')
        self.assertEqual(result['completed_cycles'], 3)
        self.assertEqual(cycle.call_count, 3)

    def test_field_input_ready_requires_current_provenance_and_process(self):
        from pokemon3ds_support.wild_gui_test import _field_input_ready
        sample = {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                  "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED},
                  "session_root": "0x0", "application": "0x0", "ui_owner": "0x0",
                  "action_select": "0x0", "navigation_child": "0x0", "cursor_valid": False,
                  "read_errors": [], "reads": [{"name": "root_global", "persisted_verified": True}],
                  "session_provenance": {"window_id": "fresh", "caption": "Azahar 2126.1.1 | Pokémon Y",
                                         "resource_class": "org.azahar_emu.Azahar"}, "emulator_process": [{"pid": 1}]}
        self.assertTrue(_field_input_ready(sample))
        sample["session_provenance"] = None
        self.assertFalse(_field_input_ready(sample))
        sample["session_provenance"] = {"window_id": "fresh", "caption": "Azahar 2126.1.1 | Pokémon Y",
                                        "resource_class": "org.azahar_emu.Azahar"}; sample["emulator_process"] = []
        self.assertFalse(_field_input_ready(sample))

    def test_session_preparation_opens_owner_and_focuses_without_gameplay_input(self):
        field = {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                 "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED},
                 "session_root": "0x0", "application": "0x0", "ui_owner": "0x0",
                 "action_select": "0x0", "navigation_child": "0x0", "cursor_valid": False,
                 "read_errors": [], "reads": [{"name": "root_global", "persisted_verified": True}],
                 "session_provenance": {"window_id": "fresh", "caption": "Azahar 2126.1.1 | Pokémon Y",
                                        "resource_class": "org.azahar_emu.Azahar"},
                 "emulator_process": [{"pid": 1}]}
        class Owner:
            def __init__(self, **unused): self.labels=[]; self.connection_count=1
            def start(self): pass
            def wait_first(self): return field
            def request_observation(self, label): self.labels.append(label); return field
            def live_status(self): return {"status": "RECORDING"}
            def cancel(self, *unused): return {"status": "ABORTED"}
        class Controller:
            def __init__(self, **unused): self.focused=0; self.presses=0
            def begin_walking(self, **unused): self.focused += 1
            def release_all(self): pass
            def close(self): pass
        with tempfile.TemporaryDirectory() as temp, \
             mock.patch('pokemon3ds_support.wild_gui_test.GDBObservationOwner', Owner), \
             mock.patch('pokemon3ds_support.wild_gui_test.KeyboardController', Controller):
            session = WildHuntSession(capture_root=temp, run_prefix='prepared', cancel=lambda: False)
            session.prepare()
            self.assertEqual(session.owner.labels, ['SESSION_PREPARE_FIELD'])
            self.assertEqual(session.controller.focused, 1)
            self.assertEqual(session.controller.presses, 0)
            session.close()

    def test_inspection_counts_found_before_escape_but_cycles_only_after_field(self):
        identity={'species':661,'ec':11,'pid':22,'raw_sha256':'a'*64}
        events=[]
        def one_cycle(**kwargs):
            sink=kwargs['progress_sink']
            sink({'stage':'INSPECTED','encounter_identity':identity,'shiny':False})
            # A duplicate full-reader/probe notification must not make a
            # second found count before the one verified teardown.
            sink({'stage':'INSPECTED','encounter_identity':identity,'shiny':False})
            sink({'stage':'ESCAPING','encounter_identity':identity,'shiny':False})
            return {'status':'ESCAPE_TRANSITION_VERIFIED',
                    'escape':{'field_verified_monotonic':time.monotonic()},
                    'slot0':{'decoded':{'species':661,'shiny':False}},
                    'shiny':False,'input_journal':{'status':'KEY_RELEASED'}}
        with mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle',side_effect=one_cycle):
            result=run_repeating_hunt(capture_root='/tmp',run_prefix='found',sprint=False,
                                      direction='Horizontal — 4 Left → 4 Right',cancel=lambda:False,
                                      max_encounters=1,progress_sink=events.append)
        inspected=[event for event in events if event['stage']=='INSPECTED']
        self.assertEqual([event['pokemon_found'] for event in inspected],[1,1])
        self.assertTrue(all(event['completed_cycles']==0 for event in inspected))
        overworld=[event for event in events if event['stage']=='OVERWORLD'][-1]
        self.assertEqual(overworld['pokemon_found'],1)
        self.assertEqual(overworld['completed_cycles'],1)
        self.assertEqual(result['pokemon_found'],1)
        self.assertEqual(result['completed_cycles'],1)

    def test_shiny_inspection_counts_found_without_a_completed_cycle(self):
        identity={'species':10,'ec':1,'pid':2,'raw_sha256':'b'*64}
        events=[]
        def shiny_cycle(**kwargs):
            kwargs['progress_sink']({'stage':'INSPECTED','encounter_identity':identity,'shiny':True})
            return {'status':'SHINY_OR_UNKNOWN_PRESERVED','slot0':{'decoded':{'species':10,'shiny':True}}}
        with mock.patch('pokemon3ds_support.wild_gui_test.run_combined_cycle',side_effect=shiny_cycle):
            result=run_repeating_hunt(capture_root='/tmp',run_prefix='shiny',sprint=False,
                                      direction='Horizontal — 4 Left → 4 Right',cancel=lambda:False,
                                      max_encounters=3,progress_sink=events.append)
        self.assertEqual(events[0]['pokemon_found'],1)
        self.assertEqual(events[0]['completed_cycles'],0)
        self.assertEqual(result['pokemon_found'],1)
        self.assertEqual(result['completed_cycles'],0)

    def test_combined_progress_events_are_ordered_before_escape_and_teardown(self):
        source = inspect.getsource(run_combined_cycle)
        inspected = source.index('"stage": "INSPECTED"')
        escaping = source.index('"stage": "ESCAPING"')
        sequence = source.index('report = sequence.run()')
        overworld = source.index('"stage": "OVERWORLD"')
        self.assertLess(inspected, escaping)
        self.assertLess(escaping, sequence)
        self.assertLess(sequence, overworld)

    def test_inspection_publishes_shiny_or_unknown_before_preservation_branch(self):
        source = inspect.getsource(run_combined_cycle)
        inspected = source.index('"stage": "INSPECTED"')
        preserve = source.index('if shiny is not False')
        self.assertLess(inspected, preserve)
        self.assertIn('"shiny": shiny if isinstance(shiny, bool) else "UNKNOWN"', source)
        self.assertIn('"shiny status is UNKNOWN; battle preserved"', source)

    def test_ram_only_gui_proposal_disables_screenshot_capture(self):
        with mock.patch('pokemon3ds_support.wild_gui_test.capture_live_recheck', return_value=(Path('/tmp/run'), {})) as capture:
            capture_gui_test_recheck('/tmp/wild-ram-only')
        self.assertFalse(capture.call_args.kwargs['capture_screenshots'])
        source = inspect.getsource(SingleEncounterGenerationTest.run)
        self.assertNotIn('screenshot=True', source)
        escape_source = inspect.getsource(__import__('pokemon3ds_support.wild_gui_test', fromlist=['run_supervised_battle_escape']).run_supervised_battle_escape)
        self.assertIn('capture_screenshots=False', escape_source)
    def test_review_context_requires_complete_unchanged_screenshot_and_preview(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'screen.png'; path.write_bytes(b'clean-image')
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            pre = {'current_chain': {'application': 'a'},
                   'current_provenance': {'window_id': 'w'},
                   'emulator_process_after': [{'pid': 1, 'start_ticks': 2}]}
            plan = {'review_context': {'chain': {'application': 'a'},
                                       'provenance': {'window_id': 'w'},
                                       'process': [{'pid': 1, 'start_ticks': 2}]},
                    'screenshot_path': str(path), 'screenshot_sha256': digest,
                    'preview_loaded': True}
            self.assertTrue(_review_context_matches(plan, pre)[0])
            for changed in ({'review_context': None}, {'screenshot_sha256': '0' * 64},
                            {'preview_loaded': False}):
                bad = dict(plan); bad.update(changed)
                self.assertFalse(_review_context_matches(bad, pre)[0])
            path.write_bytes(b'modified-image')
            self.assertFalse(_review_context_matches(plan, pre)[0])

    def test_failed_application_read_is_unknown_but_zero_root_field_is_allowed(self):
        base = {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED},
                "session_root": "0x0", "application": "0x0", "ui_owner": "0x0",
                "action_select": "0x0", "navigation_child": "0x0", "read_errors": []}
        base["reads"] = [{"name": "root_global", "persisted_verified": True}]
        self.assertTrue(_field_sample(base))
        base["session_root"] = "0x08156410"
        base["read_errors"] = [{"name": "application_pointer", "error": "timeout"}]
        self.assertFalse(_field_sample(base))
        base["read_errors"] = []
        self.assertTrue(_field_sample(base))
        base.update({"application": "0x083e60b8", "application_readable": False})
        self.assertFalse(_field_sample(base))

    def test_experimental_x_null_battle_admission_does_not_use_y_field_fingerprints(self):
        sample = {
            "identity": {"profile": "XY_X_1.5"},
            "game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
            "battle_module": {"status": "MODULE_STATE_UNKNOWN", "points": [
                {"field_match": False}, {"field_match": False}]},
            "session_root": "0x0", "application": "0x0", "ui_owner": "0x0",
            "action_select": "0x0", "navigation_child": "0x0", "read_errors": [],
            "reads": [{"name": "root_global", "persisted_verified": True}],
        }
        self.assertTrue(_field_sample(sample))
        sample["application"] = "0x083e60b8"
        self.assertFalse(_field_sample(sample))

    def test_partial_slot_is_not_valid_encounter(self):
        self.assertIsNone(_valid_slot0({"slots": [{"decoded": {
            "species": 10, "checksum_valid": True, "shiny": False,
        }}]}))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_replay_historical_zero_root_field_and_transition_candidate(self):
        path = Path(__file__).parents[1] / "captures/gui_wild_test/gui_20260926T170119_d5104d8b/ONE_ENCOUNTER_TRANSITION/manifest.json"
        manifest = json.loads(path.read_text())
        samples = manifest["samples"]
        self.assertTrue(all(_field_sample(sample) for sample in samples[:43]))
        self.assertFalse(_field_sample(samples[43]))
        self.assertTrue(_battle_transition_candidate(samples[43]))
        self.assertTrue(_battle_transition_candidate(samples[44]))
        self.assertNotEqual(samples[44]["battle_module"]["status"], BATTLE_MODULE_VERIFIED)

    def test_live_actionselect_menu_ready_overrides_loader_disagreement(self):
        path = Path(__file__).parents[1] / "captures/gui_wild_test/proposal/20260926T180935_108558/LIVE_BATTLE_RECHECK/manifest.json"
        if not path.exists():
            self.skipTest("V37.7 live proposal unavailable")
        sample = json.loads(path.read_text())["samples"][0]
        sample["battle_module"]["status"] = "MODULE_STATE_UNKNOWN"
        sample["action_select_secondary"] = sample.get("owner_action_88", sample.get("action_select"))
        self.assertTrue(_battle_menu_ready(sample))

    def test_menu_probe_follows_saved_v377_pointer_walk_without_pk6_reads(self):
        root = Path(__file__).parents[1] / "captures/gui_wild_test/proposal_v379/20260926T190303_777163/LIVE_BATTLE_RECHECK/000"
        manifest = root.parent / "manifest.json"
        if not manifest.exists():
            self.skipTest("V37.9 live fixture unavailable")
        rows = json.loads(manifest.read_text())["samples"][0]["reads"]
        blobs = {}
        for row in rows:
            data = (root / Path(row["file"]).name).read_bytes()
            blobs[int(row["address"], 16)] = data
        root_obj = bytearray(0x20)
        root_obj[0x14:0x18] = (0x083E60B8).to_bytes(4, 'little')
        blobs[0x081FB1F8] = bytes(root_obj)
        blobs[0x00736D44] = bytes.fromhex('70402de908d04de2b010d1e10040a0e1')
        blobs[0x00737784] = bytes.fromhex('f8402de90040a0e1d45084e20d0091e8')
        root_raw = blobs[0x08156410]
        battle_app = int.from_bytes(blobs[0x083E60B8][0x190:0x194], 'little')
        ui_raw = blobs[int.from_bytes(blobs[0x083E60B8][0x190:0x194], 'little')]
        action = int.from_bytes(ui_raw[0x7c:0x80], 'little')
        child = int.from_bytes(blobs[action][0x11c:0x120], 'little')
        class Fake:
            def __init__(self): self.reads=[]
            def read(self, address, length):
                self.reads.append((address,length))
                for base, data in blobs.items():
                    if base <= address and address + length <= base + len(data):
                        off=address-base; return data[off:off+length]
                raise RuntimeError(hex(address))
        fake=Fake()
        import pokemon3ds_support.research.v34_phase_recorder as rec
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(rec, 'verify_game_identity', return_value={'status':'GAME_IDENTITY_VERIFIED'}), mock.patch.object(rec, 'observe_battle_module', return_value={'status':'MODULE_STATE_UNKNOWN','points':[{'battle_match':True},{'battle_match':True}]}), mock.patch.object(rec, 'load_profile', return_value={'optional':{'wild':{'address':0x081FF744}}}), mock.patch.object(rec, 'window', return_value=[]):
            out=sample_menu_probe(fake, {'profile':'XY_Y_1.5'}, Path(temp), 'PROBE', 0, screenshot=False, storage_base=Path(temp))
        self.assertEqual(out['action_select'], hex(action))
        self.assertEqual(out['action_select_secondary'], hex(action))
        self.assertEqual(out['navigation_child'], hex(child))
        self.assertEqual(out['navigation_index'], 0)
        self.assertEqual(out['read_errors'], [])
        self.assertFalse(any(address == 0x081FF744 for address, _ in fake.reads))
        self.assertTrue(all(row['persisted_verified'] for row in out['reads']))
        def image_provider(path): path.write_bytes(b'fake-menu-screenshot')
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(rec, 'verify_game_identity', return_value={'status':'GAME_IDENTITY_VERIFIED'}), mock.patch.object(rec, 'observe_battle_module', return_value={'status':'MODULE_STATE_UNKNOWN','points':[{'battle_match':True},{'battle_match':True}]}), mock.patch.object(rec, 'load_profile', return_value={'optional':{'wild':{'address':0x081FF744}}}), mock.patch.object(rec, 'window', return_value=[]):
            shot=sample_menu_probe(fake, {'profile':'XY_Y_1.5'}, Path(temp), 'PROBE', 1, screenshot=True, storage_base=Path(temp), screenshot_provider=image_provider)
        self.assertTrue(shot['screenshot'])
        self.assertEqual(shot['screenshot_sha256'], hashlib.sha256(b'fake-menu-screenshot').hexdigest())
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(rec, 'verify_game_identity', return_value={'status':'GAME_IDENTITY_VERIFIED'}), mock.patch.object(rec, 'observe_battle_module', return_value={'status':'MODULE_STATE_UNKNOWN','points':[{'battle_match':True},{'battle_match':True}]}), mock.patch.object(rec, 'load_profile', return_value={'optional':{'wild':{'address':0x081FF744}}}), mock.patch.object(rec, 'window', return_value=[]):
            failed=sample_menu_probe(fake, {'profile':'XY_Y_1.5'}, Path(temp), 'PROBE', 2, screenshot=True, storage_base=Path(temp), screenshot_provider=lambda path: (_ for _ in ()).throw(OSError('screenshot failed')))
        self.assertIsNone(failed['screenshot'])
        self.assertIn('screenshot failed', failed['screenshot_error'])

    def test_menu_context_change_cannot_be_accepted_as_screenshot_observation(self):
        left = {'game_identity': {'status': 'GAME_IDENTITY_VERIFIED'}, 'battle_module': {'points': ({'battle_match': True}, {'battle_match': True})},
                'session_root': '0x1', 'application': '0x2', 'ui_owner': '0x3', 'action_select': '0x4',
                'action_select_secondary': '0x4', 'owner_action_7c': '0x4', 'owner_action_88': '0x4',
                'navigation_child': '0x5', 'navigation_index': 0, 'navigation_previous': 0,
                'cursor_chain': {'root': 1, 'application': 2, 'ui_owner': 3, 'action_select': 4, 'navigation_child': 5}}
        right = dict(left); right['action_select'] = '0x6'; right['action_select_secondary'] = '0x6'
        runner = SingleEncounterGenerationTest(owner=None, controller_factory=None, journal=None,
                                               sprint=False, direction='', grass_confirmed=True, cancel=lambda: False)
        self.assertNotEqual(runner._menu_context(left), runner._menu_context(right))

    def test_owner_start_failure_is_cleaned_up(self):
        class Owner:
            def __init__(self):
                self.done = threading.Event(); self.final_status = None
                self.thread = None; self.stop_event = threading.Event(); self.cancelled = False
            def start(self):
                raise OSError("GDB startup failed")
            def cancel(self, reason):
                self.cancelled = True; self.final_status = reason
        owner = Owner()
        with tempfile.TemporaryDirectory() as temp:
            journal = __import__("pokemon3ds_support.wild_input_journal", fromlist=["DurableInputJournal"]).DurableInputJournal(
                __import__("pathlib").Path(temp) / "events.jsonl")
            runner = SingleEncounterGenerationTest(owner=owner, controller_factory=lambda: None,
                journal=journal, sprint=False, direction="Horizontal — 4 Left → 4 Right",
                grass_confirmed=True, cancel=lambda: False)
            result = runner.run()
        self.assertEqual(result["status"], "STOPPED_UNCERTAIN")
        self.assertTrue(owner.cancelled)

    def test_mock_lightweight_to_full_transition_requires_two_stable_reads(self):
        class Owner:
            def __init__(self, rows):
                self.rows = iter(rows); self.done = threading.Event(); self.final_status = None
                self.thread = None; self.stop_event = threading.Event(); self.labels = []
                self.finish_result_status = "COMPLETE"
            def start(self): pass
            def wait_first(self): return field
            def request_observation(self, label, screenshot=False):
                self.labels.append(label); return next(self.rows)
            def live_status(self): return {"status": "RECORDING"}
            def finish(self, status, **kwargs):
                self.final_status = status; self.done.set(); return {"status": self.finish_result_status}
            def cancel(self, reason): self.final_status = reason
        class Controller:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def hold(self, *args, **kwargs): pass
            def press(self, *args, **kwargs): pass
            def release_all(self): pass
        def field_row():
            return {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                    "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED},
                    "session_root": "0x08156410", "application": "0x0", "ui_owner": "0x0",
                    "action_select": "0x0", "navigation_child": "0x0", "read_errors": [],
                    "reads": [{"name": "root_global", "persisted_verified": True}]}
        digest = hashlib.sha256(b"pk6").hexdigest()
        def battle_row():
            return {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                    "session_root": "0x08156410", "application": "0x083e60b8",
                    "ui_owner": "0x08515904", "action_select": "0x0856bd5c",
                    "navigation_child": "0x08571088", "read_errors": [],
                    "cursor_valid": True, "navigation_index": 0, "navigation_previous": 0,
                    "action_select_secondary": "0x0856bd5c",
                    "owner_action_7c": "0x0856bd5c", "owner_action_88": "0x0856bd5c",
                    "reads": [{"name": "root_global", "persisted_verified": True}],
                    "battle_module": {"status": BATTLE_MODULE_VERIFIED,
                                      "points": [{"battle_match": True}, {"battle_match": True}]},
                    "slots": [{"raw_sha256": digest, "decoded": {"species": 10,
                    "ec": 1, "pid": 2, "checksum_valid": True, "shiny": False}}]}
        field = field_row()
        owner = Owner([field_row(), battle_row(), battle_row(), battle_row(), battle_row(), battle_row(), battle_row()])
        switched = []
        with tempfile.TemporaryDirectory() as temp:
            from pokemon3ds_support.wild_input_journal import DurableInputJournal
            runner = SingleEncounterGenerationTest(owner=owner, controller_factory=Controller,
                journal=DurableInputJournal(__import__('pathlib').Path(temp) / 'events.jsonl'),
                sprint=False, direction="Horizontal — 4 Left → 4 Right", grass_confirmed=True,
                cancel=lambda: False, mode_switch=lambda: switched.append(True), max_cycles=1)
            result = runner.run()
        self.assertEqual(result["status"], "FIRST_ENCOUNTER_INSPECTED", result)
        self.assertEqual(len(switched), 1)
        self.assertEqual(owner.final_status, "COMPLETE")
        owner_bad = Owner([field_row(), battle_row(), battle_row(), battle_row(), battle_row(), battle_row(), battle_row()])
        owner_bad.finish_result_status = "INVALID_INTERRUPTED_ERROR"
        with tempfile.TemporaryDirectory() as temp:
            from pokemon3ds_support.wild_input_journal import DurableInputJournal
            bad_runner = SingleEncounterGenerationTest(owner=owner_bad, controller_factory=Controller,
                journal=DurableInputJournal(__import__('pathlib').Path(temp) / 'events.jsonl'),
                sprint=False, direction="Horizontal — 4 Left → 4 Right", grass_confirmed=True,
                cancel=lambda: False, mode_switch=lambda: None, max_cycles=1)
            bad_result = bad_runner.run()
        self.assertEqual(bad_result["status"], "STOPPED_UNCERTAIN")

    def test_real_mode_pipeline_probes_menu_before_any_pk6_read(self):
        class Owner:
            def __init__(self, rows): self.rows=iter(rows); self.samples=[]; self.done=threading.Event(); self.final_status=None; self.continuous=[]
            def start(self): pass
            def wait_first(self): return next(self.rows)
            def request_observation(self, label, screenshot=False):
                row=next(self.rows); self.samples.append((label,row)); return row
            def set_continuous_sampling(self, enabled): self.continuous.append(enabled)
            def finish(self, status, **kwargs): self.final_status=status; self.done.set(); return {'status':'COMPLETE'}
            def cancel(self, reason): self.final_status=reason
        class Controller:
            def __init__(self): self.presses=[]; self.releases=0
            def __enter__(self): return self
            def __exit__(self,*a): return False
            def press(self,*a,**k): self.presses.append(a[0])
            def release_all(self): self.releases += 1
        def field(): return {'game_identity':{'status':'GAME_IDENTITY_VERIFIED'},'battle_module':{'status':BATTLE_MODULE_UNLOADED_OR_REPLACED},'session_root':'0x0','application':'0x0','ui_owner':'0x0','action_select':'0x0','navigation_child':'0x0','read_errors':[],'reads':[{'name':'root_global','persisted_verified':True}]}
        def candidate():
            return {'game_identity':{'status':'GAME_IDENTITY_VERIFIED'},'battle_module':{'status':'MODULE_STATE_UNKNOWN','points':[{'battle_match':True},{'battle_match':True}]},'session_root':'0x1','application':'0x100','ui_owner':'0x200','action_select':'0x0','navigation_child':'0x0','read_errors':[],'slots':[]}
        def unresolved():
            return {'game_identity': {'status': 'GAME_IDENTITY_VERIFIED'},
                    'battle_module': {'status': 'MODULE_STATE_UNKNOWN', 'points': [],
                                      'reason': 'Short memory response: wanted 16, got 0'},
                    'session_root': '0x0', 'application': '0x0', 'ui_owner': '0x0',
                    'action_select': '0x0', 'navigation_child': '0x0', 'read_errors': [], 'slots': []}
        def menu():
            row=candidate(); row.update({'observation_mode':'battle_menu_probe','action_select':'0x300','action_select_secondary':'0x300','owner_action_7c':'0x300','owner_action_88':'0x300','navigation_child':'0x400','cursor_valid':True,'navigation_index':0,'navigation_previous':0,'reads':[{'persisted_verified':True}]}); return row
        digest=hashlib.sha256(b'pk6').hexdigest()
        def full():
            row=menu(); row.update({'observation_mode':'full_battle','slots':[{'slot':0,'raw_sha256':digest,'decoded':{'species':10,'ec':1,'pid':2,'checksum_valid':True,'shiny':False}}]}); return row
        owner=Owner([field(), unresolved(), candidate(), menu(), menu(), menu(), full(), full()]); modes=[]
        with tempfile.TemporaryDirectory() as temp:
            from pokemon3ds_support.wild_input_journal import DurableInputJournal
            controller = Controller()
            runner=SingleEncounterGenerationTest(owner=owner,controller_factory=lambda: controller,journal=DurableInputJournal(Path(temp)/'events.jsonl'),sprint=False,direction='Horizontal — 4 Left → 4 Right',grass_confirmed=True,cancel=lambda:False,mode_switch=lambda:modes.append('FULL_BATTLE'),menu_probe_switch=lambda:modes.append('BATTLE_MENU_PROBE'),max_cycles=1,fast=True)
            result=runner.run()
        self.assertEqual(result['status'],'FIRST_ENCOUNTER_INSPECTED',result)
        self.assertEqual(modes,['BATTLE_MENU_PROBE','FULL_BATTLE'])
        self.assertEqual(controller.presses, ['LEFT'])
        self.assertGreaterEqual(controller.releases, 1)
        self.assertEqual(owner.samples[1][0], 'FIELD_EXIT_OR_UNRESOLVED')
        self.assertTrue(all(not label.startswith('WALK_TRANSITION') for label, _ in owner.samples[1:]))
        self.assertTrue(all(row.get('slots') == [] for label,row in owner.samples if label.startswith('BATTLE_MENU_READY')))

    def test_transition_grace_returns_only_stable_field_or_credible_battle(self):
        def field():
            return {'game_identity': {'status': 'GAME_IDENTITY_VERIFIED'},
                    'battle_module': {'status': BATTLE_MODULE_UNLOADED_OR_REPLACED},
                    'session_root': '0x0', 'application': '0x0', 'ui_owner': '0x0',
                    'action_select': '0x0', 'navigation_child': '0x0', 'read_errors': [],
                    'reads': [{'name': 'root_global', 'persisted_verified': True}]}
        def invalid():
            return {'game_identity': {'status': 'GAME_IDENTITY_VERIFIED'},
                    'battle_module': {'status': 'MODULE_STATE_UNKNOWN', 'points': [], 'reason': 'short module read'},
                    'session_root': '0x0', 'application': '0x0', 'ui_owner': '0x0',
                    'action_select': '0x0', 'navigation_child': '0x0', 'read_errors': []}
        class Owner:
            def __init__(self, rows): self.rows = iter(rows)
            def request_observation(self, *args, **kwargs): return next(self.rows)
        runner = SingleEncounterGenerationTest(owner=Owner([invalid(), field(), field()]), controller_factory=None,
                                               journal=None, sprint=False, direction='', grass_confirmed=True,
                                               cancel=lambda: False, settle_timeout=.2, fast=True)
        state, _ = runner._await_transition_grace()
        self.assertEqual(state, 'VERIFIED_FIELD')
        runner = SingleEncounterGenerationTest(owner=Owner([invalid()]), controller_factory=None,
                                               journal=None, sprint=False, direction='', grass_confirmed=True,
                                               cancel=lambda: False, settle_timeout=.01, fast=True)
        with self.assertRaisesRegex(RuntimeError, 'FIELD_EXIT_OR_UNRESOLVED timed out'):
            runner._await_transition_grace()
        stopped = {'value': False}
        class StopOwner:
            def request_observation(self, *args, **kwargs):
                stopped['value'] = True
                return invalid()
        runner = SingleEncounterGenerationTest(owner=StopOwner(), controller_factory=None,
                                               journal=None, sprint=False, direction='', grass_confirmed=True,
                                               cancel=lambda: stopped['value'], settle_timeout=.2, fast=True)
        with self.assertRaisesRegex(RuntimeError, 'STOP requested'):
            runner._await_transition_grace()

    def test_cancellation_during_movement_releases_and_stops(self):
        class Owner:
            def __init__(self):
                self.done = threading.Event(); self.final_status = None; self.thread = None
                self.stop_event = threading.Event(); self.cancelled = False
            def start(self): pass
            def wait_first(self): return {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED}, "session_root": "0x1",
                "application": "0x0", "ui_owner": "0x0", "action_select": "0x0",
                "navigation_child": "0x0", "read_errors": [],
                "reads": [{"name": "root_global", "persisted_verified": True}]}
            def cancel(self, reason): self.cancelled = True; self.final_status = reason
        owner = Owner()
        with tempfile.TemporaryDirectory() as temp:
            from pokemon3ds_support.wild_input_journal import DurableInputJournal
            runner = SingleEncounterGenerationTest(owner=owner, controller_factory=lambda: None,
                journal=DurableInputJournal(__import__('pathlib').Path(temp) / 'events.jsonl'), sprint=False,
                direction="Horizontal — 4 Left → 4 Right", grass_confirmed=True, cancel=lambda: True)
            result = runner.run()
        self.assertEqual(result["status"], "STOPPED_UNCERTAIN")
        self.assertTrue(owner.cancelled)

    def test_rolling_battle_stability_resets_on_invalid_or_context_change(self):
        def row(digest="a", app="0x1", valid=True):
            return {"game_identity": {"status": "GAME_IDENTITY_VERIFIED"},
                    "battle_module": {"status": BATTLE_MODULE_VERIFIED},
                    "session_root": "0x10", "application": app, "ui_owner": "0x20",
                    "action_select": "0x30", "navigation_child": "0x40",
                    "read_errors": [] if valid else [{"error": "transient"}],
                    "reads": [{"persisted_verified": True}],
                    "slots": [{"raw_sha256": digest * 64 if len(digest) == 1 else digest,
                               "decoded": {"species": 10, "ec": 1, "pid": 2,
                                           "checksum_valid": True, "shiny": False}}]}
        class Owner:
            def __init__(self, rows): self.rows = rows; self.i = 0
            def request_observation(self, *args, **kwargs):
                item = self.rows[min(self.i, len(self.rows) - 1)]; self.i += 1; return item
        def run(rows, previous=None):
            owner = Owner(rows)
            runner = SingleEncounterGenerationTest(owner=owner, controller_factory=lambda: None,
                journal=None, sprint=False, direction="Horizontal — 4 Left → 4 Right",
                grass_confirmed=True, cancel=lambda: False, previous_identity=previous,
                settle_timeout=1.0)
            return runner._await_first_battle()
        self.assertEqual(run([row("a", valid=False), row("a"), row("a")])[1]["raw_sha256"], "a" * 64)
        self.assertEqual(run([row("a"), row("b"), row("b")])[1]["raw_sha256"], "b" * 64)
        with self.assertRaisesRegex(RuntimeError, "stable fresh"):
            run([row("a"), row("a", valid=False), row("a"), row("a", valid=False)])
        with self.assertRaisesRegex(RuntimeError, "stable fresh"):
            run([row("a", app="0x1"), row("a", app="0x2"), row("a", valid=False)])
        with self.assertRaisesRegex(RuntimeError, "stable fresh"):
            run([row("a"), row("a")], previous={"raw_sha256": "a" * 64})
    def test_battle_plan_requires_fresh_identity_and_fight(self):
        plan = plan_from_recheck(report(module=BATTLE_MODULE_VERIFIED, matches=True, stable=True, index=0))
        self.assertEqual(plan.mode, BATTLE_ESCAPE)
        self.assertTrue(plan.requires_confirmation)
        self.assertEqual(plan.current_species, 10)
        # A prior good capture cannot authorize a changed current cursor.
        self.assertEqual(plan_from_recheck(report(module=BATTLE_MODULE_VERIFIED, matches=True, stable=True, index=1)).mode,
                         READ_ONLY_ONLY)

    def test_new_current_encounter_does_not_require_v35_identity(self):
        row = report(module=BATTLE_MODULE_VERIFIED, matches=False, stable=True, index=0)
        row["current_encounter_identity_stable"] = True
        plan = plan_from_recheck(row)
        self.assertEqual(plan.mode, BATTLE_ESCAPE)
        self.assertTrue(plan.requires_confirmation)
        self.assertIn("current encounter", plan.reason)

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_live_pidgey_inspection_and_escape_fixture_remain_separate(self):
        root = Path(__file__).parents[1] / "captures/gui_wild_test"
        inspection = json.loads((root / "gui_20260926T202639_2ecfbaf9/gui_test_manifest.json").read_text())
        self.assertEqual(inspection["status"], "FIRST_ENCOUNTER_INSPECTED")
        self.assertEqual(inspection["slot0"]["decoded"]["species"], 16)
        self.assertIs(inspection["shiny"], False)
        self.assertEqual(inspection["recording"]["status"], "COMPLETE")
        escape = json.loads((root / "gui_20260926T085554_e798a24b/gui_test_manifest.json").read_text())
        self.assertEqual(escape["status"], "INPUT_SENT_RESULT_UNKNOWN")
        self.assertEqual(escape["input_journal"]["status"], "KEY_RELEASED")
        self.assertEqual(escape["input_journal"]["attempted_buttons"], ["DOWN", "RIGHT", "A"])

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_failed_scatterbug_combined_cycle_preserves_exact_pre_escape_failure(self):
        root = Path(__file__).parents[1] / "captures/gui_wild_test/gui_20260926T205226_4b388e8c"
        manifest = json.loads((root / "combined_cycle_manifest.json").read_text())
        self.assertEqual(manifest["status"], "STOPPED_UNCERTAIN")
        self.assertIn("cannot label a recorder COMPLETE", manifest["reason"])
        buttons = manifest["input_journal"]["attempted_buttons"]
        self.assertNotIn("DOWN", buttons)
        self.assertNotIn("A", buttons)

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_current_fletchling_inspection_reports_admission_failure_without_escape_input(self):
        root = Path(__file__).parents[1] / "captures/gui_wild_test/gui_20260926T211451_f46bb6d5"
        manifest = json.loads((root / "combined_cycle_manifest.json").read_text())
        self.assertEqual(manifest["all_slots"][0]["decoded"]["species"], 661)
        self.assertIs(manifest["all_slots"][0]["decoded"]["shiny"], False)
        self.assertEqual(manifest["combined_status"], "STOPPED_UNCERTAIN")
        self.assertEqual(manifest["escape"]["admissions"][0]["label"], "PRE_DOWN")
        self.assertEqual(manifest["escape"]["admissions"][0]["reason"],
                         "current encounter preflight is not eligible")
        events = [json.loads(line) for line in (root / "input_events.jsonl").read_text().splitlines()]
        self.assertFalse(any(row.get("button") in {"DOWN", "A"} for row in events))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_current_pidgey_window_capture_failure_sent_no_escape_input(self):
        root = Path(__file__).parents[1] / "captures/gui_wild_test/gui_20260926T213510_566cbff8"
        manifest = json.loads((root / "combined_cycle_manifest.json").read_text())
        self.assertEqual(manifest["all_slots"][0]["decoded"]["species"], 16)
        self.assertEqual(manifest["escape"]["admissions"][0]["reason"],
                         "first Azahar window provenance changed")
        events = [json.loads(line) for line in (root / "input_events.jsonl").read_text().splitlines()]
        self.assertFalse(any(row.get("button") in {"DOWN", "A"} and
                             row.get("status") == "KEYDOWN_ATTEMPTED" for row in events))

    def test_exact_v377_caterpie_record_is_current_identity_fixture(self):
        path = Path(__file__).parents[1] / "captures/gui_wild_test/proposal/20260926T180935_108558/v37_7_audit.json"
        if not path.exists():
            self.skipTest("V37.7 live proposal unavailable")
        audit = json.loads(path.read_text())
        self.assertTrue(audit["corrected_current_encounter_identity_stable"])
        self.assertEqual(audit["current_encounter"]["species"], 10)
        self.assertFalse(audit["current_encounter"]["shiny"])
        self.assertEqual(audit["historical_v35_match"], False)
        self.assertEqual(audit["raw_file_failures"], [])

    def test_field_plan_is_one_encounter_test_not_hunting(self):
        plan = plan_from_recheck(report(module=BATTLE_MODULE_UNLOADED_OR_REPLACED))
        self.assertEqual(plan.mode, OVERWORLD_ENCOUNTER)
        self.assertIn("4 LEFT", plan.reason)
        self.assertTrue(plan.requires_confirmation)

    def test_unknown_plan_is_read_only(self):
        plan = plan_from_recheck(report(module="MODULE_STATE_UNKNOWN"))
        self.assertEqual(plan.mode, READ_ONLY_ONLY)
        self.assertFalse(plan.requires_confirmation)

    def test_gui_uses_a_separate_wild_queue_confirmation_and_stop_domain(self):
        build = inspect.getsource(Dashboard.build_wild)
        self.assertIn("Unified Wild / Horde Shiny Hunter", build)
        self.assertNotIn("TEST 3 CYCLES", build)
        self.assertIn("SHINY HUNT START", build)
        self.assertNotIn("text='START SHINY HUNT'", build)
        source = inspect.getsource(Dashboard._show_wild_test_proposal)
        self.assertNotIn("messagebox.askyesno", source)
        self.assertIn("single authorization", source)
        stop = inspect.getsource(Dashboard.stop_wild)
        self.assertIn("wild_test_stop", stop)
        self.assertNotIn("self.stop_event.set()", stop)

    def test_escape_recovery_allows_twenty_total_verified_attempts(self):
        source = inspect.getsource(__import__('pokemon3ds_support.wild_gui_test',
                                               fromlist=['MAX_ESCAPE_ATTEMPTS']))
        self.assertEqual(MAX_ESCAPE_ATTEMPTS, 20)
        self.assertIn('range(2, MAX_ESCAPE_ATTEMPTS + 1)', source)
        self.assertIn('ESCAPE_FAILED_AFTER_{MAX_ESCAPE_ATTEMPTS}_ATTEMPTS', source)

    def test_walking_reader_is_lightweight_and_switches_before_pk6_inspection(self):
        source=inspect.getsource(SingleEncounterGenerationTest)
        self.assertIn("mode_switch", source)
        self.assertIn("self.mode_switch()", source)
        self.assertIn("first battle did not produce two stable fresh PK6 observations", source)
        self.assertNotIn("overworld resident PK6 baseline is unreadable", source)
        runner=inspect.getsource(__import__('pokemon3ds_support.wild_gui_test',fromlist=['x']).run_single_encounter_generation)
        self.assertIn("sample_lightweight", runner)
        self.assertIn("adaptive_sample", runner)
