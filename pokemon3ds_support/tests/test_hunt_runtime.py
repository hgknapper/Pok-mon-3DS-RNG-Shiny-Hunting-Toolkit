import contextlib,hashlib,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from pokemon3ds_support import hunt_runtime as runtime
from pokemon3ds_support.hunt_runtime_summary import summary
from pokemon3ds_support.state_observer import Observation
from pokemon3ds_support.speed import (EXACT_10X_PERCENT,EXACT_10X_UNAVAILABLE,UNTHROTTLED,
                                     parse_limit,parse_speed,SpeedControl)
from pokemon3ds_support.tests.test_final_yes import CORE,TRAINER,encrypt
from pokemon3ds_support.pokemon import decrypt
from pokemon3ds_support.encounter import generated_starter_core
from pokemon3ds_support.bounded_xy import OneRoute

class RuntimeTests(unittest.TestCase):
    def exercise(self,mode='test',results=None,stop_during=False,stop_after_reset=False,speed_label='Normal',release_error=False,route_error=False,reset_error=False,restore_error=False,method='Soft Reset',speed_capture_error=False,speed_set_error=False,initial_speed=100):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);base=Path(tmp.name)
        save=base/'main';save.write_bytes(b'unchanged');stop=base/'stop'
        req=dict(run_id='test',mode=mode,starter='Froakie',method=method,speed=speed_label,stop_file=str(stop),parent_pid=os.getppid())
        trainer=dict(TRAINER,source=str(save),sha256=hashlib.sha256(save.read_bytes()).hexdigest())
        identity=dict(game='X',version='1.5',profile='XY_X_1.5',title_id='0004000000055D00',save_candidates=[str(save)])
        p=generated_starter_core(CORE,CORE,TRAINER)
        results=results or [p]
        route=Mock();route.hold=.1;route.speed_percent=100
        def set_gameplay_speed(percent):
            route.speed_percent=percent;route.hold=.025 if percent==400 else .1
        route.set_gameplay_speed.side_effect=set_gameplay_speed
        pending=[Observation('STARTER_GENERATED','test',{'pokemon':v}) for v in results]
        def run_after_restart(*,final_confirm=None,post_reset_ready=None):
            if stop_after_reset:stop.touch()
            if post_reset_ready is not None:
                post_reset_ready(route,Observation('TITLE','test',{}))
            if stop_during:
                stop.touch();raise RuntimeError('Stop during route')
            if route_error:raise RuntimeError('Short state edge missed')
            return pending.pop(0)
        route.run_after_restart.side_effect=run_after_restart
        class ShortcutSession:
            def __init__(self,**kwargs):
                self.active=False;self.entered=False;self.handoff_restored=False;self.calls=[]
                self.reset_invalidations=0;self.entry_uncertain=False
            def enter(self):
                if speed_set_error:raise RuntimeError('Unthrottled shortcut delivery is uncertain')
                self.active=True;self.entered=True;self.calls.append('enter')
                return {'shortcut_delivery_confirmed':True,'runtime_speed_readback':'UNAVAILABLE_NO_SCREENSHOT_OCR','control':{}}
            def restore(self,release_all=None):
                if not self.active:
                    return {'shortcut_delivery_confirmed':False,'runtime_speed_readback':'UNAVAILABLE_NO_SCREENSHOT_OCR','control':{}}
                if release_all:release_all()
                if restore_error:raise RuntimeError('UNTHROTTLED RESTORE UNVERIFIED: host focus failed')
                self.active=False;self.handoff_restored=True;self.calls.append('restore')
                return {'shortcut_delivery_confirmed':True,'runtime_speed_readback':'UNAVAILABLE_NO_SCREENSHOT_OCR','control':{}}
            def invalidate_after_reset(self):
                self.reset_invalidations+=1;was_active=self.active
                self.active=False;self.entered=False;self.handoff_restored=False
                self.calls.append('reset')
                return {'normal_precondition':'USER_TESTED_F6_RESETS_NORMAL',
                        'was_attempt_unthrottled':was_active,
                        'reset_invalidations':self.reset_invalidations}
        speed=ShortcutSession()
        controls=Mock()
        if release_error:controls.close.side_effect=RuntimeError('release device failed')
        report_factory=lambda request:runtime.RunReport_original(request,base)
        calstore=Mock();calstore.statistics.return_value=dict(status='NOT CALIBRATED',sample_count=0,minimum=None,maximum=None)
        transaction=Mock();transaction.record=dict(exact_match=True,status='PASS',ec_advance=6,
            actual_ec=p['ec'],actual_pid=p['pid'],predicted_ec=p['ec'],predicted_pid=p['pid'],
            statistics=dict(status='INITIAL SAMPLE',sample_count=1,minimum=6,maximum=6))
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(runtime,'BASE',base))
            stack.enter_context(patch.object(runtime,'RunReport',side_effect=report_factory))
            stack.enter_context(patch.object(runtime,'detect',return_value=identity))
            stack.enter_context(patch.object(runtime,'trainer_xy',return_value=trainer))
            stack.enter_context(patch.object(runtime,'connect',return_value=Mock(__enter__=Mock(return_value=Mock()),__exit__=Mock(return_value=False))))
            stack.enter_context(patch.object(runtime,'preserve_check',return_value=None))
            stack.enter_context(patch.object(runtime,'KeyboardController',return_value=controls))
            stack.enter_context(patch.object(runtime,'UnthrottledShortcutSession',return_value=speed))
            stack.enter_context(patch.object(runtime,'OneRoute',return_value=route))
            stack.enter_context(patch.object(runtime,'CalibrationStore',return_value=calstore))
            stack.enter_context(patch.object(runtime,'CalibrationTransaction',return_value=transaction))
            f6=stack.enter_context(patch.object(runtime,'send_f6_once',side_effect=(RuntimeError('F6 delivery failed') if reset_error else None)))
            stack.enter_context(patch.object(runtime.signal,'signal'))
            stack.enter_context(patch('builtins.print'))
            runtime.run(req)
        return json.loads((base/'latest_run.json').read_text()),f6.call_count,speed,base
    def test_one_attempt_stops_nonshiny_restores_logs(self):
        r,n,s,b=self.exercise();self.assertEqual(n,1);self.assertEqual(r['status'],'NON-SHINY')
        self.assertEqual(r['completed_attempts'],1);self.assertEqual(r['completed_generated_pokemon'],1)
        self.assertGreater(r['pokemon_per_hour'],0);self.assertTrue((b/'latest_run.log').exists());self.assertTrue(r['save_unchanged'])
        self.assertEqual(s.calls,[]);self.assertEqual(r['speed_runtime_readback'],'UNAVAILABLE_NO_SCREENSHOT_OCR')
    def test_repeat_same_route_until_shiny_no_third_reset(self):
        p=generated_starter_core(CORE,CORE,TRAINER);shiny=dict(p,shiny=True,shiny_xor=0)
        r,n,s,b=self.exercise('hunt',[p,shiny]);self.assertEqual(n,2);self.assertIn('PRESERVED UNSAVED',r['status']);self.assertIsNone(r['speed_cleanup_verified'])
    def test_stop_during_route_prevents_repeat_restores(self):
        r,n,s,b=self.exercise('hunt',stop_during=True);self.assertEqual(n,1);self.assertEqual(r['status'],'STOPPED');self.assertIsNone(r['speed_cleanup_verified'])
    def test_numeric_ocr_speed_is_refused_before_f6(self):
        r,n,s,b=self.exercise(speed_label='3x (Experimental)')
        self.assertEqual(n,0);self.assertEqual(r['status'],'ERROR')
        self.assertIn('numeric OCR speeds are disabled',r['failure'])
    def test_release_failure_does_not_skip_speed_restore(self):
        r,n,s,b=self.exercise(speed_label='Unthrottled (Experimental)',release_error=True)
        self.assertEqual(r['status'],'ERROR');self.assertTrue(r['speed_cleanup_verified'])
        self.assertIn('release device failed',r['failure'])
    def test_cleanup_failure_is_prominent_and_logged(self):
        r,n,s,b=self.exercise(speed_label='Unthrottled (Experimental)',restore_error=True)
        self.assertEqual(r['status'],'ERROR');self.assertFalse(r['speed_restoration']['verified'])
        self.assertTrue(r['controls_released']);self.assertIn('Speed cleanup failed',r['failure'])
        self.assertIn('speed_cleanup',(b/'latest_run.log').read_text());self.assertEqual(n,1)
        self.assertIn('UNTHROTTLED RESTORE UNVERIFIED',r['failure'])
    def test_unthrottled_diagnostic_summary_uses_tracked_not_ocr_state(self):
        r,n,s,b=self.exercise(speed_label='Unthrottled (Experimental)',stop_during=True)
        self.assertTrue(r['stop_requested']);self.assertTrue(r['controls_released'])
        self.assertEqual(s.calls,['reset','enter','restore']);self.assertEqual(r['speed_after_cleanup'],100)
        text=summary(r)
        for field in ('Unthrottled (Experimental)','Stop requested: True','Controls released: True','Final speed: 100'):
            self.assertIn(field,text)
    def test_unthrottled_selection_uses_distinct_speed_state(self):
        r,n,s,b=self.exercise(speed_label='Unthrottled (Experimental)')
        self.assertEqual(n,1);self.assertEqual(s.calls,['reset','enter','restore'])
        self.assertEqual(r['speed_entry']['runtime_speed_readback'],'UNAVAILABLE_NO_SCREENSHOT_OCR')
    def test_calibration_mode_is_one_normal_speed_attempt(self):
        r,n,s,b=self.exercise(mode='calibration',method='RNG Manipulation')
        self.assertEqual(n,1);self.assertEqual(r['status'],'RNG CALIBRATION PASS')
        self.assertEqual(r['completed_generated_pokemon'],1);self.assertIsNone(r['speed_cleanup_verified'])
        self.assertEqual(r['rng_calibration']['ec_advance'],6)
    def test_calibration_non_normal_refused_before_f6(self):
        r,n,s,b=self.exercise(mode='calibration',method='RNG Manipulation',speed_label='2x (Experimental)')
        self.assertEqual(n,0);self.assertEqual(r['status'],'ERROR')
        self.assertIn('numeric OCR speeds are disabled',r['failure'])

    def test_cleanup_failure_is_terminal_and_never_restores_entry_limit(self):
        r,n,s,_=self.exercise(speed_label='Unthrottled (Experimental)',restore_error=True)
        self.assertEqual(n,1);self.assertEqual(r['status'],'ERROR')
        self.assertFalse(r['speed_cleanup_verified']);self.assertIsNone(r['speed_after_cleanup'])
        self.assertIn('UNTHROTTLED RESTORE UNVERIFIED',r['failure'])
        self.assertEqual(s.calls,['reset','enter'])
    def test_all_targets_strict_species(self):
        import struct
        for species in (650,653,656):
            raw=bytearray(decrypt(CORE));struct.pack_into('<H',raw,8,species);core=encrypt(raw)
            self.assertEqual(generated_starter_core(core,core,TRAINER,species)['species'],species)
            if species!=656:
                with self.assertRaises(ValueError):generated_starter_core(core,core,TRAINER,656)
            route=OneRoute(Mock(),Mock(),target=species);self.assertEqual(route.target_index,(650,653,656).index(species))
    def test_speed_text_rejects_ambiguous_and_missing(self):
        self.assertEqual(parse_limit([dict(text='Speed:100%/200%App:60FPS',confidence=.96)]),200)
        for data in ([],[dict(text='Speed unknown',confidence=.99)], [dict(text='Speed:100%/100%',confidence=.4)]):
            with self.assertRaises(RuntimeError):parse_limit(data)

    def test_unthrottled_status_is_distinct_from_numeric_limits(self):
        parsed=parse_speed([dict(text='Speed: 847%',confidence=.96)])
        self.assertEqual(parsed['configured_limit'],UNTHROTTLED)
        self.assertEqual(parsed['measured_percent'],847)
        self.assertNotEqual(UNTHROTTLED,995);self.assertNotEqual(UNTHROTTLED,1000)

    def test_active_runtime_never_calls_legacy_speed_capture(self):
        with patch.object(runtime,'SpeedControl',side_effect=AssertionError('legacy image speed controller called')), \
             patch('pokemon3ds_support.control.capture_azahar_window',side_effect=AssertionError('window capture called')):
            r,n,s,b=self.exercise(speed_label='Unthrottled (Experimental)')
        self.assertEqual(r['status'],'NON-SHINY')
        self.assertIsNone(r['speed_verification'])
        self.assertEqual(s.calls,['reset','enter','restore'])
        self.assertEqual(list(b.rglob('*.png'))+list(b.rglob('*.jpg')),[])

    def test_unthrottled_reenters_only_after_each_successful_reset(self):
        ordinary=generated_starter_core(CORE,CORE,TRAINER)
        shiny=dict(ordinary,shiny=True,shiny_xor=0)
        r,f6,s,_=self.exercise('hunt',[ordinary,shiny],speed_label='Unthrottled (Experimental)')
        self.assertEqual(f6,2)
        self.assertEqual(s.calls,['reset','enter','reset','enter','restore'])
        self.assertEqual(s.reset_invalidations,2)
        self.assertEqual(r['scaled_hold_seconds'],.025)

    def test_stop_after_reset_does_not_inverse_toggle(self):
        r,f6,s,_=self.exercise(speed_label='Unthrottled (Experimental)',stop_after_reset=True)
        self.assertEqual(f6,1);self.assertEqual(s.calls,['reset'])
        self.assertEqual(r['status'],'STOPPED')
        self.assertIsNone(r['speed_cleanup_verified'])

    def test_reset_error_does_not_invalidate_active_attempt_state(self):
        r,f6,s,_=self.exercise(speed_label='Unthrottled (Experimental)',reset_error=True)
        self.assertEqual(f6,1);self.assertEqual(s.calls,[])
        self.assertEqual(r['status'],'ERROR')

    def test_speed_parser_accepts_valid_status_below_previous_ocr_threshold(self):
        parsed=parse_speed([dict(text='Speed: 75% / 100%',confidence=.60)])
        self.assertEqual(parsed['configured_limit'],100)

    def test_speed_parser_accepts_common_label_ocr_damage(self):
        parsed=parse_speed([dict(text='Speecl: 75% / 100%',confidence=.70)])
        self.assertEqual(parsed['configured_limit'],100)
    def test_speed_ocr_known_limit_normalization(self):
        cases=[('Speed: 75% / 1009',100,75),('Speed: 101% / 100%',100,101),
               ('Speed: 198% / 2009',200,198),('Speed: 301% / 3009',300,301),
               ('Speed: 401% / 4009',400,401),('Speed: 102% / 100',100,102),
               ('Speed: 75% / 100)',100,75),('Speed: 75% / 100?',100,75),
               ('Speed: 75% / 100°',100,75)]
        for raw,configured,measured in cases:
            with self.subTest(raw=raw):
                parsed=parse_speed([dict(text=raw,confidence=.95)])
                self.assertEqual((parsed['configured_limit'],parsed['measured_percent']),
                                 (configured,measured))
        with self.assertRaises(RuntimeError):
            parse_speed([dict(text='Speed: 88% / 1000%',confidence=.95)])
        self.assertEqual(parse_speed([dict(text='Speed: 75% / 1009',confidence=.95)])['normalization'],
                         'trailing OCR artifact removed')
    def test_speed_ocr_zero_like_substitutions(self):
        cases=[('Speed: 101% / 10c',100,101,'OCR c->0 substitution'),
               ('Speed: 101% / 1OO',100,101,'OCR O->0 substitution'),
               ('Speed: 101% / 1Oo',100,101,'OCR O->0, o->0 substitution'),
               ('Speed: 198% / 20O',200,198,'OCR O->0 substitution'),
               ('Speed: 298% / 30O',300,298,'OCR O->0 substitution'),
               ('Speed: 398% / 40O',400,398,'OCR O->0 substitution')]
        for raw,configured,measured,reason in cases:
            with self.subTest(raw=raw):
                parsed=parse_speed([dict(text=raw,confidence=.95)])
                self.assertEqual((parsed['configured_limit'],parsed['measured_percent']),
                                 (configured,measured))
                self.assertEqual(parsed['normalized_token'],str(configured))
                self.assertEqual(parsed['normalization'],reason)
    def test_speed_ocr_rejects_unrelated_or_ambiguous(self):
        for raw in ('Battery: 75% / 1009','Speed: 75% / 00','Speed: 75% / 9999',
                    'Speed: 75% / 354','Speed: 75% / nope'):
            with self.subTest(raw=raw),self.assertRaises(RuntimeError):
                parse_speed([dict(text=raw,confidence=.95)])
    def test_speed_read_accepts_two_of_three_and_separates_measured(self):
        s=SpeedControl();s.read_once=Mock(side_effect=[
            dict(configured_limit=100,measured_percent=75,raw_ocr='Speed: 75% / 1009',normalization='trailing OCR artifact removed'),
            dict(configured_limit=100,measured_percent=98,raw_ocr='Speed: 98% / 100%',normalization='punctuation/percent artifact removed'),
            RuntimeError('OCR failure')])
        self.assertEqual(s.read(),100);self.assertEqual(s.measured_percent,86)
        self.assertEqual(s.last_read['confirmation'],'2-of-3')
        self.assertEqual(s.last_read['accepted_reads'][0]['raw_ocr'],'Speed: 75% / 1009')
    def test_speed_read_rejects_no_consensus(self):
        s=SpeedControl();s.read_once=Mock(side_effect=[
            dict(configured_limit=100,measured_percent=75,raw_ocr='Speed:75%/1009'),
            dict(configured_limit=200,measured_percent=190,raw_ocr='Speed:190%/200%'),
            RuntimeError('OCR failure')])
        with self.assertRaisesRegex(RuntimeError,'2-of-3'):s.read()

    def test_speed_read_explicit_voting_cases(self):
        for values,expected in [([100,None,100],100),([100,200,100],100)]:
            s=SpeedControl();s.read_once=Mock(side_effect=[
                (dict(configured_limit=v,measured_percent=v,raw_ocr=f'Speed: {v}% / {v}%')
                 if v is not None else RuntimeError('invalid')) for v in values])
            self.assertEqual(s.read(),expected)
        s=SpeedControl();s.read_once=Mock(side_effect=[RuntimeError('invalid')]*3)
        with self.assertRaisesRegex(RuntimeError,'2-of-3'):s.read()
        self.assertFalse(s.last_read['verified'])

    def test_speed_failure_keeps_diagnostics_for_runtime_report(self):
        s=SpeedControl();s.read_once=Mock(side_effect=[RuntimeError('bad OCR')]*3)
        with self.assertRaises(RuntimeError):s.read()
        self.assertEqual(s.last_read['source'],'live Azahar status text')
        self.assertFalse(s.last_read['verified'])
    def test_real_three_read_normalization_votes_three_of_three(self):
        rows=['Speed: 94% / 1009','Speed: 101% / 10c','Speed: 101% / 10c']
        parsed=[parse_speed([dict(text=text,confidence=.95)]) for text in rows]
        s=SpeedControl();s.read_once=Mock(side_effect=parsed)
        self.assertEqual(s.read(),100);self.assertEqual(s.measured_percent,101)
        self.assertEqual(s.last_read['confirmation'],'3-of-3')
        self.assertEqual([r['normalized_token'] for r in s.last_read['accepted_reads']],
                         ['100','100','100'])
    def test_restore_even_after_stop_uses_exact_previous_limit(self):
        s=SpeedControl(stop=lambda:True);s.original=175;s.set_limit=Mock(return_value=175)
        self.assertTrue(s.restore()['verified']);s.set_limit.assert_called_once_with(175,restoring=True)

    def test_exact_10x_request_fails_before_any_control_action(self):
        s=SpeedControl();s.read=Mock(return_value=100);s.focus_host=Mock()
        with self.assertRaisesRegex(RuntimeError,'capped at 995%') as caught:
            s.set_limit(EXACT_10X_PERCENT)
        self.assertEqual(str(caught.exception),EXACT_10X_UNAVAILABLE)
        s.focus_host.assert_not_called()

    def test_live_1000_remains_unavailable_even_if_mocked_as_current(self):
        s=SpeedControl();s.read=Mock(return_value=1000);s.focus_host=Mock()
        with self.assertRaisesRegex(RuntimeError,'capped at 995%'):
            s.set_limit(EXACT_10X_PERCENT)
        s.read.assert_not_called();s.focus_host.assert_not_called()

    def test_verified_normal_enters_unthrottled_once(self):
        s=SpeedControl(title_id='0004000000055D00')
        s.read=Mock(side_effect=[100,UNTHROTTLED]);s._toggle_per_application_speed=Mock()
        self.assertEqual(s.set_unthrottled(),UNTHROTTLED)
        s._toggle_per_application_speed.assert_called_once_with(restoring=False)

    def test_verified_unthrottled_exits_to_normal_once(self):
        s=SpeedControl(title_id='0004000000055D00')
        s.read=Mock(side_effect=[UNTHROTTLED,100]);s._toggle_per_application_speed=Mock()
        self.assertEqual(s.set_limit(100),100)
        s._toggle_per_application_speed.assert_called_once_with(restoring=False)

    def test_unthrottled_restore_returns_to_captured_normal(self):
        s=SpeedControl(title_id='0004000000055D00');s.original=100
        s.read=Mock(side_effect=[UNTHROTTLED,100]);s._toggle_per_application_speed=Mock()
        result=s.restore()
        self.assertTrue(result['verified']);self.assertEqual(result['restored_limit'],100)
        s._toggle_per_application_speed.assert_called_once_with(restoring=True)

    def test_failed_enter_is_inverted_and_fails_closed(self):
        s=SpeedControl(title_id='0004000000055D00')
        s.read=Mock(side_effect=[100,200,100]);s._toggle_per_application_speed=Mock()
        with self.assertRaisesRegex(RuntimeError,'verification failed'):
            s.set_unthrottled()
        self.assertEqual(s._toggle_per_application_speed.call_count,2)

    def test_restore_failure_is_prominently_unverified(self):
        s=SpeedControl();s.original=100;s.set_limit=Mock(side_effect=RuntimeError('no status'))
        with self.assertRaisesRegex(RuntimeError,'SPEED RESTORE UNVERIFIED'):s.restore()
    def test_copy_summary_has_result_failure_and_speed(self):
        text=summary(dict(status='ERROR',profile='XY_X_1.5',failure='test failure',
                          speed_normalization={'initial_configured_limit':355,'requested_target':100,
                                               'calculated_steps':51,'verified':True},
                          speed_restoration={'verified':True}))
        self.assertIn('test failure',text);self.assertIn('XY_X_1.5',text);self.assertIn('Speed cleanup',text);self.assertIn('Rate: 0/hr',text)
        self.assertIn("'initial_configured_limit': 355",text)

    def test_failed_attempt_does_not_count_generated_pokemon(self):
        r,n,s,b=self.exercise(route_error=True)
        self.assertEqual(r['completed_generated_pokemon'],0);self.assertEqual(r['pokemon_per_hour'],0)

