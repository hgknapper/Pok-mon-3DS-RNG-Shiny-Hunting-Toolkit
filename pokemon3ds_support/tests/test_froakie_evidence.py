"""Regression against actual PAL X 1.0 generation, not a synthetic PK6."""
import unittest
from pathlib import Path
from pokemon3ds_support.research.analyze_froakie_capture import analyze

class FroakieEvidenceTests(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_live_sample_correlates_and_core_is_stable(self):
        root=Path(__file__).resolve().parents[1]/'captures'
        a=root/'20260921T073404.878995Z';b=root/'20260921T073527.415419Z'
        self.assertEqual((a/'00085_party.bin').read_bytes()[:232],(b/'00000_party.bin').read_bytes()[:232])
        result=analyze([a,b]);p=result['froakie'][0]
        self.assertEqual((p['species'],p['ec'],p['pid']),(656,0xB44ADE67,0x6C0F0FAC))
        self.assertEqual((p['tid'],p['sid'],p['ot_name']),(12345,20255,'Tests'))
        self.assertEqual((p['sanity'],p['checksum'],p['calculated_checksum']),(0,19824,19824))
        self.assertFalse(p['shiny']);self.assertEqual(p['shiny_xor'],7301)
        self.assertEqual(p['nature'],'Bold')
        self.assertEqual(len(p['rng_matches']),1)
        hit=p['rng_matches'][0]
        self.assertEqual(hit['ec_output_index_zero_based'],3415)
        self.assertTrue(hit['ivs_match']);self.assertTrue(hit['nature_match'])

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_two_independent_generations_match_shared_field_model(self):
        from pokemon3ds_support.starter_model import predict_froakie_fields
        root=Path(__file__).resolve().parents[1]/'captures'
        import json
        identities=[]
        for name,advance in [('20260921T073404.878995Z',3415),('20260921T111500.373109Z',55451)]:
            folder=root/name
            observed=json.loads((folder/'froakie_analysis.json').read_text())['froakie'][0]
            predicted=predict_froakie_fields((folder/'00000_mt.bin').read_bytes(),advance,12345,20255)
            for field in ('ec','pid','ivs','nature','shiny_xor','shiny'):self.assertEqual(predicted[field],observed[field])
            identities.append((observed['ec'],observed['pid']))
        self.assertNotEqual(*identities)
