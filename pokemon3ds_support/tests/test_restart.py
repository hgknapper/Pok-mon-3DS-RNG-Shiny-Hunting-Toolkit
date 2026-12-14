import unittest
from unittest.mock import Mock
from pokemon3ds_support.restart import RestartController
from pokemon3ds_support.state_observer import ManualMode,Observation
class RestartTests(unittest.TestCase):
    def setup_controller(self,stop=lambda:False):
        self.release=Mock();self.f6=Mock();self.valid=Mock();self.observer=Mock()
        def make(session):
            self.observer.wait_for_state.return_value=Observation('TITLE_CONTINUE',session)
            return self.observer
        return RestartController(self.release,self.f6,self.valid,make,stop)
    def test_single_restart_fresh_session(self):
        c=self.setup_controller();c.session='old';c.rng_baseline=b'old'
        r=c.restart_emulator_game();self.f6.assert_called_once()
        self.assertNotEqual(r.session,'old');self.assertIsNone(c.rng_baseline)
        self.assertEqual(self.valid.call_count,2);self.assertGreaterEqual(self.release.call_count,2)
    def test_timeout_no_retry(self):
        c=self.setup_controller();self.observer.wait_for_state.side_effect=ManualMode('timeout')
        with self.assertRaises(ManualMode):c.restart_emulator_game(.1)
        self.f6.assert_called_once();self.assertIn('timeout',c.manual_reason)
        self.assertGreaterEqual(self.release.call_count,2)
    def test_stop_before_restart_no_input(self):
        c=self.setup_controller(stop=lambda:True)
        with self.assertRaises(ManualMode):c.restart_emulator_game()
        self.f6.assert_not_called()
    def test_stop_after_restart(self):
        stopped=[False];c=self.setup_controller(stop=lambda:stopped[0])
        self.f6.side_effect=lambda:stopped.__setitem__(0,True)
        with self.assertRaises(ManualMode):c.restart_emulator_game()
        self.f6.assert_called_once();self.observer.wait_for_state.assert_not_called()
    def test_wrong_game_no_input(self):
        c=self.setup_controller();self.valid.side_effect=ValueError('wrong game')
        with self.assertRaises(ManualMode):c.restart_emulator_game()
        self.f6.assert_not_called()
    def test_send_failure_drops_old_rng(self):
        c=self.setup_controller();c.rng_baseline=b'old';self.f6.side_effect=OSError('focus lost')
        with self.assertRaises(ManualMode):c.restart_emulator_game()
        self.assertIsNone(c.rng_baseline);self.f6.assert_called_once()
