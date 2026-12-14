import unittest
from pokemon3ds_support.autocatch_controller import AutoCatchController,CatchState
class ControllerTests(unittest.TestCase):
 def test_caught_to_field(self):
  calls=[]
  a={'battle_ready':lambda:{'pid':1},'open_bag':lambda:True,'select_ball':lambda:'Poké Ball','throw_ball':lambda i,b:True,'wait_result':lambda i,n:{'status':'CAUGHT'},'post_capture':lambda:'FIELD','field_return':lambda:True}
  r=AutoCatchController(a).execute(); self.assertEqual(r.state,CatchState.COMPLETE)
 def test_breakout_retries(self):
  n=[0]
  def w(i,a): n[0]+=1; return {'status':'BROKE_FREE' if n[0]==1 else 'CAUGHT'}
  a={'battle_ready':lambda:1,'open_bag':lambda:True,'select_ball':lambda:'Poké Ball','throw_ball':lambda i,b:True,'wait_result':w,'recheck_identity':lambda i:True,'post_capture':lambda:'FIELD','field_return':lambda:True}
  r=AutoCatchController(a,max_attempts=2).execute(); self.assertEqual(r.state,CatchState.COMPLETE); self.assertEqual(n[0],2)
 def test_move_learning_handoff_returns_to_postcapture(self):
  calls=[]
  a={'battle_ready':lambda:1,'open_bag':lambda:True,'select_ball':lambda:'Poké Ball',
     'throw_ball':lambda i,b:True,'wait_result':lambda i,n:{'status':'CAUGHT'},
     'post_capture':lambda:'MOVE_LEARNING',
     'move_learning':lambda:calls.append('handled') or {'state':'NICKNAME_PROMPT'},
     'nickname_initialize':lambda:{'state':'YES'},
     'nickname_confirm_no':lambda:{'state':'FIELD_PENDING'},
     'field_return':lambda:True}
  r=AutoCatchController(a).execute()
  self.assertEqual(r.state,CatchState.COMPLETE)
  self.assertEqual(calls,['handled'])
  self.assertIn('MOVE_LEARNING',[item['state'] for item in r.history])
 def test_unknown_stops(self):
  a={'battle_ready':lambda:1,'open_bag':lambda:True,'select_ball':lambda:'Poké Ball','throw_ball':lambda i,b:True,'wait_result':lambda i,n:{'status':'UNKNOWN'}}
  self.assertEqual(AutoCatchController(a).execute().state,CatchState.UNKNOWN)
 def test_nickname_initialization_and_no_gate(self):
  a={'battle_ready':lambda:1,'open_bag':lambda:True,'select_ball':lambda:'Poké Ball','throw_ball':lambda i,b:True,'wait_result':lambda i,n:{'status':'CAUGHT'},'post_capture':lambda:'NICKNAME_PROMPT','nickname_initialize':lambda:{'state':'CURSOR_UNINITIALIZED'},'select_no':lambda:True,'field_return':lambda:True}
  # Uninitialized is intentionally rejected by the coordinator until the
  # supervised adapter performs a controlled movement and returns YES/NO.
  self.assertEqual(AutoCatchController(a).execute().state,CatchState.UNKNOWN)
 def test_field_pending_requires_field_gate(self):
  a={'battle_ready':lambda:1,'open_bag':lambda:True,'select_ball':lambda:'Poké Ball','throw_ball':lambda i,b:True,'wait_result':lambda i,n:{'status':'CAUGHT'},'post_capture':lambda:'NICKNAME_PROMPT','nickname_initialize':lambda:{'state':'YES'},'nickname_confirm_no':lambda:{'state':'FIELD_PENDING'},'field_return':lambda:False}
  r=AutoCatchController(a).execute(); self.assertEqual(r.state,CatchState.UNKNOWN)
 def test_field_pending_calls_field_detector(self):
  called=[]
  a={'battle_ready':lambda:1,'open_bag':lambda:True,'select_ball':lambda:'Poké Ball','throw_ball':lambda i,b:True,'wait_result':lambda i,n:{'status':'CAUGHT'},'post_capture':lambda:'NICKNAME_PROMPT','nickname_initialize':lambda:{'state':'YES'},'nickname_confirm_no':lambda:{'state':'FIELD_PENDING'},'field_return':lambda:called.append(True) or True}
  r=AutoCatchController(a).execute(); self.assertEqual(r.state,CatchState.COMPLETE); self.assertEqual(called,[True])
 def test_live_session_adapter_is_executed(self):
  calls=[]
  def session(stop):
   calls.append(stop())
   return {'state':'UNKNOWN','status':'BATTLE_ACTIVE','reason':'supervised result'}
  r=AutoCatchController({'live_session':session},stop=lambda:False).execute()
  self.assertEqual(calls,[False]); self.assertEqual(r.state,CatchState.UNKNOWN)
  self.assertEqual(r.history[-1]['status'],'BATTLE_ACTIVE')
 def test_unknown_start_has_no_input_callbacks(self):
  inputs=[]
  a={'battle_ready':lambda:None,'open_bag':lambda:inputs.append('open')}
  r=AutoCatchController(a).execute()
  self.assertEqual(r.state,CatchState.UNKNOWN); self.assertEqual(inputs,[])
 def test_live_caught_without_postcapture_is_not_complete(self):
  r=AutoCatchController({'live_session':lambda stop:{'state':'UNKNOWN','status':'CAUGHT'}}).execute()
  self.assertEqual(r.state,CatchState.UNKNOWN)
 def test_operator_confirmed_catch_is_not_ram_verified_complete(self):
  r=AutoCatchController({'live_session':lambda stop:{'state':'UNKNOWN','status':'OPERATOR_CONFIRMED_CAUGHT'}}).execute()
  self.assertEqual(r.state,CatchState.UNKNOWN)
 def test_diagnostics_records_state_transitions(self):
  r=AutoCatchController({'battle_ready':lambda:{'pid':1}}).execute()
  self.assertTrue(r.diagnostics.events)
  self.assertEqual(r.diagnostics.events[0]['stage'],'BATTLE_READY')
