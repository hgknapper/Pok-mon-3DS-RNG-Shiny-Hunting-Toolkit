import json
import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.breeding_calibration import (
    CalibrationDataset, CalibrationError, decode_storage_snapshots,
    derive_parent_modifiers, find_new_egg,
)


ROOT = Path(__file__).resolve().parents[1]


class BreedingCalibrationTests(unittest.TestCase):
    def _records(self, folder):
        base = ROOT / 'captures' / folder
        report = json.loads((base / 'report.json').read_text())
        return report, decode_storage_snapshots((base / 'party.bin').read_bytes(),
                                                 (base / 'pc.bin').read_bytes())

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_two_egg_fixture_identifies_new_party_egg(self):
        first_report, first = self._records('xy_breeding_egg_content_20261013T211500Z')
        second_report, second = self._records('xy_breeding_second_egg_content_20261013T212500Z')
        # The first egg moved to PC slot 180; the second is the new party egg.
        egg = find_new_egg(first, second)
        self.assertEqual((egg.storage, egg.slot, egg.species), ('party', 5, 1))
        self.assertNotEqual(egg.pid, first_report['egg_candidates'][0]['record']['decoded']['pid'])

    def test_duplicate_or_missing_new_egg_fails_closed(self):
        with self.assertRaises(CalibrationError):
            find_new_egg([], [])

    def test_modifiers_derive_from_languages_and_items(self):
        mods = derive_parent_modifiers(
            {'language_id': 8, 'held_item_id': 280},
            {'language_id': 2, 'held_item_id': 0},
            shiny_charm=True, shiny_charm_source='validated bag item 632')
        self.assertTrue(mods.masuda)
        self.assertTrue(mods.shiny_charm)
        self.assertTrue(mods.destiny_knot)
        self.assertFalse(mods.everstone)

    def test_bounded_dataset(self):
        with tempfile.TemporaryDirectory() as temp:
            dataset = CalibrationDataset(Path(temp) / 'fixtures.jsonl', max_eggs=2)
            self.assertEqual(dataset.append({'child': {'pid': 1}}), 0)
            self.assertEqual(dataset.append({'child': {'pid': 2}}), 1)
            with self.assertRaises(CalibrationError):
                dataset.append({'child': {'pid': 3}})


if __name__ == '__main__':
    unittest.main()
