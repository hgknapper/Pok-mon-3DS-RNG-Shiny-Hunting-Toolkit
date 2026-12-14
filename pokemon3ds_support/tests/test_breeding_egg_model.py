import unittest

from pokemon3ds_support.research.xy_breeding_egg_model import (
    NATURES, normalize_pk6_ivs, stored_seed_frame, next_frame,
)


class EggModelTests(unittest.TestCase):
    def test_nature_catalog_matches_gen6_order(self):
        self.assertEqual(NATURES[10], "Timid")
        self.assertEqual(NATURES[19], "Rash")
        self.assertEqual(NATURES[22], "Sassy")

    def test_pk6_order_is_normalized_for_egg6(self):
        decoded = {"HP": 1, "Attack": 2, "Defense": 3,
                   "Speed": 6, "SpAttack": 4, "SpDefense": 5}
        self.assertEqual(normalize_pk6_ivs(decoded), (1, 2, 3, 4, 5, 6))

    def test_daycare_seed_is_frame_minus_one_descriptor(self):
        f = stored_seed_frame(bytes.fromhex("8b0babc7aa82a682"))
        self.assertEqual(f.key_words, (0xC7AB0B8B, 0x82A682AA))
        self.assertEqual(f.frame, -1)

    def test_next_frame_must_be_explicit(self):
        f = next_frame((1, 2))
        self.assertEqual(f.frame, 0)
        self.assertEqual(f.seed_source, "derived_next_key")


if __name__ == '__main__':
    unittest.main()