if __name__=='__main__':unittest.main()

class RetryIntegrationTests(unittest.TestCase):
 def test_three_throw_breakout_breakout_caught_reaches_complete(self):
  outcomes=iter(('BROKE_FREE','BROKE_FREE','CAUGHT'))
  calls=[]
  def select():
   calls.append('select'); return 'Poké Ball'
  def throw(identity, ball):
   calls.append(('throw',identity,ball)); return True
  def recheck(identity):
   calls.append(('recheck',identity)); return {'species':676,'pid':1,'ec':2}
  a={'battle_ready':lambda:{'species':676,'pid':1,'ec':2},
     'open_bag':lambda:calls.append('bag') or True,
     'select_ball':select,'throw_ball':throw,
     'wait_result':lambda identity,attempt:{'status':next(outcomes)},
     'recheck_identity':recheck,
     # The live level handler owns these guarded actions; this integration
     # adapter models its already-verified two-A completion before post-catch.
     'post_capture':lambda:calls.extend(('level_A_1','level_A_2')) or 'FIELD',
     'field_return':lambda:True}
  run=AutoCatchController(a,max_attempts=3).execute()
  self.assertEqual(run.state,CatchState.COMPLETE)
  self.assertEqual(len([c for c in calls if isinstance(c,tuple) and c[0]=='throw']),3)
  self.assertEqual(len([c for c in calls if isinstance(c,tuple) and c[0]=='recheck']),2)
  self.assertEqual([row['state'] for row in run.history].count('BROKE_FREE'),2)
  self.assertEqual(calls[-2:],['level_A_1','level_A_2'])

 def test_identity_change_after_breakout_stops_before_second_throw(self):
  throws=[]
  a={'battle_ready':lambda:{'species':676,'pid':1,'ec':2},
     'open_bag':lambda:True,'select_ball':lambda:'Poké Ball',
     'throw_ball':lambda *args:throws.append(args) or True,
     'wait_result':lambda *args:{'status':'BROKE_FREE'},
     'recheck_identity':lambda identity:False}
  run=AutoCatchController(a,max_attempts=3).execute()
  self.assertEqual(run.state,CatchState.UNKNOWN)
  self.assertEqual(len(throws),1)

 def test_ball_depletion_stops_before_second_throw(self):
  selections=iter(('Poké Ball',None))
  throws=[]
  a={'battle_ready':lambda:{'species':676,'pid':1,'ec':2},
     'open_bag':lambda:True,'select_ball':lambda:next(selections),
     'throw_ball':lambda *args:throws.append(args) or True,
     'wait_result':lambda *args:{'status':'BROKE_FREE'},
     'recheck_identity':lambda identity:True}
  run=AutoCatchController(a,max_attempts=3).execute()
  self.assertEqual(run.state,CatchState.UNKNOWN)
  self.assertEqual(len(throws),1)

 def test_cancelled_throw_and_unexpected_outcome_do_not_retry(self):
  a={'battle_ready':lambda:1,'open_bag':lambda:True,'select_ball':lambda:'Poké Ball',
     'throw_ball':lambda *args:False}
  self.assertEqual(AutoCatchController(a,max_attempts=3).execute().state,CatchState.UNKNOWN)
  b={'battle_ready':lambda:1,'open_bag':lambda:True,'select_ball':lambda:'Poké Ball',
     'throw_ball':lambda *args:True,'wait_result':lambda *args:{'status':'TARGET_LOST_UNCLASSIFIED'}}
  self.assertEqual(AutoCatchController(b,max_attempts=3).execute().state,CatchState.UNKNOWN)
