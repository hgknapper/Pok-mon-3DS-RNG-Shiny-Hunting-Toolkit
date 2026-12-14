"""Wild V37.29 experimental fast-walk identity contract (no emulator input)."""
import unittest
from unittest import mock

from pokemon3ds_support.wild_gui_test import _WildFastWalkingIdentity


class WildFastWalkIdentityTests(unittest.TestCase):
    def setUp(self):
        self.mode = {'name': 'OVERWORLD_LIGHTWEIGHT'}
        self.initial = {
            'profile': 'XY_Y_1.5', 'game': 'Y', 'title_id': '0004000000055E00',
            'live_identity_verified': True, 'live_window': {'id': 'w1'},
            'update_evidence': {'contents': [{'sha256': 'verified-build'}]},
            'trainer': {'tid': 1, 'sid': 2},
        }

    def test_full_identity_at_preparation_and_battle_fast_walk_checks_live_title(self):
        identity = _WildFastWalkingIdentity(self.mode, enabled=True)
        with (mock.patch('pokemon3ds_support.wild_gui_test.status', return_value=self.initial) as full,
              mock.patch('pokemon3ds_support.wild_gui_test.live_window_identity', return_value={
                  'title_id': self.initial['title_id'], 'game': 'Y',
                  'window': {'id': 'w1', 'active': True}, 'source': 'fresh window',
              }) as live):
            self.assertEqual(identity()['update_evidence'], self.initial['update_evidence'])
            self.assertEqual(full.call_count, 1)
            self.mode['name'] = 'FAST_WALK'
            for _ in range(3):
                data = identity()
                self.assertEqual(data['identity_source'], 'fresh window')
                self.assertEqual(data['live_window']['id'], 'w1')
                self.assertIsNot(data['update_evidence'], None)
            self.assertEqual(full.call_count, 1, 'installed content must not be rehashed on each pulse')
            self.assertEqual(live.call_count, 3, 'live window must still be checked on every pulse')
            self.mode['name'] = 'BATTLE_MENU_PROBE'
            identity()
            self.assertEqual(full.call_count, 2, 'battle probes require full normal identity')

    def test_changed_live_title_fails_closed_without_refreshing_stale_baseline(self):
        identity = _WildFastWalkingIdentity(self.mode, enabled=True)
        with (mock.patch('pokemon3ds_support.wild_gui_test.status', return_value=self.initial) as full,
              mock.patch('pokemon3ds_support.wild_gui_test.live_window_identity', return_value={
                  'title_id': '0004000000055D00', 'game': 'X', 'window': {'id': 'w2'},
                  'source': 'fresh window',
              })):
            identity()
            self.mode['name'] = 'FAST_WALK'
            with self.assertRaisesRegex(RuntimeError, 'title changed'):
                identity()
            self.assertEqual(full.call_count, 1)

    def test_unverified_initial_identity_cannot_enable_fast_cache(self):
        identity = _WildFastWalkingIdentity(self.mode, enabled=True)
        invalid = dict(self.initial, live_identity_verified=False)
        with (mock.patch('pokemon3ds_support.wild_gui_test.status', return_value=invalid) as full,
              mock.patch('pokemon3ds_support.wild_gui_test.live_window_identity') as live):
            identity()
            self.mode['name'] = 'FAST_WALK'
            identity()
            self.assertEqual(full.call_count, 2)
            live.assert_not_called()

    def test_normal_speed_never_uses_fast_cache(self):
        identity = _WildFastWalkingIdentity(self.mode, enabled=False)
        with (mock.patch('pokemon3ds_support.wild_gui_test.status', return_value=self.initial) as full,
              mock.patch('pokemon3ds_support.wild_gui_test.live_window_identity') as live):
            identity()
            self.mode['name'] = 'FAST_WALK'
            identity()
            self.assertEqual(full.call_count, 2)
            live.assert_not_called()

    def test_each_cached_result_is_a_new_mapping_and_live_errors_fail_closed(self):
        identity = _WildFastWalkingIdentity(self.mode, enabled=True)
        with (mock.patch('pokemon3ds_support.wild_gui_test.status', return_value=self.initial),
              mock.patch('pokemon3ds_support.wild_gui_test.live_window_identity', side_effect=[
                  {'title_id': self.initial['title_id'], 'game': 'Y',
                   'window': {'id': 'w1'}, 'source': 'fresh'},
                  RuntimeError('no unique current game window'),
              ])):
            identity()
            self.mode['name'] = 'FAST_WALK'
            first = identity()
            first['_wild_observation_label'] = 'MUTATED'
            with self.assertRaisesRegex(RuntimeError, 'no unique current'):
                identity()
            self.assertNotIn('_wild_observation_label', self.initial)


if __name__ == '__main__':
    unittest.main()
