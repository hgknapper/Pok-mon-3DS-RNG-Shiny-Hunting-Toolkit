"""Single F6 orchestration with fresh session isolation; no retry loop.

The caller must supply a verified title observer. That RAM classifier is not yet
available for X 1.0, so this is tested infrastructure, not an enabled hunt path.
"""
import uuid
from .state_observer import ManualMode

class RestartController:
    def __init__(self,release_all,send_f6,validate_identity,make_observer,stop=lambda:False):
        self.release_all,self.send_f6=release_all,send_f6
        self.validate_identity,self.make_observer=validate_identity,make_observer
        self.stop=stop;self.session=None;self.rng_baseline=None;self.manual_reason=None
    def check_stop(self):
        if self.stop():raise ManualMode('Stop requested during restart')
    def restart_emulator_game(self,timeout=30):
        try:
            self.release_all();self.check_stop()
            self.validate_identity();self.check_stop()
            # Invalidate previous stream before F6 can possibly reach the emulator.
            self.rng_baseline=None;self.session=str(uuid.uuid4())
            self.send_f6()  # Exactly once; an exception never causes an automatic retry.
            self.check_stop()
            observer=self.make_observer(self.session)
            result=observer.wait_for_state('TITLE_CONTINUE',timeout)
            self.check_stop();self.validate_identity();self.check_stop()
            return result
        except Exception as exc:
            self.manual_reason=str(exc)
            raise ManualMode(f'Restart stopped: {exc}') from exc
        finally:self.release_all()


def send_f6_once(controls, stop=lambda:False):
    """Native Steam Deck adapter. No hotkey remapping or guest memory writes."""
    import time
    from .control import window
    from evdev import UInput,ecodes
    controls.release_all()
    if stop():raise ManualMode('Stop before F6')
    candidates=window(focus=True)
    if len(candidates)!=1:raise ManualMode('Need one Pokémon X/Y window')
    with UInput({ecodes.EV_KEY:[ecodes.KEY_F6]},name='Pokemon3DS Restart') as device:
        try:
            time.sleep(.5)  # Host virtual keyboard registration, not game synchronization.
            active=[w for w in window(all_azahar=True) if w['active']]
            if len(active)!=1 or active[0]['id']!=candidates[0]['id']:
                raise ManualMode('Restart window focus not confirmed')
            if stop():raise ManualMode('Stop before F6 key-down')
            device.write(ecodes.EV_KEY,ecodes.KEY_F6,1);device.syn()
            deadline=time.monotonic()+.08
            while time.monotonic()<deadline and not stop():time.sleep(.005)
        finally:
            device.write(ecodes.EV_KEY,ecodes.KEY_F6,0);device.syn();controls.release_all()
