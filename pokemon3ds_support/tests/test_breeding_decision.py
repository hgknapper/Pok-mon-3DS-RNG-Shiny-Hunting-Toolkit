import unittest
from pokemon3ds_support.breeding_decision import evaluate_waiting_egg


def prediction(**extra):
    value = {'shiny': False, 'nature': 'Timid', 'ivs': [31, 20, 20, 31, 10, 15]}
    value.update(extra)
    return value

CONTEXT = {'trainer_verified': True, 'modifiers_verified': True,
           'seed_stable': True, 'egg_ready': True, 'branch_supported': True}


class BreedingDecisionTests(unittest.TestCase):
    def test_keep(self):
        self.assertEqual(evaluate_waiting_egg(prediction(shiny=True), context=CONTEXT).decision, 'KEEP')

    def test_reject_non_shiny(self):
        self.assertEqual(evaluate_waiting_egg(prediction(), context=CONTEXT).decision, 'REJECT')

    def test_unknown_missing_shiny(self):
        self.assertEqual(evaluate_waiting_egg(prediction(shiny=None), context=CONTEXT).decision, 'UNKNOWN')

    def test_either_iv_filter_may_pass(self):
        result = evaluate_waiting_egg(prediction(shiny=True), context=CONTEXT, minimum_total_ivs=100,
                                      minimum_ivs={'HP': 31, 'Attack': 31, 'Defense': 31,
                                                   'SpAttack': 31, 'SpDefense': 31, 'Speed': 31})
        self.assertEqual(result.decision, 'KEEP')

    def test_other_filters_still_required(self):
        result = evaluate_waiting_egg(prediction(shiny=True), context=CONTEXT, nature='Modest', minimum_total_ivs=0)
        self.assertEqual(result.decision, 'REJECT')

    def test_incomplete_context_is_unknown(self):
        result = evaluate_waiting_egg(prediction(shiny=True), context={
            'trainer_verified': True, 'modifiers_verified': False,
            'seed_stable': True, 'egg_ready': True, 'branch_supported': True})
        self.assertEqual(result.decision, 'UNKNOWN')

    def test_absent_context_is_unknown(self):
        self.assertEqual(evaluate_waiting_egg(prediction(shiny=False)).decision, 'UNKNOWN')

    def test_invalid_iv_value_is_unknown(self):
        self.assertEqual(evaluate_waiting_egg(prediction(shiny=True, ivs=[31, 31, 31, 31, 31, 32]),
                                              context=CONTEXT).decision, 'UNKNOWN')


if __name__ == '__main__':
    unittest.main()
