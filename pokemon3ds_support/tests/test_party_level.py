import struct
import unittest

from pokemon3ds_support.party_level import (
    PartyLevelSnapshot, active_level_increased, active_level_message_matches, experience_for_level,
    level_from_experience, read_party_level,
)


class Identity:
    species = 651
    pid = 0x12345678
    ec = 0xAABBCCDD
    nickname = "Quilladin"


class PartyLevelTests(unittest.TestCase):
    def test_growth_thresholds_round_trip(self):
        for rate in range(6):
            for level in (1, 2, 15, 16, 36, 50, 68, 98, 100):
                exp = experience_for_level(level, rate)
                self.assertEqual(level_from_experience(exp, rate), level)

    def test_active_level_requires_exact_identity_and_increase(self):
        base = PartyLevelSnapshot(651, 0x12345678, 0xAABBCCDD, 2978, 16, 3)
        raised = PartyLevelSnapshot(651, 0x12345678, 0xAABBCCDD, 3375, 17, 3)
        unchanged = PartyLevelSnapshot(651, 0x12345678, 0xAABBCCDD, 3000, 16, 3)
        wrong = PartyLevelSnapshot(1, 0x12345678, 0xAABBCCDD, 3375, 17, 3)
        self.assertTrue(active_level_increased(base, raised, Identity()))
        self.assertFalse(active_level_increased(base, unchanged, Identity()))
        self.assertFalse(active_level_increased(base, wrong, Identity()))

    def test_active_level_message_requires_active_name_and_exact_next_level(self):
        baseline = PartyLevelSnapshot(651, 0x12345678, 0xAABBCCDD, 2978, 16, 3)
        self.assertTrue(active_level_message_matches(baseline, Identity(), ("17", "Quilladin")))
        self.assertFalse(active_level_message_matches(baseline, Identity(), ("16", "Quilladin")))
        self.assertFalse(active_level_message_matches(baseline, Identity(), ("17", "Bulbasaur")))
        self.assertFalse(active_level_message_matches(baseline, Identity(), ("17", "Quilladin", "stale")))

    def test_pk6_reader_rejects_invalid_core(self):
        with self.assertRaises(ValueError):
            read_party_level(bytes(232))


if __name__ == '__main__':
    unittest.main()
