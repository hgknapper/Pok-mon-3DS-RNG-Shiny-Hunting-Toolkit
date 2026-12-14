"""Offline tests for the optional Unthrottled main-MT target approach."""
from dataclasses import replace
from types import SimpleNamespace
import tempfile,unittest
from unittest.mock import Mock,patch

from pokemon3ds_support.auto_rng import AutomaticRNG,LearnedStore,Policy,InvalidAttempt,RNGStop
from pokemon3ds_support.rng import MT19937
from pokemon3ds_support.speed import UNTHROTTLED
from pokemon3ds_support.speed import AVAILABLE_SPEEDS
from pokemon3ds_support.starter_model import XYStarterGenerationPolicy
from pokemon3ds_support.gui import Dashboard
from pokemon3ds_support.tests.test_auto_rng import ToyAdapter,ToySession
from pokemon3ds_support.tests.test_rng_calibration import snapshot,YES
from pokemon3ds_support.xy_rng_target import (
    FAST_APPROACH_ENTER_DISTANCE,FAST_APPROACH_EXIT_DISTANCE,
    FastApproachHandoff,XYTriggerSession)


def advanced(origin,count):
    rng=MT19937.from_bytes(origin.state);rng.outputs(count)
    return replace(origin,state=rng.to_bytes())


class FakeSpeed:
    def __init__(self,enter=UNTHROTTLED,restore=100,restore_error=None):
        self.enter=enter;self.restore=restore;self.restore_error=restore_error
        self.calls=[];self.state=100
    def set_unthrottled(self):
        self.calls.append(('enter',self.state));self.state=self.enter;return self.enter
    def set_limit(self,target,restoring=False):
        self.calls.append(('restore',target,restoring))
        if self.restore_error:raise RuntimeError(self.restore_error)
        self.state=self.restore;return self.restore


