"""Offline contracts for the separate FAST SHINY HUNT engine."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from pokemon3ds_support.wild_fast_hunt import (
    FAST_INTER_PULSE_TARGET_SECONDS,
    FAST_OBSERVER_INTERVAL_SECONDS,
    FAST_STATE_FRESHNESS_SECONDS,
    FAST_WALKING_HOLD_SECONDS,
    BufferedMovementJournal,
    FastObservationPublisher,
    FastWildRuntime,
)
from pokemon3ds_support.wild_fast_samples import (
    sample_fast_battle_menu, sample_fast_field,
)
from pokemon3ds_support.wild_module_state import (
    BATTLE_MODULE_UNLOADED_OR_REPLACED,
    GAME_IDENTITY_VERIFIED,
)
from pokemon3ds_support.wild_supervised_sequence import RunRejectedMenuReady
from pokemon3ds_support.wild_gui_test import (
    SingleEncounterGenerationTest,
    WildHuntSession,
    _WildFastWalkingIdentity,
    _adaptive_wild_sample,
)
from pokemon3ds_support.wild_fast_watch import (
    BATTLE_READY_WATCH,
    FIELD_RETURN_WATCH,
    TIER1_BATTLE_READY_CANDIDATE,
    TIER1_FIELD,
    TIER1_POSSIBLE_BATTLE,
    WALK_FIELD_WATCH,
    FastWildStateWatcher,
)


def field_sample(number=1):
    return {"sample": number, "game_identity": {"status": GAME_IDENTITY_VERIFIED},
            "battle_module": {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED,
                              "points": [{"field_match": True}, {"field_match": True}]},
            "session_root": "0x08156410", "application": "0x0", "ui_owner": "0x0",
            "action_select": "0x0", "navigation_child": "0x0", "read_errors": [],
            "reads": [{"name": "root_global", "persisted_verified": True}],
            "timing": {"owner_total_seconds": .01, "gdb_read_seconds": .004}}


def battle_sample(number=2, *, menu=False):
    row = {"sample": number, "game_identity": {"status": GAME_IDENTITY_VERIFIED},
           "battle_module": {"status": "BATTLE_MODULE_VERIFIED",
                             "points": [{"battle_match": True}, {"battle_match": True}]},
           "session_root": "0x1", "application": "0x2", "ui_owner": "0x3",
           "action_select": "0x4", "action_select_secondary": "0x4",
           "owner_action_7c": "0x4", "owner_action_88": "0x4",
           "navigation_child": "0x5", "navigation_index": 0,
           "navigation_previous": 0, "cursor_valid": menu, "read_errors": [],
           "reads": [{"name": "root_global", "persisted_verified": True}]}
    return row


class FakeDevice:
    def __init__(self): self.writes = []
    def write(self, kind, key, value): self.writes.append((kind, key, value, time.monotonic()))
    def syn(self): pass


class FakeController:
    def __init__(self):
        self.config = object()
        self.mapping = {"name": "fixture", "buttons": {"UP": "U", "DOWN": "D", "LEFT": "L", "RIGHT": "R"}}
        self.keys = {"UP": 1, "DOWN": 2, "LEFT": 3, "RIGHT": 4}
        self.ecodes = type("Codes", (), {"EV_KEY": 1})
        self.device = FakeDevice()
        self.held = set()
        self.focus_checks = 0
    def _walking_focus(self): self.focus_checks += 1; return {"id": "window"}
    def release_all(self):
        for key in tuple(self.held):
            self.device.write(self.ecodes.EV_KEY, key, 0)
        self.held.clear()


class FakeOwner:
    def __init__(self):
        self.errors = []
        self.done = threading.Event()
        self.connection_count = 1
    def set_continuous_sampling(self, enabled): self.continuous = enabled
    def resume_sampling(self): self.resumed = getattr(self, 'resumed', 0) + 1


class WatchGDB:
    def __init__(self, watcher, *, module='field', ready=False):
        self.watcher = watcher
        self.module = module
        self.ready = ready
        self.chunk_size = 4096
        self.reads = []
        self.root = 0x1000
        self.app = 0x2000
        self.ui = 0x3000
        self.action = 0x4000
        self.child = 0x5000

    def read(self, address, length):
        self.reads.append((address, length))
        if address == self.watcher.start and length == self.watcher.length:
            raw = bytearray(length)
            source = self.watcher._field if self.module == 'field' else self.watcher._battle
            for point, value in zip(__import__(
                    'pokemon3ds_support.wild_module_state', fromlist=['BATTLE_POINTS']).BATTLE_POINTS,
                    source):
                offset = point - self.watcher.start
                raw[offset:offset + len(value)] = value
            return bytes(raw)
        if address == 0x08156410 and length == 0x20:
            return self.root.to_bytes(4, 'little') + bytes(28)
        if address == self.root + 0x14 and length == 4:
            return self.app.to_bytes(4, 'little')
        if address == self.app and length == 0x194:
            from pokemon3ds_support.action_cursor import ActionSelectReader
            raw = bytearray(length)
            raw[0:4] = ActionSelectReader.APP_VPTR.to_bytes(4, 'little')
            raw[0x0c:0x10] = self.root.to_bytes(4, 'little')
            raw[0x190:0x194] = self.ui.to_bytes(4, 'little')
            return bytes(raw)
        if address == self.ui and length == 0x90:
            raw = bytearray(length); raw[0:4] = self.app.to_bytes(4, 'little')
            raw[0x7c:0x80] = self.action.to_bytes(4, 'little')
            raw[0x88:0x8c] = self.action.to_bytes(4, 'little')
            return bytes(raw)
        if address == self.action and length == 0x120:
            from pokemon3ds_support.action_cursor import ActionSelectReader
            raw = bytearray(length)
            raw[0:4] = ActionSelectReader.ACTION_VPTR.to_bytes(4, 'little')
            raw[0x11c:0x120] = self.child.to_bytes(4, 'little')
            return bytes(raw)
        if address == self.child and length in (0x16, 0x18):
            raw = bytearray(length)
            raw[0x14] = 0 if self.ready else 0xff
            raw[0x15] = 0
            return bytes(raw)
        if address == self.child + 0x14 and length == 2:
            return bytes((0 if self.ready else 0xff, 0))
        raise AssertionError((hex(address), length))


class FastWildTests(unittest.TestCase):
    def test_constants_preserve_hold_and_target_only_the_gap(self):
        self.assertEqual(FAST_WALKING_HOLD_SECONDS, .060)
        self.assertEqual(FAST_INTER_PULSE_TARGET_SECONDS, .005)
        self.assertEqual(FAST_OBSERVER_INTERVAL_SECONDS, .01)

    def test_compact_tier1_field_allows_consecutive_fast_pulses(self):
        """A compact FIELD trigger must not be rechecked as a full sample."""
        class Owner:
            def __init__(self):
                self.done = threading.Event()
                self.stop_event = threading.Event()
                self.final_status = None
                self.thread = None
                self.continuous = []
            def set_continuous_sampling(self, enabled):
                self.continuous.append(enabled)
            def cancel(self, reason):
                self.final_status = reason

        class Controller:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def begin_walking(self, **kwargs): pass
            def release_all(self): pass

        class Runtime:
            def __init__(self):
                self.presses = []
            def begin_cycle(self, controller, *, journal_path): pass
            def press(self, controller, button):
                self.presses.append(button)
                now = time.monotonic()
                return {"button": button, "pressed_monotonic": now,
                        "released_monotonic": now + .060,
                        "hold_seconds": .060, "focus_seconds": 0.0}
            def walking_observation(self):
                return {"sample": "tier1-field", "fast_tier1": True,
                        "fast_watch_profile": WALK_FIELD_WATCH,
                        "fast_tier1_state": TIER1_FIELD,
                        "observation_seconds": .050,
                        "timing": {"gdb_read_seconds": .050}}
            @staticmethod
            def walking_state(sample):
                return sample.get("fast_tier1_state")
            def movement_summary(self):
                return {"keydown_attempted": True, "keydown_count": len(self.presses),
                        "status": "KEY_RELEASED"}
            def close_cycle(self): pass

        from pokemon3ds_support.wild_input_journal import DurableInputJournal
        owner = Owner()
        runtime = Runtime()
        with tempfile.TemporaryDirectory() as temp:
            runner = SingleEncounterGenerationTest(
                owner=owner, controller_factory=Controller,
                journal=DurableInputJournal(Path(temp) / "events.jsonl"),
                sprint=False, direction="Horizontal — 1 Left → 1 Right",
                grass_confirmed=True, cancel=lambda: False, max_cycles=1,
                fast=True, owner_already_started=True,
                initial_field=field_sample(), keep_owner_open=True,
                fast_runtime=runtime)
            result = runner.run()
        self.assertEqual(runtime.presses, ["LEFT", "RIGHT"])
        self.assertEqual(result["reason"], "movement limit reached before an encounter")

    def test_background_identity_reuses_session_binding_between_focus_leases(self):
        mode = {"name": "OVERWORLD_LIGHTWEIGHT"}
        identity = _WildFastWalkingIdentity(mode, enabled=True)
        baseline = {"profile": "XY_Y_1.5", "live_identity_verified": True,
                    "title_id": "0004000000055E00", "game": "Y"}
        with mock.patch("pokemon3ds_support.wild_gui_test.status", return_value=baseline) as full:
            self.assertEqual(identity()["profile"], "XY_Y_1.5")
            mode["name"] = "FAST_BACKGROUND_WALK"
            self.assertEqual(identity()["identity_source"],
                             "session-bound FAST background observer")
        self.assertEqual(full.call_count, 1)

    def test_publisher_reports_field_transition_and_menu(self):
        publisher = FastObservationPublisher()
        publisher.publish(field_sample())
        current, age = publisher.current()
        self.assertEqual(current["state"], "FIELD")
        self.assertLess(age, .05)
        publisher.publish(battle_sample())
        self.assertEqual(publisher.current()[0]["state"], "ENCOUNTER_TRANSITION")
        self.assertTrue(publisher.battle_event.is_set())
        publisher.publish(battle_sample(3, menu=True))
        self.assertEqual(publisher.current()[0]["state"], "BATTLE_READY")

    def test_walking_watch_uses_one_contiguous_read_and_no_full_data(self):
        watcher = FastWildStateWatcher()
        gdb = WatchGDB(watcher, module='field')
        sample = watcher.sample(gdb, 1)
        self.assertEqual(sample['fast_watch_profile'], WALK_FIELD_WATCH)
        self.assertEqual(sample['fast_tier1_state'], TIER1_FIELD)
        self.assertEqual(gdb.reads, [(watcher.start, watcher.length)])
        self.assertEqual(sample['timing']['gdb_read_count'], 1)
        self.assertEqual(sample['timing']['rsp_memory_requests'], 1)
        self.assertEqual(sample['timing']['bytes_read'], watcher.length)
        self.assertEqual(sample.get('slots'), None)
        self.assertEqual(sample.get('reads'), None)

    def test_experimental_x_field_calibration_accepts_only_its_run_local_field_bytes(self):
        watcher = FastWildStateWatcher()
        calibration = field_sample()
        calibration['identity'] = {'profile': 'XY_X_1.5'}
        calibration['battle_module']['points'] = [
            {'actual': value.hex()} for value in watcher._field]
        watcher.calibrate_experimental_field(calibration)
        gdb = WatchGDB(watcher, module='field')
        self.assertEqual(watcher.sample(gdb, 1)['fast_tier1_state'], TIER1_FIELD)
        gdb.module = 'battle'
        self.assertEqual(watcher.sample(gdb, 2)['fast_tier1_state'], TIER1_POSSIBLE_BATTLE)

    def test_short_module_read_publishes_unknown_transition_without_killing_owner(self):
        watcher = FastWildStateWatcher()
        class ShortGDB:
            chunk_size = 4096
            def read(self, address, length):
                raise IOError(f"Short memory response: wanted {length}, got 0")
        sample = watcher.sample(ShortGDB(), 1)
        self.assertEqual(sample['fast_tier1_state'], 'UNKNOWN')
        self.assertEqual(sample['timing']['gdb_read_count'], 1)
        self.assertEqual(sample['timing']['rsp_memory_requests'], 1)
        self.assertEqual(sample['timing']['bytes_read'], 0)
        self.assertTrue(sample['read_errors'][0]['transient_transition'])
        publisher = FastObservationPublisher()
        publisher.publish(sample)
        self.assertTrue(publisher.battle_event.is_set())
        self.assertFalse(publisher.error_event.is_set())

    def test_non_memory_transport_failure_still_fails_closed(self):
        watcher = FastWildStateWatcher()
        class DeadGDB:
            chunk_size = 4096
            def read(self, address, length):
                raise ConnectionError("RSP connection closed")
        with self.assertRaisesRegex(ConnectionError, "connection closed"):
            watcher.sample(DeadGDB(), 1)

    def test_walking_watch_publishes_possible_battle_without_menu_reads(self):
        watcher = FastWildStateWatcher()
        gdb = WatchGDB(watcher, module='battle')
        sample = watcher.sample(gdb, 1)
        self.assertEqual(sample['fast_tier1_state'], TIER1_POSSIBLE_BATTLE)
        self.assertEqual(len(gdb.reads), 1)
        self.assertEqual(watcher.profile, BATTLE_READY_WATCH)

    def test_battle_ready_profile_caches_chain_and_then_reads_only_cursor(self):
        watcher = FastWildStateWatcher(); watcher.set_profile(BATTLE_READY_WATCH)
        gdb = WatchGDB(watcher, module='battle', ready=True)
        first = watcher.sample(gdb, 1)
        second = watcher.sample(gdb, 2)
        self.assertEqual(first['fast_tier1_state'], TIER1_BATTLE_READY_CANDIDATE)
        self.assertEqual(first['timing']['gdb_read_count'], 7)
        self.assertTrue(first['timing']['battle_chain_resolved'])
        self.assertEqual(second['timing']['gdb_read_count'], 2)
        self.assertTrue(second['timing']['battle_chain_cache_hit'])
        self.assertEqual(second['timing']['gdb_reads'][-1]['purpose'],
                         'cached ActionSelect cursor')
        self.assertNotIn('slots', second)
        metrics = watcher.metrics()['profiles'][BATTLE_READY_WATCH]
        self.assertEqual(metrics['ram_requests_per_poll'], 4.5)

    def test_battle_chain_cache_invalidates_for_new_walk_or_unknown(self):
        watcher = FastWildStateWatcher(); watcher.set_profile(BATTLE_READY_WATCH)
        gdb = WatchGDB(watcher, module='battle', ready=True)
        watcher.sample(gdb, 1)
        self.assertIsNotNone(watcher._battle_chain)
        watcher.set_profile(WALK_FIELD_WATCH)
        self.assertIsNone(watcher._battle_chain)
        watcher.set_profile(BATTLE_READY_WATCH)
        watcher.sample(gdb, 2)
        class ShortGDB:
            chunk_size = 4096
            def read(self, address, length):
                raise IOError(f"Short memory response: wanted {length}, got 0")
        watcher.sample(ShortGDB(), 3)
        self.assertIsNone(watcher._battle_chain)

    def test_fast_authoritative_samples_use_minimal_persisted_reads(self):
        watcher = FastWildStateWatcher()
        info = {'profile': 'XY_Y_1.5', '_wild_verified_identity': {
            'result': {'status': GAME_IDENTITY_VERIFIED}}}
        with tempfile.TemporaryDirectory() as temp, mock.patch(
                'pokemon3ds_support.wild_fast_samples.window',
                return_value=[{'id': 'azahar'}]):
            base = Path(temp); run = base / 'run'; (run / 'phase').mkdir(parents=True)
            battle_gdb = WatchGDB(watcher, module='battle', ready=True)
            battle = sample_fast_battle_menu(
                battle_gdb, info, run, 'phase', 1, storage_base=base)
            self.assertTrue(battle['cursor_valid'])
            self.assertEqual(len(battle_gdb.reads), 8)
            self.assertEqual(battle['observation_mode'],
                             'fast_authoritative_battle_menu')
            field_gdb = WatchGDB(watcher, module='field')
            field_gdb.root = 0
            field = sample_fast_field(
                field_gdb, info, run, 'phase', 2, storage_base=base)
            self.assertEqual(field_gdb.reads,
                             [(watcher.start, watcher.length), (0x08156410, 0x20)])
            self.assertEqual(field['session_root'], '0x0')
    def test_fast_inspection_reads_slots_only_and_carries_authoritative_context(self):
        ready = battle_sample(10, menu=True)
        ready.update({'session_provenance': {'window_id': 'w'},
                      'emulator_process': [{'pid': 4}], 'active_windows': [{'id': 'w'}]})
        state = {'mode': {'name': 'FAST_POKEMON_INSPECTION'},
                 'inspected_full': {'row': None},
                 'fast_inspection_context': ready}
        resident = {'sample': 11, 'slots': [{'slot': 0}],
                    'reads': [{'name': 'wild_resident_five_slots',
                               'persisted_verified': True}], 'read_errors': [],
                    'game_identity': {'status': GAME_IDENTITY_VERIFIED}}
        with mock.patch('pokemon3ds_support.wild_gui_test.sample_horde_resident_slots',
                        return_value=resident) as slots:
            row = _adaptive_wild_sample(object(), state, object(), {'profile': 'XY_Y_1.5'},
                                        Path('/tmp'), 'phase', 11, fast=True,
                                        screenshot=False, focus=False, storage_base=Path('/tmp'))
        slots.assert_called_once()
        self.assertEqual(row['observation_mode'], 'fast_authoritative_pokemon_inspection')
        self.assertEqual(row['application'], ready['application'])
        self.assertEqual(row['fast_authoritative_menu_sample'], 10)
        self.assertEqual([item['name'] for item in row['reads']],
                         ['wild_resident_five_slots'])

    def test_transient_menu_pointer_read_is_not_a_transport_failure(self):
        watcher = FastWildStateWatcher(); watcher.set_profile(BATTLE_READY_WATCH)
        class TransitionGDB(WatchGDB):
            def read(self, address, length):
                if address == self.action:
                    raise IOError('Memory read 0x00004000: E01')
                return super().read(address, length)
        sample = watcher.sample(TransitionGDB(watcher, module='battle'), 1)
        self.assertEqual(sample['fast_tier1_state'], 'BATTLE_NOT_READY')

    def test_field_return_profile_uses_same_minimal_module_watch(self):
        watcher = FastWildStateWatcher(); watcher.set_profile(FIELD_RETURN_WATCH)
        gdb = WatchGDB(watcher, module='field')
        sample = watcher.sample(gdb, 1)
        self.assertEqual(sample['fast_tier1_state'], TIER1_FIELD)
        self.assertEqual(len(gdb.reads), 1)

    def test_battle_ready_trigger_runs_full_tier2_observation(self):
        full = battle_sample(10, menu=True)
        class Owner(FakeOwner):
            def __init__(self): super().__init__(); self.requests = []
            def request_observation(self, label, **kwargs):
                self.requests.append(label); return full
        owner = Owner()
        runtime = FastWildRuntime(stop=lambda: False, route='Horizontal — 1 Left → 1 Right')
        runtime.attach(type('Session', (), {'owner': owner})())
        runtime._cycle = {'inspection_started_monotonic': None}
        runtime._menu_sequence = runtime.publisher.sequence
        candidate = {'sample': 'tier1-ready', 'fast_tier1': True,
                     'fast_watch_profile': BATTLE_READY_WATCH,
                     'fast_tier1_state': TIER1_BATTLE_READY_CANDIDATE,
                     'fast_battle_chain': {'root': 1, 'application': 2,
                                           'ui_owner': 3, 'action_select': 4,
                                           'child': 5},
                     'timing': {'gdb_read_seconds': .01, 'owner_total_seconds': .01}}
        timer = threading.Timer(.01, lambda: runtime.publisher.publish(candidate))
        timer.start()
        result = runtime.next_menu_observation(timeout=1)
        timer.join(); runtime.close()
        self.assertIs(result, full)
        self.assertEqual(owner.requests, ['FAST_TIER2_BATTLE_MENU'])
        self.assertTrue(result['fast_compact_ready_verified'])

    def test_menu_wait_does_not_suspend_observer_after_automatic_promotion(self):
        class Owner(FakeOwner):
            def __init__(self):
                super().__init__(); self.continuous_calls = []
            def set_continuous_sampling(self, enabled):
                self.continuous_calls.append(enabled)
        owner = Owner()
        session = type('Session', (), {
            'owner': owner, 'mode': {'name': 'FAST_BACKGROUND_WALK'},
            'state': {'fast_inspection_context': None}})()
        runtime = FastWildRuntime(stop=lambda: False,
                                  route='Horizontal — 1 Left → 1 Right')
        runtime.attach(session)
        runtime.watcher.set_profile(BATTLE_READY_WATCH)
        runtime.begin_menu_wait()
        runtime.close()
        self.assertEqual(runtime.watcher.profile, BATTLE_READY_WATCH)
        self.assertEqual(session.mode['name'], 'FAST_BATTLE_MENU_PROBE')
        self.assertEqual(owner.continuous_calls, [True])

    def test_compact_field_return_requires_two_full_positive_observations(self):
        full = field_sample(20)
        full.update({'session_root': '0x0', 'session_provenance': {'window_id': '1'},
                     'emulator_process': [{'pid': 1}], 'cursor_valid': False})
        class Owner(FakeOwner):
            def __init__(self): super().__init__(); self.requests = []
            def request_observation(self, label, **kwargs):
                self.requests.append(label); return dict(full)
        owner = Owner()
        runtime = FastWildRuntime(stop=lambda: False, route='Horizontal — 1 Left → 1 Right')
        cached = []
        runtime.attach(type('Session', (), {
            'owner': owner, 'mode': {'name': 'POST_A_RECOVERY_PROBE'},
            'cache_verified_field': lambda self, row, at: cached.append((row, at))})())
        trigger = {'sample': 'tier1-field', 'fast_tier1': True,
                   'fast_watch_profile': FIELD_RETURN_WATCH,
                   'fast_tier1_state': TIER1_FIELD,
                   'timing': {'gdb_read_seconds': .01, 'owner_total_seconds': .01}}
        timer = threading.Timer(.01, lambda: runtime.publisher.publish(trigger))
        timer.start(); result = runtime.wait_post_a(timeout=1); timer.join(); runtime.close()
        self.assertEqual(owner.requests, ['FAST_TIER2_POST_A_FIELD_FIRST',
                                          'FAST_TIER2_POST_A_FIELD_SECOND'])
        self.assertEqual(result['first']['sample'], 20)
        self.assertEqual(result['second']['sample'], 20)
        self.assertEqual(cached[0][0]['sample'], 20)

    def test_post_run_ready_candidate_is_authoritatively_checked_without_waiting_timeout(self):
        full = field_sample(21)
        full.update({'session_root': '0x0', 'session_provenance': {'window_id': '1'},
                     'emulator_process': [{'pid': 1}], 'cursor_valid': False})
        class Owner(FakeOwner):
            def __init__(self): super().__init__(); self.requests = []
            def request_observation(self, label, **kwargs):
                self.requests.append(label); return dict(full)
        owner = Owner(); cached = []
        runtime = FastWildRuntime(stop=lambda: False,
                                  route='Horizontal — 1 Left → 1 Right')
        runtime.attach(type('Session', (), {
            'owner': owner, 'mode': {'name': 'POST_A_RECOVERY_PROBE'},
            'cache_verified_field': lambda self, row, at: cached.append((row, at))})())
        transition = {'sample': 'post-run-battle', 'fast_tier1': True,
                      'fast_watch_profile': FIELD_RETURN_WATCH,
                      'fast_tier1_state': TIER1_POSSIBLE_BATTLE, 'timing': {}}
        candidate = {'sample': 'old-ready', 'fast_tier1': True,
                     'fast_watch_profile': BATTLE_READY_WATCH,
                     'fast_tier1_state': TIER1_BATTLE_READY_CANDIDATE, 'timing': {}}
        field = {'sample': 'field', 'fast_tier1': True,
                 'fast_watch_profile': FIELD_RETURN_WATCH,
                 'fast_tier1_state': TIER1_FIELD, 'timing': {}}
        def publish():
            time.sleep(.36); runtime.publisher.publish(transition)
            time.sleep(.02); runtime.publisher.publish(candidate)
            time.sleep(.02); runtime.publisher.publish(field)
        worker = threading.Thread(target=publish); worker.start()
        result = runtime.wait_post_a(timeout=1)
        worker.join(); runtime.close()
        self.assertEqual(result['second']['sample'], 21)
        self.assertEqual(owner.requests, ['FAST_TIER2_POST_A_MENU_FIRST',
                                          'FAST_TIER2_POST_A_MENU_SECOND',
                                          'FAST_TIER2_POST_A_FIELD_FIRST',
                                          'FAST_TIER2_POST_A_FIELD_SECOND'])

    def test_post_run_stable_ready_menu_triggers_bounded_recovery_early(self):
        menu = battle_sample(22, menu=True)
        class Owner(FakeOwner):
            def __init__(self): super().__init__(); self.requests = []
            def request_observation(self, label, **kwargs):
                self.requests.append(label); return dict(menu)
        owner = Owner()
        runtime = FastWildRuntime(stop=lambda: False,
                                  route='Horizontal — 1 Left → 1 Right')
        runtime.attach(type('Session', (), {
            'owner': owner, 'mode': {'name': 'POST_A_RECOVERY_PROBE'},
            'cache_verified_field': lambda self, row, at: None})())
        transition = {'sample': 'post-run-battle', 'fast_tier1': True,
                      'fast_watch_profile': FIELD_RETURN_WATCH,
                      'fast_tier1_state': TIER1_POSSIBLE_BATTLE, 'timing': {}}
        candidate = {'sample': 'returned-ready', 'fast_tier1': True,
                     'fast_watch_profile': BATTLE_READY_WATCH,
                     'fast_tier1_state': TIER1_BATTLE_READY_CANDIDATE, 'timing': {}}
        def publish():
            time.sleep(.36); runtime.publisher.publish(transition)
            time.sleep(.02); runtime.publisher.publish(candidate)
        worker = threading.Thread(target=publish); worker.start()
        with self.assertRaisesRegex(RunRejectedMenuReady, 'returned after RUN'):
            runtime.wait_post_a(timeout=1)
        worker.join(); pair = runtime.rejected_menu_pair(); runtime.close()
        self.assertEqual(owner.requests, ['FAST_TIER2_POST_A_MENU_FIRST',
                                          'FAST_TIER2_POST_A_MENU_SECOND'])
        self.assertEqual(pair['second']['sample'], 22)
        self.assertGreaterEqual(owner.resumed, 1)

    def test_recent_second_field_sample_is_consumed_without_third_read(self):
        row = field_sample(30)
        row.update({'session_root': '0x0', 'application': '0x0', 'ui_owner': '0x0',
                    'action_select': '0x0', 'navigation_child': '0x0',
                    'session_provenance': {
                        'window_id': 'w', 'caption': 'Azahar 2126.1.1 | Pokémon Y',
                        'resource_class': 'org.azahar_emu.Azahar'},
                    'emulator_process': [{'pid': 1}]})
        class Owner:
            def request_observation(self, *args, **kwargs):
                raise AssertionError('a third Field observation was requested')
        session = WildHuntSession.__new__(WildHuntSession)
        session.cancel = lambda: False; session.owner = Owner()
        session._recent_verified_field = {'sample': row,
                                          'monotonic': time.monotonic()}
        self.assertIs(session.fresh_field_admission(), row)
        self.assertIsNone(session._recent_verified_field)

    def test_stale_state_fails_closed(self):
        clock = [10.0]
        publisher = FastObservationPublisher(freshness=.2, clock=lambda: clock[0])
        publisher.publish(field_sample())
        clock[0] += .21
        with self.assertRaisesRegex(RuntimeError, "stale"):
            publisher.current()
        self.assertEqual(publisher.stale_count, 1)

    def test_delayed_inflight_poll_pauses_input_until_new_publication(self):
        publisher = FastObservationPublisher(freshness=.02)
        publisher.publish({"fast_tier1": True, "fast_tier1_state": TIER1_FIELD,
                           "fast_watch_profile": WALK_FIELD_WATCH})
        with publisher.condition:
            publisher.latest["published_monotonic"] -= .03
        worker = threading.Thread(target=lambda: (time.sleep(.015), publisher.publish({
            "fast_tier1": True, "fast_tier1_state": TIER1_FIELD,
            "fast_watch_profile": WALK_FIELD_WATCH})))
        worker.start()
        record, age = publisher.fresh_or_wait(stop=lambda: False, timeout=.1)
        worker.join()
        self.assertEqual(record["state"], "FIELD")
        self.assertLessEqual(age, publisher.freshness)
        self.assertEqual(publisher.delayed_publication_waits, 1)
        self.assertEqual(publisher.delayed_publication_recoveries, 1)
        self.assertEqual(publisher.stale_count, 0)

    def test_delayed_poll_without_replacement_still_fails_closed(self):
        publisher = FastObservationPublisher(freshness=.01)
        publisher.publish({"fast_tier1": True, "fast_tier1_state": TIER1_FIELD,
                           "fast_watch_profile": WALK_FIELD_WATCH})
        with publisher.condition:
            publisher.latest["published_monotonic"] -= .02
        with self.assertRaisesRegex(RuntimeError, "remained stale"):
            publisher.fresh_or_wait(stop=lambda: False, timeout=.02)
        self.assertEqual(publisher.delayed_publication_waits, 1)
        self.assertEqual(publisher.delayed_publication_recoveries, 0)
        self.assertEqual(publisher.stale_count, 1)

    def test_delayed_replacement_battle_blocks_keydown(self):
        runtime = FastWildRuntime(stop=lambda: False,
                                  route="Horizontal — 1 Left → 1 Right")
        runtime.session = type("Session", (), {"owner": FakeOwner()})()
        runtime.publisher.publish(field_sample())
        with runtime.publisher.condition:
            runtime.publisher.latest["published_monotonic"] -= .21
        controller = FakeController()
        runtime._controller = controller
        runtime._movement_journal = mock.Mock()
        runtime._last_focus_check = time.monotonic()
        runtime._cycle = {"release_to_keydown": [], "keydown_to_keydown": []}
        timer = threading.Timer(.02, lambda: runtime.publisher.publish(battle_sample()))
        timer.start()
        result = runtime.press(controller, "LEFT")
        timer.join()
        self.assertTrue(result["skipped_before_keydown"])
        self.assertEqual(controller.device.writes, [])

    def test_next_cycle_rearms_and_waits_for_new_field_instead_of_rejecting_old_publication(self):
        runtime = FastWildRuntime(stop=lambda: False,
                                  route="Horizontal — 1 Left → 1 Right")
        owner = FakeOwner()
        runtime.attach(type("Session", (), {"owner": owner})())
        runtime._cycle = {"movement_keydown_attempted": True, "movement_keydown_count": 10}
        runtime.publisher.publish(field_sample(40))
        # Reproduce the live cycle-123 boundary: the last compact record is
        # beyond the freshness guard while authoritative Field confirmation
        # has completed and compact sampling is being rearmed.
        time.sleep(FAST_STATE_FRESHNESS_SECONDS + .01)
        fresh = field_sample(41)
        timer = threading.Timer(.02, lambda: runtime.publisher.publish(fresh))
        timer.start()
        controller = FakeController()
        with tempfile.TemporaryDirectory() as temp, mock.patch(
                "pokemon3ds_support.wild_fast_hunt.active_keyboard_mapping",
                return_value=controller.mapping):
            runtime.begin_cycle(controller, journal_path=Path(temp) / "events.jsonl")
            runtime.close_cycle()
        timer.join(); runtime.close()
        self.assertEqual(runtime.publisher.latest["sample"]["sample"], 41)
        self.assertEqual(runtime.publisher.stale_count, 0)
        self.assertTrue(owner.continuous)
        self.assertEqual(runtime.movement_summary()["keydown_count"], 0)

    def test_two_pulses_keep_sixty_ms_hold_and_short_release_gap(self):
        runtime = FastWildRuntime(stop=lambda: False, route="Horizontal — 1 Left → 1 Right")
        owner = FakeOwner()
        runtime.session = type("Session", (), {"owner": owner})()
        runtime.publisher.publish(field_sample())
        controller = FakeController()
        with tempfile.TemporaryDirectory() as temp, mock.patch(
                "pokemon3ds_support.wild_fast_hunt.active_keyboard_mapping",
                return_value=controller.mapping):
            runtime._controller = controller
            runtime._movement_journal = BufferedMovementJournal(Path(temp) / "movement.jsonl")
            runtime._last_focus_check = time.monotonic()
            runtime._cycle = {"release_to_keydown": [], "keydown_to_keydown": [],
                              "battle_detection_to_release_seconds": None,
                              "battle_detection_monotonic": None,
                              "inspection_started_monotonic": None}
            first = runtime.press(controller, "LEFT")
            runtime.walking_observation()
            second = runtime.press(controller, "RIGHT")
            runtime.close_cycle()
        self.assertGreaterEqual(first["released_monotonic"] - first["pressed_monotonic"], .055)
        self.assertGreaterEqual(second["released_monotonic"] - second["pressed_monotonic"], .055)
        gap = second["pressed_monotonic"] - first["released_monotonic"]
        self.assertGreaterEqual(gap, .004)
        self.assertLess(gap, .05)
        self.assertFalse(controller.held)

    def test_battle_publication_blocks_a_new_keydown(self):
        runtime = FastWildRuntime(stop=lambda: False, route="Horizontal — 1 Left → 1 Right")
        runtime.session = type("Session", (), {"owner": FakeOwner()})()
        runtime.publisher.publish(battle_sample())
        controller = FakeController()
        runtime._controller = controller
        runtime._movement_journal = mock.Mock()
        runtime._last_focus_check = time.monotonic()
        runtime._cycle = {"release_to_keydown": [], "keydown_to_keydown": []}
        result = runtime.press(controller, "LEFT")
        self.assertTrue(result["skipped_before_keydown"])
        self.assertEqual(controller.device.writes, [])

    def test_battle_during_hold_releases_immediately(self):
        runtime = FastWildRuntime(stop=lambda: False, route="Horizontal — 1 Left → 1 Right")
        runtime.session = type("Session", (), {"owner": FakeOwner()})()
        runtime.publisher.publish(field_sample())
        controller = FakeController()
        with tempfile.TemporaryDirectory() as temp, mock.patch(
                "pokemon3ds_support.wild_fast_hunt.active_keyboard_mapping",
                return_value=controller.mapping):
            runtime._controller = controller
            runtime._movement_journal = BufferedMovementJournal(Path(temp) / "movement.jsonl")
            runtime._last_focus_check = time.monotonic()
            runtime._cycle = {"release_to_keydown": [], "keydown_to_keydown": [],
                              "battle_detection_to_release_seconds": None,
                              "battle_detection_monotonic": None,
                              "inspection_started_monotonic": None}
            timer = threading.Timer(.01, lambda: runtime.publisher.publish(battle_sample()))
            timer.start()
            event = runtime.press(controller, "LEFT")
            timer.join()
            runtime.close_cycle()
        self.assertLess(event["released_monotonic"] - event["pressed_monotonic"], .055)
        self.assertFalse(controller.held)
        self.assertEqual(controller.device.writes[-1][2], 0)

    def test_stop_during_hold_releases_key(self):
        stop = threading.Event()
        runtime = FastWildRuntime(stop=stop.is_set, route="Horizontal — 1 Left → 1 Right")
        runtime.session = type("Session", (), {"owner": FakeOwner()})()
        runtime.publisher.publish(field_sample())
        controller = FakeController()
        with tempfile.TemporaryDirectory() as temp, mock.patch(
                "pokemon3ds_support.wild_fast_hunt.active_keyboard_mapping",
                return_value=controller.mapping):
            runtime._controller = controller
            runtime._movement_journal = BufferedMovementJournal(Path(temp) / "movement.jsonl")
            runtime._last_focus_check = time.monotonic()
            runtime._cycle = {"release_to_keydown": [], "keydown_to_keydown": [],
                              "battle_detection_to_release_seconds": None,
                              "battle_detection_monotonic": None,
                              "inspection_started_monotonic": None}
            timer = threading.Timer(.01, stop.set); timer.start()
            runtime.press(controller, "LEFT")
            timer.join(); runtime.close_cycle()
        self.assertFalse(controller.held)
        self.assertEqual(controller.device.writes[-1][2], 0)

    def test_observer_error_and_duplicate_owner_fail_closed(self):
        runtime = FastWildRuntime(stop=lambda: False, route="Horizontal — 1 Left → 1 Right")
        owner = FakeOwner(); owner.connection_count = 2
        runtime.session = type("Session", (), {"owner": owner})()
        with self.assertRaisesRegex(RuntimeError, "live and unique"):
            runtime._owner_health()
        self.assertTrue(runtime.publisher.error_event.is_set())

    def test_buffered_journal_persists_before_close(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            journal = BufferedMovementJournal(path)
            journal("KEYDOWN_ATTEMPTED", button="LEFT")
            journal("KEY_RELEASED", button="LEFT")
            journal.close()
            text = path.read_text()
        self.assertIn("KEYDOWN_ATTEMPTED", text)
        self.assertIn("KEY_RELEASED", text)

    def test_gui_exposes_separate_fast_entry_point(self):
        from inspect import getsource
        from pokemon3ds_support.gui import Dashboard
        self.assertIn("SHINY HUNT START", getsource(Dashboard.build_wild))
        self.assertIn("FAST_CONTINUOUS_SHINY_HUNT", getsource(Dashboard._wild_test_execution_worker))
        self.assertIn("run_fast_unified_wild_hunt", getsource(Dashboard._run_one_unified_wild_segment))


if __name__ == "__main__":
    unittest.main()


# Public fixtures are synthetic; production fingerprints remain immutable data.
def setUpModule():
    from unittest.mock import patch
    from pokemon3ds_support import wild_module_state as module
    from pokemon3ds_support import wild_fast_watch as watch, wild_fast_samples as samples
    global _signature_patches
    def synthetic(path, point):
        return bytes([1 if path == module.BATTLE_FILE else 2]) * 16
    _signature_patches = [patch.object(module, '_source_hash', synthetic),
                          patch.object(watch, '_source_hash', synthetic),
                          patch.object(samples, '_BATTLE_BYTES', (bytes([1])*16,)*2),
                          patch.object(samples, '_FIELD_BYTES', (bytes([2])*16,)*2)]
    for item in _signature_patches: item.start()
    globals()['_source_hash'] = synthetic

def tearDownModule():
    for item in reversed(_signature_patches): item.stop()
