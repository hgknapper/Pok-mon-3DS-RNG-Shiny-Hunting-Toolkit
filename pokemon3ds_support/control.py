"""Transient KDE window control. No key input unless explicitly requested.
Uses system Python's dbus/evdev packages, without installing OS dependencies.
"""
import json
import os
from pathlib import Path
import tempfile
import time
if __package__:
    from .keyboard_mapping import active_keyboard_mapping, DEFAULT_CONFIG, BUTTONS
else:
    from keyboard_mapping import active_keyboard_mapping, DEFAULT_CONFIG, BUTTONS


def _system_window(focus, all_azahar):
    """Use SteamOS' DBus-capable Python only when this interpreter lacks it."""
    import subprocess
    command = [
        '/usr/bin/python3', '-c',
        ('import json; from pokemon3ds_support.control import window; '
         f'print(json.dumps(window(focus={bool(focus)!r}, all_azahar={bool(all_azahar)!r})))'),
    ]
    result = subprocess.run(command, cwd=str(Path(__file__).resolve().parents[1]),
                            capture_output=True, text=True, timeout=10, check=False)
    if result.returncode:
        raise RuntimeError('system DBus window helper failed: '+result.stderr.strip())
    try:
        rows = json.loads(result.stdout)
    except ValueError as exc:
        raise RuntimeError('system DBus window helper returned invalid JSON') from exc
    if not isinstance(rows, list):
        raise RuntimeError('system DBus window helper returned an invalid window list')
    return rows


def window(focus=False, all_azahar=False):
    try:
        import dbus
        import dbus.service
        from dbus.mainloop.glib import DBusGMainLoop
        from gi.repository import GLib
    except ModuleNotFoundError as exc:
        if exc.name == 'dbus':
            return _system_window(focus, all_azahar)
        raise
    DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    loop = GLib.MainLoop()
    service = f'org.pokemon3ds.Control.p{os.getpid()}'
    name = dbus.service.BusName(service, bus=bus)
    class Reply(dbus.service.Object):
        value = None
        @dbus.service.method('org.pokemon3ds.Control', in_signature='s', out_signature='')
        def Report(self, message):
            self.value = json.loads(str(message))
            loop.quit()
    reply = Reply(name, '/Report')
    scripting = dbus.Interface(bus.get_object('org.kde.KWin','/Scripting'), 'org.kde.kwin.Scripting')
    plugin = f'pokemon3ds_probe_{os.getpid()}'
    script = '''
const windows = workspace.windowList().filter(w => /azahar/i.test(String(w.resourceClass)) && (ALL_AZAHAR || /Pok.mon [XY]/.test(w.caption)));
if (FOCUS && windows.length === 1) {
    windows[0].minimized = false;
    workspace.activeWindow = windows[0];
}
const result = windows.map(w => ({caption:w.caption, resourceClass:String(w.resourceClass),
    id:String(w.internalId), active:w === workspace.activeWindow,
    cursor:{x:workspace.cursorPos.x,y:workspace.cursorPos.y},
    geometry:{x:w.frameGeometry.x,y:w.frameGeometry.y,width:w.frameGeometry.width,height:w.frameGeometry.height}}));
callDBus(SERVICE, '/Report', 'org.pokemon3ds.Control', 'Report', JSON.stringify(result));
'''.replace('ALL_AZAHAR',str(all_azahar).lower()).replace('FOCUS',str(focus).lower()).replace('SERVICE',json.dumps(service))
    timeout = GLib.timeout_add_seconds(5, lambda: (loop.quit(), False)[1])
    try:
        with tempfile.TemporaryDirectory(prefix='pokemon3ds_kwin_') as folder:
            path = Path(folder)/'probe.js'; path.write_text(script)
            sid = bus.call_blocking('org.kde.KWin','/Scripting','org.kde.kwin.Scripting',
                                    'loadScript','ss',(str(path),plugin))
            obj = bus.get_object('org.kde.KWin',f'/Scripting/Script{sid}')
            dbus.Interface(obj,'org.kde.kwin.Script').run()
            loop.run()
        if reply.value is None:
            raise RuntimeError('KWin window query timed out')
        return reply.value
    finally:
        GLib.source_remove(timeout)
        scripting.unloadScript(plugin)
        reply.remove_from_connection()


