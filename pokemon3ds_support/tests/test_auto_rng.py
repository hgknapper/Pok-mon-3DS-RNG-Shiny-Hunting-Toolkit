"""Arbitrary synthetic encounter delays; no production calibration supplied."""
from dataclasses import dataclass,replace
import json,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import Mock,patch

from pokemon3ds_support.auto_rng import (AutomaticRNG,CalibrationKey,LearnedStore,Policy,
    Generated,InvalidAttempt,TargetSkipped,RNGStop,distribution,TriggerObservation)
from pokemon3ds_support.xy_rng_target import (MainMTEngine,XYTriggerSession,
    TrackingHandoff,trigger_crossing_decision)
from pokemon3ds_support.tests.test_rng_calibration import snapshot,actual_from,YES
from pokemon3ds_support.starter_model import generation_from_outputs
from pokemon3ds_support.rng import MT19937
from pokemon3ds_support.state_observer import Observation

KEY=CalibrationKey('SyntheticGame','r1','synthetic_profile','TOY_GIFT_MODEL','gift_room','100','TOY_RNG','TOY_PRE_INPUT_V2')

@dataclass
class ToySnapshot:
    session_id:str
    state:bytes=b'synthetic complete state'
    advance:int=0
    def metadata(self):return dict(session_id=self.session_id,advance=self.advance)

class ToySession:
    def __init__(self,adapter,phase,n):
        self.adapter=adapter;self.phase=phase;self.number=n;self.session_id=uuid.uuid4().hex
        if adapter.reuse_session:self.session_id='reused'
        self.planned=None;self.trigger_diagnostics={};self.trigger_calls=0
    def snapshot_origin(self):
        if self.adapter.stop_after_snapshot:self.adapter.stopped=True
        self.origin=ToySnapshot(self.session_id);return self.origin
    def search(self,snapshot,minimum,maximum,stop):
        if stop():raise RNGStop('Stop search')
        self.adapter.search_minimum=minimum
        return max(1000,minimum+100)
    def reference_advance(self,c):return c
    def describe(self,c):return dict(reference=c,random_property=c*11+7)
    def track_to(self,snapshot,planned,policy,stop,log,target=None,preparation_lead=0):
        self.planned=planned
        if self.adapter.skip:raise TargetSkipped('synthetic polling gap')
        if self.adapter.stop_tracking:self.adapter.stopped=True;raise RNGStop('Stop tracking')
        log(dict(current_advance=planned,remaining_advances=0,trigger_remaining=0,
                 target_remaining=(target-planned) if target is not None else None,
                 observed_poll_gap=1))
    def trigger(self):
        if self.adapter.stopped:raise RNGStop('Stop trigger')
        self.trigger_calls+=1;self.adapter.trigger_count+=1
        if self.phase=='calibration':advance=self.adapter.delays[min(self.number-1,len(self.adapter.delays)-1)]
        else:advance=self.planned+self.adapter.delays[0]+self.adapter.host_bias
        self.trigger_diagnostics={'synthetic':True}
        reference=self.planned if self.planned is not None else 0
        state=replace(self.origin,advance=reference)
        self.trigger_observation=TriggerObservation(state,self.adapter.key.trigger_reference,reference,
            state,0,{},'TOY_TRIGGER')
        shiny=self.adapter.natural_shiny
        # Optional target preservation fixture; actual observed flag is authoritative.
        if self.phase=='target' and self.adapter.shiny_target:shiny=True
        if self.adapter.stop_after_trigger:self.adapter.stopped=True
        return Generated(None,dict(reference=advance,random_property=advance*11+7),shiny)
    def locate(self,snapshot,result,maximum,stop):
        if stop():raise RNGStop('Stop locating')
        if snapshot.session_id!=self.session_id:raise InvalidAttempt('wrong session')
        if self.phase=='target' and self.adapter.invalid_target:return None
        reference=result.fields['reference']-snapshot.advance
        return reference if 0<=reference<=maximum else None

