import unittest

from pokemon3ds_support.breeding_rng_controller import BreedingController, BreedingRunState


class BreedingRngControllerTests(unittest.TestCase):
    def setUp(self):
        self.c = BreedingController()
        self.ctx = {k: True for k in ("profile_verified", "parents_verified", "trainer_verified",
                                      "modifiers_verified", "position_verified")}

    def test_recoverable_miss_returns_to_walking(self):
        self.assertEqual(self.c.startup(self.ctx), BreedingRunState.CHECK_EGG_READY)
        self.assertEqual(self.c.check_egg_ready({"egg_ready": 1}), BreedingRunState.RETURN_TO_ATTENDANT)
        self.assertEqual(self.c.predict_current({"shiny": False, "seed_display": "A"}), BreedingRunState.PREPARE_REJECTION_DIALOGUE)
        self.assertEqual(self.c.rejection_dialogue({"verified": True, "state": "REJECTION_FINAL_DIALOGUE"}), BreedingRunState.SEARCH_SHINY_RNG_TARGET)
        self.assertEqual(self.c.target_selected({"attainable": True, "seed_display": "B"}), BreedingRunState.TRACK_MAIN_MT)
        self.assertEqual(self.c.trigger_result({"seed_verified": True, "target_hit": False, "signed_error": -1}), BreedingRunState.VERIFY_NEXT_EGG_SEED)
        self.assertEqual(self.c.next_seed({"shiny": False, "seed_display": "C"}), BreedingRunState.WALK_UNTIL_EGG_READY)
        self.assertEqual(self.c.run.eggs_generated, 1)
        self.assertEqual(self.c.run.targets_missed, 1)

    def test_unknown_never_rejects(self):
        self.assertEqual(self.c.startup(self.ctx), BreedingRunState.CHECK_EGG_READY)
        self.assertEqual(self.c.predict_current({"shiny": None}), BreedingRunState.ERROR_OR_UNCERTAIN)

    def test_collected_egg_must_match(self):
        expected = {"species": 1, "pid": 2, "ec": 3, "nature": "Relaxed", "ivs": [1,2,3,4,5,6], "shiny": True}
        self.assertEqual(self.c.collected(dict(expected), expected), BreedingRunState.SHINY_SUCCESS)
        c = BreedingController()
        bad = dict(expected, pid=4)
        self.assertEqual(c.collected(bad, expected), BreedingRunState.ERROR_OR_UNCERTAIN)


if __name__ == "__main__":
    unittest.main()