class FastApproachTests(unittest.TestCase):
    def setUp(self):
        self.origin=snapshot('fast')
        self.route=Mock(target=656);self.route.stop.return_value=False
        self.speed=FakeSpeed()
        self.session=XYTriggerSession(self.route,YES,Mock(),{}, {},{},'fast',tempfile.mkdtemp(),100,
                                      speed_control=self.speed)
        self.logs=[]

    def run_fast(self,target,planned=None,states=(),policy=None,stop=lambda:False,speed=None):
        if speed is not None:self.session.speed_control=speed
        planned=target-323 if planned is None else planned
        states=iter(states)
        with patch.object(self.session.engine,'snapshot',side_effect=lambda *args:next(states)):
            return self.session.fast_approach(self.origin,target,planned,policy or Policy(),
                                              stop,self.logs.append,sleep=lambda _:None)

    def test_entry_threshold_is_strictly_greater_than_20000(self):
        for distance in (20_000,19_999):
            self.speed.calls.clear()
            result=self.run_fast(distance,states=())
            self.assertFalse(result.used);self.assertEqual(self.speed.calls,[])
        result=self.run_fast(20_001,states=(advanced(self.origin,15_001),advanced(self.origin,15_001)),
                             policy=Policy(maximum_poll_gap=20_000))
        self.assertTrue(result.used);self.assertEqual(self.speed.calls[0][0],'enter')
        self.assertEqual(result.diagnostics['fast_enter_threshold'],FAST_APPROACH_ENTER_DISTANCE)

    def test_tracked_shortcut_uses_exact_thresholds_and_no_speed_readback(self):
        class Tracked:
            def __init__(self):self.calls=[]
            def enter(self):
                self.calls.append('enter')
                return {'shortcut_delivery_confirmed':True,
                        'runtime_speed_readback':'UNAVAILABLE_NO_SCREENSHOT_OCR','control':{}}
            def restore(self,release_all=None):
                self.calls.append('restore')
                if release_all:release_all()
                return {'shortcut_delivery_confirmed':True,
                        'runtime_speed_readback':'UNAVAILABLE_NO_SCREENSHOT_OCR','control':{}}
        tracked=Tracked();self.session.speed_control=tracked
        # 20,001 enters; the first full-state read lands at exactly 5,000,
        # where the session restores before the post-restore reconciliation.
        result=self.run_fast(20_001,planned=20_000,
            states=(advanced(self.origin,15_001),advanced(self.origin,15_001)),
            policy=Policy(maximum_poll_gap=20_000))
        self.assertTrue(result.used);self.assertEqual(tracked.calls,['enter','restore'])
        self.assertFalse(result.diagnostics['unthrottled_verified'])
        self.assertFalse(result.diagnostics['normal_restore_verified'])
        self.assertTrue(result.diagnostics['normal_restore_shortcut_delivered'])
        self.assertEqual(result.diagnostics['unthrottled_runtime_readback'],'UNAVAILABLE_NO_SCREENSHOT_OCR')

    def test_entry_must_verify_unthrottled(self):
        bad=FakeSpeed(enter=100)
        with self.assertRaisesRegex(InvalidAttempt,'not verified'):
            self.run_fast(30_000,states=(),speed=bad)
        self.assertNotIn(('restore',100,True),bad.calls)

    def test_remains_fast_above_5000_and_exact_5000_hands_off(self):
        result=self.run_fast(30_000,states=(advanced(self.origin,10_000),
                    advanced(self.origin,25_000),advanced(self.origin,25_000)),
                    policy=Policy(maximum_poll_gap=20_000))
        fast=[row for row in self.logs if row['status']=='FAST APPROACH — UNTHROTTLED']
        self.assertEqual([row['target_remaining'] for row in fast[-2:]],[20_000,5_000])
        self.assertEqual(result.current_advance,25_000)
        self.assertTrue(result.diagnostics['normal_restore_verified'])
        self.assertEqual(result.diagnostics['post_restore_resync_distance'],5_000)
        self.assertEqual(result.diagnostics['fast_exit_threshold'],FAST_APPROACH_EXIT_DISTANCE)

    def test_below_5000_hands_off_and_resyncs_before_precision(self):
        events=[]
        speed=FakeSpeed()
        original_set=speed.set_limit
        def restore(*args,**kwargs):events.append('restore');return original_set(*args,**kwargs)
        speed.set_limit=restore
        self.session.speed_control=speed
        states=iter((advanced(self.origin,25_500),advanced(self.origin,25_700)))
        def read(*args):events.append('snapshot');return next(states)
        with patch.object(self.session.engine,'snapshot',side_effect=read):
            result=self.session.fast_approach(self.origin,30_000,29_677,
                Policy(maximum_poll_gap=30_000),lambda:False,self.logs.append,base_advance=0)
        # The final snapshot is necessarily after the verified restore call.
        self.assertEqual(events,['snapshot','restore','snapshot'])
        self.assertEqual(result.current_advance,25_700)
        self.assertEqual(result.diagnostics['post_restore_resync_distance'],4_300)

    def test_large_valid_gap_is_exactly_reconciled_and_diagnosed(self):
        result=self.run_fast(40_000,states=(advanced(self.origin,9_500),advanced(self.origin,35_000),
                    advanced(self.origin,35_000)),policy=Policy(maximum_poll_gap=30_000))
        self.assertEqual(result.diagnostics['fast_observation_count'],2)
        self.assertEqual(result.diagnostics['largest_fast_observed_gap'],25_500)

    def test_target_passed_while_fast_never_triggers_gameplay(self):
        result=self.run_fast(23_500,states=(advanced(self.origin,24_000),advanced(self.origin,24_000)),
                             policy=Policy(maximum_poll_gap=30_000))
        self.assertTrue(result.stale)
        self.assertTrue(result.diagnostics['target_passed_during_fast_approach'])
        self.route.press.assert_not_called()

    def test_target_passed_during_handoff_never_triggers_gameplay(self):
        result=self.run_fast(23_500,states=(advanced(self.origin,18_500),advanced(self.origin,24_000)),
                             policy=Policy(maximum_poll_gap=20_000))
        self.assertTrue(result.stale)
        self.assertTrue(result.diagnostics['target_passed_during_handoff'])
        self.route.press.assert_not_called()

    def test_stop_while_fast_restores_verified_100(self):
        calls={'n':0}
        def stop():calls['n']+=1;return calls['n']>=2
        with self.assertRaises(RNGStop):self.run_fast(30_000,states=(),stop=stop)
        self.assertEqual(self.speed.calls[-1],('restore',100,True));self.assertEqual(self.speed.state,100)

    def test_exception_while_fast_restores_verified_100(self):
        with patch.object(self.session.engine,'snapshot',side_effect=RuntimeError('transport')):
            with self.assertRaisesRegex(RuntimeError,'transport'):
                self.session.fast_approach(self.origin,30_000,29_677,Policy(),lambda:False,self.logs.append)
        self.assertEqual(self.speed.state,100)

    def test_failed_restore_is_prominent_and_blocks_input(self):
        speed=FakeSpeed(restore_error='no live verification')
        with self.assertRaisesRegex(InvalidAttempt,'SPEED RESTORE UNVERIFIED'):
            self.run_fast(30_000,states=(advanced(self.origin,25_000),),
                          policy=Policy(maximum_poll_gap=30_000),speed=speed)
        self.route.press.assert_not_called()

    def test_full_state_mismatch_fails_closed_and_restores(self):
        wrong=snapshot('fast',seed=999)
        with self.assertRaisesRegex(InvalidAttempt,'tracking lost'):
            self.run_fast(30_000,states=(wrong,))
        self.assertEqual(self.speed.state,100);self.route.press.assert_not_called()

    def test_precision_tracker_accepts_absolute_base_only_after_handoff(self):
        current=advanced(self.origin,25_000);later=advanced(self.origin,25_100)
        logs=[]
        with patch.object(self.session.engine,'snapshot',return_value=later):
            self.session.track_to(current,25_200,Policy(),lambda:False,logs.append,
                                  target=25_523,preparation_lead=200,base_advance=25_000)
        self.assertEqual(self.session.tracking_handoff.current_advance,25_100)
        self.assertEqual(logs[-1]['trigger_remaining'],100)