class ToyAdapter:
    def __init__(self,delay=13,key=KEY):
        self.key=key;self.delays=list(delay) if isinstance(delay,list) else [delay]
        self.sessions=[];self.calls=[];self.host_bias=4;self.trigger_count=0
        self.stopped=False;self.stop_after_snapshot=False;self.stop_after_trigger=False
        self.stop_tracking=False;self.skip=False;self.invalid_target=False;self.reuse_session=False
        self.natural_shiny=False;self.shiny_target=False
        self.search_minimum=None
        self.targeting_ready=True
    def run_at_trigger(self,callback,phase,n):
        self.calls.append((phase,n));session=ToySession(self,phase,n);self.sessions.append(session)
        return callback(session)

class GenericControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=LearnedStore(self.tmp.name)
    def run_bot(self,adapter=None,force=False,test=True,policy=None):
        adapter=adapter or ToyAdapter();bot=AutomaticRNG(adapter,self.store,policy,
            stop=lambda:adapter.stopped,force_fresh=force,test_one=test)
        result=bot.run();return bot,result
    def test_arbitrary_calibrations_discovered_from_zero(self):
        for delay in (11,67,913):
            adapter=ToyAdapter(delay,key=replace(KEY,context=str(delay)))
            bot,result=self.run_bot(adapter)
            self.assertEqual(bot.stats()['median'],delay)
            self.assertEqual(bot.stats()['status'],'STABLE')
            self.assertEqual(adapter.calls,[('calibration',1),('calibration',2),('target',1)])
            self.assertEqual(len(set(s.session_id for s in adapter.sessions)),3)
    def test_one_sample_is_insufficient(self):
        self.assertEqual(distribution([72],Policy())['status'],'INSUFFICIENT')
        self.assertEqual(distribution([],Policy())['status'],'NO_DATA')
        self.assertEqual(distribution([72]*2,Policy())['status'],'STABLE')
    def test_variable_samples_stop_at_bound_without_targeting(self):
        adapter=ToyAdapter([19,31]);bot,result=self.run_bot(adapter)
        self.assertEqual(result['status'],'CALIBRATION UNSTABLE')
        self.assertEqual(bot.stats()['values'],[19,31]);self.assertEqual(len(adapter.calls),2)
        self.assertTrue(all(p=='calibration' for p,n in adapter.calls))
    def test_fresh_epoch_ignores_old_values_preserves_evidence(self):
        old,_=self.run_bot(ToyAdapter(31));before=list(Path(self.tmp.name).rglob('*'))
        new,result=self.run_bot(ToyAdapter(79),force=True)
        self.assertNotEqual(old.epoch,new.epoch);self.assertEqual(new.stats()['values'],[79]*2)
        self.assertTrue(all(p.exists() for p in before));self.assertEqual(old.stats()['values'],[31]*2)
    def test_normal_launch_reuses_only_exact_key_latest_epoch(self):
        old,_=self.run_bot(ToyAdapter(41));adapter=ToyAdapter(41);new,_=self.run_bot(adapter)
        self.assertEqual(old.epoch,new.epoch);self.assertEqual(adapter.calls,[('target',1)])
    def test_profile_revision_model_context_speed_and_engine_are_isolated(self):
        self.run_bot(ToyAdapter(8))
        for field in ('game','revision','profile','encounter_model','context','speed','rng_engine','trigger_reference'):
            adapter=ToyAdapter(18,key=replace(KEY,**{field:'other'}));bot,_=self.run_bot(adapter)
            self.assertEqual(bot.stats()['values'],[18]*2);self.assertEqual(adapter.calls[0][0],'calibration')
    def test_derived_delay_and_separate_zero_bias_feed_formula(self):
        adapter=ToyAdapter(17);bot,result=self.run_bot(adapter)
        self.assertEqual(result['planned_trigger'],result['target_advance']-17)
        self.assertEqual(result['bias_used'],0);self.assertEqual(result['advance_error'],4)
        self.assertEqual(bot.biases()['estimate'],4);self.assertEqual(bot.stats()['values'],[17]*2)
    def test_search_skips_candidates_without_safe_trigger_lead(self):
        adapter=ToyAdapter(17);bot,result=self.run_bot(adapter)
        self.assertEqual(adapter.search_minimum,17+bot.policy.minimum_trigger_lead)
        self.assertGreaterEqual(result['planned_trigger'],bot.policy.minimum_trigger_lead)
    def test_late_and_early_miss_learn_signed_bias(self):
        for error in (6,-9):
            adapter=ToyAdapter(53,key=replace(KEY,context=str(error)));adapter.host_bias=error
            bot,result=self.run_bot(adapter)
            self.assertEqual(result['advance_error'],error);self.assertEqual(bot.biases()['estimate'],error)
    def test_execution_median_not_cumulative_and_intrinsic_unchanged(self):
        adapter=ToyAdapter(33);adapter.host_bias=7
        bot,result=self.run_bot(adapter,test=False,policy=Policy(maximum_target_attempts=3))
        self.assertEqual(bot.biases()['values'],[7,7,7]);self.assertEqual(bot.biases()['estimate'],7)
        self.assertEqual(bot.stats()['values'],[33]*2);self.assertEqual(result['advance_error'],0)
        self.assertEqual(len(adapter.calls),5)
    def test_invalid_match_does_not_update_bias(self):
        adapter=ToyAdapter();adapter.invalid_target=True
        bot=AutomaticRNG(adapter,self.store,test_one=True)
        with self.assertRaisesRegex(InvalidAttempt,'uniquely'):bot.run()
        self.assertEqual(bot.biases()['sample_count'],0);self.assertEqual(bot.stats()['sample_count'],2)
    def test_target_skipped_does_not_press_and_is_bounded(self):
        adapter=ToyAdapter();adapter.skip=True
        bot,result=self.run_bot(adapter,test=False,policy=Policy(maximum_target_attempts=2))
        self.assertEqual(result['status'],'TARGET SKIPPED');self.assertEqual(adapter.trigger_count,2)
        self.assertEqual(adapter.calls[-2:],[('target',1),('target',2)])
        self.assertEqual(bot.biases()['sample_count'],0)
    def test_natural_shiny_stops_in_calibration(self):
        adapter=ToyAdapter();adapter.natural_shiny=True
        bot,result=self.run_bot(adapter,test=False)
        self.assertIn('PRESERVED UNSAVED',result['status']);self.assertEqual(adapter.calls,[('calibration',1)])
    def test_shiny_target_stops_retry_loop(self):
        adapter=ToyAdapter();adapter.shiny_target=True
        bot,result=self.run_bot(adapter,test=False)
        self.assertIn('PRESERVED UNSAVED',result['status']);self.assertEqual(adapter.calls[-1],('target',1))
        self.assertEqual(len(adapter.calls),3)
        self.assertFalse(result['natural_shiny'])
    def test_shiny_preserved_even_if_target_reconstruction_fails(self):
        adapter=ToyAdapter();adapter.shiny_target=True;adapter.invalid_target=True
        bot,result=self.run_bot(adapter,test=False)
        self.assertIn('PRESERVED UNSAVED',result['status']);self.assertEqual(len(adapter.calls),3)
        self.assertEqual(bot.biases()['sample_count'],0)
    def test_execution_uses_robust_median_history(self):
        bot,_=self.run_bot(ToyAdapter())
        epoch=bot.epoch
        for value in (-2,100):
            snapshot=ToySnapshot(uuid.uuid4().hex)
            self.store.append(KEY,epoch,'execution',dict(valid=True,exact_match=True,status='MISS',
                session_id=snapshot.session_id,bias_sample=value),snapshot)
        self.assertEqual(bot.biases()['values'],[4,-2,100]);self.assertEqual(bot.biases()['estimate'],4)
    def test_stop_before_snapshot_prevents_any_route(self):
        adapter=ToyAdapter();adapter.stopped=True
        with self.assertRaises(RNGStop):self.run_bot(adapter)
        self.assertEqual(adapter.calls,[])
    def test_stop_after_snapshot_prevents_final_input(self):
        adapter=ToyAdapter();adapter.stop_after_snapshot=True
        with self.assertRaises(RNGStop):self.run_bot(adapter)
        self.assertEqual(adapter.trigger_count,0)
    def test_stop_after_a_prevents_next_reset_and_sample(self):
        adapter=ToyAdapter();adapter.stop_after_trigger=True
        bot=AutomaticRNG(adapter,self.store,stop=lambda:adapter.stopped)
        with self.assertRaises(RNGStop):bot.run()
        self.assertEqual(len(adapter.calls),1);self.assertEqual(bot.stats()['sample_count'],0)
    def test_stop_during_tracking_sends_no_target_a(self):
        adapter=ToyAdapter();adapter.stop_tracking=True
        with self.assertRaises(RNGStop):self.run_bot(adapter)
        self.assertEqual(adapter.trigger_count,2)
    def test_old_raw_session_cannot_be_reused(self):
        adapter=ToyAdapter();adapter.reuse_session=True
        with self.assertRaisesRegex(InvalidAttempt,'Fresh session'):self.run_bot(adapter)
        self.assertEqual(adapter.trigger_count,1)
    def test_corrupt_persisted_snapshot_excluded(self):
        bot,_=self.run_bot(ToyAdapter())
        path=next(self.store.folder(KEY,bot.epoch).glob('intrinsic/*.bin'));path.write_bytes(b'corrupt')
        self.assertEqual(bot.stats()['sample_count'],1)
    def test_invalid_evidence_not_storable(self):
        epoch=self.store.open_epoch(KEY)
        with self.assertRaises(ValueError):self.store.append(KEY,epoch,'intrinsic',{'valid':False})
    def test_configurable_policy_bounds(self):
        for kwargs in ({'minimum_samples':1},{'maximum_calibration_attempts':1},
                       {'maximum_target_attempts':0},{'search_bound':0}):
            with self.assertRaises(ValueError):Policy(**kwargs)

