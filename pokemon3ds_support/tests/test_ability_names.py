import unittest
from pokemon3ds_support.ability_names import ability_name, _NAMES

class AbilityNamesTests(unittest.TestCase):
 def test_known_gen6_ids(self):
  for number,name in ((1,'Stench'),(2,'Drizzle'),(29,'Clear Body'),(33,'Swift Swim'),(191,'Delta Stream')):
   self.assertEqual(ability_name(number),name)
 def test_unknown_does_not_guess_species_ability(self):
  for value in (None,True,'29',0,192,999):
   self.assertIn('Unknown ability',ability_name(value))
 def test_complete_generation_six_table(self):
  self.assertEqual(set(_NAMES),{str(i) for i in range(1,192)})