def capture_azahar_window(path, *, settle=0.15):
    """Capture the uniquely identified, active Azahar window.

    ``spectacle -a`` is KDE's active-window mode; unlike the old desktop
    capture it cannot include a terminal covering the emulator.  Focus is
    established and checked immediately before capture, and the window
    record is returned for provenance binding.
    """
    path = os.fspath(path)
    candidates = window(focus=True, all_azahar=True)
    if len(candidates) != 1:
            raise RuntimeError('expected exactly one Pokémon game Azahar window')
    target = candidates[0]
    if settle:
        time.sleep(settle)
    active = [row for row in window(all_azahar=True) if row.get('active')]
    if len(active) != 1 or active[0].get('id') != target.get('id'):
        raise RuntimeError('Azahar focus was not confirmed for window capture')
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    import subprocess
    subprocess.run(['spectacle', '-b', '-n', '-a', '-o', path], check=True,
                   timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if not Path(path).is_file() or Path(path).stat().st_size == 0:
        raise RuntimeError('KDE active-window capture produced no image')
    return active[0]


class KeyboardController:
    """Semantic, bounded input; every pulse releases before returning to its caller.

    Therefore no keys remain down while a hunt checks GDB, Stop, or game state.
    The saved profile must have been accepted in Azahar; file parsing alone is not
    evidence of the emulator's in-memory configuration.
    """
    stop = staticmethod(lambda: False)

    def __init__(self, config=None, stop=lambda:False):
        from evdev import UInput, ecodes
        import atexit
        self.stop = stop
        self.config = config or DEFAULT_CONFIG
        self.mapping = active_keyboard_mapping(self.config, require_all=False)
        self.ecodes = ecodes
        self.keys = {b:getattr(ecodes, 'KEY_'+k) for b,k in self.mapping['buttons'].items()}
        self.device = UInput({ecodes.EV_KEY:list(self.keys.values())}, name='Pokemon3DS Bot Keyboard')
        self.held = set()
        self.closed = False
        self._walking_window = None
        self._burst_window = None
        self._fast_last_focus = 0.0
        atexit.register(self.close)
        time.sleep(.5)

    def release_all(self):
        if self.closed:return
        # Release every declared key, including any whose down write was interrupted.
        try:
            for key in set(self.keys.values()):
                self.device.write(self.ecodes.EV_KEY,key,0)
            self.device.syn()
        finally:self.held.clear()

    def close(self):
        if self.closed:return
        try:self.release_all()
        finally:
            self.device.close()
            self.closed = True

    def begin_walking(self, abort=lambda: False):
        """Focus once and retain the exact window identity for walking pulses.

        Subsequent pulses verify that same active window without repeatedly
        activating it or waiting for the historical 150 ms focus settle.
        """
        if self.stop() or abort():
            raise RuntimeError('Stop/cancel requested before walking focus')
        if active_keyboard_mapping(self.config, require_all=False) != self.mapping:
            raise RuntimeError('Active keyboard profile changed; input refused')
        candidates = window(focus=True, all_azahar=True)
        if len(candidates) != 1:
            raise RuntimeError('Need exactly one Pokémon game window')
        time.sleep(.15)
        active = [row for row in window(all_azahar=True) if row['active']]
        if len(active) != 1 or active[0]['id'] != candidates[0]['id']:
            raise RuntimeError('Game focus not confirmed (possibly a modal dialog)')
        self._walking_window = {key: active[0].get(key) for key in ('id', 'caption', 'resourceClass')}
        self._fast_last_focus = time.monotonic()
        return active[0]

    def _walking_focus(self):
        if not isinstance(self._walking_window, dict) or not self._walking_window.get('id'):
            raise RuntimeError('Walking focus session was not established')
        active = [row for row in window(all_azahar=True) if row.get('active')]
        if len(active) != 1:
            raise RuntimeError('Game focus changed during walking')
        for key, expected in self._walking_window.items():
            if expected is not None and active[0].get(key) != expected:
                raise RuntimeError('Game window identity changed during walking')
        return active[0]

    def _burst_focus(self):
        """Verify an already-settled input window without reactivating it."""
        if not isinstance(self._burst_window, dict) or not self._burst_window.get('id'):
            raise RuntimeError('Burst focus session was not established')
        active = [row for row in window(all_azahar=True) if row.get('active')]
        if len(active) != 1:
            raise RuntimeError('Game focus changed during input burst')
        for key, expected in self._burst_window.items():
            if expected is not None and active[0].get(key) != expected:
                raise RuntimeError('Game window identity changed during input burst')
        return active[0]

    def fast_pulse(self, button, *, hold=.060, gap=.005, abort=lambda: False):
        """Emit one Wild-FAST-style pulse during an established walk session.

        Focus and mapping are leased at session start and rechecked at a
        bounded interval, rather than paying a window activation/query cost on
        every directional pulse. Existing held controls (notably sprint) are
        preserved while this pulse's key is released independently.
        """
        if self.stop() or abort():
            raise RuntimeError('Stop/cancel requested before fast input')
        button = button.upper()
        if button not in self.keys:
            raise ValueError('Unknown semantic button '+button)
        if not .02 <= hold <= .2:
            raise ValueError('Hold must be 20–200 ms')
        if not 0 <= gap <= .2:
            raise ValueError('Gap must be 0–200 ms')
        if self.closed:
            raise RuntimeError('Input device is closed')
        if time.monotonic() - self._fast_last_focus >= .5:
            self._walking_focus()
            if active_keyboard_mapping(self.config, require_all=False) != self.mapping:
                raise RuntimeError('Active keyboard profile changed during fast walking')
            self._fast_last_focus = time.monotonic()
        key = self.keys[button]
        pressed = time.monotonic()
        self.held.add(key)
        try:
            self.device.write(self.ecodes.EV_KEY, key, 1); self.device.syn()
            deadline = time.monotonic() + hold
            while time.monotonic() < deadline and not self.stop() and not abort():
                time.sleep(min(.002, max(0.0, deadline - time.monotonic())))
        finally:
            self.device.write(self.ecodes.EV_KEY, key, 0); self.device.syn()
            self.held.discard(key)
        if gap:
            time.sleep(gap)
        return {'button': button, 'key': self.mapping['buttons'][button],
                'pressed_monotonic': pressed, 'released_monotonic': time.monotonic(),
                'hold_seconds': hold, 'gap_seconds': gap,
                'walking_session': True, 'focus_reused': True,
                'stop_requested': self.stop(), 'cancelled': abort()}

    def press(self, button, hold=.1, abort=lambda:False, before_keydown=None, journal=None,
              preserve_held=False, walking_session=False, reuse_confirmed_focus=False):
        """Send one bounded pulse and optionally journal the physical write boundary.

        ``journal`` is Wild Encounter diagnostic evidence only.  Its default
        leaves the established starter input behaviour unchanged.
        """
        def note(status, **details):
            if journal is not None:
                journal(status, button=button, **details)
        keydown_attempted=False
        keydown_returned=False
        start=None
        active=None
        focus_started=None
        focus_completed=None
        if self.stop() or abort():raise RuntimeError('Stop/cancel requested before input')
        button=button.upper()
        if button not in self.keys:raise ValueError('Unknown semantic button '+button)
        if not .02 <= hold <= .2:raise ValueError('Hold must be 20–200 ms')
        if self.closed:raise RuntimeError('Input device is closed')
        # This durable intent record precedes any possible uinput key-down.
        note('NO_INPUT_ATTEMPTED', hold_seconds=hold)
        try:
            if active_keyboard_mapping(self.config, require_all=False) != self.mapping:
                raise RuntimeError('Active keyboard profile changed; input refused')
            focus_started=time.monotonic()
            if walking_session:
                active=[self._walking_focus()]
                candidates=active
            elif reuse_confirmed_focus:
                active=[self._burst_focus()]
                candidates=active
            else:
                candidates=window(focus=True, all_azahar=True)
                if len(candidates)!=1:raise RuntimeError('Need exactly one Pokémon game window')
                time.sleep(.15)
                active=[w for w in window(all_azahar=True) if w['active']]
                if len(active)!=1 or active[0]['id']!=candidates[0]['id']:
                    raise RuntimeError('Game focus not confirmed (possibly a modal dialog)')
                self._burst_window = {key: active[0].get(key) for key in ('id','caption','resourceClass')}
            focus_completed=time.monotonic()
            if before_keydown is not None:
                hook_started=time.monotonic()
                before_keydown()
                hook_completed=time.monotonic()
                active=[w for w in window(all_azahar=True) if w['active']]
                if len(active)!=1 or active[0]['id']!=candidates[0]['id']:
                    raise RuntimeError('Game focus changed during pre-input observation')
            if self.stop() or abort():raise RuntimeError('Stop/cancel requested before key-down')
            key=self.keys[button]
            start=time.monotonic()
            self.held.add(key)
            keydown_attempted=True
            note('KEYDOWN_ATTEMPTED', key=self.mapping.get('buttons', {}).get(button, button))
            self.device.write(self.ecodes.EV_KEY,key,1);self.device.syn()
            keydown_returned=True
            note('KEYDOWN_WRITE_RETURNED', key=self.mapping.get('buttons', {}).get(button, button))
            deadline=time.monotonic()+hold
            while time.monotonic()<deadline and not self.stop() and not abort():time.sleep(min(.005,max(0,deadline-time.monotonic())))
        except BaseException as exc:
            if keydown_attempted:
                note('INPUT_OUTCOME_UNKNOWN', error=str(exc), keydown_write_returned=keydown_returned)
            raise
        finally:
            try:
                if preserve_held and keydown_attempted:
                    # Wild walking can hold B while issuing a directional
                    # pulse.  The default keeps the established Starter
                    # behaviour of releasing every declared key.
                    self.device.write(self.ecodes.EV_KEY, self.keys[button], 0)
                    self.device.syn()
                    self.held.discard(self.keys[button])
                else:
                    self.release_all()
            except BaseException as exc:
                if keydown_attempted:
                    note('INPUT_OUTCOME_UNKNOWN', error=f'release failure: {exc}', keydown_write_returned=keydown_returned)
                raise
            else:
                note('KEY_RELEASED', keydown_write_returned=keydown_returned)
        record={'button':button,'key':self.mapping['buttons'][button],
                'profile':self.mapping['name'],'pressed_monotonic':start,
                'released_monotonic':time.monotonic(),'window':active[0],
                'hold_seconds':hold,'focus_seconds':None if focus_started is None else focus_completed-focus_started,
                'walking_session':walking_session,'focus_reused':reuse_confirmed_focus,
                'stop_requested':self.stop(),'cancelled':abort()}
        if before_keydown is not None:
            record.update(pre_keydown_hook_started=hook_started,pre_keydown_hook_completed=hook_completed)
        return record

    def hold(self, button, abort=lambda:False, before_keydown=None, journal=None, walking_session=False):
        """Hold one semantic key for a bounded Wild-only movement session.

        The caller must release it with :meth:`release` or rely on
        ``release_all`` in this controller's context-manager exit.  This is an
        additive API; the established pulse-based ``press`` path is unchanged.
        """
        def note(status, **details):
            if journal is not None:
                journal(status, button=button, **details)
        if self.stop() or abort():
            raise RuntimeError('Stop/cancel requested before held input')
        button=button.upper()
        if button not in self.keys:
            raise ValueError('Unknown semantic button '+button)
        if self.closed:
            raise RuntimeError('Input device is closed')
        keydown_attempted=False
        keydown_returned=False
        try:
            if active_keyboard_mapping(self.config, require_all=False) != self.mapping:
                raise RuntimeError('Active keyboard profile changed; input refused')
            if walking_session:
                active=[self._walking_focus()]
            else:
                candidates=window(focus=True, all_azahar=True)
                if len(candidates)!=1:
                    raise RuntimeError('Need exactly one Pokémon game window')
                time.sleep(.15)
                active=[w for w in window(all_azahar=True) if w['active']]
                if len(active)!=1 or active[0]['id']!=candidates[0]['id']:
                    raise RuntimeError('Game focus not confirmed (possibly a modal dialog)')
            if before_keydown is not None:
                before_keydown()
            if self.stop() or abort():
                raise RuntimeError('Stop/cancel requested before held key-down')
            key=self.keys[button]
            self.held.add(key)
            keydown_attempted=True
            note('KEYDOWN_ATTEMPTED', key=self.mapping.get('buttons', {}).get(button, button), held=True)
            self.device.write(self.ecodes.EV_KEY,key,1);self.device.syn()
            keydown_returned=True
            note('KEYDOWN_WRITE_RETURNED', key=self.mapping.get('buttons', {}).get(button, button), held=True)
            return {'button':button,'key':self.mapping['buttons'][button],
                    'profile':self.mapping['name'],'held':True,'window':active[0]}
        except BaseException as exc:
            if keydown_attempted:
                note('INPUT_OUTCOME_UNKNOWN', error=str(exc), keydown_write_returned=keydown_returned, held=True)
            self.release_all()
            raise

    def release(self, button, journal=None):
        """Release one key that was acquired through :meth:`hold`."""
        button=button.upper()
        if button not in self.keys:
            raise ValueError('Unknown semantic button '+button)
        key=self.keys[button]
        try:
            self.device.write(self.ecodes.EV_KEY,key,0);self.device.syn()
        except BaseException as exc:
            if journal is not None:
                journal('INPUT_OUTCOME_UNKNOWN', button=button, error=f'release failure: {exc}', held=True)
            self.release_all()
            raise
        self.held.discard(key)
        if journal is not None:
            journal('KEY_RELEASED', button=button, held=True)

    def __enter__(self):return self
    def __exit__(self,*args):self.close()


def press(button, hold=.1):
    with KeyboardController() as controller:return controller.press(button,hold)


def press_left():
    return press('LEFT')


if __name__=='__main__':
    import argparse
    import signal
    def interrupted(signum, frame):
        raise SystemExit(128+signum)
    for sig in (signal.SIGTERM,signal.SIGINT,signal.SIGHUP):signal.signal(sig,interrupted)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=('probe','focus','left','inspect','mapping','press'))
    p.add_argument('button',nargs='?',choices=BUTTONS)
    args=p.parse_args()
    if args.action=='press' and not args.button:p.error('press requires a semantic button')
    if args.action in ('left','press'):result=press(args.button or 'LEFT')
    elif args.action=='mapping':result=active_keyboard_mapping(require_all=False)
    else:result=window(args.action in ('focus','inspect'))
    if args.action=='inspect':
        import subprocess
        time.sleep(.3)
        subprocess.run(['spectacle','-b','-n','-o',str(Path(__file__).parent/'captures/focused_emulator.png')],check=True)
    print(json.dumps(result,indent=2))
