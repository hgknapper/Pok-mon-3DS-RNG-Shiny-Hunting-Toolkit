import json,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch

from pokemon3ds_support.rng import MT19937
from pokemon3ds_support.starter_model import MTSnapshot,generation_from_outputs
from pokemon3ds_support.rng_calibration import (
    CalibrationMatch,CalibrationStore,CalibrationTransaction,locate_generated_starter)
from pokemon3ds_support.state_observer import ManualMode,Observation
from pokemon3ds_support.bounded_xy import OneRoute

YES=Observation('CONFIRM_MENU_YES','test',{'starter_selector':dict(
    selected_starter='FROAKIE',selected_species=656,index=2,
    confirmation=dict(cursor=0,menu_phase=1,accepted=0))})

def snapshot(session='session-a',seed=123,tid=12345,sid=20255):
    return MTSnapshot('X','1.5','XY_X_1.5',session,'Tests',tid,sid,0x08C52848,
                      MT19937.seeded(seed).to_bytes(),1.0)

def actual_from(candidate,shiny=None):
    p=candidate.to_dict();p.update(species=656,ot='Tests',tid=candidate.tid,sid=candidate.sid,
                                   egg=False,shiny=candidate.shiny if shiny is None else shiny)
    return p

class MatchTests(unittest.TestCase):
    def test_live_target_execution_enabled_only_with_verified_v2_reference(self):
        profile=json.loads((Path(__file__).resolve().parents[1]/'profiles/XY_X_1.5.json').read_text())
        self.assertTrue(profile['starter_field_model']['live_target_execution'])
        self.assertTrue(profile['automatic_rng']['trigger_reference_live_verified'])
        self.assertEqual(profile['automatic_rng']['minimum_samples'],2)
        self.assertEqual(profile['automatic_rng']['maximum_target_attempts'],10)
        self.assertEqual(profile['starter_field_model']['calibration_speed_percent'],100)
    def test_unique_same_session_full_reconstruction(self):
        s=snapshot();candidate=generation_from_outputs(s,7,'Froakie');actual=actual_from(candidate)
        found=locate_generated_starter(s,actual,'Froakie','session-a',20)
        self.assertEqual(found.status,'EXACT');self.assertEqual(found.candidate.ec_advance,7)
        self.assertEqual((found.candidate.ec,found.candidate.pid),(actual['ec'],actual['pid']))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_preserved_real_x15_froakie_capture(self):
        root=Path(__file__).resolve().parents[1]/'captures/x15_20260921T164202Z'
        state=(root/'generation_normalized/froakie_generate_00_mt.bin').read_bytes()
        actual=json.loads((root/'froakie_analysis.json').read_text())['froakie'][0]
        s=MTSnapshot('X','1.5','XY_X_1.5','real-x15','Tests',12345,20255,0x08C52848,state,1.0)
        found=locate_generated_starter(s,actual,'Froakie','real-x15',400)
        self.assertEqual(found.status,'EXACT');self.assertEqual(found.candidate.ec_advance,351)

    def test_same_session_required(self):
        s=snapshot();actual=actual_from(generation_from_outputs(s,0,'Froakie'))
        with self.assertRaisesRegex(ValueError,'session'):locate_generated_starter(s,actual,'Froakie','another',10)

    def test_ec_only_or_wrong_iv_nature_is_rejected(self):
        s=snapshot();actual=actual_from(generation_from_outputs(s,5,'Froakie'))
        actual['ivs']=dict(actual['ivs'],HP=(actual['ivs']['HP']+1)%32)
        result=locate_generated_starter(s,actual,'Froakie','session-a',20)
        self.assertEqual(result.status,'NO MATCH');self.assertGreaterEqual(result.ec_only_matches,1)
        actual=actual_from(generation_from_outputs(s,5,'Froakie'));actual['nature']='Hardy' if actual['nature']!='Hardy' else 'Bold'
        self.assertEqual(locate_generated_starter(s,actual,'Froakie','session-a',20).status,'NO MATCH')

    def test_bound_is_respected_and_no_match_clean(self):
        s=snapshot();actual=actual_from(generation_from_outputs(s,11,'Froakie'))
        self.assertEqual(locate_generated_starter(s,actual,'Froakie','session-a',10).status,'NO MATCH')
        self.assertEqual(locate_generated_starter(s,actual,'Froakie','session-a',11).candidate.ec_advance,11)

class StoreTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.store=CalibrationStore(self.tmp.name)
    def record(self,s,i,value):return dict(sample_id=f'id{i}',profile=s.profile,session_id=s.session_id,exact_match=True,ec_advance=value)
    def test_append_only_and_snapshot_preserved(self):
        s=snapshot();saved,path=self.store.append(s,self.record(s,1,8))
        self.assertTrue(path.exists());self.assertEqual((path.parent/saved['pre_confirm_snapshot_file']).read_bytes(),s.state)
        with self.assertRaises(FileExistsError):self.store.append(s,self.record(s,1,9))
        self.assertEqual(json.loads(path.read_text())['ec_advance'],8)
    def test_statistics_one_two_three(self):
        s=snapshot()
        expected=[('INITIAL SAMPLE',3,3,3),('INSUFFICIENT',3,5,4),('OBSERVED — TARGET EXECUTION DISABLED',3,9,5)]
        for i,(value,row) in enumerate(zip((3,5,9),expected),1):
            self.store.append(s,self.record(s,i,value));stats=self.store.statistics(s.profile)
            self.assertEqual((stats['status'],stats['minimum'],stats['maximum'],stats['median']),row)
        self.assertEqual(stats['sample_count'],3);self.assertEqual(stats['range'],6)
        self.assertEqual(stats['live_target_execution'],'DISABLED')

