import unittest
from pokemon3ds_support.navigation import classify_navigation as c,NavigationOutcome as N
class NavigationTests(unittest.TestCase):
    def test_turn_is_not_movement_or_failed_trigger(self):
        self.assertEqual(c(before_tile=(1,2),after_tile=(1,2),before_facing='UP',after_facing='LEFT'),N.TURN_ONLY)
    def test_one_tile(self):self.assertEqual(c(before_tile=(1,2),after_tile=(0,2)),N.MOVED_ONE_TILE)
    def test_event(self):self.assertEqual(c(event_started=True),N.EVENT_TRIGGERED)
    def test_no_movement_is_not_automatically_blocked(self):
        self.assertEqual(c(before_tile=(1,2),after_tile=(1,2)),N.UNKNOWN)
        self.assertEqual(c(before_tile=(1,2),after_tile=(1,2),blocked_observed=True),N.BLOCKED)
    def test_missing_position_is_unknown(self):self.assertEqual(c(before_facing='UP',after_facing='LEFT'),N.UNKNOWN)
