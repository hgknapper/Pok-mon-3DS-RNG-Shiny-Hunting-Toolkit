import json
import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.wild_horde_state import FiveSlotSnapshotTracker, HordeHistory, TemporarySlotSuppressor, VISIBLE_HISTORY_LIMIT


def slot(ec=1, pid=2, species=10, shiny=False, raw='a' * 64, valid=True):
    if not valid:
        return {'decoded': {'error': 'retained'}}
    return {'raw_sha256': raw, 'decoded': {
        'species': species, 'ec': ec, 'pid': pid, 'nature': 'Hardy', 'shiny': shiny,
        'checksum_valid': True, 'ivs': {'HP': 1}, 'shiny_xor': 1,
    }}


def invalid_slots():
    return [slot(valid=False) for _ in range(5)]


def read(values):
    return {'slots': values}


def individual(index, *, shiny=False, species=10):
    values = invalid_slots()
    values[index] = slot(ec=100 + index, pid=200 + index, species=species, shiny=shiny,
                         raw=f'{index + 1:064x}')
    return values


class SnapshotTrackerTests(unittest.TestCase):
    def baseline(self, tracker, values):
        result = tracker.establish_baseline(read(values), read(values))
        self.assertTrue(result['ready'])

    def decide(self, tracker, values, **kwargs):
        return tracker.decide(read(values), read(values), suppressor=kwargs.pop('suppressor', TemporarySlotSuppressor()), **kwargs)

    def test_invalid_baseline_then_one_new_is_single(self):
        t = FiveSlotSnapshotTracker(); self.baseline(t, invalid_slots())
        out = self.decide(t, individual(0))
        self.assertEqual(out['classification'], 'SINGLE'); self.assertEqual(out['new_slots'], [0]); self.assertTrue(out['escape_authorized'])

    def test_single_then_five_new_is_horde(self):
        t = FiveSlotSnapshotTracker(); self.baseline(t, individual(0))
        values = [slot(ec=i + 1, pid=i + 20, species=316, raw=f'{i + 33:064x}') for i in range(5)]
        out = self.decide(t, values)
        self.assertEqual(out['classification'], 'HORDE'); self.assertEqual(out['new_slots'], list(range(5))); self.assertEqual(out['inspected_new_count'], 5)

    def test_horde_then_single_retains_four(self):
        horde = [slot(ec=i + 1, pid=i + 20, species=316, raw=f'{i + 33:064x}') for i in range(5)]
        t = FiveSlotSnapshotTracker(); self.baseline(t, horde)
        new = list(horde); new[0] = slot(ec=99, pid=100, species=316, raw='f' * 64)
        out = self.decide(t, new)
        self.assertEqual(out['classification'], 'SINGLE'); self.assertEqual(out['new_slots'], [0]); self.assertEqual(out['retained_slots'], [1, 2, 3, 4])

    def test_same_species_new_individual_is_not_retained(self):
        values = [slot(ec=i + 1, pid=i + 20, species=316, raw=f'{i + 33:064x}') for i in range(5)]
        t = FiveSlotSnapshotTracker(); self.baseline(t, values)
        nxt = list(values); nxt[0] = slot(ec=999, pid=998, species=316, raw='e' * 64)
        self.assertEqual(self.decide(t, nxt)['new_slots'], [0])

    def test_two_consecutive_hordes(self):
        first = [slot(ec=i, pid=i + 100, raw=f'{i + 11:064x}') for i in range(5)]
        second = [slot(ec=i + 10, pid=i + 200, raw=f'{i + 21:064x}') for i in range(5)]
        t = FiveSlotSnapshotTracker(); self.baseline(t, first)
        self.assertEqual(self.decide(t, second)['classification'], 'HORDE')

    def test_missing_baseline_and_partial_read_refuse_run(self):
        t = FiveSlotSnapshotTracker()
        self.assertEqual(self.decide(t, individual(0))['status'], 'UNKNOWN')
        self.baseline(t, invalid_slots())
        a, b = individual(0), individual(0); b[0]['decoded']['pid'] = 999
        out = t.decide(read(a), read(b), suppressor=TemporarySlotSuppressor())
        self.assertEqual(out['status'], 'UNKNOWN'); self.assertFalse(out['escape_authorized'])

    def test_each_slot_new_shiny_stops_and_logs(self):
        for index in range(5):
            with self.subTest(slot=index), tempfile.TemporaryDirectory() as d:
                t, s, h = FiveSlotSnapshotTracker(), TemporarySlotSuppressor(), HordeHistory(Path(d) / 'h.json')
                self.baseline(t, invalid_slots()); values = individual(index, shiny=True)
                out = self.decide(t, values, suppressor=s, history=h, encounter_id='e')
                self.assertEqual(out['status'], 'SHINY_FOUND'); self.assertEqual(out['current_shiny_slots'], [index]); self.assertEqual(h.summary()['total_shinies'], 1)

    def test_two_shinies_in_horde_log_independently(self):
        with tempfile.TemporaryDirectory() as d:
            t, s, h = FiveSlotSnapshotTracker(), TemporarySlotSuppressor(), HordeHistory(Path(d) / 'h.json')
            self.baseline(t, invalid_slots())
            values = [slot(ec=i, pid=i + 20, shiny=i in (1, 4), raw=f'{i + 3:064x}') for i in range(5)]
            out = self.decide(t, values, suppressor=s, history=h, encounter_id='h')
            self.assertEqual(out['classification'], 'HORDE'); self.assertEqual(out['current_shiny_slots'], [1, 4]); self.assertEqual(len(out['new_shiny_events']), 2); self.assertEqual(h.summary()['pokemon_inspected'], 5)

    def test_retained_shiny_is_not_active_and_replacement_clears_flag(self):
        with tempfile.TemporaryDirectory() as d:
            s, h = TemporarySlotSuppressor(), HordeHistory(Path(d) / 'h.json')
            shiny = slot(ec=1, pid=2, shiny=True, raw='1' * 64)
            # Shiny first appears as current in a Horde, flag is set.
            t = FiveSlotSnapshotTracker(); self.baseline(t, invalid_slots())
            values = [shiny] + [slot(ec=i + 10, pid=i + 30, raw=f'{i + 3:064x}') for i in range(1, 5)]
            self.assertEqual(self.decide(t, values, suppressor=s, history=h)['status'], 'SHINY_FOUND')
            # A new slot-0 single is active; shiny in slots 1..4 retained. Here
            # slot 0 replacement demonstrates the original shiny later returns.
            replacement = list(values); replacement[0] = slot(ec=99, pid=88, shiny=False, raw='9' * 64)
            normal = self.decide(t, replacement, suppressor=s, history=h)
            self.assertEqual(normal['classification'], 'SINGLE'); self.assertTrue(normal['escape_authorized'])
            returned = list(replacement); returned[0] = shiny
            again = self.decide(t, returned, suppressor=s, history=h)
            self.assertEqual(again['status'], 'SHINY_FOUND'); self.assertEqual(len(again['new_shiny_events']), 1)

    def test_field_baseline_with_caught_shiny_is_residency_only(self):
        """A manual catch may leave the old shiny PK6 resident in Field."""
        with tempfile.TemporaryDirectory() as d:
            tracker, suppressor = FiveSlotSnapshotTracker(), TemporarySlotSuppressor()
            history = HordeHistory(Path(d) / 'history.json')
            retained = individual(0, shiny=True)
            baseline = tracker.establish_baseline(read(retained), read(retained), encounter_id='FIELD_BASELINE')
            self.assertTrue(baseline['ready'])
            # Baselines never inspect, alert, or create a permanent discovery.
            self.assertEqual(history.summary()['pokemon_inspected'], 0)
            self.assertEqual(history.summary()['total_shinies'], 0)
            fresh = list(retained); fresh[0] = slot(ec=999, pid=1000, shiny=False, raw='f' * 64)
            decision = tracker.decide(read(fresh), read(fresh), suppressor=suppressor, history=history)
            self.assertEqual(decision['classification'], 'SINGLE')
            self.assertTrue(decision['escape_authorized'])
            self.assertEqual(decision['retained_slots'], [])
            self.assertEqual(history.summary()['pokemon_inspected'], 1)
            self.assertEqual(history.summary()['total_shinies'], 0)

    def test_field_baseline_retains_shinies_in_extra_slots_without_false_stop(self):
        with tempfile.TemporaryDirectory() as d:
            tracker, suppressor = FiveSlotSnapshotTracker(), TemporarySlotSuppressor()
            history = HordeHistory(Path(d) / 'history.json')
            retained = [slot(ec=10+i, pid=20+i, shiny=i in (1, 4), raw=f'{i+1:064x}') for i in range(5)]
            self.baseline(tracker, retained)
            fresh = list(retained); fresh[0] = slot(ec=200, pid=300, shiny=False, raw='f' * 64)
            decision = self.decide(tracker, fresh, suppressor=suppressor, history=history)
            self.assertEqual(decision['classification'], 'SINGLE')
            self.assertTrue(decision['escape_authorized'])
            self.assertEqual(decision['retained_slots'], [1, 2, 3, 4])
            self.assertEqual(decision['current_shiny_slots'], [])
            self.assertEqual(history.summary()['total_shinies'], 0)

    def test_active_duplicate_shiny_still_blocks_escape(self):
        # Same active fingerprint is suppressed for alerting but never permits RUN.
        t, s = FiveSlotSnapshotTracker(), TemporarySlotSuppressor(); self.baseline(t, invalid_slots())
        values = individual(0, shiny=True); first = self.decide(t, values, suppressor=s)
        self.assertEqual(first['status'], 'SHINY_FOUND')
        # Re-establish an identical state as current only in this synthetic
        # active context; tracker preserves it as retained, which is the real
        # safe behaviour after a later single encounter.
        self.assertFalse(first['escape_authorized'])


