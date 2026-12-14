"""End-to-end runtime orchestration with mocked emulator I/O only."""
import contextlib,hashlib,json,os,tempfile,unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock,patch
from pokemon3ds_support import hunt_runtime as runtime
from pokemon3ds_support.auto_rng import Generated
from pokemon3ds_support.state_observer import Observation
from pokemon3ds_support.tests.test_auto_rng import ToyAdapter,ToySession
from pokemon3ds_support.tests.test_final_yes import CORE,TRAINER
from pokemon3ds_support.encounter import generated_starter_core
from pokemon3ds_support.hunt_runtime_summary import summary
from pokemon3ds_support.xy_rng_target import TRIGGER_REFERENCE

class AutomaticRuntimeTests(unittest.TestCase):
    def exercise(self,mode='rng_test',speed_label='Normal',shiny=False,stop_after=None,skip=False,invalid=False,reference_verified=True,force_fresh=True,perfect_iv_requirement=0):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);base=Path(tmp.name)
        save=base/'main';save.write_bytes(b'synthetic unchanged save');stopfile=base/'stop'
        request=dict(run_id='automatic',mode=mode,starter='Froakie',method='RNG Manipulation',
            speed=speed_label,stop_file=str(stopfile),parent_pid=os.getppid(),force_fresh_calibration=force_fresh,
            perfect_iv_requirement=perfect_iv_requirement)
        trainer=dict(TRAINER,source=str(save),sha256=hashlib.sha256(save.read_bytes()).hexdigest())
        identity=dict(game='X',version='1.5',profile='XY_X_1.5',save_candidates=[str(save)])
        pokemon=generated_starter_core(CORE,CORE,TRAINER)
        toy=ToyAdapter(29);toy.natural_shiny=shiny;toy.skip=skip;toy.invalid_target=invalid
        toy.key=replace(toy.key,trigger_reference=TRIGGER_REFERENCE)
        route=Mock(target=656);controls=Mock();speed=Mock()
        speed.capture.return_value={'effective_limit':100};speed.set_limit.return_value=100
        speed.measured_percent=100;speed.last_read=None;speed.last_control=None
        def session_factory(route,obs,g,identity,trainer,profile,session_id,evidence_dir,configured_speed):
            parts=evidence_dir.name.split('_');phase=parts[1];number=int(parts[2])
            session=ToySession(toy,phase,number);session.session_id=session_id
            original=session.trigger
            def generate():
                generated=original();actual=dict(pokemon,shiny=generated.shiny)
                fields=dict(generated.fields,**actual)
                if stop_after and toy.trigger_count==stop_after:stopfile.touch()
                return Generated(Observation('STARTER_GENERATED',session_id,{'pokemon':actual}),fields,generated.shiny)
            session.trigger=generate;return session
        route.run_after_restart.side_effect=lambda final_confirm:final_confirm(route,None)
        original_report=runtime.RunReport
        original_profile=runtime.load_profile
        def profile_fixture(name):
            result=original_profile(name)
            result['automatic_rng']['trigger_reference_live_verified']=reference_verified
            return result
        with contextlib.ExitStack() as stack:
            for name,value in [('BASE',base),('detect',Mock(return_value=identity)),
                               ('load_profile',profile_fixture),
                               ('trainer_xy',Mock(return_value=trainer)),
                               ('connect',Mock(return_value=Mock(__enter__=Mock(return_value=Mock()),__exit__=Mock(return_value=False)))),
                               ('preserve_check',Mock(return_value=None)),('KeyboardController',Mock(return_value=controls)),
                               ('SpeedControl',Mock(return_value=speed)),('OneRoute',Mock(return_value=route)),
                               ('RunReport',lambda req:original_report(req,base)),
                               ('XYTriggerSession',session_factory)]:stack.enter_context(patch.object(runtime,name,value))
            f6=stack.enter_context(patch.object(runtime,'send_f6_once'))
            stack.enter_context(patch.object(runtime.signal,'signal'));stack.enter_context(patch('builtins.print'))
            runtime.run(request)
        return json.loads((base/'latest_run.json').read_text()),f6.call_count,speed,controls,base

    def test_test_auto_calibrates_two_then_one_target_and_restores(self):
        result,resets,speed,controls,base=self.exercise()
        self.assertEqual(resets,3);self.assertEqual(result['auto_rng']['intrinsic']['values'],[29]*2)
        self.assertEqual(result['auto_rng']['status'],'MISS');self.assertEqual(result['auto_rng']['execution']['estimate'],4)
        self.assertEqual(result['completed_generated_pokemon'],3);controls.close.assert_called_once()
        speed.set_limit.assert_not_called()
        self.assertTrue(result['save_unchanged']);self.assertIsNone(result['speed_restoration']['verified'])
    def test_full_start_is_bounded_and_corrects_valid_miss(self):
        result,resets,speed,_,_=self.exercise(mode='rng_start')
        self.assertEqual(resets,12);self.assertEqual(result['auto_rng']['target_attempt'],10)
        self.assertEqual(result['auto_rng']['execution']['values'],[4]*10)
        self.assertEqual(result['auto_rng']['intrinsic']['values'],[29]*2);self.assertIsNone(result['speed_cleanup_verified'])
    def test_natural_shiny_preserved_without_second_reset(self):
        result,resets,speed,_,_=self.exercise(shiny=True)
        self.assertEqual(resets,1);self.assertIn('PRESERVED UNSAVED',result['status']);self.assertIsNone(result['speed_cleanup_verified'])
    def test_stop_after_calibration_a_prevents_next_reset(self):
        result,resets,speed,_,_=self.exercise(stop_after=1)
        self.assertEqual(resets,1);self.assertEqual(result['status'],'STOPPED');self.assertIsNone(result['speed_cleanup_verified'])
    def test_non_normal_rejected_before_input_or_speed_change(self):
        result,resets,speed,controls,_=self.exercise(speed_label='2x (Experimental)')
        self.assertEqual(resets,0);speed.set_limit.assert_not_called();controls.press.assert_not_called()
    def test_reference_audit_guard_refuses_target_before_any_restart(self):
        result,resets,speed,controls,_=self.exercise(reference_verified=False)
        self.assertEqual(resets,0);controls.press.assert_not_called()
        speed.set_limit.assert_not_called()
        self.assertIn('reference needs a calibration-only audit',result['failure'])
    def test_reference_audit_mode_generates_bounded_samples_no_target(self):
        result,resets,speed,controls,_=self.exercise(mode='rng_audit',reference_verified=False)
        self.assertEqual(resets,5);self.assertIn('NO TARGET ATTEMPT',result['status'])
        self.assertNotIn('target_attempt',result['auto_rng']);self.assertIsNone(result['speed_cleanup_verified'])
    def test_skipped_target_no_generation_and_restoration(self):
        result,resets,speed,_,_=self.exercise(skip=True)
        self.assertEqual(resets,3);self.assertEqual(result['status'],'TARGET SKIPPED')
        self.assertEqual(result['completed_generated_pokemon'],2);self.assertIsNone(result['speed_cleanup_verified'])
    def test_invalid_target_no_bias_or_retry_and_restore(self):
        result,resets,speed,_,_=self.exercise(invalid=True)
        self.assertEqual(resets,3);self.assertEqual(result['status'],'ERROR')
        self.assertEqual(result['auto_rng']['execution']['sample_count'],0);self.assertIsNone(result['speed_cleanup_verified'])
    def test_copy_has_epoch_intrinsic_execution_target_actual_without_state(self):
        result,_,_,_,_=self.exercise();text=summary(result)
        for item in ('Fresh calibration forced: YES','Intrinsic: STABLE','Execution: 1 samples',
                     'Planned A:','Trigger remaining:','Target EC:','Advance error:',
                     'Predicted Pokémon:','Actual Pokémon:'):
            self.assertIn(item,text)
        self.assertNotIn('snapshot_file',text)

    def test_normal_rng_start_forces_fresh_epoch_even_when_request_flag_is_false(self):
        result, resets, _, _, _ = self.exercise(mode='rng_start', force_fresh=False)
        self.assertEqual(resets, 12)
        self.assertTrue(result['auto_rng']['force_fresh'])
        self.assertEqual(result['auto_rng']['intrinsic']['sample_count'], 2)
        self.assertEqual(result['auto_rng']['intrinsic']['values'], [29, 29])

    def test_two_separate_rng_starts_each_begin_with_two_fresh_samples(self):
        first = self.exercise(mode='rng_start', force_fresh=False)[0]
        second = self.exercise(mode='rng_start', force_fresh=False)[0]
        for result in (first, second):
            self.assertTrue(result['auto_rng']['force_fresh'])
            self.assertEqual(result['auto_rng']['intrinsic']['sample_count'], 2)
            self.assertEqual(result['auto_rng']['intrinsic']['values'], [29, 29])

    def test_perfect_six_requirement_still_calibrates_twice_before_targeting(self):
        result, resets, _, _, _ = self.exercise(mode='rng_start', force_fresh=False,
                                                 perfect_iv_requirement=6)
        # Calibration is an ordinary-generation measurement and does not use
        # the target's shiny/Perfect-IV filter or consume target budget.
        self.assertEqual(resets, 12)
        self.assertEqual(result['auto_rng']['intrinsic']['sample_count'], 2)
        self.assertEqual(result['auto_rng']['perfect_iv_requirement'], 6)
        self.assertEqual(result['auto_rng']['target_attempt'], 10)

if __name__=='__main__':unittest.main()
