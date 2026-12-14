import unittest
from types import SimpleNamespace

from pokemon3ds_support.active_battler import CANDIDATE, UNKNOWN, VERIFIED, bind_command_menu_name


def party(*items):
    return [{'slot': index + 1, 'status': 'decoded_candidate', 'core_stable': True,
             'nickname': nickname, 'pokemon': {'species': species, 'pid': pid, 'ec': ec}}
            for index, (nickname, species, pid, ec) in enumerate(items)]


class ActiveBattlerTests(unittest.TestCase):
    def setUp(self):
        self.menu = SimpleNamespace(menu_active=True)
        self.sub = SimpleNamespace(state='CANDIDATE', candidate_names=('Quilladin', 'Quilladin'),
                                   evidence={'stable': True})
        self.encounter = {'species': 676, 'pid': 1, 'ec': 2}

    def test_unique_name_stays_candidate_until_profile_mapping_is_validated(self):
        result = bind_command_menu_name(self.menu, self.sub,
                                        party(('Quilladin', 651, 10, 20)), self.encounter)
        self.assertEqual(result.state, CANDIDATE)
        self.assertEqual((result.party_slot, result.species, result.pid, result.ec), (1, 651, 10, 20))
        self.assertFalse(result.valid_for_encounter(self.encounter))

    def test_profile_validated_unique_name_binds_encounter(self):
        result = bind_command_menu_name(self.menu, self.sub,
                                        party(('Quilladin', 651, 10, 20)), self.encounter,
                                        command_name_mapping_verified=True)
        self.assertEqual(result.state, VERIFIED)
        self.assertTrue(result.valid_for_encounter(dict(self.encounter)))
        self.assertFalse(result.valid_for_encounter({'species': 1, 'pid': 1, 'ec': 2}))

    def test_duplicate_nickname_fails_closed(self):
        result = bind_command_menu_name(self.menu, self.sub,
                                        party(('Quilladin', 651, 10, 20), ('Quilladin', 1, 30, 40)))
        self.assertEqual(result.state, UNKNOWN)
        self.assertIn('multiple', result.reason)

    def test_stale_or_opponent_name_fails_closed(self):
        stale = SimpleNamespace(state='CANDIDATE', candidate_names=('Furfrou', 'Furfrou'),
                                evidence={'stable': False})
        result = bind_command_menu_name(self.menu, stale, party(('Quilladin', 651, 10, 20)))
        self.assertEqual(result.state, UNKNOWN)
        opponent = SimpleNamespace(state='CANDIDATE', candidate_names=('Abra', 'Abra'),
                                   evidence={'stable': True})
        result = bind_command_menu_name(self.menu, opponent, party(('Quilladin', 651, 10, 20)))
        self.assertEqual(result.state, UNKNOWN)

    def test_mismatched_parallel_records_fail_closed(self):
        mismatch = SimpleNamespace(state='CANDIDATE', candidate_names=('Quilladin', 'Abra'),
                                   evidence={'stable': True})
        self.assertEqual(bind_command_menu_name(self.menu, mismatch,
                         party(('Quilladin', 651, 10, 20))).state, UNKNOWN)


if __name__ == '__main__':
    unittest.main()

class ActiveBattlerRefreshTests(unittest.TestCase):
    def test_failed_throw_menu_return_refreshes_same_bound_active_identity(self):
        menu = SimpleNamespace(menu_active=True)
        sub = SimpleNamespace(state='CANDIDATE', candidate_names=('Bulbasaur', 'Bulbasaur'),
                              evidence={'stable': True})
        encounter = {'species': 63, 'pid': 0x1111, 'ec': 0x2222}
        result = bind_command_menu_name(
            menu, sub, party(('Quilladin', 651, 10, 20), ('Bulbasaur', 1, 30, 40)),
            encounter, command_name_mapping_verified=True)
        self.assertEqual(result.state, VERIFIED)
        self.assertEqual(result.party_slot, 2)
        self.assertTrue(result.valid_for_encounter(encounter))

    def test_unknown_refresh_cannot_retain_a_previous_identity(self):
        menu = SimpleNamespace(menu_active=True)
        stale = SimpleNamespace(state='CANDIDATE', candidate_names=('Abra', 'Abra'),
                                evidence={'stable': False})
        result = bind_command_menu_name(menu, stale, party(('Bulbasaur', 1, 30, 40)),
                                        {'species': 63, 'pid': 1, 'ec': 2},
                                        command_name_mapping_verified=True)
        self.assertEqual(result.state, UNKNOWN)
        self.assertFalse(result.valid_for_encounter({'species': 63, 'pid': 1, 'ec': 2}))
