import unittest

from pokemon3ds_support.autocatch_profiles import (capability_for,
                                                    require_manual_test_profile,
                                                    require_ready_profile)


class AutoCatchProfileTests(unittest.TestCase):
    def test_y15_is_the_only_currently_enabled_profile(self):
        capability = require_ready_profile({"profile": "XY_Y_1.5"})
        self.assertTrue(capability.ready)
        self.assertEqual(capability.state, "READY")

    def test_x15_is_a_ready_profile_with_runtime_preflight(self):
        capability = capability_for("XY_X_1.5")
        self.assertTrue(capability.ready)
        self.assertEqual(capability.state, "READY")
        self.assertEqual(require_ready_profile({"profile": "XY_X_1.5"}).state,
                         "READY")
        # The old helper remains a compatibility alias for saved callers.
        self.assertEqual(require_manual_test_profile({"profile": "XY_X_1.5"}).state,
                         "READY")

    def test_unknown_profiles_are_unsupported(self):
        capability = capability_for("ORAS_OR_1.4")
        self.assertEqual(capability.state, "UNSUPPORTED")
        with self.assertRaisesRegex(RuntimeError, "AUTO_CATCH_PROFILE_UNSUPPORTED"):
            require_ready_profile({"profile": "ORAS_OR_1.4"})


if __name__ == "__main__":
    unittest.main()
