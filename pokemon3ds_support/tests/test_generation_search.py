import unittest
from dataclasses import replace
from unittest.mock import Mock

from pokemon3ds_support.generation_policy import (
    EncounterModifiers,GenerationPolicy,ModifierFact,ModifierState,PIDRollPolicy,
    PredictionUnavailable,ShinyProbe,detect_available_modifiers,xy_starter_modifiers)
from pokemon3ds_support.rng import MT19937
from pokemon3ds_support.starter_model import (
    MTSnapshot,PROGRESSIVE_SEARCH_HORIZONS,StarterCandidate,StarterFilter,
    XYStarterGenerationPolicy,progressive_search_starter_targets,
    search_starter_targets,starter_candidate_from_outputs)


def snapshot(tid=1,sid=2):
    return MTSnapshot('X','1.5','XY_X_1.5','session','Trainer',tid,sid,0,
                      MT19937.seeded(12345).to_bytes(),0)


class ModifierPolicyTests(unittest.TestCase):
    def test_explicit_states_are_distinct(self):
        states={ModifierFact.true().state,ModifierFact.false().state,
                ModifierFact.unknown().state,ModifierFact.not_applicable().state}
        self.assertEqual(states,set(ModifierState))
        with self.assertRaises(ValueError):ModifierFact(ModifierState.UNKNOWN,False)

    def test_unverified_detectors_stay_unknown(self):
        detected=detect_available_modifiers(save={'bag':'unverified'},party=[{'nature':'Adamant'}])
        self.assertIs(detected.shiny_charm.state,ModifierState.UNKNOWN)
        self.assertIs(detected.lead_ability.state,ModifierState.UNKNOWN)

    def test_xy_starter_policy_is_single_pid_and_masuda_is_na(self):
        policy=XYStarterGenerationPolicy();policy.validate()
        self.assertEqual(policy.pid_offsets,(1,))
        self.assertEqual(policy.modifiers.shiny_roll_count.value,1)
        self.assertIs(policy.modifiers.masuda_active.state,ModifierState.NOT_APPLICABLE)

    def test_shiny_charm_fact_does_not_change_starter_pid_semantics(self):
        detected=replace(detect_available_modifiers(),shiny_charm=ModifierFact.true('fixture'))
        policy=XYStarterGenerationPolicy(xy_starter_modifiers(detected))
        outputs=[5,0x12345678]+[0]*8
        self.assertEqual(policy.probe_shiny(outputs,1,2).final_pid,outputs[1])
        self.assertEqual(policy.pid_offsets,(1,))

    def test_shiny_lock_and_unknown_required_fact_fail_closed(self):
        locked=replace(xy_starter_modifiers(),shiny_locked=ModifierFact.true('fixture'))
        with self.assertRaisesRegex(PredictionUnavailable,'SHINY_LOCKED'):
            progressive_search_starter_targets(snapshot(),0,policy=XYStarterGenerationPolicy(locked),horizons=(10,))
        class NeedsChain(XYStarterGenerationPolicy):
            required_modifiers=('fishing_chain',)
        with self.assertRaisesRegex(PredictionUnavailable,'fishing_chain'):
            progressive_search_starter_targets(snapshot(),0,policy=NeedsChain(EncounterModifiers()),horizons=(10,))

    def test_synthetic_multiple_pid_rolls_need_no_core_change(self):
        policy=PIDRollPolicy((1,2),'first_shiny_else_last')
        tid=sid=0;nonshiny=0x00100000;shiny=0x00000000
        probe=policy.probe_shiny([9,nonshiny,shiny],tid,sid)
        self.assertTrue(probe.shiny);self.assertEqual(probe.final_pid,shiny)
        self.assertEqual(probe.rolls_checked,2)

    def test_synthetic_multiple_roll_policy_runs_through_core_search(self):
        base=MT19937.seeded(12345);outputs=base.outputs(10)
        sid=(outputs[2]>>16)^(outputs[2]&0xFFFF)
        s=snapshot(0,sid)
        class TwoRoll(PIDRollPolicy):
            required_modifiers=()
            def __init__(self):super().__init__((1,2),'first_shiny_else_last',EncounterModifiers())
            def build_candidate(self,values,advance,snapshot,target,probe):
                return starter_candidate_from_outputs(values,advance,snapshot.tid,snapshot.sid,target,
                    final_pid=probe.final_pid,profile=snapshot.profile,game=snapshot.game,
                    revision=snapshot.revision,session_id=snapshot.session_id)
        result=progressive_search_starter_targets(s,policy=TwoRoll(),horizons=(1,))
        self.assertEqual(result.status,'FOUND');self.assertEqual(result.candidate.pid,outputs[2])

    def test_guaranteed_iv_rule_is_adapter_owned_fact(self):
        modifiers=replace(EncounterModifiers(),guaranteed_perfect_ivs=ModifierFact.true('synthetic adapter',3))
        policy=PIDRollPolicy((1,),modifiers=modifiers)
        self.assertEqual(policy.modifiers.guaranteed_perfect_ivs.value,3)


class FakeStream:
    instances=[];target=None
    def __init__(self,snapshot,start,filters,target,policy,predicate,stop):
        self.cursor=start;self.examined=0;self.shiny_candidates_seen=0;self.iv_evaluations=0
        self.iv_qualified_shiny_candidates=0
        self.calls=[];FakeStream.instances.append(self)
    def scan_to(self,end):
        begin=self.cursor;self.calls.append((begin,end))
        if FakeStream.target is not None and begin<=FakeStream.target<end:
            self.examined+=FakeStream.target-begin+1;self.cursor=FakeStream.target
            return Mock(ec_advance=FakeStream.target)
        self.examined+=end-begin;self.cursor=end;return None


