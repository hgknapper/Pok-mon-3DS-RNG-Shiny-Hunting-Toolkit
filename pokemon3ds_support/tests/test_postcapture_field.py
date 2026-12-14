import unittest
from pokemon3ds_support.postcapture_field import (verify_two_positive_field,
    transfer_message_action_needed, automatic_transfer_transition_allowed)

def positive(n):
    return {'sample_monotonic':n,'game_identity':{'status':'GAME_IDENTITY_VERIFIED'},
            'battle_module':{'points':[{'field_match':True},{'field_match':True}]},
            'reads':[{'name':'root_global','persisted_verified':True}],
            'session_provenance':{},'emulator_process':True,
            'session_root':'0x0','application':'0x0','ui_owner':'0x0',
            'action_select':'0x0','navigation_child':'0x0','cursor_valid':False}

class FieldGateTests(unittest.TestCase):
 def test_two_positive_samples_complete(self):
  samples=iter([positive(1),positive(2)])
  result=verify_two_positive_field(lambda:next(samples),sleep=lambda _:None)
  self.assertEqual(result['state'],'FIELD_RETURN_VERIFIED')
 def test_one_positive_does_not_complete(self):
  samples=iter([positive(1)] + [{'sample_monotonic':2}]*2)
  result=verify_two_positive_field(lambda:next(samples,{'sample_monotonic':3}),timeout=.01,sleep=lambda _:None)
  self.assertNotEqual(result['state'],'FIELD_RETURN_VERIFIED')

 def test_missing_fresh_marker_is_not_a_second_positive(self):
  cached=positive(1)
  samples=iter([cached, dict(cached), dict(cached)])
  result=verify_two_positive_field(lambda:next(samples, dict(cached)),timeout=.01,sleep=lambda _:None)
  self.assertNotEqual(result['state'],'FIELD_RETURN_VERIFIED')

 def test_stop_during_field_wait_is_fail_closed(self):
  result=verify_two_positive_field(lambda:positive(1),stop=lambda:True,sleep=lambda _:None)
  self.assertEqual(result['state'],'STOPPED')

 def test_transfer_a_needed_before_field(self):
  self.assertTrue(transfer_message_action_needed({'sample_monotonic':1}))

 def test_transfer_a_skipped_when_field_already_present(self):
  self.assertFalse(transfer_message_action_needed(positive(1)))

 def test_transfer_a_is_never_duplicated(self):
  self.assertFalse(transfer_message_action_needed({'sample_monotonic':1}, already_sent=True))
 def test_automatic_transition_requires_first_a(self):
  self.assertTrue(automatic_transfer_transition_allowed('POST_NICKNAME_TRANSITION', first_a_sent=True))
  self.assertTrue(automatic_transfer_transition_allowed('FIELD_PENDING', first_a_sent=True))
  self.assertFalse(automatic_transfer_transition_allowed('POST_NICKNAME_TRANSITION', first_a_sent=False))
 def test_automatic_transition_stop_wins(self):
  self.assertFalse(automatic_transfer_transition_allowed('POST_NICKNAME_TRANSITION', first_a_sent=True, stop_requested=True))

if __name__=='__main__': unittest.main()
