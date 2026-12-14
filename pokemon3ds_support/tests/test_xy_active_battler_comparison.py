import json
import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.research.xy_active_battler_comparison import (
    STAGES, compare_stages, initialize_session,
)


class ActiveBattlerComparisonTests(unittest.TestCase):
    def test_initialize_refuses_existing_session(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'session'
            initialize_session(folder)
            self.assertTrue((folder / 'README.md').exists())
            with self.assertRaises(FileExistsError):
                initialize_session(folder)

    def test_compare_keeps_identity_unresolved_when_name_changes(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / 'session'; initialize_session(folder)
            for stage, name in zip(STAGES, ('Quilladin', 'Bulbasaur')):
                target = folder / stage; target.mkdir()
                report = {
                    'action_select': {'root': '0x1', 'application': '0x2', 'ui_owner': '0x3',
                                      'action_select': '0x4', 'navigation_child': '0x5',
                                      'cursor': 0, 'previous_cursor': 0},
                    'substitution': {'candidate_names': [name, name]},
                    'active_identity_candidate': {'state': 'CANDIDATE', 'nickname': name, 'party_slot': 1 if name == 'Quilladin' else 2},
                    'party': [{'slot': 1, 'species': 651, 'pid': 1, 'ec': 2}],
                }
                (target / 'observation.json').write_text(json.dumps(report))
            result = compare_stages(folder)
            self.assertEqual(result['identity_connection'], 'NO_DIRECT_BATTLE_TO_PK6_POINTER')
            self.assertEqual(result['command_prompt_name_mapping'], 'VERIFIED_SUPERVISED_XY_Y_1_5')
            self.assertIn('substitution.candidate_names', result['changed_fields'])


if __name__ == '__main__':
    unittest.main()