runtime.RunReport_original=runtime.RunReport

class StopStageTests(unittest.TestCase):
    def test_stop_in_each_route_wait_never_sends_input(self):
        from pokemon3ds_support.state_observer import ManualMode
        for stage in ('TITLE','CONTINUE','loaded overworld','starter navigation','dialogue/nickname','Froakie selection','Froakie confirmation','generation settling'):
            with self.subTest(stage=stage):
                c=Mock();r=OneRoute(Mock(),c,stop=lambda:True);r.stage=stage
                with self.assertRaises(ManualMode):
                    if stage=='generation settling':r.wait_generated()
                    else:r.wait(lambda o:True)
                c.press.assert_not_called()
    def test_stop_before_keyboard_input(self):
        from pokemon3ds_support.control import KeyboardController
        c=KeyboardController.__new__(KeyboardController);c.stop=lambda:True;c.device=Mock()
        with self.assertRaisesRegex(RuntimeError,'Stop'):c.press('A')
        c.device.write.assert_not_called()
    def test_stop_before_restart_does_not_create_hotkey_device(self):
        import sys,types
        from pokemon3ds_support.restart import send_f6_once
        from pokemon3ds_support.state_observer import ManualMode
        fake=types.SimpleNamespace(UInput=Mock(),ecodes=Mock());c=Mock()
        with patch.dict(sys.modules,{'evdev':fake}):
            with self.assertRaises(ManualMode):send_f6_once(c,stop=lambda:True)
        fake.UInput.assert_not_called();c.release_all.assert_called()
