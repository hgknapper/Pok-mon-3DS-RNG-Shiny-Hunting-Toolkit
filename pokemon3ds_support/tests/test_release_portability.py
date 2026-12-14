"""Release-only packaging checks, no emulator and no private fixtures."""
import hashlib
import json
from pathlib import Path
import unittest
from pokemon3ds_support.wild_module_state import _source_hash, _reference_matches, BATTLE_FILE, FIELD_FILE, BATTLE_POINTS
from pokemon3ds_support.wild_species import species_name

class ReleasePortabilityTests(unittest.TestCase):
    def test_all_dynamic_fingerprints_are_bounded_sha256(self):
        for module in (BATTLE_FILE,FIELD_FILE):
            for point in BATTLE_POINTS:
                value=_source_hash(module,point)
                self.assertEqual(len(value),64)
                self.assertEqual(len(bytes.fromhex(value)),32)
    def test_digest_match_preserves_exact_byte_identity_and_length(self):
        raw=b'synthetic-span!!'
        self.assertEqual(len(raw),16)
        digest=hashlib.sha256(raw).hexdigest()
        self.assertTrue(_reference_matches(raw,digest))
        self.assertFalse(_reference_matches(b'X'+raw[1:],digest))
        self.assertFalse(_reference_matches(raw[:-1],digest))
        self.assertTrue(_reference_matches(raw,raw))
    def test_species_data_ships_with_package(self):
        self.assertEqual(species_name(1),'Bulbasaur')
        self.assertEqual(species_name(656),'Froakie')
    def test_profiles_and_notice_files_ship(self):
        root=Path(__file__).resolve().parents[2]
        for name in ('XY_X_1.5','XY_Y_1.5','ORAS_AS_UPDATE_7280','ORAS_OR_UPDATE_7280'):
            data=json.loads((root/'pokemon3ds_support/profiles'/f'{name}.json').read_text())
            self.assertEqual(data['id'],name)
        self.assertTrue((root/'licenses/3DSRNGTool-MIT.txt').is_file())
