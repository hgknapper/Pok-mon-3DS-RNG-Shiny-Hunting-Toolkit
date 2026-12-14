"""Stored route evidence plus synthetic lifecycle mutations of a real pane.

No live gameplay. Relocated/reclaimed object scenarios below are synthetic; old
GUI logs establish the interrupted handoff but did not capture replacement RAM.
"""
import json
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from pokemon3ds_support.bounded_xy import DialoguePaneBinding
from pokemon3ds_support.dialogue_edge import DialogueAnchorChanged,DialogueEdge
from pokemon3ds_support.state_observer import ManualMode,Observation
from pokemon3ds_support.tests.test_dialogue_pane import Memory
from pokemon3ds_support.hunt_runtime_summary import summary

ROOT=Path(__file__).resolve().parents[1]/'captures'

class PaneBindingTests(unittest.TestCase):
    def binding(self):
        memory=Memory();reader=memory.reader();initial=reader()
        binding=DialoguePaneBinding(reader,initial,lambda:False,sleep=lambda _:None)
        return memory,reader,binding
    @staticmethod
    def change():return DialogueAnchorChanged({'field':'pane.type','expected':1,'actual':0})
    def replace(self,memory,binding,bit):
        old=binding.p['child'];new=0x08512000
        for address in list(memory.data):
            if old<=address<old+0x100:memory.data[new+address-old]=memory.data[address]
        memory.word(binding.p['root']+0x14,new+4)
        memory.word(new+4,binding.p['root']+0x14)
        memory.word(new+0x14,new+0x14)
        memory.word(old,0);memory.put(new+0xb7,bytes([bit]))
        return new
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_rebind_uses_full_captured_tree_and_stable_duplicate_reads(self):
        g,r,b=self.binding();new=self.replace(g,b,0)
        with self.assertRaises(DialogueAnchorChanged) as failure:b.validate()
        self.assertEqual(failure.exception.detail['field'],'pane.type')
        result=b.recover(failure.exception)
        self.assertEqual(result,dict(kind='REBOUND',bit=0,child=new));b.validate()
        self.assertEqual(len(b.diagnostics[-1]['observations']),2)
        self.assertIn((new+0xb7,17),g.calls)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_ready_replacement_is_only_baseline(self):
        g,r,b=self.binding();new=self.replace(g,b,1)
        result=b.recover(self.change())
        self.assertEqual((result['kind'],result['bit'],result['child']),('REBOUND',1,new))
        self.assertNotIn('rose',result)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_changed_marker_link_identified(self):
        g,r,b=self.binding();g.word(b.p['message_manager']+0x34,0)
        with self.assertRaises(DialogueAnchorChanged) as e:b.validate()
        self.assertEqual(e.exception.detail['field'],'manager.marker')
        self.assertEqual(e.exception.detail['actual'],0)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_invalid_type_name_pointer_fingerprint_all_remain_unknown(self):
        for corruption in ('type','name','pointer','fingerprint'):
            with self.subTest(corruption=corruption):
                g,r,b=self.binding();new=self.replace(g,b,0)
                if corruption=='type':g.word(new,0)
                elif corruption=='name':g.put(new+0xb8,b'xx')
                elif corruption=='pointer':g.word(b.p['message_manager']+0x34,0)
                else:g.put(0x73a840,bytes([g.data[0x73a840]^1]))
                with self.assertRaises(ManualMode):b.recover(self.change(),max_reads=3)
                self.assertEqual(b.diagnostics[-1]['result'],'UNKNOWN')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_unstable_new_pointer_chain_cannot_rebind(self):
        g,r,b=self.binding();new=self.replace(g,b,0);original=r.snapshot
        def changing():
            result=original();g.put(new+0xb7,bytes([1-g.read(new+0xb7,1)[0]]));return result
        r.snapshot=changing
        with self.assertRaisesRegex(ManualMode,'timeout'):b.recover(self.change(),max_reads=3)
        self.assertEqual(b.p['child'],0x0850fc4c)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_stop_and_session_profile_change_refuse_resolution(self):
        for change in ('stop','session','profile'):
            g,r,b=self.binding()
            if change=='stop':b.stop=lambda:True
            elif change=='session':r.session='different'
            else:r.profile={**r.profile,'id':'XY_X_1.0'}
            with self.subTest(change=change),self.assertRaises(ManualMode):b.recover(self.change())
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_stale_result_session_refused(self):
        g,r,b=self.binding();b.reader=Mock(return_value=Observation('DIALOGUE_READY','other',b.original.evidence))
        b.reader.session=b.session;b.reader.profile=r.profile
        with self.assertRaisesRegex(ManualMode,'Stale'):b.recover(self.change())
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_unknown_bound_and_disconnect_fail_closed(self):
        for disconnect in (False,True):
            g,r,b=self.binding();fake=Mock(return_value=Observation('UNKNOWN',b.session,{'reason':'transition'}))
            fake.session=b.session;fake.profile=r.profile;b.reader=fake
            if disconnect:fake.side_effect=ConnectionError('lost GDB')
            with self.assertRaises((ManualMode,ConnectionError)):b.recover(self.change(),max_reads=3)
            self.assertEqual(fake.call_count,1 if disconnect else 3)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_same_session_stable_known_handoff(self):
        g,r,b=self.binding();handoff=Observation('STARTER_SELECT_READY',b.session,
            {'process_type':'N3app11poke3select4ProcE','starter_selector':{'index':3}})
        fake=Mock(side_effect=[Observation('UNKNOWN',b.session),handoff,handoff])
        fake.session=b.session;fake.profile=r.profile;fake.u32=r.u32;b.reader=fake
        result=b.recover(self.change())
        self.assertEqual(result,dict(kind='HANDOFF',state='STARTER_SELECT_READY'))
        self.assertEqual(b.p['child'],0x0850fc4c)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_different_application_root_rejected(self):
        g,r,b=self.binding();g.word(0x5eda08,0x08100000)
        fake=Mock(return_value=Observation('STARTER_SELECT_READY',b.session,{'process_type':'N3app11poke3select4ProcE'}))
        fake.session=b.session;fake.profile=r.profile;fake.u32=r.u32;b.reader=fake
        with self.assertRaisesRegex(ManualMode,'root changed'):b.recover(self.change())
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_teardown_bound_covers_recorded_remaining_transition(self):
        # Old failures occur ~2.8s after fall; successful selector-ready logs
        # occur ~5.7-5.9s after fall. A 1.5s grace would stop prematurely.
        g,r,b=self.binding();now=[0.0];b.clock=lambda:now[0]
        b.sleep=lambda seconds:now.__setitem__(0,now[0]+seconds)
        busy=Observation('STARTER_SELECT_BUSY',b.session,{'process_type':'N3app11poke3select4ProcE'})
        ready=Observation('STARTER_SELECT_READY',b.session,{'process_type':'N3app11poke3select4ProcE'})
        fake=Mock(side_effect=lambda:busy if now[0]<3.2 else ready)
        fake.session=b.session;fake.profile=r.profile;fake.u32=r.u32;b.reader=fake
        self.assertEqual(b.recover(self.change())['kind'],'HANDOFF')
        self.assertLess(now[0],4);self.assertLessEqual(fake.call_count,160)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_unexpected_semantic_state_is_not_a_handoff(self):
        g,r,b=self.binding();fake=Mock(return_value=Observation('TITLE',b.session))
        fake.session=b.session;fake.profile=r.profile;b.reader=fake
        with self.assertRaisesRegex(ManualMode,'Unexpected'):b.recover(self.change())

