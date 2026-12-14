"""Offline arbitrary-limit parsing and bounded Azahar speed-control tests."""
import sys,types,unittest
from unittest.mock import Mock,patch

from pokemon3ds_support.speed import (EXACT_10X_PERCENT,NUMERIC_CHECKPOINT_STEPS,
    UNTHROTTLED,SpeedControl,normalize_configured_token,parse_speed,
    valid_numeric_limit)
from pokemon3ds_support.hunt_runtime import cleanup_starter_speed


class SmartSpeedParsingTests(unittest.TestCase):
    def test_live_failure_grammar_uses_configured_355_not_measured_or_volume(self):
        rows=[dict(text='VOLUME: 100%',confidence=.88),
              dict(text='Speed: 192% / 355%',confidence=.86),
              dict(text='Frame: 11.47 ms',confidence=.84),
              dict(text='App: 43 FPS',confidence=.85)]
        parsed=parse_speed(rows)
        self.assertEqual(parsed['configured_limit'],355)
        self.assertEqual(parsed['measured_percent'],192)

    def test_split_speed_tokens_reconstruct_only_bounded_speed_field(self):
        rows=[dict(text='VOLUME: 100%',confidence=.9),
              dict(text='Speed:',confidence=.9),dict(text='192%',confidence=.9),
              dict(text='/',confidence=.9),dict(text='355%',confidence=.9),
              dict(text='App: 43 FPS',confidence=.9)]
        self.assertEqual(parse_speed(rows)['configured_limit'],355)

    def test_every_source_valid_numeric_limit_is_accepted(self):
        self.assertTrue(all(valid_numeric_limit(value) for value in range(5,996,5)))
        for value in (0,1,101,354,996,1000,True,'100'):
            with self.subTest(value=value):self.assertFalse(valid_numeric_limit(value))
        for value in (5,50,95,100,105,200,355,400,500,750,995):
            self.assertEqual(normalize_configured_token(str(value))[0],value)

    def test_invalid_configured_tokens_remain_rejected(self):
        for token in ('0','101','354','996','1000','garbage'):
            with self.subTest(token=token),self.assertRaises(ValueError):
                normalize_configured_token(token)

    def test_configured_consensus_ignores_measured_fluctuation(self):
        s=SpeedControl();s.read_once=Mock(side_effect=[
            dict(configured_limit=355,measured_percent=192),
            dict(configured_limit=355,measured_percent=125),
            dict(configured_limit=355,measured_percent=205)])
        self.assertEqual(s.read(),355)
        self.assertEqual(s.last_read['confirmation'],'3-of-3')