class ProgressiveSearchTests(unittest.TestCase):
    def setUp(self):FakeStream.instances=[];FakeStream.target=None

    def run_fake(self,**kwargs):
        return progressive_search_starter_targets(snapshot(),stream_factory=FakeStream,
            policy=XYStarterGenerationPolicy(),**kwargs)

    def test_exact_stage_sequence_and_no_rescan(self):
        result=self.run_fake()
        self.assertEqual(result.status,'NO_TARGET_IN_SESSION_RANGE')
        self.assertEqual([end for _,end in FakeStream.instances[-1].calls],list(PROGRESSIVE_SEARCH_HORIZONS))
        self.assertEqual(FakeStream.instances[-1].calls[0],(0,50_000))
        self.assertTrue(all(left==previous for (left,_),(_,previous) in
                            zip(FakeStream.instances[-1].calls[1:],FakeStream.instances[-1].calls)))
        self.assertEqual(result.examined,100_000_000)

    def test_target_returns_in_earliest_stage(self):
        FakeStream.target=12
        result=self.run_fake()
        self.assertEqual(result.candidate.ec_advance,12)
        self.assertEqual(FakeStream.instances[-1].calls,[(0,50_000)])

    def test_stage_boundary_checked_once(self):
        FakeStream.target=50_000
        result=self.run_fake()
        self.assertEqual(result.candidate.ec_advance,50_000)
        self.assertEqual(FakeStream.instances[-1].calls[:2],[(0,50_000),(50_000,250_000)])

    def test_safe_minimum_is_first_cursor(self):
        self.run_fake(minimum_advance=123)
        self.assertEqual(FakeStream.instances[-1].calls[0],(123,50_000))

    def test_progress_fields_are_structured(self):
        events=[]
        self.run_fake(horizons=(10,20),progress=events.append)
        self.assertEqual(events[0]['range_start'],0);self.assertEqual(events[0]['range_end'],10)
        self.assertIn('shiny_candidates_seen',events[-1]);self.assertIn('iv_evaluations',events[-1])
        self.assertIn('iv_qualified_shiny_candidates',events[-1])
        self.assertIn('candidates_per_second',events[-1])

    def test_stop_interrupts_real_stream(self):
        with self.assertRaises(InterruptedError):
            progressive_search_starter_targets(snapshot(),stop=lambda:True,horizons=(10,))

    def test_real_search_buffer_is_bounded(self):
        from pokemon3ds_support.starter_model import _StarterSearchStream
        stream=_StarterSearchStream(snapshot(),0,StarterFilter(),'Froakie',
                                    XYStarterGenerationPolicy(),lambda _:False,lambda:False)
        stream.scan_to(5_000);stream.scan_to(10_000)
        self.assertEqual((len(stream.window),stream.window.maxlen),(10,10))
        expected=MT19937.seeded(12345).outputs(10_001)[-1]
        self.assertEqual(stream.window[0],expected)


class CountingPolicy(XYStarterGenerationPolicy):
    def __init__(self,shiny):super().__init__();self.shiny=shiny;self.builds=0
    def probe_shiny(self,outputs,tid,sid):
        pid=((tid^sid^(0 if self.shiny else 16))<<16)&0xFFFFFFFF
        return ShinyProbe(pid,0 if self.shiny else 16,self.shiny,1,(pid,))
    def build_candidate(self,outputs,advance,snapshot,target,probe):
        self.builds+=1
        return super().build_candidate(outputs,advance,snapshot,target,probe)


class ShinyFirstTests(unittest.TestCase):
    def test_nonshiny_positions_never_evaluate_ivs(self):
        policy=CountingPolicy(False)
        result=progressive_search_starter_targets(snapshot(),policy=policy,horizons=(100,))
        self.assertEqual((result.examined,result.iv_evaluations,policy.builds),(100,0,0))

    def test_shiny_then_evaluates_ivs(self):
        policy=CountingPolicy(True)
        result=progressive_search_starter_targets(snapshot(),policy=policy,horizons=(1,))
        self.assertEqual((result.status,result.iv_evaluations,policy.builds),('FOUND',1,1))

    def test_shiny_insufficient_ivs_is_skipped(self):
        policy=CountingPolicy(True)
        result=progressive_search_starter_targets(snapshot(),filters=StarterFilter(minimum_perfect_ivs=6),
                                                   policy=policy,horizons=(20,))
        self.assertEqual(result.status,'NO_TARGET_IN_SESSION_RANGE')
        self.assertEqual(result.iv_evaluations,20)

    def test_real_stream_iv_evaluations_equal_only_shiny_positions(self):
        result=search_starter_targets(snapshot(),99_999,StarterFilter(),predicate=lambda _:False)
        self.assertEqual(result.examined,100_000)
        self.assertEqual(result.iv_evaluations,result.shiny_candidates_seen)
        self.assertLess(result.iv_evaluations,result.examined//100)

    def test_current_xy_result_is_unchanged(self):
        result=search_starter_targets(snapshot(tid=12345,sid=20255),20_000,target='Froakie')
        self.assertEqual(result.candidate.ec_advance,1197)
