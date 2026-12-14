import unittest

from pokemon3ds_support.ball_priority import (
    effective_priority, move, normalize_enabled, normalize_order, valid_balls,
)
from pokemon3ds_support.encounter_catching import validate_ball_priority


class BallPriorityTests(unittest.TestCase):
    def test_xy_list_is_complete_and_game_scoped(self):
        self.assertEqual(valid_balls(), (
            'Master Ball', 'Ultra Ball', 'Great Ball', 'Poké Ball', 'Net Ball',
            'Dive Ball', 'Nest Ball', 'Repeat Ball', 'Timer Ball', 'Luxury Ball',
            'Premier Ball', 'Dusk Ball', 'Heal Ball', 'Quick Ball'))

    def test_legacy_order_is_kept_and_missing_balls_append_once(self):
        order=normalize_order('Quick Ball, Ultra Ball, Quick Ball, Poké Ball')
        self.assertEqual(order[:3],('Quick Ball','Ultra Ball','Poké Ball'))
        self.assertEqual(len(order),len(set(order)))
        self.assertEqual(set(order),set(valid_balls()))

    def test_move_is_single_step_and_boundaries_are_stable(self):
        order=('Quick Ball','Ultra Ball','Great Ball')
        self.assertEqual(move(order,'Ultra Ball',-1),('Ultra Ball','Quick Ball','Great Ball'))
        self.assertEqual(move(order,'Quick Ball',-1),order)
        self.assertEqual(move(order,'Great Ball',1),order)

    def test_disable_keeps_order_but_removes_effective_choice(self):
        order=('Quick Ball','Ultra Ball','Great Ball')
        enabled={'Quick Ball':True,'Ultra Ball':False,'Great Ball':True}
        self.assertEqual(effective_priority(order,enabled,allow_master_ball=False),
                         ('Quick Ball','Great Ball'))
        self.assertEqual(order[1],'Ultra Ball')

    def test_master_requires_the_separate_permission(self):
        order=('Master Ball','Quick Ball')
        enabled={'Master Ball':True,'Quick Ball':True}
        self.assertEqual(effective_priority(order,enabled,allow_master_ball=False),('Quick Ball',))
        self.assertEqual(effective_priority(order,enabled,allow_master_ball=True),order)

    def test_old_priority_migrates_as_enabled_and_new_balls_default_off(self):
        order=normalize_order(('Net Ball','Quick Ball'))
        enabled=normalize_enabled({},order,legacy_priority=('Net Ball','Quick Ball'))
        self.assertTrue(enabled['Net Ball'])
        self.assertTrue(enabled['Quick Ball'])
        self.assertFalse(enabled['Ultra Ball'])
        self.assertFalse(enabled['Master Ball'])

    def test_oras_legal_ball_set_excludes_unobtainable_and_later_balls(self):
        order=normalize_order((),game='ORAS')
        self.assertIn('Quick Ball',order)
        self.assertNotIn('Safari Ball',order)
        self.assertNotIn('Dream Ball',order)
        self.assertEqual(validate_ball_priority(('Net Ball','Quick Ball'),game='ORAS'),
                         ('Net Ball','Quick Ball'))
        with self.assertRaises(ValueError):
            validate_ball_priority(('Beast Ball',),game='ORAS')