class SmartNumericControlTests(unittest.TestCase):
    def controller(self,readings):
        s=SpeedControl();s.read=Mock(side_effect=readings)
        s._send_relative_steps=Mock();return s

    def test_transition_math_is_exact_and_general(self):
        cases=[(355,100,'decrease',51),(100,355,'increase',51),
               (995,100,'decrease',179),(5,100,'increase',19),
               (175,300,'increase',25)]
        for current,target,direction,steps in cases:
            with self.subTest(current=current,target=target):
                self.assertEqual(SpeedControl.numeric_transition(current,target),
                                 dict(direction=direction,steps=steps))

    def test_355_to_100_uses_bounded_batches_and_final_verification(self):
        s=self.controller([355,255,155,100])
        self.assertEqual(s.set_limit(100),100)
        self.assertEqual([call.args[:2] for call in s._send_relative_steps.call_args_list],
                         [('decrease',20),('decrease',20),('decrease',11)])
        self.assertEqual(s.last_control['calculated_steps'],51)
        self.assertEqual(s.last_control['actions_sent'],51)
        self.assertTrue(s.last_control['verified'])

    def test_100_to_355_uses_the_same_general_primitive(self):
        s=self.controller([100,200,300,355])
        self.assertEqual(s.set_limit(355),355)
        self.assertEqual([call.args[:2] for call in s._send_relative_steps.call_args_list],
                         [('increase',20),('increase',20),('increase',11)])

    def test_boundary_transitions_have_calculated_bounded_counts(self):
        down=list(range(895,194,-100))+[100]
        s=self.controller([995]+down);self.assertEqual(s.set_limit(100),100)
        self.assertEqual(sum(call.args[1] for call in s._send_relative_steps.call_args_list),179)
        self.assertTrue(all(call.args[1]<=NUMERIC_CHECKPOINT_STEPS for call in s._send_relative_steps.call_args_list))
        up=self.controller([5,100]);self.assertEqual(up.set_limit(100),100)
        up._send_relative_steps.assert_called_once_with('increase',19,restoring=False)

    def test_already_at_target_sends_zero_actions(self):
        s=self.controller([100]);self.assertEqual(s.set_limit(100),100)
        s._send_relative_steps.assert_not_called();self.assertEqual(s.last_control['actions_sent'],0)

    def test_checkpoint_wrong_direction_or_unchanged_fails_closed(self):
        for observed,reason in ((360,'wrong direction'),(355,'unchanged')):
            s=self.controller([355,observed])
            with self.subTest(observed=observed),self.assertRaisesRegex(RuntimeError,reason):
                s.set_limit(100)
            self.assertEqual(s._send_relative_steps.call_count,1)

    def test_unexpected_unthrottled_checkpoint_fails_closed(self):
        s=self.controller([355,UNTHROTTLED])
        with self.assertRaisesRegex(RuntimeError,'unexpectedly entered Unthrottled'):
            s.set_limit(100)

    def test_final_state_is_authoritatively_checked(self):
        s=self.controller([105,105])
        with self.assertRaisesRegex(RuntimeError,'unchanged'):s.set_limit(100)

    def test_original_arbitrary_limit_is_restored_exactly(self):
        s=self.controller([100,200,300,355]);s.original=355
        result=s.restore()
        self.assertTrue(result['verified']);self.assertEqual(result['restored_limit'],355)
        self.assertEqual(result['control']['calculated_steps'],51)

    def test_exact_1000_is_not_a_numeric_target(self):
        s=self.controller([])
        with self.assertRaisesRegex(RuntimeError,'capped at 995%'):
            s.set_limit(EXACT_10X_PERCENT)
        s.read.assert_not_called();s._send_relative_steps.assert_not_called()

    def test_starter_cleanup_already_at_100_sends_no_relative_actions(self):
        s=self.controller([100])
        result=cleanup_starter_speed(s)
        self.assertTrue(result['verified']);self.assertEqual(result['final_configured_limit'],100)
        s._send_relative_steps.assert_not_called()

    def test_starter_cleanup_exits_unthrottled_and_finishes_at_100(self):
        s=SpeedControl(title_id='0004000000055D00')
        s.read=Mock(side_effect=[UNTHROTTLED,100]);s._toggle_per_application_speed=Mock()
        result=cleanup_starter_speed(s)
        self.assertTrue(result['verified']);self.assertEqual(result['final_configured_limit'],100)
        s._toggle_per_application_speed.assert_called_once_with(restoring=True)

    def test_stop_during_numeric_batch_releases_every_speed_key(self):
        device=Mock();device.__enter__=Mock(return_value=device);device.__exit__=Mock(return_value=False)
        codes=types.SimpleNamespace(EV_KEY=1,KEY_EQUAL=13,KEY_LEFTSHIFT=42,KEY_MINUS=12)
        fake=types.SimpleNamespace(UInput=Mock(return_value=device),ecodes=codes)
        s=SpeedControl(stop=lambda:True);s._verify_relative_shortcuts=Mock()
        s.focus_host=Mock(return_value=[{'id':'game'}])
        with patch.dict(sys.modules,{'evdev':fake}),patch('pokemon3ds_support.speed.window',return_value=[{'id':'game','active':True}]),patch('pokemon3ds_support.speed.time.sleep'):
            with self.assertRaisesRegex(RuntimeError,'Stop during speed change'):
                s._send_relative_steps('decrease',1)
        calls=[call.args for call in device.write.call_args_list]
        for key in (13,42,12):self.assertIn((1,key,0),calls)


if __name__=='__main__':unittest.main()
