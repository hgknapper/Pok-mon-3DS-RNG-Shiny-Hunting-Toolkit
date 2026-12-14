import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from pokemon3ds_support.oras_hunt_policy import should_catch
from pokemon3ds_support.gui import Dashboard

class PolicyTests(unittest.TestCase):
    def decide(self,**kw):
        return should_catch(**dict(dict(shiny=False,auto_catch=True,catch_every=False),**kw))
    def test_disabled_filters_do_not_match_even_perfect_ivs(self):
        self.assertFalse(self.decide(ivs=[31]*6))
    def test_shiny_caught(self):self.assertTrue(self.decide(shiny=True))
    def test_catch_every_explicit(self):self.assertTrue(self.decide(catch_every=True))
    def test_auto_catch_off_flees_nonshiny(self):self.assertFalse(self.decide(auto_catch=False,catch_every=True))
    def test_auto_catch_off_preserves_shiny(self):
        with self.assertRaisesRegex(RuntimeError,'SHINY_FOUND'):self.decide(shiny=True,auto_catch=False)
    def test_unknown_shiny_cannot_flee_or_throw(self):
        for mode in (True,False):
            with self.assertRaisesRegex(RuntimeError,'SHINY_STATUS_UNVERIFIED'):self.decide(shiny=None,catch_every=mode)
    def test_iv_modes_are_explicit_or_conditions(self):
        self.assertFalse(self.decide(ivs=[0]*6,minimum_iv=31))
        self.assertTrue(self.decide(ivs=[31]*6,minimum_iv=31))
        self.assertTrue(self.decide(ivs=[30]*6,minimum_iv=31,minimum_total=180))
        self.assertFalse(self.decide(ivs=[1]*6,minimum_total=180))
    def test_invalid_iv_data_stops(self):
        for ivs in ([31]*5,[32]*6,['31']*6):
            with self.assertRaisesRegex(RuntimeError,'IVS_UNVERIFIED'):self.decide(ivs=ivs,minimum_iv=31)
    def test_gui_checkbox_controls_actual_policy(self):
        def var(value):return Mock(get=Mock(return_value=value))
        gui=SimpleNamespace(oras_auto_catch=var(True),oras_catch_every=var(False),
                            oras_iv_enabled=var(False),oras_total_enabled=var(False),
                            oras_iv_min=var('31'),oras_total_min=var('180'))
        encounter=dict(player_shiny=False,decoded=dict(ivs={k:31 for k in range(6)}))
        self.assertFalse(Dashboard._oras_should_catch_target(gui,encounter))
        gui.oras_catch_every.get.return_value=True
        self.assertTrue(Dashboard._oras_should_catch_target(gui,encounter))
        gui.oras_catch_every.get.return_value=False
        self.assertTrue(Dashboard._oras_should_catch_target(gui,{**encounter,'player_shiny':True}))
    def test_persistence_keeps_other_settings(self):
        gui=SimpleNamespace(_load_wild_settings=lambda:dict(ball_order=['Ultra Ball']),
                            _persist_wild_settings=Mock(),oras_auto_catch=Mock(),oras_catch_every=Mock())
        gui.oras_auto_catch.get.return_value=True;gui.oras_catch_every.get.return_value=False
        Dashboard._persist_oras_target_settings(gui)
        saved=gui._persist_wild_settings.call_args.args[0]
        self.assertIs(saved['oras_catch_every'],False)
        self.assertEqual(saved['ball_order'],['Ultra Ball'])