class ReplacementTargetTests(unittest.TestCase):
    def test_passed_fast_target_searches_replacement_same_session_without_reset(self):
        class Session(ToySession):
            def __init__(self,*args,**kwargs):
                super().__init__(*args,**kwargs);self.fast_calls=0;self.search_calls=0
                self.generation_policy=SimpleNamespace(supports_unthrottled_approach=True)
            def search(self,*args,**kwargs):
                self.search_calls+=1;return super().search(*args,**kwargs)
            def fast_approach(self,snapshot,target,planned,policy,stop,log,base_advance=0):
                self.fast_calls+=1
                if self.fast_calls==1:
                    now=replace(snapshot,advance=base_advance+200)
                    return FastApproachHandoff(now,base_advance+200,True,True,
                        {'fast_approach_used':True,'fast_approach_result':'TARGET_PASSED'})
                return FastApproachHandoff(snapshot,base_advance,False,False,
                    {'fast_approach_used':False})
            def track_to(self,*args,base_advance=0,**kwargs):return super().track_to(*args,**kwargs)
        class Adapter(ToyAdapter):
            def run_at_trigger(self,callback,phase,n):
                self.calls.append((phase,n));session=Session(self,phase,n);self.sessions.append(session)
                return callback(session)
        with tempfile.TemporaryDirectory() as folder:
            adapter=Adapter(13);bot=AutomaticRNG(adapter,LearnedStore(folder),test_one=True)
            result=bot.run();target_session=adapter.sessions[-1]
        self.assertEqual(target_session.search_calls,2)
        self.assertEqual(adapter.calls.count(('target',1)),1)
        self.assertEqual(adapter.trigger_count,3) # two calibration generations + one target generation
        self.assertTrue(result['replacement_target_selected'])

    def test_fast_approach_does_not_change_intrinsic_or_execution_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            adapter=ToyAdapter(37);bot=AutomaticRNG(adapter,LearnedStore(folder),test_one=True)
            bot.run()
            self.assertEqual(bot.stats()['values'],[37,37])
            self.assertEqual(bot.biases()['values'],[4])

    def test_calibration_sessions_never_call_fast_approach(self):
        # AutomaticRNG only invokes the optional capability from target(), after
        # the two ordinary calibration callbacks have completed.
        adapter=ToyAdapter(21)
        with tempfile.TemporaryDirectory() as folder:
            AutomaticRNG(adapter,LearnedStore(folder),test_one=True).run()
        self.assertEqual([phase for phase,_ in adapter.calls[:2]],['calibration','calibration'])