class EdgeRebindingTests(unittest.TestCase):
    def exercise(self,replacement,*,new_rise=False,stop_on_resolve=False):
        flag=[1];stale=[False];stopped=threading.Event();release=Mock()
        def valid():
            if stale[0]:raise DialogueAnchorChanged({'field':'pane.type'})
        def recover(exc):
            stale[0]=False
            if stop_on_resolve:stopped.set()
            if replacement=='handoff':return {'kind':'HANDOFF','state':'STARTER_SELECT_READY'}
            flag[0]=replacement
            return {'kind':'REBOUND','bit':replacement,'child':123}
        watcher=DialogueEdge(lambda:flag[0],valid,stopped.is_set,poll_interval=.0005,recover_anchor=recover)
        def press():
            flag[0]=0;deadline=time.monotonic()+.5
            while not watcher.fell and time.monotonic()<deadline:time.sleep(.001)
            self.assertTrue(watcher.fell)
            stale[0]=True;flag[0]=1
            if new_rise:
                while not watcher.recoveries and time.monotonic()<deadline:time.sleep(.001)
                flag[0]=1
        if stop_on_resolve:
            with self.assertRaises(ManualMode):watcher.transact(press,release,timeout=.08)
            result=None
        else:result=watcher.transact(press,release,timeout=.08)
        release.assert_called_once();return watcher,result
    def test_stale_rise_menu_handoff_has_no_fabricated_edge(self):
        w,result=self.exercise('handoff')
        self.assertEqual([v for _,v in w.edges],[1,0]);self.assertFalse(result['rose'])
        self.assertEqual(w.handoff_state,'STARTER_SELECT_READY')
    def test_ready_replacement_does_not_count_as_rise(self):
        w,result=self.exercise(1)
        self.assertFalse(result['rose']);self.assertEqual([v for _,v in w.edges],[1,0])
    def test_busy_replacement_requires_actual_new_rise(self):
        w,result=self.exercise(0,new_rise=True)
        self.assertTrue(result['rose']);self.assertEqual([v for _,v in w.edges],[1,0,1])
        self.assertEqual(w.recoveries[0]['bit'],0)
    def test_stop_during_resolution_releases(self):self.exercise('handoff',stop_on_resolve=True)
    def test_no_recovery_before_real_fall(self):
        flag=[1];release=Mock();recovery=Mock();count=[0]
        def valid():
            count[0]+=1
            if count[0]>1:raise DialogueAnchorChanged({'field':'pane.type'})
        w=DialogueEdge(lambda:flag[0],valid,recover_anchor=recovery)
        with self.assertRaises(DialogueAnchorChanged):w.transact(lambda:flag.__setitem__(0,0),release,timeout=.1)
        recovery.assert_not_called();release.assert_called_once()
    def test_invalid_initial_anchor_sends_zero_input(self):
        press=Mock();release=Mock();recovery=Mock()
        w=DialogueEdge(lambda:1,Mock(side_effect=DialogueAnchorChanged({'field':'pane.type'})),recover_anchor=recovery)
        with self.assertRaises(DialogueAnchorChanged):w.transact(press,release)
        press.assert_not_called();recovery.assert_not_called();release.assert_called_once()

