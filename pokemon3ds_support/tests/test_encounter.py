from pokemon3ds_support.tests.synthetic_pk6 import record, party
import unittest
from pathlib import Path
from pokemon3ds_support.encounter import party_slots

class PartyTests(unittest.TestCase):
    def test_synthetic_empty_party(self):
        p=Path(__file__).parents[1]/'captures/20260916T225551.609896Z/00000_requested_08CE1CE8.bin'
        self.assertEqual([x['status'] for x in party_slots(party(),{})],['empty']*6)
    def test_published_misaligned_offset_rejected(self):
        p=Path(__file__).parents[1]/'captures/20260916T225418.671583Z/00000_requested_08CE1CF8.bin'
        self.assertEqual([x['status'] for x in party_slots(bytes(484*6),{})],['invalid']*6)
    def test_truncated_party_rejected(self):
        with self.assertRaises(ValueError):party_slots(bytes(100),{})

class StablePartyTests(unittest.TestCase):
    def setUp(self):
        self.raw=party(record())
        self.trainer={'tid':12345,'sid':20255}
    def test_synthetic_stable_froakie(self):
        from pokemon3ds_support.encounter import stable_party_slots
        slots=stable_party_slots(self.raw,self.raw,self.trainer)
        self.assertTrue(slots[0]['core_stable'])
        self.assertEqual(slots[0]['pokemon']['species'],656)
    def test_changed_core_is_never_an_ordinary_pokemon(self):
        from pokemon3ds_support.encounter import stable_party_slots
        changed=bytearray(self.raw);changed[0]^=1
        slots=stable_party_slots(changed,self.raw,self.trainer)
        self.assertEqual(slots[0]['status'],'unstable')
        self.assertNotIn('pokemon',slots[0])
    def test_short_confirmation_rejected(self):
        from pokemon3ds_support.encounter import stable_party_slots
        with self.assertRaises(ValueError):stable_party_slots(self.raw,self.raw[:-1],self.trainer)

    def test_capture_confirms_and_records_post_generation_rng(self):
        import tempfile,json
        from unittest.mock import Mock,patch
        from pokemon3ds_support.encounter import capture_event
        root=Path(__file__).parents[1]/'captures/20260921T073404.878995Z'
        states={'mt':bytes(2500),'tiny':bytes(16)}
        g=Mock();g.read.side_effect=[self.raw,self.raw]
        with tempfile.TemporaryDirectory() as tmp,patch('pokemon3ds_support.encounter.validate_executable'),patch('pokemon3ds_support.encounter.sample',side_effect=lambda g,k:(123,states[k],True)):
            result=capture_event(g,Path(tmp),self.trainer,1,0)
            row=json.loads((Path(tmp)/'encounter_samples.jsonl').read_text())
            self.assertTrue(result['pokemon_candidates'][0]['core_stable'])
            self.assertIn('party_confirmation',row)
            self.assertEqual(set(row['post_generation_rng']),{'mt','tiny'})
            self.assertFalse(result['left_sent'])
    def test_failed_confirmation_aborts_without_input(self):
        import tempfile
        from unittest.mock import Mock,patch
        from pokemon3ds_support.encounter import capture_event
        g=Mock();g.read.side_effect=[self.raw,OSError('GDB lost')]
        with tempfile.TemporaryDirectory() as tmp,patch('pokemon3ds_support.encounter.validate_executable'),patch('pokemon3ds_support.encounter.sample',return_value=(123,b'captured',True)),patch('pokemon3ds_support.encounter.subprocess.run') as inputs:
            with self.assertRaisesRegex(OSError,'GDB lost'):capture_event(g,Path(tmp),self.trainer,1,0)
            inputs.assert_not_called()
