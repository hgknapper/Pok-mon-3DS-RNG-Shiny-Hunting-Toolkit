import threading,time,unittest
from unittest.mock import Mock
from pokemon3ds_support.dialogue_edge import DialogueEdge
from pokemon3ds_support.state_observer import ManualMode

class EdgeTests(unittest.TestCase):
    def test_observes_busy_during_blocking_key_hold(self):
        flag=[1];release=Mock();valid=Mock()
        def press():
            flag[0]=0;time.sleep(.025);flag[0]=1;time.sleep(.025)
        watcher=DialogueEdge(lambda:flag[0],valid)
        result=watcher.transact(press,release,timeout=.2)
        self.assertEqual([v for t,v in result['edges']],[1,0,1]);release.assert_called_once()
    def test_ready_after_a_without_edge_fails(self):
        press=Mock();release=Mock()
        with self.assertRaisesRegex(ManualMode,'No observed'):DialogueEdge(lambda:1,lambda:None).transact(press,release,timeout=.03)
        press.assert_called_once();release.assert_called_once()
    def test_invalid_precondition_never_inputs(self):
        press=Mock();release=Mock()
        with self.assertRaises(ManualMode):DialogueEdge(lambda:0,lambda:None).transact(press,release)
        press.assert_not_called();release.assert_called_once()
    def test_read_error_releases(self):
        read=Mock(side_effect=ConnectionError('lost'));press=Mock();release=Mock()
        with self.assertRaises(ConnectionError):DialogueEdge(read,lambda:None).transact(press,release)
        press.assert_not_called();release.assert_called_once()
    def test_invalid_anchor_after_edge_stops(self):
        flag=[1];valid=Mock(side_effect=[None,ManualMode('invalid')]);release=Mock()
        def press():flag[0]=0;time.sleep(.02)
        with self.assertRaises(ManualMode):DialogueEdge(lambda:flag[0],valid).transact(press,release)
        release.assert_called_once()
    def test_input_error_cancels_watcher(self):
        release=Mock()
        with self.assertRaises(OSError):DialogueEdge(lambda:1,lambda:None).transact(Mock(side_effect=OSError('input')),release)
        release.assert_called_once()
    def test_menu_hint_requires_falling_edge(self):
        flag=[1];release=Mock()
        def press():flag[0]=0
        r=DialogueEdge(lambda:flag[0],lambda:None,transition_hint=lambda:True).transact(press,release,timeout=.4)
        self.assertTrue(r['fell']);self.assertFalse(r['rose'])
    def test_stop_before_input(self):
        press=Mock();release=Mock()
        with self.assertRaises(ManualMode):DialogueEdge(lambda:1,lambda:None,stop=lambda:True).transact(press,release)
        press.assert_not_called();release.assert_called_once()
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_real_resumed_event_edges_and_generated_core(self):
        import json
        from pathlib import Path
        from pokemon3ds_support.encounter import generated_starter_core
        root=Path(__file__).resolve().parents[1]/'captures/fast_dialogue_20260922'
        report=json.loads((root/'result.json').read_text())
        self.assertEqual((report['status'],report['f6'],report['dialogue_inputs']),('PASS',0,22))
        edges=report['edge_transactions'];self.assertEqual(sum(e['rose'] for e in edges),19)
        for e in edges:
            self.assertTrue(e['fell']);self.assertIsNone(e['error'])
            self.assertEqual([v for t,v in e['edges']],[1,0,1] if e['rose'] else [1,0])
            self.assertEqual(sorted(t for t,v in e['edges']),[t for t,v in e['edges']])
        a=(root/'froakie_first.bin').read_bytes();b=(root/'froakie_second.bin').read_bytes()
        self.assertEqual(generated_starter_core(a,b,dict(name='Tests',tid=12345,sid=20255)),report['pokemon'])
        self.assertEqual(report['inputs'],28);self.assertTrue(report['save_unchanged'])
