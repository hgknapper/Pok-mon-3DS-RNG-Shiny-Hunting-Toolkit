import unittest
import json
import copy
from pathlib import Path

from pokemon3ds_support.wild_lifecycle import (
    INSPECTING,
    NON_SHINY,
    OVERWORLD,
    SHINY,
    UNKNOWN,
    WALKING,
    ESCAPING,
    ModuleGatedWildLifecycle,
    ModuleGatedWildEncounterStateMachine,
)
from pokemon3ds_support.wild_module_state import (
    BATTLE_MODULE_UNLOADED_OR_REPLACED,
    BATTLE_MODULE_VERIFIED,
    GAME_IDENTITY_VERIFIED,
)
from pokemon3ds_support.research.v36_live_recheck import EXPECTED_CATERPIE, build_run_preconditions
from pokemon3ds_support.wild_supervised_escape import SupervisedEscapeGate, FIGHT


def process_row(pid=1, tick=2, digest='process'):
    return {'pid': pid, 'start_ticks': tick, 'cmdline_sha256': digest,
            'exe_path': '/usr/bin/azahar', 'exe_device': 1, 'exe_inode': 2}


def slot(index, *, ec=1, pid=2, raw='a' * 64, shiny=False, valid=True):
    if not valid:
        return {'slot': index, 'raw_sha256': raw, 'decoded': {'error': 'invalid sanity/checksum'}}
    return {'slot': index, 'raw_sha256': raw,
            'decoded': {'species': 10, 'ec': ec, 'pid': pid, 'checksum_valid': True, 'shiny': shiny}}


def sample(*, module, slots, app=0, ui=0, action=0, child=0, window='1'):
    return {
        'game_identity': {'status': GAME_IDENTITY_VERIFIED},
        'battle_module': {'status': module},
        'application': hex(app), 'ui_owner': hex(ui), 'action_select': hex(action),
        'navigation_child': hex(child), 'slots': slots,
        'active_windows': [{'id': window}],
    }


class ModuleGatedLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.overworld = sample(module=BATTLE_MODULE_UNLOADED_OR_REPLACED,
                                slots=[slot(0, valid=False)] + [slot(i, raw=str(i) * 64, valid=False) for i in range(1, 5)])
        self.battle = sample(module=BATTLE_MODULE_VERIFIED,
                             slots=[slot(0, ec=0xBA05DBC1, pid=0xE1B56A2B, raw='b' * 64)] +
                                   [slot(i, raw=str(i) * 64, valid=False) for i in range(1, 5)],
                             app=0x083E60B8, ui=0x08515904, action=0x0856BD5C, child=0x08571088)
        self.observer = ModuleGatedWildLifecycle(self.overworld, self.battle)

    def test_overworld_resident_data_is_never_current_enemy(self):
        result = self.observer.assess(self.overworld)
        self.assertEqual(result.state, OVERWORLD)
        self.assertEqual(result.current_enemy, 'NOT_CURRENT')
        self.assertFalse(result.run_eligible)

    def test_transition_matched_nonshiny_needs_count_or_supervision(self):
        result = self.observer.assess(self.battle)
        self.assertEqual(result.state, INSPECTING)
        self.assertEqual(result.freshness, 'TRANSITION_MATCHED')
        self.assertFalse(result.run_eligible)
        result = self.observer.assess(self.battle, supervised_single=True, supervised_menu_ready=True)
        self.assertEqual(result.state, NON_SHINY)
        self.assertTrue(result.run_eligible)
        self.assertTrue(result.supervised_only)

    def test_shiny_stops_even_when_slots_are_not_proven_empty(self):
        shiny = dict(self.battle)
        shiny['slots'] = [slot(0, ec=3, pid=4, raw='c' * 64, shiny=True)] + shiny['slots'][1:]
        # Update both observed transition and current sample; it is still a fresh transition.
        result = ModuleGatedWildLifecycle(self.overworld, shiny).assess(shiny, supervised_single=True,
                                                                         supervised_menu_ready=True)
        self.assertEqual(result.state, SHINY)
        self.assertFalse(result.run_eligible)

    def test_missing_or_malformed_shiny_value_never_becomes_nonshiny(self):
        for value in (None, 'false', 0):
            suspect = dict(self.battle)
            suspect['slots'] = [slot(0, raw='d' * 64, shiny=value)] + suspect['slots'][1:]
            result = ModuleGatedWildLifecycle(self.overworld, suspect).assess(
                suspect, supervised_single=True, supervised_menu_ready=True)
            self.assertEqual(result.state, UNKNOWN)
            self.assertFalse(result.run_eligible)

    def test_additional_valid_slot_vetoes_single_and_additional_shiny_preserves(self):
        extra = dict(self.battle)
        extra['slots'] = extra['slots'][:]
        extra['slots'][2] = slot(2, ec=22, pid=33, raw='e' * 64, shiny=False)
        result = ModuleGatedWildLifecycle(self.overworld, extra).assess(
            extra, supervised_single=True, supervised_menu_ready=True)
        self.assertEqual(result.state, INSPECTING)
        self.assertFalse(result.run_eligible)
        extra_shiny = dict(extra)
        extra_shiny['slots'] = extra['slots'][:]
        extra_shiny['slots'][2] = slot(2, ec=22, pid=33, raw='f' * 64, shiny=True)
        result = ModuleGatedWildLifecycle(self.overworld, extra_shiny).assess(
            extra_shiny, supervised_single=True, supervised_menu_ready=True)
        self.assertEqual(result.state, SHINY)
        self.assertFalse(result.run_eligible)

    def test_unresolved_slots_are_not_described_as_empty_without_supervision(self):
        result = self.observer.assess(self.battle)
        self.assertEqual(result.state, INSPECTING)
        self.assertIn('occupancy is unresolved', result.reason)

    def test_replacement_or_session_mismatch_fails_closed(self):
        changed = dict(self.battle)
        changed['active_windows'] = [{'id': 'different'}]
        result = self.observer.assess(changed, supervised_single=True, supervised_menu_ready=True)
        self.assertEqual(result.state, INSPECTING)
        self.assertFalse(result.run_eligible)
        invalid = dict(self.battle)
        invalid['game_identity'] = {'status': 'GAME_IDENTITY_INVALID'}
        self.assertEqual(self.observer.assess(invalid).state, UNKNOWN)

    def test_state_machine_requires_grass_and_run_cursor_then_field_return(self):
        released = []
        machine = ModuleGatedWildEncounterStateMachine(self.observer, release=lambda: released.append(True))
        self.assertEqual(machine.inspect(self.overworld, grass_verified=False).state, UNKNOWN)
        self.assertTrue(released)
        self.assertEqual(machine.inspect(self.overworld, grass_verified=True).state, OVERWORLD)
        self.assertEqual(machine.walking_started(), WALKING)
        battle = machine.inspect(self.battle, supervised_single=True, supervised_menu_ready=True)
        self.assertEqual(battle.state, NON_SHINY)
        self.assertEqual(machine.begin_escape(cursor_index=1, menu_active=True), UNKNOWN)
        self.assertEqual(machine.inspect(self.battle, supervised_single=True, supervised_menu_ready=True).state, NON_SHINY)
        self.assertEqual(machine.begin_escape(cursor_index=3, menu_active=True), ESCAPING)
        self.assertEqual(machine.escape_returned(self.overworld, grass_verified=False), UNKNOWN)

    def test_replays_v35_field_to_battle_fixture_when_available(self):
        root = Path(__file__).resolve().parents[1] / 'captures' / 'v34' / '20260926T060443_317031'
        if not root.exists():
            self.skipTest('V35 live fixture unavailable')
        overworld = json.loads((root / 'PHASE_C_OVERWORLD_BASELINE' / 'manifest.json').read_text())['samples'][-1]
        battle = json.loads((root / 'PHASE_C_FINAL_RECHECK' / 'manifest.json').read_text())['samples'][0]
        result = ModuleGatedWildLifecycle(overworld, battle).assess(
            battle, supervised_single=True, supervised_menu_ready=True)
        self.assertEqual(result.state, NON_SHINY)
        self.assertTrue(result.run_eligible)
        self.assertTrue(result.supervised_only)

    def test_recheck_prerequisites_reject_stale_or_changed_evidence(self):
        core = slot(0, ec=EXPECTED_CATERPIE['ec'], pid=EXPECTED_CATERPIE['pid'],
                    raw=EXPECTED_CATERPIE['raw_sha256'], shiny=False)
        base = sample(module=BATTLE_MODULE_VERIFIED, slots=[core] + self.battle['slots'][1:],
                      app=0x083E60B8, ui=0x08515904, action=0x0856BD5C, child=0x08571088)
        base['session_root'] = '0x81fb1f8'
        for row in (base,):
            row.update(cursor_valid=True, navigation_index=0, navigation_previous=0,
                       started=10.0, ended=10.2,
                       session_provenance={'window_id': '1', 'caption': 'Azahar 2126.1.1 | Pokémon Y',
                                           'resource_class': 'org.azahar_emu.Azahar', 'active': True},
                       read_errors=[])
        expected = {'chain': {key: base[key] for key in ('session_root', 'application', 'ui_owner', 'action_select', 'navigation_child')},
                    'slot0': EXPECTED_CATERPIE, 'provenance': {'window_id': '1'}}
        process = (process_row(10, 20, 'x'),)
        good = build_run_preconditions(expected=expected, first=base, second=dict(base), failures=[],
                                       process_before=process, process_after=process,
                                       ordinary_single_reviewed=True, menu_visible_reviewed=True)
        self.assertTrue(all(good.values()))
        for mutator in (
            lambda first, second, failures, before, after: failures.append('broken.bin'),
            lambda first, second, failures, before, after: first.update(application='0x1'),
            lambda first, second, failures, before, after: first['slots'][0]['decoded'].update(pid=0x1234),
            lambda first, second, failures, before, after: first.update(session_provenance={'window_id': 'other'}),
            lambda first, second, failures, before, after: first['read_errors'].append({'error': 'read failure'}),
            lambda first, second, failures, before, after: second.update(ended=30.0),
        ):
            first, second, failures = copy.deepcopy(base), copy.deepcopy(base), []
            first['read_errors'] = []; second['read_errors'] = []
            mutator(first, second, failures, process, process)
            rejected = build_run_preconditions(expected=expected, first=first, second=second, failures=failures,
                                                process_before=process, process_after=process,
                                                ordinary_single_reviewed=True, menu_visible_reviewed=True)
            self.assertFalse(all(rejected.values()))
        restarted = build_run_preconditions(expected=expected, first=copy.deepcopy(base), second=copy.deepcopy(base), failures=[],
                                            process_before=process,
                                            process_after=(process_row(10, 21, 'x'),),
                                            ordinary_single_reviewed=True, menu_visible_reviewed=True)
        self.assertFalse(restarted['current_session_provenance_valid'])

    def test_battle_type_review_cannot_imply_menu_review(self):
        core = slot(0, ec=EXPECTED_CATERPIE['ec'], pid=EXPECTED_CATERPIE['pid'],
                    raw=EXPECTED_CATERPIE['raw_sha256'], shiny=False)
        live = sample(module=BATTLE_MODULE_VERIFIED, slots=[core] + self.battle['slots'][1:],
                      app=0x083E60B8, ui=0x08515904, action=0x0856BD5C, child=0x08571088)
        live['session_root'] = '0x81fb1f8'
        for row in (live,):
            row.update(cursor_valid=True, navigation_index=0, navigation_previous=0, started=1.0, ended=1.2,
                       session_provenance={'window_id': '1', 'caption': 'Azahar 2126.1.1 | Pokémon Y',
                                           'resource_class': 'org.azahar_emu.Azahar', 'active': True}, read_errors=[])
        expected = {'chain': {key: live[key] for key in ('session_root', 'application', 'ui_owner', 'action_select', 'navigation_child')},
                    'slot0': EXPECTED_CATERPIE, 'provenance': {'window_id': '1'}}
        checks = build_run_preconditions(expected=expected, first=live, second=dict(live), failures=[],
                                         process_before=(process_row(1, 1, 'x'),),
                                         process_after=(process_row(1, 1, 'x'),),
                                         ordinary_single_reviewed=True, menu_visible_reviewed=False)
        self.assertFalse(checks['active_command_menu_supervised_reviewed'])

    def test_individual_escape_pulse_requires_exact_current_identity_and_cursor(self):
        current = sample(module=BATTLE_MODULE_VERIFIED,
                         slots=[slot(0, ec=EXPECTED_CATERPIE['ec'], pid=EXPECTED_CATERPIE['pid'],
                                     raw=EXPECTED_CATERPIE['raw_sha256'], shiny=False)] + self.battle['slots'][1:],
                         app=0x083E60B8, ui=0x08515904, action=0x0856BD5C, child=0x08571088)
        current.update(cursor_valid=True, navigation_index=FIGHT, read_errors=[])
        current.update(session_root='0x81fb1f8', persisted_verified=True,
                       session_provenance={'window_id': '1', 'caption': 'Azahar 2126.1.1 | Pokémon Y',
                                           'resource_class': 'org.azahar_emu.Azahar', 'active': True},
                       emulator_process=[process_row(1, 2, 'process')])
        expected_chain = {key: current[key] for key in ('session_root', 'application', 'ui_owner', 'action_select', 'navigation_child')}
        preflight = {'run_eligible': True, 'run_preconditions': {'a': True, 'b': True},
                     'expected_v35': {'slot0': EXPECTED_CATERPIE, 'chain': expected_chain,
                                      'provenance': {'window_id': '1'}},
                     'emulator_process_after': current['emulator_process'],
                     'review_binding': {'ordinary_single': True, 'menu_visible': True}}
        gate = SupervisedEscapeGate(preflight)
        recorder = {'status': 'RECORDING', 'samples': 1, 'errors': [], 'file_failures': [],
                    'last_success_time': __import__('time').time()}
        self.assertTrue(gate.admit(current, copy.deepcopy(current), FIGHT, recorder=recorder).allowed)
        changed = copy.deepcopy(current); changed['slots'][0]['decoded']['pid'] = 9
        self.assertFalse(gate.admit(changed, changed, FIGHT, recorder=recorder).allowed)
        wrong = copy.deepcopy(current); wrong['navigation_index'] = 1
        self.assertFalse(gate.admit(wrong, wrong, FIGHT, recorder=recorder).allowed)
        ambiguous = copy.deepcopy(current); ambiguous['slots'][0]['decoded']['shiny'] = None
        self.assertFalse(gate.admit(ambiguous, ambiguous, FIGHT, recorder=recorder).allowed)

    def test_gate_rejects_v37_1_pointer_window_and_extra_slot_regressions(self):
        current = sample(module=BATTLE_MODULE_VERIFIED,
                         slots=[slot(0, ec=EXPECTED_CATERPIE['ec'], pid=EXPECTED_CATERPIE['pid'],
                                     raw=EXPECTED_CATERPIE['raw_sha256'], shiny=False)] + self.battle['slots'][1:],
                         app=0x083E60B8, ui=0x08515904, action=0x0856BD5C, child=0x08571088)
        current.update(session_root='0x81fb1f8', cursor_valid=True, navigation_index=FIGHT,
                       read_errors=[], persisted_verified=True,
                       session_provenance={'window_id': '1', 'caption': 'Azahar 2126.1.1 | Pokémon Y',
                                           'resource_class': 'org.azahar_emu.Azahar', 'active': True},
                       emulator_process=[process_row(1, 2, 'process')])
        expected_chain = {key: current[key] for key in ('session_root', 'application', 'ui_owner', 'action_select', 'navigation_child')}
        preflight = {'run_eligible': True, 'run_preconditions': {'all': True},
                     'expected_v35': {'slot0': EXPECTED_CATERPIE, 'chain': expected_chain,
                                      'provenance': {'window_id': '1'}},
                     'emulator_process_after': current['emulator_process'],
                     'review_binding': {'ordinary_single': True, 'menu_visible': True}}
        recorder = {'status': 'RECORDING', 'samples': 2, 'errors': [], 'file_failures': [],
                    'last_success_time': __import__('time').time()}
        gate = SupervisedEscapeGate(preflight)
        mutations = (
            lambda row: row.update(application='0x083e60bc'),
            lambda row: row['session_provenance'].update(window_id='other'),
            lambda row: row['slots'].__setitem__(3, slot(3, ec=21, pid=22, raw='3' * 64, shiny=True)),
            lambda row: row.update(action_select='0x0856bd60'),
        )
        for mutate in mutations:
            changed = copy.deepcopy(current); mutate(changed)
            self.assertFalse(gate.admit(changed, changed, FIGHT, recorder=recorder).allowed)

    def test_exact_v377_current_identity_admits_without_v35_match(self):
        root = Path(__file__).resolve().parents[1] / 'captures/gui_wild_test/proposal/20260926T180935_108558'
        if not root.exists():
            self.skipTest('V37.7 live proposal unavailable')
        report = json.loads((root / 'v36_live_recheck.json').read_text())
        manifest = json.loads((root / 'LIVE_BATTLE_RECHECK/manifest.json').read_text())
        first, second = manifest['samples']
        preflight = copy.deepcopy(report)
        preflight.update({
            'current_encounter_identity': report['observed']['slot0'],
            'current_chain': report['observed']['chain'],
            'current_provenance': report['observed']['provenance'],
            'current_encounter_identity_stable': True,
            'current_encounter_ready': True,
            'run_eligible': True,
            'review_binding': {'ordinary_single': True, 'menu_visible': True,
                               'screenshot': report.get('screenshot'),
                               'identity': report['observed']['slot0']},
        })
        first['emulator_process'] = report['emulator_process_after']
        second['emulator_process'] = report['emulator_process_after']
        first['persisted_verified'] = True
        second['persisted_verified'] = True
        gate = SupervisedEscapeGate(preflight)
        recorder = {'status': 'RECORDING', 'samples': 2, 'errors': [], 'file_failures': [],
                    'last_success_time': __import__('time').time()}
        self.assertTrue(gate.admit(first, second, FIGHT, recorder=recorder).allowed)
