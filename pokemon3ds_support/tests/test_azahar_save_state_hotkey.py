import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pokemon3ds_support.azahar_save_state_hotkey import (
    AzaharSaveStateHotkey, SaveStateHotkeyError, configured_save_shortcut,
)


def config(path, value='Ctrl+C'):
    Path(path).write_text('[Shortcuts]\n'
                          'Main%20Window\\Save%20to%20Oldest%20Non-Quicksave%20Slot\\KeySeq='+value+'\n')


class ECodes:
    EV_KEY=1; KEY_LEFTCTRL=29; KEY_C=46


class Device:
    events=[]
    def __init__(self,*args,**kwargs): pass
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def write(self,*event): self.events.append(event)
    def syn(self): self.events.append(('syn',))


class SaveStateHotkeyTests(unittest.TestCase):
    def test_config_requires_the_expected_ctrl_c_shortcut(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'qt-config.ini'; config(path)
            self.assertEqual(configured_save_shortcut(path),'Ctrl+C')
            config(path,'Ctrl+S')
            hotkey=AzaharSaveStateHotkey(config_path=path,ecodes_module=ECodes,
                                         uinput_factory=Device)
            with self.assertRaisesRegex(SaveStateHotkeyError,'not configured as Ctrl.C'):
                hotkey.create()

    def test_focus_checked_delivery_releases_ctrl_and_c(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'qt-config.ini'; config(path); Device.events=[]
            row={'id':'azahar','resourceClass':'org.azahar_emu.Azahar','active':True}
            hotkey=AzaharSaveStateHotkey(config_path=path,ecodes_module=ECodes,
                uinput_factory=Device,window_query=lambda **_: [dict(row)],
                process_query=lambda:{'pid':1,'start_ticks':2},sleep=lambda _:None)
            result=hotkey.create(hold_seconds=.02)
            self.assertEqual(result['status'],'SAVE_STATE_SHORTCUT_DELIVERED_UNVERIFIED')
            self.assertTrue(result['keydown_written']);self.assertTrue(result['released'])
            self.assertIn((ECodes.EV_KEY,ECodes.KEY_LEFTCTRL,1),Device.events)
            self.assertIn((ECodes.EV_KEY,ECodes.KEY_C,1),Device.events)
            self.assertIn((ECodes.EV_KEY,ECodes.KEY_LEFTCTRL,0),Device.events)
            self.assertIn((ECodes.EV_KEY,ECodes.KEY_C,0),Device.events)

    def test_flat_qsettings_host_fallback_delivers_ctrl_c(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'qt-config.ini'
            path.write_text('Shortcuts\\Main%20Window\\Save%20to%20Oldest%20Non-Quicksave%20Slot\\KeySeq=Ctrl+C\n')
            row={'id':'azahar','resourceClass':'org.azahar_emu.Azahar','active':True}
            hotkey=AzaharSaveStateHotkey(config_path=path,
                window_query=lambda **_: [dict(row)],
                process_query=lambda:{'pid':1,'start_ticks':2},sleep=lambda _:None)
            with patch('pokemon3ds_support.azahar_save_state_hotkey.Path.exists', return_value=False), \
                 patch('pokemon3ds_support.azahar_save_state_hotkey.subprocess.run') as run:
                result=hotkey.create()
            self.assertEqual(result['delivery'],'xdotool_window')
            run.assert_called_once()