class StoredHandoffTests(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_two_real_failures_fell_before_stale_rise_validation(self):
        for name in ('gui_20260922T210539_b3ab85a7','gui_20260922T211037_8a87d106'):
            rows=[json.loads(l) for l in (ROOT/name/'events.jsonl').read_text().splitlines()]
            inputs=[r['data'] for r in rows if r['kind']=='input_intent']
            edge=[r['data'] for r in rows if r['kind']=='dialogue_edges'][-1]
            self.assertEqual((inputs[-1]['number'],inputs[-1]['button']),(28,'A'))
            self.assertTrue(edge['fell']);self.assertFalse(edge['rose'])
            self.assertEqual([v for _,v in edge['edges']],[1,0])
            self.assertEqual(edge['direct_samples'][-1]['bit'],1)
            self.assertEqual(edge['error'],'Wait-mark anchor/type changed; UNKNOWN')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_five_previous_successes_used_input28_for_selector_handoff(self):
        rows=[json.loads(l) for l in (ROOT/'gui_20260922T203052_106da259/events.jsonl').read_text().splitlines()]
        matched=0
        for i,row in enumerate(rows):
            if row['kind']!='input_intent' or row['data']['number']!=28:continue
            after=rows[i+1:];edge=next(r['data'] for r in after if r['kind']=='dialogue_edges')
            state=next(r['data'] for r in after if r['kind']=='state')
            self.assertTrue(edge['fell']);self.assertFalse(edge['rose']);self.assertIsNone(edge['error'])
            self.assertEqual(state['state'],'STARTER_SELECT_READY');matched+=1
        self.assertEqual(matched,5)
    def test_copy_summary_contains_concise_resolution(self):
        report=summary({'dialogue_edge':{'anchor_resolution':[{'change':{'field':'pane.type'},'result':'HANDOFF','state':'STARTER_SELECT_READY'}]}})
        self.assertIn('pane.type',report);self.assertIn('HANDOFF',report);self.assertIn('NOT an edge',report)