class MainMTTrackingTests(unittest.TestCase):
    def advance(self,s,n):
        rng=MT19937.from_bytes(s.state);rng.outputs(n);return replace(s,state=rng.to_bytes())
    def test_exact_full_state_across_wrap_and_twist(self):
        s=snapshot();t=self.advance(s,1249)
        self.assertEqual(MainMTEngine.distance_between(s,t,1500),1249)
    def test_same_index_wrong_full_state_rejected(self):
        self.assertIsNone(MainMTEngine.distance_between(snapshot(seed=1),snapshot(seed=2),10))
    def test_different_sessions_refused(self):
        with self.assertRaises(InvalidAttempt):MainMTEngine.distance_between(snapshot(),snapshot('new'),20)
    def test_tracking_matches_actual_advances_and_skip(self):
        s=snapshot();engine=MainMTEngine();reads=iter([self.advance(s,n) for n in (1,3,7)])
        logs=[];engine.track(s,lambda:next(reads),7,Policy(),lambda:False,logs.append)
        self.assertEqual([x['current_advance'] for x in logs],[1,3,7])
        self.assertEqual(logs[-1]['trigger_remaining'],0)
        with self.assertRaises(TargetSkipped):
            engine.track(s,lambda:self.advance(s,8),7,Policy(),lambda:False,lambda x:None)

    def test_healthy_long_distance_tracking_ignores_wall_clock_deadline(self):
        s=snapshot();engine=MainMTEngine()
        reads=iter([self.advance(s,n) for n in (1,3,7)])
        # These values are deliberately far beyond the former 120-second
        # tracking deadline.  Individual reads remain bounded; only the
        # healthy approach phase is allowed to continue.
        clock=iter((0.0, 121.0, 242.0))
        handoff=engine.track(s,lambda:next(reads),7,Policy(),
                             lambda:False,lambda _:None,clock=lambda:next(clock),
                             sleep=lambda _:None)
        self.assertEqual(handoff.current_advance,7)
    def test_tracking_loss_and_stop_fail_closed(self):
        with self.assertRaises(InvalidAttempt):MainMTEngine().track(snapshot(),lambda:snapshot(seed=222),7,
            Policy(maximum_poll_gap=8),lambda:False,lambda x:None)
        with self.assertRaises(RNGStop):MainMTEngine().track(snapshot(),Mock(),7,Policy(),lambda:True,Mock())
    def test_early_arm_uses_measured_preparation_lead(self):
        s=snapshot();reads=iter([self.advance(s,n) for n in (1,3,7)])
        handoff=MainMTEngine().track(s,lambda:next(reads),20,Policy(),lambda:False,lambda x:None,
                                     target=40,preparation_lead=18)
        self.assertEqual(handoff.current_advance,3)
        self.assertEqual(handoff.arm_lead,18)
    def test_trigger_crossing_window(self):
        self.assertEqual([trigger_crossing_decision(n,10,2) for n in (7,9,10)],
                         ['WAIT','WAIT','SEND_A'])
        self.assertEqual(trigger_crossing_decision(11,10,2),'SEND_A')
        self.assertEqual(trigger_crossing_decision(12,10,2),'SEND_A')
        self.assertEqual(trigger_crossing_decision(13,10,2),'MISSED_TRIGGER')

class XYTransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.s=snapshot('test');self.route=Mock(target=656,target_name='Froakie')
        self.route.stop.return_value=False;self.route.reader.return_value=YES
        self.route.press.return_value={'hold_seconds':.1}
        self.pokemon=actual_from(generation_from_outputs(self.s,19,'Froakie'))
        self.route.wait_generated.return_value=Observation('STARTER_GENERATED','test',{'pokemon':self.pokemon})
        self.session=XYTriggerSession(self.route,YES,Mock(),{}, {},{},'test',self.tmp.name,100)
        def press(observation,button,before_keydown=None):
            if before_keydown:
                with patch.object(self.session.engine,'snapshot',return_value=self.s):before_keydown()
            return {'hold_seconds':.1}
        self.route.press.side_effect=press
    def capture(self):
        with patch('pokemon3ds_support.xy_rng_target.capture_live_mt_snapshot',return_value=self.s),\
             patch.object(self.session.engine,'snapshot',return_value=self.s):
            return self.session.snapshot_origin()
    def test_full_origin_before_single_guarded_a(self):
        self.capture();self.route.press.assert_not_called()
        self.assertTrue((Path(self.tmp.name)/'origin_mt.bin').exists())
        actual=self.session.trigger();self.route.press.assert_called_once_with(YES,'A',before_keydown=self.session._observe_trigger)
        self.assertEqual(actual.fields,self.pokemon)
        with self.assertRaises(InvalidAttempt):self.session.trigger()
    def test_snapshot_error_and_incoherent_state_send_no_input(self):
        with patch('pokemon3ds_support.xy_rng_target.capture_live_mt_snapshot',side_effect=ValueError('bad')):
            with self.assertRaises(ValueError):self.session.snapshot_origin()
        self.route.press.assert_not_called()
        with patch('pokemon3ds_support.xy_rng_target.capture_live_mt_snapshot',return_value=self.s),\
             patch.object(self.session.engine,'snapshot',return_value=snapshot('test',seed=9)):
            with self.assertRaisesRegex(InvalidAttempt,'Incoherent'):self.session.snapshot_origin()
        self.route.press.assert_not_called()
    def test_unknown_or_wrong_session_does_not_capture_or_trigger(self):
        self.route.reader.return_value=Observation('UNKNOWN','test',{})
        with self.assertRaises(InvalidAttempt):self.capture()
        self.route.press.assert_not_called()
    def test_non_normal_refused(self):
        self.session.speed=200
        with self.assertRaisesRegex(InvalidAttempt,'Normal'):self.capture()
        self.route.press.assert_not_called()
    def test_stop_before_trigger(self):
        self.capture();self.route.stop.return_value=True
        with self.assertRaises(RNGStop):self.session.trigger()
        self.route.press.assert_not_called()
    def test_actual_fields_require_complete_match(self):
        self.capture();generated=self.session.trigger()
        found=self.session.locate(self.s,generated,30,lambda:False)
        self.assertEqual(found.ec_advance,19)
        generated.fields=dict(generated.fields,pid=generated.fields['pid']^1)
        self.assertIsNone(self.session.locate(self.s,generated,30,lambda:False))
    def test_calibration_and_target_share_trigger_observation_reference(self):
        self.capture();rng=MT19937.from_bytes(self.s.state);rng.outputs(7)
        later=replace(self.s,state=rng.to_bytes())
        with patch.object(self.session.engine,'snapshot',return_value=later):
            self.session._observe_trigger()
        calibration=self.session.trigger_observation
        self.assertEqual(calibration.origin_advance,7)
        self.session.planned_trigger=7;self.session.last_tracked=later
        self.session.tracking_policy=Policy();self.session.tracking_handoff=TrackingHandoff(later,7,1,1,1,2)
        with patch.object(self.session.engine,'snapshot',return_value=later):
            self.session._observe_trigger()
        targeting=self.session.trigger_observation
        self.assertEqual(calibration.reference_point,targeting.reference_point)
        self.assertEqual(calibration.snapshot.state,targeting.snapshot.state)
        self.assertEqual(calibration.absolute_reference(12),19)
        self.assertEqual(targeting.absolute_reference(12),19)
    def test_new_pre_keydown_reference_passing_planned_point_skips(self):
        self.capture();self.session.planned_trigger=0;self.session.last_tracked=self.s
        self.session.tracking_policy=Policy();self.session.tracking_handoff=TrackingHandoff(self.s,0,1,1,1,2)
        rng=MT19937.from_bytes(self.s.state);rng.outputs(3);late=replace(self.s,state=rng.to_bytes())
        with patch.object(self.session.engine,'snapshot',return_value=late):
            with self.assertRaises(TargetSkipped):self.session._observe_trigger()
        self.route.press.assert_not_called()

    def test_armed_observer_waits_then_sends_at_exact_reference(self):
        self.capture();self.session.planned_trigger=6;self.session.target_advance=29
        self.session.last_tracked=self.s;self.session.tracking_policy=Policy()
        self.session.tracking_handoff=TrackingHandoff(self.s,0,2,4,2,10)
        states=[self._advanced(n) for n in (1,2,3,4,5,6)]
        with patch.object(self.session.engine,'snapshot',side_effect=states):self.session._observe_trigger()
        self.assertEqual(self.session.trigger_observation.origin_advance,6)
        self.assertEqual([x['decision'] for x in self.session.trigger_trace],['WAIT','WAIT','SEND_A'])

    def test_armed_observer_accepts_small_crossing_and_rejects_large(self):
        self.capture();self.session.planned_trigger=5;self.session.target_advance=20
        self.session.last_tracked=self.s;self.session.tracking_policy=Policy()
        self.session.tracking_handoff=TrackingHandoff(self.s,0,2,4,2,10)
        with patch.object(self.session.engine,'snapshot',side_effect=[self._advanced(4),self._advanced(6)]):
            self.session._observe_trigger()
        self.assertEqual(self.session.trigger_observation.origin_advance,6)
        self.assertEqual(self.session.trigger_trace[-1]['decision'],'SEND_A')
        self.session.trigger_observation=None;self.session.trigger_trace=[]
        with patch.object(self.session.engine,'snapshot',side_effect=[self._advanced(5),self._advanced(8)]):
            with self.assertRaisesRegex(TargetSkipped,'MISSED_TRIGGER'):self.session._observe_trigger()
        self.assertEqual(self.session.trigger_trace[-1]['decision'],'MISSED_TRIGGER')

    def _advanced(self,n):
        rng=MT19937.from_bytes(self.s.state);rng.outputs(n);return replace(self.s,state=rng.to_bytes())

if __name__=='__main__':unittest.main()
