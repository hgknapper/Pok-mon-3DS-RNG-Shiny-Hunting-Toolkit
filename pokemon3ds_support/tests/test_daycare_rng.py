import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.daycare_rng import (
    ACCEPT_CONTEXT, REJECT_CONTEXT, DaycareCalibrationKey,
    DaycareCalibrationSample, DaycareCalibrationStore,
    DaycareMappingUnavailable, attainable_advance, require_seed_mapper,
    find_adjacent_seed_candidates, seed_from_main_mt_outputs,
    search_future_egg_targets,
)
from pokemon3ds_support.rng import MT19937


class DaycareRNGTests(unittest.TestCase):
    def _states(self):
        a = MT19937.seeded(0x12345678).to_bytes()
        b = MT19937.from_bytes(a)
        b.next(); b.next()
        return a, b.to_bytes()

    def test_accept_and_reject_are_separate_contexts(self):
        self.assertNotEqual(DaycareCalibrationKey(trigger_context=ACCEPT_CONTEXT).digest,
                            DaycareCalibrationKey(trigger_context=REJECT_CONTEXT).digest)

    def test_store_round_trip_verifies_full_state_hashes(self):
        pre, post = self._states()
        key = DaycareCalibrationKey(trigger_context=ACCEPT_CONTEXT)
        row = DaycareCalibrationSample(
            key=key, session_id="s1", pre_mt=pre, post_mt=post,
            pre_seed="AA", post_seed="BB", generated_seed="BB",
            trigger_reference="FIRST_YES_NO", input_timestamp=1.0,
            generated_timestamp=2.0, exact_generation_advance=2,
            valid=True, evidence={"operator_stage": "accepted"})
        with tempfile.TemporaryDirectory() as td:
            store = DaycareCalibrationStore(Path(td))
            path = store.append(row)
            self.assertTrue(path.exists())
            self.assertEqual(len(store.samples(key)), 1)

    def test_invalid_evidence_cannot_train(self):
        pre, post = self._states()
        row = DaycareCalibrationSample(
            key=DaycareCalibrationKey(), session_id="s1", pre_mt=pre, post_mt=post,
            pre_seed="AA", post_seed="BB", generated_seed="BB",
            trigger_reference="FIRST_YES_NO", input_timestamp=1.0,
            generated_timestamp=2.0, valid=False)
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(Exception):
                DaycareCalibrationStore(td).append(row)

    def test_target_execution_fails_without_mapper(self):
        with self.assertRaises(DaycareMappingUnavailable):
            require_seed_mapper(None)

    def test_parity_check_is_explicit(self):
        self.assertTrue(attainable_advance(10, 14, parity=0))
        self.assertFalse(attainable_advance(10, 13, parity=0))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_sample03_seed_is_adjacent_main_mt_pair(self):
        root = (Path(__file__).resolve().parents[1] / 'captures' /
                'xy_daycare_rng_calibration_reject_20261026T063150' /
                'rejection_sample_03')
        state = (root / 'pre_trigger_mt.bin').read_bytes()
        seed = bytes.fromhex('8fafc1253f418b43')
        self.assertEqual(find_adjacent_seed_candidates(state, seed, limit=191), [178])
        self.assertEqual(seed_from_main_mt_outputs(state, 178), seed)

    def test_future_search_returns_candidate_without_claiming_execution(self):
        state = MT19937.seeded(0xA5A5A5A5).to_bytes()
        found = search_future_egg_targets(
            state, [1, 31, 20, 1, 11, 19], [31] * 6,
            max_advance=20, tsv=1344, tid=10000, sid=29471,
            predicate=lambda result: result["nature"] == result["nature"],
        )
        self.assertIsNotNone(found)
        self.assertEqual(found["target_advance"], 0)
        self.assertEqual(found["attainability"], "PREDICTED_ONLY")
        self.assertEqual(len(found["seed_bytes_hex"]), 16)

    def test_future_search_honours_parity(self):
        state = MT19937.seeded(0xB6B6B6B6).to_bytes()
        found = search_future_egg_targets(
            state, [1, 31, 20, 1, 11, 19], [31] * 6,
            max_advance=20, parity=1, tsv=1344, tid=10000, sid=29471,
            predicate=lambda result: True,
        )
        self.assertIsNotNone(found)
        self.assertEqual(found["target_advance"] % 2, 1)


if __name__ == '__main__':
    unittest.main()
