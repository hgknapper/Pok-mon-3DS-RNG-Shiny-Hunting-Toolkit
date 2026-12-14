import unittest

from pokemon3ds_support.research.xy_breeding_egg_rng_compare import predict_waiting_egg
from pokemon3ds_support.gen6_shiny import gen6_shiny_values


MALE_IVS = (1, 31, 20, 1, 11, 19)  # Ivysaur, HP/Atk/Def/SpA/SpD/Spe
FEMALE_IVS = (31, 31, 31, 31, 31, 31)  # Ditto

FIXTURES = (
    ("BC81E9B6AA8882F2", "Rash", (1,31,31,1,11,8), 0xFE40CE0D, 0x423D6F05),
    ("BA7A2F9CFC00CA17", "Sassy", (17,31,20,1,31,19), 0x5F4B13D1, 0xC682A409),
    ("F89C5485C78E0950", "Hasty", (31,31,20,31,31,1), 0x125BF6FD, 0x5ABCF70D),
    ("555A0AEDB253122B", "Lax", (1,31,24,1,11,31), 0x0EE61D85, 0x49637477),
    ("EF55F8920E3307AC", "Timid", (31,31,31,9,31,19), 0xF71F9160, 0x7E1B9AEE),
)

LATEST_PID_ATTEMPTS = tuple(int(x, 16) for x in (
    "A2060BED", "E6A9BFA2", "4B008DB6", "9FF7A992",
    "075F37CB", "A3933367", "91852641", "7E1B9AEE"))
TID, SID = 10000, 29471


class EggFixtureTests(unittest.TestCase):
    def test_five_live_eggs_match_exactly(self):
        for seed, nature, ivs, ec, pid in FIXTURES:
            with self.subTest(seed=seed):
                result = predict_waiting_egg(seed, MALE_IVS, FEMALE_IVS)
                self.assertEqual(result['nature'], nature)
                self.assertEqual(tuple(result['ivs']), ivs)
                self.assertEqual(result['ec'], ec)
                self.assertIn(pid, result['pid_attempts'])
                self.assertEqual(result['frame'], -1)

    def test_latest_pid_attempt_sequence(self):
        result = predict_waiting_egg(FIXTURES[-1][0], MALE_IVS, FEMALE_IVS)
        self.assertEqual(tuple(result['pid_attempts']), LATEST_PID_ATTEMPTS)

    def test_early_shiny_stops_at_first_attempt(self):
        first = LATEST_PID_ATTEMPTS[0]
        pid_xor = (first >> 16) ^ (first & 0xffff)
        result = predict_waiting_egg(FIXTURES[-1][0], MALE_IVS, FEMALE_IVS,
                                     tid=TID, sid=TID ^ pid_xor)
        self.assertTrue(result['shiny'])
        self.assertEqual(result['pid_attempt_count'], 1)
        self.assertEqual(result['pid'], first)

    def test_no_shiny_is_explicit_false(self):
        result = predict_waiting_egg(FIXTURES[-1][0], MALE_IVS, FEMALE_IVS,
                                     tid=TID, sid=SID)
        self.assertFalse(result['shiny'])
        self.assertEqual(result['pid_attempt_count'], 8)

    def test_final_attempt_shiny(self):
        last = LATEST_PID_ATTEMPTS[-1]
        pid_xor = (last >> 16) ^ (last & 0xffff)
        result = predict_waiting_egg(FIXTURES[-1][0], MALE_IVS, FEMALE_IVS,
                                     tid=TID, sid=TID ^ pid_xor)
        self.assertTrue(result['shiny'])
        self.assertEqual(result['pid_attempt_count'], 8)

    def test_shiny_boundaries_use_full_xor(self):
        for raw, expected in ((0, True), (15, True), (16, False), (31, False)):
            pid = ((TID ^ SID) ^ raw) & 0xFFFF
            self.assertEqual(bool(gen6_shiny_values(pid, TID, SID)['shiny']), expected)

    def test_psv_near_match_is_not_shiny(self):
        tsv = (TID ^ SID) >> 4
        for delta in (1, 15):
            pid = ((tsv ^ delta) << 4) & 0xFFFF
            self.assertFalse(gen6_shiny_values(pid, TID, SID)['shiny'])

    def test_tsv_without_trainer_ids_is_rejected(self):
        with self.assertRaises(ValueError):
            predict_waiting_egg(FIXTURES[-1][0], MALE_IVS, FEMALE_IVS, tsv=0)


if __name__ == '__main__':
    unittest.main()