class EncounterFastApproachPolicyTests(unittest.TestCase):
    def test_xy_starter_policy_allows_opt_in_after_normal_calibration(self):
        self.assertFalse(XYStarterGenerationPolicy().supports_unthrottled_approach)
        self.assertTrue(XYStarterGenerationPolicy(supports_unthrottled_approach=True).supports_unthrottled_approach)

    def run_xy_distance(self,distance):
        class Session(ToySession):
            def __init__(self,*args,**kwargs):
                super().__init__(*args,**kwargs)
                self.generation_policy=XYStarterGenerationPolicy()
                self.fast_calls=0;self.tracked_target=None
            def search(self,snapshot,minimum,maximum,stop):
                return distance
            def fast_approach(self,*args,**kwargs):
                self.fast_calls+=1
                raise AssertionError('XY starter policy must not enter Unthrottled')
            def track_to(self,snapshot,planned,policy,stop,log,target=None,preparation_lead=0):
                self.tracked_target=target
                return super().track_to(snapshot,planned,policy,stop,log,target,preparation_lead)
        class Adapter(ToyAdapter):
            def run_at_trigger(self,callback,phase,n):
                self.calls.append((phase,n));session=Session(self,phase,n);self.sessions.append(session)
                return callback(session)
        with tempfile.TemporaryDirectory() as folder:
            adapter=Adapter(23)
            bot=AutomaticRNG(adapter,LearnedStore(folder),test_one=True)
            result=bot.run();session=adapter.sessions[-1]
            stats=bot.stats();biases=bot.biases()
        return adapter,stats,biases,result,session

    def test_xy_starter_policy_is_conservatively_disabled(self):
        self.assertFalse(XYStarterGenerationPolicy.supports_unthrottled_approach)

    def test_distant_xy_starter_targets_never_enter_unthrottled(self):
        for distance in (400_000,20_001,20_000):
            with self.subTest(distance=distance):
                adapter,stats,biases,result,session=self.run_xy_distance(distance)
                self.assertEqual(session.fast_calls,0)
                self.assertEqual(session.tracked_target,distance)
                self.assertFalse(result['fast_approach_allowed'])
                self.assertFalse(result['fast_approach_used'])
                self.assertEqual(result['fast_approach_reason'],'disabled by encounter policy')
                self.assertEqual(stats['values'],[23,23])
                self.assertEqual(biases['values'],[4])
                self.assertEqual(adapter.calls[:2],[('calibration',1),('calibration',2)])

    def test_near_xy_target_uses_unchanged_precision_tracker(self):
        _,_,_,result,session=self.run_xy_distance(10_000)
        self.assertEqual(session.fast_calls,0)
        self.assertEqual(session.tracked_target,10_000)
        self.assertEqual(result['target_advance'],10_000)
        self.assertEqual(result['planned_trigger'],10_000-23)

    def test_manual_unthrottled_option_remains_available(self):
        self.assertEqual(AVAILABLE_SPEEDS['Unthrottled (Experimental)'],UNTHROTTLED)

    def test_gui_reports_policy_skip_without_fast_active_state(self):
        text=Dashboard.automatic_rng_text(dict(
            fast_approach_allowed=False,fast_approach_used=False,
            fast_approach_reason='disabled by encounter policy'))
        self.assertIn('Fast approach: disabled by encounter policy',text)
        self.assertNotIn('FAST APPROACH — UNTHROTTLED',text)


if __name__=='__main__':unittest.main()
