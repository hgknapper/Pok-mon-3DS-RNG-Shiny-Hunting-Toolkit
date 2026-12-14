import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from keyboard_mapping import (active_keyboard_mapping, autocatch_input_profile_preflight,
                              AUTOCATCH_REQUIRED_BUTTONS, BUTTONS)
from control import KeyboardController

class MappingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'qt-config.ini'
        keys=[16777235,16777237,16777234,16777236,90,88,65,83,81,87,16777220,16777219]
        self.text='[Controls]\nprofile=1\nprofiles\\size=2\nprofiles\\1\\name=Manual\nprofiles\\2\\name=Bot Keyboard\n'
        for button,key in zip(BUTTONS,keys):
            self.text+=f'profiles\\2\\button_{button.lower()}="code:{key},engine:keyboard"\n'
        self.path.write_text(self.text)
    def test_active_profile_and_qt_translation(self):
        result=active_keyboard_mapping(self.path)
        self.assertEqual(result['name'],'Bot Keyboard')
        self.assertEqual(result['buttons'],dict(zip(BUTTONS,['UP','DOWN','LEFT','RIGHT','Z','X','A','S','Q','W','ENTER','BACKSPACE'])))
    def test_mixed_profile_rejected(self):
        self.path.write_text(self.text.replace('code:90,engine:keyboard','button:0,engine:sdl'))
        with self.assertRaisesRegex(ValueError,'A is not a keyboard'):active_keyboard_mapping(self.path)
    def test_unused_controller_buttons_do_not_block_keyboard_subset(self):
        self.path.write_text(self.text.replace('code:81,engine:keyboard','button:4,engine:sdl'))
        result=active_keyboard_mapping(self.path,require_all=False)
        self.assertNotIn('L',result['buttons'])
        self.assertEqual(result['buttons']['A'],'Z')
    def test_duplicate_rejected(self):
        self.path.write_text(self.text.replace('code:88,','code:90,'))
        with self.assertRaisesRegex(ValueError,'Duplicate'):active_keyboard_mapping(self.path)

    def test_autocatch_preflight_ready_for_required_keyboard_subset(self):
        self.path.write_text(self.text.replace('code:90,engine:keyboard','code:88,engine:keyboard',1))
        result=autocatch_input_profile_preflight(self.path)
        self.assertEqual(result['state'],'READY')
        self.assertEqual(tuple(result['required_controls']),AUTOCATCH_REQUIRED_BUTTONS)
        self.assertEqual(result['actual_mappings']['A'],'X')
        self.assertTrue(result['signature'])

    def test_autocatch_preflight_rejects_correct_name_with_wrong_a(self):
        self.path.write_text(self.text.replace('profiles\\2\\name=Bot Keyboard',
                                               'profiles\\2\\name=desktop'))
        result=autocatch_input_profile_preflight(self.path)
        self.assertEqual(result['state'],'INVALID')
        self.assertIn('A',result['failed_controls'])
        self.assertIn('expected keyboard X',result['controls']['A']['reason'])

    def test_autocatch_preflight_rejects_unbound_direction_and_sdl_binding(self):
        text=self.text.replace('code:90,engine:keyboard','code:88,engine:keyboard',1)
        text=text.replace('code:16777236,engine:keyboard','button:1,engine:sdl')
        text=text.replace('profiles\\2\\button_left="code:16777234,engine:keyboard"\n','')
        self.path.write_text(text)
        result=autocatch_input_profile_preflight(self.path)
        self.assertEqual(result['state'],'INVALID')
        self.assertIn('RIGHT',result['failed_controls'])
        self.assertIn('LEFT',result['failed_controls'])
        self.assertEqual(result['controls']['RIGHT']['actual'],'sdl')
        self.assertEqual(result['controls']['LEFT']['actual'],'unbound')

    def test_autocatch_preflight_rejects_unbound_a(self):
        text=self.text.replace('profiles\\2\\button_a="code:90,engine:keyboard"\n','')
        self.path.write_text(text)
        result=autocatch_input_profile_preflight(self.path)
        self.assertEqual(result['state'],'INVALID')
        self.assertIn('A',result['failed_controls'])
        self.assertEqual(result['controls']['A']['actual'],'unbound')

    def test_autocatch_preflight_rechecks_actual_active_profile(self):
        ready=self.text.replace('code:90,engine:keyboard','code:88,engine:keyboard',1)
        self.path.write_text(ready)
        displayed=autocatch_input_profile_preflight(self.path)
        self.assertEqual(displayed['state'],'READY')
        self.path.write_text(ready.replace('profile=1','profile=0'))
        launch=autocatch_input_profile_preflight(self.path)
        self.assertEqual(launch['state'],'INVALID')
        self.assertNotEqual(displayed['signature'],launch['signature'])

    def test_autocatch_preflight_unreadable_is_unknown(self):
        result=autocatch_input_profile_preflight(Path(self.tmp.name)/'missing.ini')
        self.assertEqual(result['state'],'UNKNOWN')
        self.assertIsNone(result['signature'])

    def test_autocatch_preflight_signature_changes_with_mapping(self):
        self.path.write_text(self.text.replace('code:90,engine:keyboard','code:88,engine:keyboard',1))
        first=autocatch_input_profile_preflight(self.path)
        self.path.write_text(self.path.read_text().replace('code:88,engine:keyboard','code:90,engine:keyboard',1))
        second=autocatch_input_profile_preflight(self.path)
        self.assertNotEqual(first['signature'],second['signature'])
        self.assertEqual(second['state'],'INVALID')

class FakeDevice:
    def __init__(self):self.events=[]
    def write(self,*event):self.events.append(event)
    def syn(self):pass
    def close(self):self.events.append('closed')

class ReleaseTests(unittest.TestCase):
    def test_interruption_during_hold_releases_key(self):
        from types import SimpleNamespace
        controller=KeyboardController.__new__(KeyboardController)
        controller.config='unused'; controller.mapping={'name':'Bot Keyboard'}
        controller.keys={'A':44};controller.ecodes=SimpleNamespace(EV_KEY=1)
        controller.held=set();controller.closed=False;controller.device=FakeDevice()
        w={'id':'game','active':True}
        with patch('control.active_keyboard_mapping',return_value=controller.mapping),patch('control.window',return_value=[w]),patch('control.time.sleep',side_effect=[None,KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):controller.press('A')
        self.assertEqual(controller.device.events,[(1,44,1),(1,44,0)])
        self.assertFalse(controller.held)
        controller.close()
        self.assertEqual(controller.device.events[-1],'closed')
    def test_modal_window_blocks_press(self):
        from types import SimpleNamespace
        controller=KeyboardController.__new__(KeyboardController)
        controller.config='unused';controller.mapping={};controller.keys={'A':44}
        controller.ecodes=SimpleNamespace(EV_KEY=1);controller.device=FakeDevice()
        controller.held=set();controller.closed=False
        with patch('control.active_keyboard_mapping',return_value={}),patch('control.window',side_effect=[[{'id':'game'}],[{'id':'dialog','active':True}]]),patch('control.time.sleep'):
            with self.assertRaisesRegex(RuntimeError,'focus'):controller.press('A')
        self.assertNotIn((1,44,1),controller.device.events)

if __name__=='__main__':unittest.main()
