"""Focused, bounded delivery of Azahar's configured pre-catch save shortcut."""
from __future__ import annotations

import configparser
import subprocess
import time
from pathlib import Path
from typing import Callable, Mapping

from .azahar_speed_hotkeys import azahar_process_identity
from .control import window
from .keyboard_mapping import DEFAULT_CONFIG


SAVE_TO_OLDEST_KEY = 'Main%20Window\\Save%20to%20Oldest%20Non-Quicksave%20Slot\\KeySeq'
EXPECTED_SHORTCUT = 'Ctrl+C'


class SaveStateHotkeyError(RuntimeError):
    pass


def configured_save_shortcut(path=DEFAULT_CONFIG) -> str:
    """Read only the configured Azahar save-state shortcut.

    Older research fixtures use an INI ``[Shortcuts]`` section.  Current
    Azahar Qt settings are a flat ``QSettings`` file whose key is prefixed
    with ``Shortcuts\\`` and has no INI section header; support both formats.
    """
    parser=configparser.ConfigParser(interpolation=None,delimiters=('=',),strict=True)
    parser.optionxform=str
    try:
        source_path=Path(path)
        text=source_path.read_text()
        try:
            parser.read_string(text)
            value=parser['Shortcuts'].get(SAVE_TO_OLDEST_KEY)
            if value is not None:
                return value.strip()
        except (KeyError, configparser.Error):
            pass
        prefix='Shortcuts\\'+SAVE_TO_OLDEST_KEY+'='
        for line in text.splitlines():
            if line.startswith(prefix):
                return line[len(prefix):].strip()
        raise SaveStateHotkeyError('Azahar save-state shortcut is unavailable')
    except (OSError, configparser.Error) as exc:
        raise SaveStateHotkeyError('Azahar save-state shortcut is unavailable') from exc


class AzaharSaveStateHotkey:
    """Deliver one Ctrl+C only after configuration, focus, and identity checks."""
    def __init__(self, *, stop: Callable[[], bool] = lambda: False,
                 config_path=DEFAULT_CONFIG, window_query: Callable[..., list[Mapping]] = window,
                 process_query: Callable[[], Mapping] = azahar_process_identity,
                 uinput_factory=None, ecodes_module=None,
                 sleep: Callable[[float], None] = time.sleep):
        self.stop=stop;self.config_path=config_path;self.window_query=window_query
        self.process_query=process_query;self.uinput_factory=uinput_factory
        self.ecodes_module=ecodes_module;self.sleep=sleep

    def _identity(self):
        rows=self.window_query(focus=True,all_azahar=True)
        if len(rows) != 1 or rows[0].get('resourceClass') != 'org.azahar_emu.Azahar':
            raise SaveStateHotkeyError('expected exactly one Azahar window')
        self.sleep(.05)
        active=[row for row in self.window_query(all_azahar=True) if row.get('active')]
        if len(active) != 1 or active[0].get('id') != rows[0].get('id'):
            raise SaveStateHotkeyError('Azahar focus was not confirmed')
        return {'window':dict(active[0]),'process':dict(self.process_query())}

    @staticmethod
    def _same_identity(left, right):
        return (left.get('window',{}).get('id') == right.get('window',{}).get('id')
                and left.get('process') == right.get('process'))

    def create(self, *, hold_seconds=.08):
        if not .02 <= hold_seconds <= .2:
            raise SaveStateHotkeyError('save-state shortcut hold must be 20–200 ms')
        if self.stop():
            raise SaveStateHotkeyError('STOP requested before save-state shortcut')
        if configured_save_shortcut(self.config_path) != EXPECTED_SHORTCUT:
            raise SaveStateHotkeyError('Azahar save-state shortcut is not configured as Ctrl+C')
        identity=self._identity()
        started=time.monotonic()
        try:
            if self.ecodes_module is None:
                from evdev import UInput, ecodes
            else:
                ecodes=self.ecodes_module; UInput=self.uinput_factory
        except (ImportError, OSError):
            return self._create_with_xdotool(identity, started=started)
        factory=self.uinput_factory or UInput
        if factory is None:
            return self._create_with_xdotool(identity, started=started)
        if self.uinput_factory is None and not Path('/dev/uinput').exists():
            return self._create_with_xdotool(identity, started=started)
        keys=(ecodes.KEY_LEFTCTRL,ecodes.KEY_C)
        keydown_written=False
        with factory({ecodes.EV_KEY:list(keys)},name='Pokemon3DS Azahar Save State') as device:
            try:
                if self.stop():
                    raise SaveStateHotkeyError('STOP requested before save-state key-down')
                for key in keys:
                    device.write(ecodes.EV_KEY,key,1)
                device.syn();keydown_written=True
                deadline=time.monotonic()+hold_seconds
                while time.monotonic() < deadline:
                    if self.stop():
                        raise SaveStateHotkeyError('STOP requested during save-state shortcut')
                    self.sleep(min(.005,max(0,deadline-time.monotonic())))
            finally:
                for key in reversed(keys):
                    device.write(ecodes.EV_KEY,key,0)
                device.syn()
        active=self._identity()
        if not self._same_identity(identity,active):
            raise SaveStateHotkeyError('Azahar window or process identity changed during save-state shortcut')
        return {'status':'SAVE_STATE_SHORTCUT_DELIVERED_UNVERIFIED',
                'shortcut':EXPECTED_SHORTCUT,'keydown_written':keydown_written,
                'released':True,'hold_seconds':hold_seconds,
                'window':dict(active['window']),'process':dict(active['process']),
                'elapsed_seconds':time.monotonic()-started}

    def _create_with_xdotool(self, identity, *, started):
        """Fallback for hosts exposing no /dev/uinput device.

        This is a host-only Azahar shortcut, never a Pokémon controller
        action. Focus and process identity are checked before and after it.
        """
        if self.stop():
            raise SaveStateHotkeyError('STOP requested before save-state shortcut')
        window_id=str(identity.get('window', {}).get('id', ''))
        if not window_id:
            raise SaveStateHotkeyError('Azahar window id unavailable for Ctrl+C fallback')
        try:
            subprocess.run(['xdotool','key','--clearmodifiers','--window',window_id,'ctrl+c'],
                           check=True, timeout=.5,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except (OSError, subprocess.SubprocessError) as exc:
            detail=''
            if isinstance(exc, subprocess.CalledProcessError):
                detail=(exc.stderr or b'').decode(errors='replace').strip()
            suffix=f': {detail}' if detail else ''
            raise SaveStateHotkeyError(
                'SAVE_STATE_INPUT_UNAVAILABLE — uinput unavailable and '
                f'xdotool Ctrl+C fallback failed{suffix}') from exc
        active=self._identity()
        if not self._same_identity(identity,active):
            raise SaveStateHotkeyError('Azahar window or process identity changed during save-state shortcut')
        return {'status':'SAVE_STATE_SHORTCUT_DELIVERED_UNVERIFIED',
                'shortcut':EXPECTED_SHORTCUT,'keydown_written':True,
                'released':True,'delivery':'xdotool_window','hold_seconds':0,
                'window':dict(active['window']),'process':dict(active['process']),
                'elapsed_seconds':time.monotonic()-started}
