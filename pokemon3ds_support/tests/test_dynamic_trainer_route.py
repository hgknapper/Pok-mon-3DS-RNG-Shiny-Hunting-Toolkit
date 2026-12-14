import json
import unittest
from pathlib import Path

from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.xy_rng_target import XYStarterEncounter
from pokemon3ds_support.starter_model import StarterFilter, starter_candidate_from_outputs, MTSnapshot, search_starter_targets
from pokemon3ds_support.rng import MT19937


class DynamicTrainerRouteTests(unittest.TestCase):
    def setUp(self):
        self.profile = load_profile('XY_X_1.5')
        self.identity = {'game': 'X', 'version': '1.5', 'profile': 'XY_X_1.5'}

    def make_trainer(self, name, tid, sid, digest='save'):
        return {'name': name, 'tid': tid, 'sid': sid, 'sha256': digest}

    def test_route_key_is_shared_by_different_trainers(self):
        a = XYStarterEncounter(self.identity, self.profile,
                                self.make_trainer('Tests', 12345, 20255, 'old'),
                                'Froakie', 100, lambda *args: None)
        b = XYStarterEncounter(self.identity, self.profile,
                                self.make_trainer('NewName', 59654, 63795, 'new'),
                                'Froakie', 100, lambda *args: None)
        self.assertEqual(a.key, b.key)
        context = json.loads(a.key.context)
        self.assertNotIn('save_sha256', context)
        self.assertNotIn('tid', context)
        self.assertNotIn('sid', context)
        self.assertNotIn('species', context)

    def test_all_xy_starters_share_the_same_generation_calibration_context(self):
        keys=[]
        for species in ('Chespin','Fennekin','Froakie'):
            encounter=XYStarterEncounter(self.identity, self.profile,
                self.make_trainer('Trainer', 1, 2), species, 100, lambda *args: None)
            keys.append(encounter.key)
        self.assertEqual(keys[0], keys[1]);self.assertEqual(keys[1], keys[2])

    def test_legacy_species_key_is_compatible_for_migration(self):
        from pokemon3ds_support.auto_rng import LearnedStore
        current=XYStarterEncounter(self.identity, self.profile,
            self.make_trainer('Trainer', 1, 2), 'Froakie', 100, lambda *args: None).key
        legacy=json.loads(current.context);legacy['species']=656
        saved=dict(current.to_dict(),context=json.dumps(legacy,sort_keys=True,separators=(',',':')))
        self.assertTrue(LearnedStore._compatible_key(saved,current))

    def test_species_remains_part_of_non_starter_context(self):
        from pokemon3ds_support.auto_rng import CalibrationKey,LearnedStore
        gift_a=CalibrationKey('X','1.5','XY_X_1.5','XY_GIFT_V1',
            json.dumps({'trigger':'GIFT_CONFIRM','species':100},sort_keys=True),
            'NORMAL_100','MAIN_MT19937_ROLLING_V1','REF_V2')
        gift_b=CalibrationKey('X','1.5','XY_X_1.5','XY_GIFT_V1',
            json.dumps({'trigger':'GIFT_CONFIRM','species':200},sort_keys=True),
            'NORMAL_100','MAIN_MT19937_ROLLING_V1','REF_V2')
        self.assertFalse(LearnedStore._compatible_key(gift_a.to_dict(),gift_b))

    def test_wrong_revision_remains_rejected(self):
        identity = dict(self.identity, version='1.0', profile='XY_X_1.0')
        with self.assertRaises(Exception):
            XYStarterEncounter(identity, self.profile, self.make_trainer('Other', 1, 2),
                               'Froakie', 100, lambda *args: None)

    def test_current_trainer_ids_drive_shiny_filter(self):
        outputs = [0, 0] + [0] * 8
        candidate_a = starter_candidate_from_outputs(outputs, 0, 0x10, 0, 'Froakie')
        candidate_b = starter_candidate_from_outputs(outputs, 0, 0, 0, 'Froakie')
        self.assertFalse(StarterFilter().matches(candidate_a))
        self.assertTrue(StarterFilter().matches(candidate_b))

    def test_perfect_iv_filter_composes_with_current_trainer_shiny(self):
        outputs = [0, 0] + [0xF8000000] * 3 + [0] * 5
        candidate = starter_candidate_from_outputs(outputs, 0, 0, 0, 'Froakie')
        self.assertTrue(candidate.shiny)
        self.assertGreaterEqual(candidate.perfect_iv_count, 3)
        self.assertTrue(StarterFilter(minimum_perfect_ivs=3).matches(candidate))

    def test_live_snapshot_and_search_use_current_trainer_ids(self):
        state = MT19937.seeded(123).to_bytes()
        snapshot = MTSnapshot('X', '1.5', 'XY_X_1.5', 'new-session', 'NewName',
                              59654, 63795, 0x08C52848, state)
        result = search_starter_targets(snapshot, 0, StarterFilter(shiny=None), 'Froakie')
        self.assertEqual(result.candidate.tid, 59654)
        self.assertEqual(result.candidate.sid, 63795)
        self.assertEqual(result.candidate.shiny_xor,
                         (result.candidate.pid >> 16) ^ (result.candidate.pid & 0xFFFF) ^ 59654 ^ 63795)

    def test_production_route_has_no_save_specific_identity_gate(self):
        runtime_source = (Path(__file__).resolve().parents[1] / 'hunt_runtime.py').read_text()
        self.assertNotIn("('Tests',12345,20255)", runtime_source)
        self.assertNotIn('Route is calibrated for the existing Tests', runtime_source)

    def test_gui_route_message_is_save_agnostic(self):
        gui_source = (Path(__file__).resolve().parents[1] / 'gui.py').read_text()
        self.assertIn('supported Aquacorde starter route/state', gui_source)
        self.assertNotIn('existing Tests pre-starter save', gui_source)

    def test_unknown_navigation_state_remains_fail_closed(self):
        navigation_source = (Path(__file__).resolve().parents[1] / 'bounded_xy.py').read_text()
        self.assertIn("raise ManualMode", navigation_source)


if __name__ == '__main__':
    unittest.main()