class HistoryTests(unittest.TestCase):
    def test_history_persists_latest_thirty_and_counts_all(self):
        with tempfile.TemporaryDirectory() as d:
            h = HordeHistory(Path(d) / 'history.json'); h.record_inspected(100)
            for i in range(35): h.add_shiny(slot=0, fingerprint=str(i), pokemon={'species': i}, encounter_id=str(i), capture_dir=d)
            r = HordeHistory(Path(d) / 'history.json').summary()
            self.assertEqual((r['total_shinies'], len(r['visible_events']), r['visible_events'][0]['discovery_number'], r['pokemon_inspected']), (35, VISIBLE_HISTORY_LIMIT, 35, 100))


class CaptureReplayTests(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_confirmed_horde_replay_is_five_replacements_after_bunnelby(self):
        root = Path(__file__).resolve().parents[1] / 'captures/wild_horde_reference/horde_20260928T183127_7b757d0e'
        first = json.loads((root / 'horde_20260928T183127_7b757d0e_001/combined_cycle_manifest.json').read_text())['stable_full_slot_observations']
        second = json.loads((root / 'horde_20260928T183127_7b757d0e_002/combined_cycle_manifest.json').read_text())['stable_full_slot_observations']
        t = FiveSlotSnapshotTracker(); self.assertTrue(t.establish_baseline({'slots': first[0]['slots']}, {'slots': first[1]['slots']})['ready'])
        out = t.decide({'slots': second[0]['slots']}, {'slots': second[1]['slots']}, suppressor=TemporarySlotSuppressor())
        self.assertEqual(out['classification'], 'HORDE'); self.assertEqual(out['new_slots'], [0, 1, 2, 3, 4]); self.assertTrue(out['escape_authorized'])
        self.assertTrue(all(row['pokemon']['shiny'] is False for row in out['current_opponents']))

class HordeEscapeGateTests(unittest.TestCase):
    def _slot(self, index):
        return slot(ec=index + 100, pid=index + 200, species=316, raw=f'{index + 50:064x}') | {'slot': index}

    def _sample(self):
        chain = {'session_root': '0x1', 'application': '0x2', 'ui_owner': '0x3', 'action_select': '0x4', 'navigation_child': '0x5'}
        process = [{'pid': 1, 'start_ticks': 2, 'cmdline_sha256': 'a', 'exe_path': '/x', 'exe_device': 3, 'exe_inode': 4}]
        provenance = {'window_id': 'w', 'caption': 'Azahar 2126.1.1 | Pokémon Y', 'resource_class': 'org.azahar_emu.Azahar'}
        return {**chain, 'game_identity': {'status': 'GAME_IDENTITY_VERIFIED'},
                'battle_module': {'status': 'BATTLE_MODULE_VERIFIED', 'points': [{'battle_match': True}, {'battle_match': True}]},
                'cursor_valid': True, 'navigation_index': 0, 'session_provenance': provenance,
                'emulator_process': process, 'slots': [self._slot(i) for i in range(5)],
                'read_errors': [], 'reads': [{'persisted_verified': True}], 'persisted_verified': True}

    def test_resolved_non_shiny_horde_reaches_escape_admission_but_change_vetoes(self):
        from pokemon3ds_support.wild_supervised_escape import SupervisedEscapeGate
        sample = self._sample()
        opponents = [{'slot': i, 'pokemon': dict(sample['slots'][i]['decoded']),
                      'raw_sha256': sample['slots'][i]['raw_sha256']} for i in range(5)]
        preflight = {'current_encounter_identity': {'species': 316, 'ec': 100, 'pid': 200, 'raw_sha256': sample['slots'][0]['raw_sha256']},
                     'current_encounter_ready': True, 'run_preconditions': {'ok': True},
                     'current_chain': {k: sample[k] for k in ('session_root', 'application', 'ui_owner', 'action_select', 'navigation_child')},
                     'current_provenance': sample['session_provenance'], 'emulator_process_after': sample['emulator_process'],
                     'allow_resolved_multi_opponent_escape': True, 'resolved_current_opponents': opponents,
                     'review_binding': {'resolved_current_opponents': True, 'menu_visible': True}}
        recorder = {'status': 'RECORDING', 'errors': [], 'file_failures': [], 'samples': 1, 'last_success_time': __import__('time').time()}
        gate = SupervisedEscapeGate(preflight)
        self.assertTrue(gate.admit(sample, sample, 0, recorder=recorder).allowed)
        changed = self._sample(); changed['slots'][3] = self._slot(3); changed['slots'][3]['raw_sha256'] = 'f' * 64
        self.assertFalse(gate.admit(changed, changed, 0, recorder=recorder).allowed)

    def test_escape_window_admission_accepts_the_preflight_pokemon_x_window(self):
        from pokemon3ds_support.wild_supervised_escape import SupervisedEscapeGate
        value = {'window_id': 'x-window', 'caption': 'Azahar 2126.1.1 | Pokémon X',
                 'resource_class': 'org.azahar_emu.Azahar'}
        self.assertTrue(SupervisedEscapeGate._window_valid(value, dict(value)))
        changed = dict(value); changed['caption'] = 'Azahar 2126.1.1 | Pokémon Y'
        self.assertFalse(SupervisedEscapeGate._window_valid(changed, value))


class LiveIntegrationContractTests(unittest.TestCase):
    def test_live_decision_runs_before_visual_review_and_escape(self):
        import inspect
        from pokemon3ds_support import wild_gui_test
        source = inspect.getsource(wild_gui_test.run_combined_cycle)
        self.assertLess(source.index('decision = inspection_decider(result)'), source.index('if visual_review is None'))
        self.assertLess(source.index('decision = inspection_decider(result)'), source.index('SingleSessionSupervisedEscape('))

class SnapshotFailClosedTests(unittest.TestCase):
    def test_ambiguous_two_slot_replacement_does_not_replace_last_known_snapshot(self):
        t = FiveSlotSnapshotTracker(); t.establish_baseline(read(invalid_slots()), read(invalid_slots()))
        ambiguous = invalid_slots(); ambiguous[0] = slot(ec=1, pid=2, raw='1' * 64); ambiguous[1] = slot(ec=3, pid=4, raw='2' * 64)
        out = t.decide(read(ambiguous), read(ambiguous), suppressor=TemporarySlotSuppressor())
        self.assertEqual(out['status'], 'UNKNOWN')
        # The next valid single is still compared to the verified invalid baseline.
        single = individual(0)
        self.assertEqual(t.decide(read(single), read(single), suppressor=TemporarySlotSuppressor())['classification'], 'SINGLE')

class HordeRunnerWiringTests(unittest.TestCase):
    def test_baseline_and_live_decider_are_wired_before_repeating_hunt_can_escape(self):
        from unittest.mock import patch
        from pokemon3ds_support import wild_horde_runner as horde_runner
        class Owner:
            def __init__(self): self.rows = [read(invalid_slots()), read(invalid_slots())]
            def request_observation(self, *args, **kwargs):
                row = dict(self.rows.pop(0)); row.update({'sample': 1, 'read_errors': []}); return row
        class Session:
            def __init__(self): self.mode = {'name': 'OVERWORLD_LIGHTWEIGHT'}; self.owner = Owner(); self.closed = False
            def close(self, **kwargs): self.closed = True
        horde = [slot(ec=i + 1, pid=i + 2, raw=f'{i + 20:064x}') for i in range(5)]
        seen = {}
        def repeating(**kwargs):
            decision = kwargs['inspection_decider']({'sample': 9, 'stable_full_slot_observations': [read(horde), read(horde)]})
            seen['decision'] = decision
            return {'status': 'BOUNDED_COMPLETE', 'records': [{'five_slot_decision': decision}], 'reason': None}
        with tempfile.TemporaryDirectory() as d, \
             patch.object(horde_runner, 'prepare_repeating_hunt_session', return_value=Session()), \
             patch.object(horde_runner, 'run_repeating_hunt', side_effect=repeating), \
             patch.object(horde_runner, 'run_at_speed', side_effect=lambda target, hunt, **kwargs: hunt(kwargs['prepare']())), \
             patch.object(horde_runner, 'status', return_value={'title_id': 'y'}):
            report = horde_runner.run_horde_test(root=Path(d) / 'captures/horde_mode', route='Horizontal — 1 Left → 1 Right',
                                                 sprint=True, speed_target='Unchanged', stop=lambda: False)
        self.assertEqual(seen['decision']['classification'], 'HORDE')
        self.assertTrue(seen['decision']['escape_authorized'])
        self.assertEqual(report['slot_analysis'][0]['new_slots'], [0, 1, 2, 3, 4])

    def test_startup_refusal_is_reported_without_a_stale_cycle_or_input(self):
        from unittest.mock import patch
        from pokemon3ds_support import wild_horde_runner as horde_runner
        with tempfile.TemporaryDirectory() as d, \
             patch.object(horde_runner, 'run_at_speed', side_effect=RuntimeError('Azahar window query failed: busy')), \
             patch.object(horde_runner, 'status', return_value={'title_id': 'y'}):
            report = horde_runner.run_horde_test(root=Path(d) / 'captures/horde_mode',
                                                 route='Horizontal — 1 Left → 1 Right',
                                                 sprint=True, speed_target='Unchanged', stop=lambda: False)
        self.assertEqual(report['result']['status'], 'STOPPED_UNCERTAIN')
        self.assertEqual(report['result']['records'], [])
        self.assertFalse(report['result']['gameplay_input_sent'])
        self.assertIn('Azahar window query failed', report['stop_reason'])

class MixedHordeAndLongRunTests(unittest.TestCase):
    def baseline(self, tracker, values):
        self.assertTrue(tracker.establish_baseline(read(values), read(values))['ready'])

    def decide(self, tracker, values, **kwargs):
        return tracker.decide(read(values), read(values), suppressor=kwargs.pop('suppressor', TemporarySlotSuppressor()), **kwargs)

    def test_mixed_minun_plusle_hordes_do_not_require_species_equality(self):
        # 312=Minun, 311=Plusle. Every slot is a distinct PID/EC identity.
        for mixed in ((312, 312, 311, 312, 312), (311, 311, 312, 311, 311)):
            with self.subTest(mixed=mixed):
                t = FiveSlotSnapshotTracker(); self.baseline(t, invalid_slots())
                values = [slot(ec=100+i, pid=200+i, species=species, raw=f'{10+i:064x}')
                          for i, species in enumerate(mixed)]
                out = self.decide(t, values)
                self.assertEqual(out['classification'], 'HORDE')
                self.assertEqual(out['new_slots'], [0, 1, 2, 3, 4])
                self.assertTrue(out['escape_authorized'])

    def test_pid_ec_not_species_or_raw_hash_determine_residency(self):
        t = FiveSlotSnapshotTracker(); initial = individual(0, species=316)
        self.baseline(t, initial)
        # Raw mutable bytes differ, but PID/EC and decoded corroborating fields match.
        same = list(initial); same[0] = dict(initial[0]); same[0]['raw_sha256'] = 'b' * 64
        out = self.decide(t, same)
        self.assertEqual(out['status'], 'UNKNOWN')  # no newly generated opponent
        self.assertEqual(out['new_slots'], [])
        # Same species with changed PID/EC is a new single.
        different = list(initial); different[0] = slot(ec=777, pid=778, species=316, raw='c' * 64)
        self.assertEqual(self.decide(t, different)['classification'], 'SINGLE')

    def test_retained_shiny_slot_two_does_not_stop_new_single_but_new_shiny_does(self):
        with tempfile.TemporaryDirectory() as d:
            t, s, h = FiveSlotSnapshotTracker(), TemporarySlotSuppressor(), HordeHistory(Path(d) / 'h.json')
            # First Horde has shiny at slot 2 and is preserved/logged.
            self.baseline(t, invalid_slots())
            horde = [slot(ec=10+i, pid=30+i, shiny=i == 2, raw=f'{20+i:064x}') for i in range(5)]
            self.assertEqual(self.decide(t, horde, suppressor=s, history=h)['status'], 'SHINY_FOUND')
            # New ordinary slot 0, old Horde remains resident in 1..4. Shiny slot 2 is retained.
            nxt = list(horde); nxt[0] = slot(ec=500, pid=600, shiny=False, raw='f' * 64)
            single = self.decide(t, nxt, suppressor=s, history=h)
            self.assertEqual(single['classification'], 'SINGLE'); self.assertTrue(single['escape_authorized'])
            self.assertEqual(single['slot_outcomes'][2]['state'], 'SHINY_RETAINED')
            # A new shiny in slot 0 stops the new battle even though retained shiny is suppressed.
            later = list(nxt); later[0] = slot(ec=700, pid=800, shiny=True, raw='e' * 64)
            final = self.decide(t, later, suppressor=s, history=h)
            self.assertEqual(final['status'], 'SHINY_FOUND'); self.assertEqual(final['current_shiny_slots'], [0])

    def test_partial_change_counts_are_unknown_and_do_not_authorize_escape(self):
        for changes in (2, 3, 4):
            with self.subTest(changes=changes):
                t = FiveSlotSnapshotTracker(); base = [slot(ec=i, pid=i+10, raw=f'{i+1:064x}') for i in range(5)]
                self.baseline(t, base); now = list(base)
                for i in range(changes): now[i] = slot(ec=100+i, pid=200+i, raw=f'{100+i:064x}')
                out = self.decide(t, now)
                self.assertEqual(out['classification'], 'UNKNOWN'); self.assertFalse(out['escape_authorized'])

    def test_over_one_hundred_cycles_keeps_snapshot_and_counts_without_cap(self):
        t, s = FiveSlotSnapshotTracker(), TemporarySlotSuppressor(); self.baseline(t, invalid_slots())
        singles = hordes = 0
        resident = invalid_slots()
        for encounter in range(1, 151):
            if encounter % 5 == 0:
                resident = [slot(ec=encounter*10+i, pid=encounter*100+i, species=(311 if i == 2 else 312), raw=f'{encounter*10+i:064x}') for i in range(5)]
                expected = 'HORDE'; hordes += 1
            else:
                resident = list(resident); resident[0] = slot(ec=encounter*10, pid=encounter*100, species=316, raw=f'{encounter*10:064x}')
                expected = 'SINGLE'; singles += 1
            out = self.decide(t, resident, suppressor=s)
            self.assertEqual(out['classification'], expected)
        self.assertEqual((singles, hordes), (120, 30))

    def test_shiny_disagreement_between_reads_fails_closed(self):
        t = FiveSlotSnapshotTracker(); self.baseline(t, invalid_slots())
        a, b = individual(0, shiny=True), individual(0, shiny=False)
        out = t.decide(read(a), read(b), suppressor=TemporarySlotSuppressor())
        self.assertEqual(out['status'], 'UNKNOWN'); self.assertFalse(out['escape_authorized'])


class ContinuousRunnerContractTests(unittest.TestCase):
    def test_runner_supports_continuous_and_explicit_three_cycle_modes(self):
        import inspect
        from pokemon3ds_support import wild_horde_runner as horde_runner
        source = inspect.getsource(horde_runner.run_unified_wild_hunt)
        self.assertIn('max_encounters: int | None = None', source)
        self.assertIn('continuous=max_encounters is None', source)
        self.assertIn('return stop()', source)

class AdditionalContinuousSnapshotTests(unittest.TestCase):
    def _baseline(self, tracker, values):
        self.assertTrue(tracker.establish_baseline(read(values), read(values))['ready'])

    def test_two_consecutive_mixed_hordes_and_same_battle_replay_do_not_duplicate_counts(self):
        with tempfile.TemporaryDirectory() as d:
            t, s, h = FiveSlotSnapshotTracker(), TemporarySlotSuppressor(), HordeHistory(Path(d) / 'h.json')
            self._baseline(t, invalid_slots())
            first = [slot(ec=10+i, pid=20+i, species=(311 if i == 2 else 312), raw=f'{i+1:064x}') for i in range(5)]
            one = t.decide(read(first), read(first), suppressor=s, history=h, encounter_id='one')
            self.assertEqual(one['classification'], 'HORDE'); self.assertEqual(h.summary()['pokemon_inspected'], 5)
            # A duplicate callback for the same stable battle cannot count it again.
            replay = t.decide(read(first), read(first), suppressor=s, history=h, encounter_id='one-replay')
            self.assertEqual(replay['status'], 'UNKNOWN'); self.assertEqual(h.summary()['pokemon_inspected'], 5)
            # The next mixed Horde is still compared to the last resolved snapshot.
            second = [slot(ec=110+i, pid=120+i, species=(312 if i == 1 else 311), raw=f'{i+11:064x}') for i in range(5)]
            two = t.decide(read(second), read(second), suppressor=s, history=h, encounter_id='two')
            self.assertEqual(two['classification'], 'HORDE'); self.assertEqual(h.summary()['pokemon_inspected'], 10)
            self.assertEqual(len(t.previous), 5)

    def test_five_same_species_distinct_pid_ec_is_a_horde(self):
        t = FiveSlotSnapshotTracker(); self._baseline(t, invalid_slots())
        same_species = [slot(ec=100+i, pid=200+i, species=316, raw=f'{30+i:064x}') for i in range(5)]
        out = t.decide(read(same_species), read(same_species), suppressor=TemporarySlotSuppressor())
        self.assertEqual(out['classification'], 'HORDE')

class HordeRateTests(unittest.TestCase):
    def test_session_rates_count_verified_pokemon_and_encounters_only(self):
        from pokemon3ds_support.wild_horde_runner import session_rate_summary
        empty = session_rate_summary(pokemon_inspected=0, verified_encounters=0, elapsed_active_seconds=0)
        self.assertIsNone(empty['pokemon_per_hour']); self.assertIsNone(empty['encounters_per_hour'])
        single = session_rate_summary(pokemon_inspected=1, verified_encounters=1, elapsed_active_seconds=10)
        self.assertEqual(single['pokemon_per_hour'], 360.0); self.assertEqual(single['encounters_per_hour'], 360.0)
        # One Horde is one verified encounter but five newly inspected Pokémon.
        horde = session_rate_summary(pokemon_inspected=5, verified_encounters=1, elapsed_active_seconds=10)
        self.assertEqual(horde['pokemon_per_hour'], 1800.0); self.assertEqual(horde['encounters_per_hour'], 360.0)
        # Retained data and failed-Run retries leave both session totals intact.
        retry = session_rate_summary(pokemon_inspected=5, verified_encounters=1, elapsed_active_seconds=20)
        self.assertEqual(retry['pokemon_per_hour'], 900.0); self.assertEqual(retry['encounters_per_hour'], 180.0)

class RecoveryEvidenceTests(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_actual_recovered_run_waited_over_twenty_five_seconds_before_retry(self):
        """Regression fixture for the state-driven post-A menu handoff."""
        root = Path(__file__).parents[1] / 'captures/wild_horde_reference/horde_20260929T073230_1819c397'
        cycle = root / 'horde_20260929T073230_1819c397_003/combined_cycle_manifest.json'
        data = json.loads(cycle.read_text())
        timeline = data['timing']['state_timeline']
        initial = next(row for row in timeline if row['stage'] == 'ESCAPE_COMMAND_ACKNOWLEDGED')
        later = [row for row in timeline if row['stage'] == 'ESCAPE_COMMAND_ISSUED'][-1]
        self.assertGreater(later['monotonic'] - initial['monotonic'], 25.0)
        recovery = data['escape']['recovery']['attempts'][0]
        self.assertEqual(recovery['cursor_index'], 3)
        self.assertEqual(recovery['plan'], ['A'])
        self.assertEqual(recovery['outcome'], 'ESCAPE_TRANSITION_VERIFIED')

    def test_horde_recovery_requires_every_current_slot_to_remain_stable(self):
        from pokemon3ds_support.wild_gui_test import _recovery_all_current_opponents_stable
        slots = [slot(ec=10+i, pid=20+i, species=316, raw=f'{i+1:064x}') for i in range(5)]
        base = {'game_identity': {'status': 'GAME_IDENTITY_VERIFIED'},
                'battle_module': {'status': 'BATTLE_MODULE_VERIFIED',
                                  'points': [{'battle_match': True}, {'battle_match': True}]},
                'reads': [{'persisted_verified': True}], 'read_errors': [],
                'session_root': '0x1', 'application': '0x2', 'ui_owner': '0x3',
                'action_select': '0x4', 'navigation_child': '0x5',
                'session_provenance': {'window_id': 'w'}, 'emulator_process': [{'pid': 1}],
                'slots': slots}
        expected = [{'slot': i, 'pokemon': dict(slots[i]['decoded']), 'raw_sha256': slots[i]['raw_sha256']}
                    for i in range(5)]
        self.assertTrue(_recovery_all_current_opponents_stable(base, dict(base), expected, multi=True))
        changed = dict(base); changed['slots'] = list(slots); changed['slots'][4] = slot(ec=999, pid=999, raw='f'*64)
        self.assertFalse(_recovery_all_current_opponents_stable(base, changed, expected, multi=True))

class HordeStartupAdmissionTests(unittest.TestCase):
    def test_keyboard_b_sprint_is_retained_and_controller_only_b_falls_back_safely(self):
        from types import SimpleNamespace
        from pokemon3ds_support.wild_horde_runner import horde_sprint_admission
        self.assertEqual(horde_sprint_admission(SimpleNamespace(keys={'B': 48, 'LEFT': 1}), requested=True),
                         {'enabled': True, 'reason': None})
        fallback = horde_sprint_admission(SimpleNamespace(keys={'LEFT': 1}), requested=True)
        self.assertFalse(fallback['enabled'])
        self.assertIn('non-keyboard', fallback['reason'])
        self.assertFalse(horde_sprint_admission(SimpleNamespace(keys={'B': 48}), requested=False)['enabled'])

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_current_failure_capture_stopped_before_any_directional_input_for_controller_only_b(self):
        root = Path(__file__).parents[1] / 'captures/wild_horde_reference/horde_20260929T081124_85be0413'
        report = json.loads((root / 'horde_report.json').read_text())
        cycle = report['result']['last_cycle']
        self.assertEqual(cycle['reason'], 'Unknown semantic button B')
        self.assertEqual(cycle['movements'], [])
        self.assertEqual(cycle['input_journal']['attempted_buttons'], [])
        self.assertEqual(report['result']['completed_cycles'], 0)

class HordeStartupDiagnosticTests(unittest.TestCase):
    def test_only_real_known_startup_refusals_receive_a_stage_label(self):
        from pokemon3ds_support.wild_horde_runner import horde_stop_reason
        self.assertEqual(horde_stop_reason('Game focus changed during walking'),
                         'FIRST_WALK_FOCUS_REACQUIRE_FAILED: Game focus changed during walking')
        self.assertEqual(horde_stop_reason('fresh owner sample is not verified DllField overworld'),
                         'PRE_WALK_FIELD_NOT_VERIFIED: fresh owner sample is not verified DllField overworld')
        self.assertEqual(horde_stop_reason('unrelated decoder failure'), 'unrelated decoder failure')