class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.s=snapshot();self.actual=actual_from(generation_from_outputs(self.s,6,'Froakie'))
        self.generated=Observation('STARTER_GENERATED','test',{'pokemon':self.actual})
        self.order=[]
        self.route=Mock(target=656,target_name='Froakie',hold=.1,stage='Froakie confirmation')
        self.route.stop.return_value=False
        self.route.press.side_effect=lambda o,b:(self.order.append('A') or dict(
            pressed_monotonic=10.0,released_monotonic=10.1,hold_seconds=.1))
        self.route.wait_generated.side_effect=lambda:(self.order.append('generated') or self.generated)
        self.store=CalibrationStore(Path(self.tmp.name)/'history')
    def transaction(self,capture=None,speed=100):
        capture=capture or (lambda session:(self.order.append('snapshot') or self.s))
        return CalibrationTransaction(capture,self.store,Path(self.tmp.name)/'evidence','session-a',speed,max_advance=20)
    def test_snapshot_precedes_exactly_one_a_and_sample(self):
        tx=self.transaction();result=tx(self.route,YES)
        self.assertIs(result,self.generated);self.assertEqual(self.order,['snapshot','A','generated'])
        self.route.press.assert_called_once_with(YES,'A');self.assertTrue(tx.record['exact_match'])
        self.route.wait_generated.assert_called_once_with()
        self.assertEqual(tx.record['ec_advance'],6);self.assertEqual(tx.record['actual_ec'],self.actual['ec'])
        self.assertTrue((Path(self.tmp.name)/'evidence/pre_confirm_mt.bin').exists())
    def test_snapshot_failure_sends_zero_final_a(self):
        tx=self.transaction(lambda session:(_ for _ in ()).throw(RuntimeError('snapshot failed')))
        with self.assertRaisesRegex(RuntimeError,'snapshot failed'):tx(self.route,YES)
        self.route.press.assert_not_called()
    def test_stop_before_and_after_snapshot_sends_no_a(self):
        self.route.stop.return_value=True
        with self.assertRaises(ManualMode):self.transaction()(self.route,YES)
        self.route.press.assert_not_called()
        self.route.stop.side_effect=[False,True]
        with self.assertRaisesRegex(ManualMode,'final A not sent'):self.transaction()(self.route,YES)
        self.route.press.assert_not_called()
    def test_speed_not_normal_refused(self):
        with self.assertRaisesRegex(ManualMode,'Normal speed'):self.transaction(speed=200)(self.route,YES)
        self.route.press.assert_not_called()
    def test_after_a_failure_sends_no_further_gameplay_input(self):
        self.route.wait_generated.side_effect=ManualMode('Stop after A')
        with self.assertRaises(ManualMode):self.transaction()(self.route,YES)
        self.route.press.assert_called_once_with(YES,'A')
    def test_ambiguous_match_not_stored(self):
        fake=CalibrationMatch('AMBIGUOUS',20,21,(Mock(),Mock()),2)
        with patch('pokemon3ds_support.rng_calibration.locate_generated_starter',return_value=fake):
            with self.assertRaisesRegex(ManualMode,'ambiguous'):self.transaction()(self.route,YES)
        self.assertEqual(self.store.statistics('XY_X_1.5')['sample_count'],0)
    def test_no_match_not_stored(self):
        fake=CalibrationMatch('NO MATCH',20,21,(),1)
        with patch('pokemon3ds_support.rng_calibration.locate_generated_starter',return_value=fake):
            with self.assertRaisesRegex(ManualMode,'no match'):self.transaction()(self.route,YES)
        self.assertEqual(self.store.statistics('XY_X_1.5')['sample_count'],0)
    def test_natural_shiny_is_recorded_and_no_restart_path_exists(self):
        base=snapshot(tid=0,sid=0);candidate=generation_from_outputs(base,0,'Froakie')
        shiny_snapshot=snapshot(tid=candidate.pid_hi^candidate.pid_lo,sid=0)
        shiny_actual=actual_from(generation_from_outputs(shiny_snapshot,0,'Froakie'))
        self.assertTrue(shiny_actual['shiny'])
        self.s=shiny_snapshot;self.actual=shiny_actual
        self.route.wait_generated.side_effect=None
        self.route.wait_generated.return_value=Observation('STARTER_GENERATED','test',{'pokemon':shiny_actual})
        tx=CalibrationTransaction(lambda session:shiny_snapshot,self.store,Path(self.tmp.name)/'shiny','session-a',100,max_advance=2)
        tx(self.route,YES);self.assertTrue(tx.record['natural_shiny']);self.route.press.assert_called_once()

    def test_existing_route_hands_final_yes_to_calibration_without_final_a(self):
        nickname=Observation('NICKNAME_MENU','test',{'generic_menu':dict(cursor=0)})
        nickyes=Observation('NICKNAME_YES_NO','test',{'generic_menu':dict(cursor=0)})
        ready=Observation('DIALOGUE_READY','test',{})
        select=Observation('STARTER_SELECT_READY','test',{'starter_selector':dict(index=2,selected_species=656)})
        route=OneRoute(Mock(),Mock(),target=656);route.empty_party=Mock();route.press=Mock()
        route.wait=Mock(side_effect=[nickname,ready,nickyes,ready,select,select,YES])
        callback=Mock(return_value='generated')
        self.assertEqual(route.run_event(final_confirm=callback),'generated')
        callback.assert_called_once_with(route,YES)
        # Nickname, nickname Yes, and selector A only; callback owns the final A.
        self.assertEqual(route.press.call_count,3)

if __name__=='__main__':unittest.main()
