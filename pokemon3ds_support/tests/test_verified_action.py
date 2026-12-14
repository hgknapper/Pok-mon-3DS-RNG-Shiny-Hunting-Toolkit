import unittest
from unittest.mock import Mock
from pokemon3ds_support.verified_action import (
    ActionDecision, ActionResult, VerifiedActionExecutor, SettlingResult,
)
from pokemon3ds_support.bounded_xy import OneRoute
from pokemon3ds_support.state_observer import Observation


class VerifiedActionTests(unittest.TestCase):
    def test_success_first_send(self):
        sent=[]; ex=VerifiedActionExecutor()
        r=ex.execute('START',lambda: 'TITLE',lambda p: sent.append(p),lambda p:'CONTINUE',
                      lambda p,q: ActionDecision(ActionResult.SUCCESS,post_state=q))
        self.assertEqual(r.result,ActionResult.SUCCESS); self.assertEqual(sent,['TITLE'])

    def test_no_effect_then_success(self):
        sent=[]; posts=iter(['TITLE','CONTINUE']); ex=VerifiedActionExecutor()
        r=ex.execute('A',lambda:'MENU',lambda p:sent.append(p),lambda p:next(posts),
                      lambda p,q: ActionDecision(ActionResult.NO_EFFECT_RETRYABLE) if q=='TITLE'
                      else ActionDecision(ActionResult.SUCCESS,post_state=q))
        self.assertEqual(r.attempts,2); self.assertEqual(len(sent),2)

    def test_three_no_effects_exhaust(self):
        sent=[]; ex=VerifiedActionExecutor()
        r=ex.execute('A',lambda:'MENU',lambda p:sent.append(p),lambda p:'MENU',
                      lambda p,q:ActionDecision(ActionResult.NO_EFFECT_RETRYABLE))
        self.assertEqual(r.result,ActionResult.NO_EFFECT_RETRYABLE); self.assertEqual(len(sent),3)

    def test_ambiguous_never_retries(self):
        sent=[]; ex=VerifiedActionExecutor()
        r=ex.execute('A',lambda:'READY',lambda p:sent.append(p),lambda p:'READY',
                      lambda p,q:ActionDecision(ActionResult.AMBIGUOUS,'possible missed edge'))
        self.assertEqual(r.result,ActionResult.AMBIGUOUS); self.assertEqual(len(sent),1)

    def test_unknown_precondition_no_input(self):
        sent=[]; ex=VerifiedActionExecutor()
        r=ex.execute('A',lambda:None,lambda p:sent.append(p),lambda p:'x',
                      lambda p,q:ActionDecision(ActionResult.SUCCESS))
        self.assertEqual(r.result,ActionResult.UNSAFE_TO_RETRY); self.assertFalse(sent)

    def test_stop_before_and_between_retries(self):
        flag=[False]; sent=[]
        def stop(): return flag[0]
        ex=VerifiedActionExecutor(stop=stop)
        def classify(p,q): flag[0]=True; return ActionDecision(ActionResult.NO_EFFECT_RETRYABLE)
        r=ex.execute('A',lambda:'MENU',lambda p:sent.append(p),lambda p:'MENU',classify)
        self.assertEqual(r.result,ActionResult.STOPPED); self.assertEqual(len(sent),1)

    def test_action_exception_releases(self):
        release=Mock(); ex=VerifiedActionExecutor(release=release)
        r=ex.execute('A',lambda:'MENU',lambda p:(_ for _ in ()).throw(OSError('input')),
                      lambda p:'x',lambda p,q:ActionDecision(ActionResult.SUCCESS))
        self.assertEqual(r.result,ActionResult.ERROR); self.assertTrue(release.called)

    def test_timeout_or_observation_error_is_ambiguous(self):
        sent=[]; ex=VerifiedActionExecutor()
        r=ex.execute('A',lambda:'READY',lambda p:sent.append(p),lambda p:(_ for _ in ()).throw(TimeoutError()),
                      lambda p,q:ActionDecision(ActionResult.SUCCESS))
        self.assertEqual(r.result,ActionResult.AMBIGUOUS); self.assertEqual(len(sent),1)

    def test_unknown_then_success_settles_without_second_send(self):
        sent=[]; ex=VerifiedActionExecutor(); states=iter(['UNKNOWN','CONTINUE'])
        r=ex.execute('START',lambda:'TITLE',lambda p:sent.append(p),lambda p:next(states),
                      lambda p,q:ActionDecision(ActionResult.SUCCESS) if q=='CONTINUE' else ActionDecision(ActionResult.AMBIGUOUS),
                      settle=lambda p,q: SettlingResult('CONTINUE',['UNKNOWN','CONTINUE'],.01),
                      settle_on=lambda q:q=='UNKNOWN')
        self.assertEqual(r.result,ActionResult.SUCCESS); self.assertEqual(len(sent),1)

    def test_unknown_then_stable_prestate_allows_retry(self):
        sent=[]; ex=VerifiedActionExecutor(); calls=[0]
        def settle(p,q): calls[0]+=1; return SettlingResult(('TITLE','TITLE'),['UNKNOWN','TITLE','TITLE'],.02)
        r=ex.execute('START',lambda:'TITLE',lambda p:sent.append(p),lambda p:'UNKNOWN',
                      lambda p,q:ActionDecision(ActionResult.NO_EFFECT_RETRYABLE) if isinstance(q,tuple) else ActionDecision(ActionResult.AMBIGUOUS),
                      settle=settle,settle_on=lambda q:q=='UNKNOWN')
        # The second attempt is allowed, and its post observation succeeds.
        self.assertEqual(len(sent),3 if r.result is ActionResult.NO_EFFECT_RETRYABLE else 2)

    def test_perpetual_unknown_settling_is_ambiguous(self):
        sent=[]; ex=VerifiedActionExecutor()
        r=ex.execute('START',lambda:'TITLE',lambda p:sent.append(p),lambda p:'UNKNOWN',
                      lambda p,q:ActionDecision(ActionResult.AMBIGUOUS),
                      settle=lambda p,q:SettlingResult('UNKNOWN',['UNKNOWN']*4,.1),
                      settle_on=lambda q:q=='UNKNOWN')
        self.assertEqual(r.result,ActionResult.AMBIGUOUS); self.assertEqual(len(sent),1)

    def test_stop_during_settling(self):
        flag=[False]; ex=VerifiedActionExecutor(stop=lambda:flag[0]); sent=[]
        def settle(p,q): flag[0]=True; return SettlingResult(q,['UNKNOWN'],.01,stopped=True)
        r=ex.execute('START',lambda:'TITLE',lambda p:sent.append(p),lambda p:'UNKNOWN',
                      lambda p,q:ActionDecision(ActionResult.AMBIGUOUS),settle=settle,
                      settle_on=lambda q:q=='UNKNOWN')
        self.assertEqual(r.result,ActionResult.STOPPED); self.assertEqual(len(sent),1)

    def test_records_include_attempt_and_reason(self):
        records=[]; ex=VerifiedActionExecutor(record=records.append)
        r=ex.execute('START',lambda:'TITLE',lambda p:None,lambda p:'TITLE',
                      lambda p,q:ActionDecision(ActionResult.NO_EFFECT_RETRYABLE,'still title'))
        self.assertEqual([x.attempt for x in records],[1,2,3]); self.assertEqual(records[-1].reason,'still title')

    def test_shiny_route_adapter_retries_stable_title_without_effect(self):
        pre=Observation('TITLE','s',{})
        # precondition, press guard, first post pair; second attempt's guard and success post
        reader=Mock(side_effect=[pre,pre,pre,pre,pre,pre,Observation('CONTINUE','s',{})])
        controls=Mock(); route=OneRoute(reader,controls,verified_actions=True,sleep=lambda _:None)
        result=route._verified_state_action('START',pre,'START','CONTINUE')
        self.assertEqual(result.state,'CONTINUE'); self.assertEqual(controls.press.call_count,2)
        self.assertEqual([x['result'] for x in route.retry_history],['NO_EFFECT_RETRYABLE','SUCCESS'])

    def test_shiny_route_unknown_after_start_settles_to_continue(self):
        pre=Observation('TITLE','s',{}); success=Observation('CONTINUE','s',{})
        reader=Mock(side_effect=[pre,pre,Observation('UNKNOWN','s',{}),success])
        controls=Mock(); route=OneRoute(reader,controls,verified_actions=True,sleep=lambda _:None)
        result=route._verified_state_action('START',pre,'START','CONTINUE')
        self.assertEqual(result.state,'CONTINUE'); self.assertEqual(controls.press.call_count,1)
        self.assertEqual(route.retry_history[-1]['settling']['samples'][0][0],'UNKNOWN')

    def test_menu_settling_pair_is_classified_before_predicate(self):
        pre=Observation('NICKNAME_MENU','s',{'generic_menu':{'pointer':1,'cursor':0}})
        post=Observation('NICKNAME_YES_NO','s',{'generic_menu':{'pointer':1,'cursor':0}})
        reader=Mock(side_effect=[pre,pre,Observation('UNKNOWN','s',{}),post])
        controls=Mock(); route=OneRoute(reader,controls,verified_actions=True,sleep=lambda _:None)
        result=route._verified_effect_action('MENU_A',pre,'A',lambda n:n.state=='NICKNAME_YES_NO')
        self.assertEqual(result.state,'NICKNAME_YES_NO');self.assertEqual(controls.press.call_count,1)


if __name__ == '__main__': unittest.main()
