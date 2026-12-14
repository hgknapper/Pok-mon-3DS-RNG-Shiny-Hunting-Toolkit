import unittest

from pokemon3ds_support.wild_species import species_name


class WildSpeciesNameTests(unittest.TestCase):
    def test_gen6_names_use_national_dex_ids(self):
        self.assertEqual(species_name(316), 'Gulpin')
        self.assertEqual(species_name(656), 'Froakie')
        self.assertEqual(species_name(721), 'Volcanion')

    def test_unknown_species_has_safe_fallback(self):
        self.assertEqual(species_name(9999), 'Unknown species (#9999)')
        self.assertEqual(species_name('not-a-species'), 'Unknown species')
