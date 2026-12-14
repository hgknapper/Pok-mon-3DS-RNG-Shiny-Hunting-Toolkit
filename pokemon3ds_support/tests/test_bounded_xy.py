import unittest
from unittest.mock import Mock
from pokemon3ds_support.bounded_xy import OneRoute,CodeCache,RouteReader
from pokemon3ds_support.state_observer import Observation,ManualMode
from pokemon3ds_support.tests.test_final_yes import CORE,EMPTY,PROFILE,TRAINER
from pokemon3ds_support.tests.test_starter_selector import Memory

class BoundedTests(unittest.TestCase):
    def test_unknown_polled_without_input_until_ready(self):
        r=Mock(side_effect=[Observation('UNKNOWN','s'),Observation('DIALOGUE_BUSY','s'),Observation('DIALOGUE_READY','s')]);c=Mock()
        route=OneRoute(r,c,sleep=lambda _:None)
        self.assertEqual(route.wait(lambda o:o.state=='DIALOGUE_READY').state,'DIALOGUE_READY');c.press.assert_not_called()
    def test_unknown_timeout_no_input(self):
        r=Mock(return_value=Observation('UNKNOWN','s'));c=Mock()
        with self.assertRaises(ManualMode):OneRoute(r,c,clock=Mock(side_effect=[0,0,20]),sleep=lambda _:None).wait(lambda _:True,1)
        c.press.assert_not_called()
    def test_pre_input_unknown_blocks(self):
        r=Mock(return_value=Observation('UNKNOWN','s'));c=Mock()
        with self.assertRaises(ManualMode):OneRoute(r,c).press(Observation('DIALOGUE_READY','s'),'A')
        c.press.assert_not_called()
    def test_generation_torn_empty_then_valid_no_input(self):
        r=Mock(profile=PROFILE);r.g.read.side_effect=[EMPTY,CORE,EMPTY,EMPTY,CORE,CORE]
        r.generated_starter.return_value=Observation('STARTER_GENERATED','s',{'pokemon':{'shiny':False}})
        c=Mock();route=OneRoute(r,c,sleep=lambda _:None)
        self.assertEqual(route.wait_generated().state,'STARTER_GENERATED');c.press.assert_not_called()
        r.generated_starter.assert_called_once_with((CORE,CORE))
    def test_generation_stable_invalid_stops(self):
        r=Mock(profile=PROFILE);r.g.read.side_effect=[CORE,CORE];r.generated_starter.return_value=Observation('UNKNOWN','s')
        c=Mock()
        with self.assertRaises(ManualMode):OneRoute(r,c).wait_generated()
        c.press.assert_not_called()
    def test_cache_only_code_and_reset(self):
        g=Mock();g.read.return_value=b'test';cache=CodeCache(g,PROFILE)
        key=next(iter(cache.module));cache.read(*key);cache.read(*key);self.assertEqual(g.read.call_count,1)
        cache.new_process();cache.read(*key);self.assertEqual(g.read.call_count,2)
        cache.read(0x8000000,4);cache.read(0x8000000,4);self.assertEqual(g.read.call_count,4)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_real_confirmation_unchanged_with_cached_reader(self):
        g=Memory('27_reopen_confirmation');cache=CodeCache(g,PROFILE);r=RouteReader(cache,TRAINER,'s',PROFILE)
        e=g.e;r.type_name=lambda a:{e['manager']:'N10gamesystem15GameProcManagerE',e['process']:'N3app11poke3select4ProcE'}.get(a)
        self.assertEqual(r().state,'CONFIRM_MENU_YES');self.assertEqual(r().state,'CONFIRM_MENU_YES')
    def test_stop_no_input(self):
        c=Mock()
        with self.assertRaises(ManualMode):OneRoute(Mock(),c,stop=lambda:True).wait(lambda _:True)
        c.press.assert_not_called()
    @unittest.skip("Private live event log excluded from public distribution")
    def test_live_missed_dialogue_edge_stops_without_second_a(self):
        import json
        from pathlib import Path
        from pokemon3ds_support.bounded_xy import signature
        root=Path(__file__).resolve().parents[1]/'captures/bounded_run_20260922'
        rows=[json.loads(x) for x in max(root.glob('events_*.jsonl')).read_text().splitlines()]
        last_input=max(x['time'] for x in rows if x['kind']=='input')
        states=[x['data'] for x in rows if x['kind']=='state' and x['time']>last_input]
        self.assertEqual([x['state'] for x in states],['UNKNOWN','DIALOGUE_READY'])
        observations=[Observation(x['state'],'s',x['evidence']) for x in states]
        r=Mock(side_effect=observations);c=Mock()
        route=OneRoute(r,c,clock=Mock(side_effect=[0,0,1,11]),sleep=lambda _:None)
        old=signature(observations[-1])
        with self.assertRaises(ManualMode):route.wait(lambda n:signature(n)!=old,10)
        c.press.assert_not_called()
