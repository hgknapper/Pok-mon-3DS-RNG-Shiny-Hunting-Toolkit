"""State-checked XY daycare dialogue actions."""
from __future__ import annotations
import time, struct
from .bounded_xy import RouteReader, CodeCache
from .control import KeyboardController, window
from .daycare_dialogue import read_live_daycare_menu, read_live_daycare_final_message

EGG_READY_ADDRESS = 0x08C80124
EGG_SEED_ADDRESS = 0x08C8012C

def _wait_text_or_menu(g, rr, trainer, profile, phase, deadline, press, stop=lambda: False):
    while time.monotonic() < deadline:
        if stop():
            raise RuntimeError('STOP requested')
        o = read_live_daycare_menu(g, trainer, profile, phase=phase)
        if o.verified: return o
        s = rr.snapshot()
        if s.get('state') == 'DIALOGUE_READY':
            press('A'); time.sleep(.3)
        else: time.sleep(.12)
    raise RuntimeError(f'{phase} daycare menu was not verified')

def reject_to_final(g, trainer, profile, *, timeout=45, stop=lambda: False):
    """Navigate both menus and stop at the verified final rejection message."""
    rr = RouteReader(CodeCache(g, profile), trainer, 'daycare-actions', profile)
    c = KeyboardController(); c.release_all()
    try:
        wins = window(focus=True)
        if len(wins) != 1 or not wins[0].get('active'):
            raise RuntimeError('Game focus not confirmed before rejection dialogue')
        if stop(): raise RuntimeError('STOP requested')
        c.press('A', hold=.1); time.sleep(.3)
        first = _wait_text_or_menu(g, rr, trainer, profile, 'FIRST', time.monotonic()+timeout,
                                   lambda key: c.press(key, hold=.1), stop=stop)
        if first.state.value != 'FIRST_YES_SELECTED': raise RuntimeError('first menu did not open on YES')
        if stop(): raise RuntimeError('STOP requested')
        c.press('DOWN', hold=.1); time.sleep(.25)
        no1 = read_live_daycare_menu(g, trainer, profile, phase='FIRST')
        if not no1.verified or no1.state.value != 'FIRST_NO_SELECTED': raise RuntimeError('first NO was not verified')
        if stop(): raise RuntimeError('STOP requested')
        c.press('A', hold=.1); time.sleep(.4)
        second = _wait_text_or_menu(g, rr, trainer, profile, 'SECOND', time.monotonic()+timeout,
                                    lambda key: c.press(key, hold=.1), stop=stop)
        if second.state.value != 'SECOND_YES_SELECTED': raise RuntimeError('second menu did not open on YES')
        if stop(): raise RuntimeError('STOP requested')
        c.press('DOWN', hold=.1); time.sleep(.25)
        no2 = read_live_daycare_menu(g, trainer, profile, phase='SECOND')
        if not no2.verified or no2.state.value != 'SECOND_NO_SELECTED': raise RuntimeError('second NO was not verified')
        if stop(): raise RuntimeError('STOP requested')
        c.press('A', hold=.1); time.sleep(.5)
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            if stop(): raise RuntimeError('STOP requested')
            final=read_live_daycare_final_message(g, profile)
            if final.verified: return final.as_dict()
            time.sleep(.15)
        raise RuntimeError('final rejection message was not verified')
    finally:
        c.release_all(); c.close()


def reject_verified_final_message(g, profile, *, timeout=15, stop=lambda: False):
    """Decline the current verified non-shiny egg at the final message.

    This is the recovery path when no qualifying future target exists inside
    the current search horizon.  It performs exactly one guarded A/X pulse,
    only after the owned final acknowledgement is read, and requires the egg
    flag to clear and the seed to change.  The caller then generates the next
    egg before searching again from a fresh Main MT state.
    """
    if stop():
        raise RuntimeError('STOP requested')
    final = read_live_daycare_final_message(g, profile)
    if not final.verified:
        raise RuntimeError('final rejection message was not verified for fallback decline')
    ready_before = g.read(EGG_READY_ADDRESS, 1)[0]
    seed_before = g.read(EGG_SEED_ADDRESS, 8)
    if ready_before != 1:
        raise RuntimeError('egg-ready was not active before fallback decline')
    wins = window(focus=True)
    if len(wins) != 1 or not wins[0].get('active'):
        raise RuntimeError('Game focus not confirmed before fallback decline')
    c = KeyboardController(); c.release_all()
    try:
        c.press('A', hold=.1, abort=stop)
        deadline = time.monotonic() + timeout
        last_ready = ready_before
        last_seed = seed_before
        while time.monotonic() < deadline:
            if stop():
                raise RuntimeError('STOP requested')
            last_ready = g.read(EGG_READY_ADDRESS, 1)[0]
            last_seed = g.read(EGG_SEED_ADDRESS, 8)
            if last_ready == 0 and last_seed != seed_before:
                return {'status': 'FALLBACK_REJECTED',
                        'final_message': final.as_dict(),
                        'input_sent': True,
                        'egg_ready_before': ready_before,
                        'egg_ready_after': last_ready,
                        'seed_before': seed_before.hex(),
                        'seed_after': last_seed.hex()}
            time.sleep(.05)
        raise RuntimeError('fallback decline transition was not verified')
    finally:
        c.release_all(); c.close()

def accept_shiny(g, trainer, profile, *, timeout=30, stop=lambda: False):
    """Accept a verified shiny offer and require a new valid party PK6."""
    # The live party reader is part of the GUI/profile layer.  Keep this
    # import local so the action module remains lightweight, but import the
    # actual exported reader (``breeding_live`` intentionally only exposes
    # daycare-parent and waiting-egg readers).
    from .gui import read_party
    before = read_party(g, trainer, profile)
    rr = RouteReader(CodeCache(g, profile), trainer, 'daycare-actions', profile)
    c=KeyboardController(); c.release_all()
    try:
        wins = window(focus=True)
        if len(wins) != 1 or not wins[0].get('active'):
            raise RuntimeError('Game focus not confirmed before shiny acceptance')
        c.press('A', hold=.1); time.sleep(.3)
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            if stop(): raise RuntimeError('STOP requested')
            o=read_live_daycare_menu(g, trainer, profile, phase='FIRST')
            if o.verified:
                if o.state.value != 'FIRST_YES_SELECTED': raise RuntimeError('shiny offer did not open on YES')
                c.press('A', hold=.1); time.sleep(.5); break
            s=rr.snapshot()
            if s.get('state')=='DIALOGUE_READY': c.press('A', hold=.1); time.sleep(.3)
            else: time.sleep(.12)
        else: raise RuntimeError('shiny acceptance menu not verified')
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            if stop(): raise RuntimeError('STOP requested')
            # The egg can be committed to the party before the route reader
            # publishes OVERWORLD (and that publication can be missed during
            # the short dialogue transition).  Party identity is the
            # authoritative post-acceptance proof, so poll it directly and
            # require one stable new PID/EC record instead of gating on a
            # secondary scene label.
            after=read_party(g, trainer, profile)
            new=[p for p in after if p and not any(
                q and p.get('pid') == q.get('pid') and p.get('ec') == q.get('ec')
                for q in before)]
            if len(new)==1 and new[0].get('egg') is True:
                return {'pokemon':new[0], 'party_before':before, 'party_after':after}
            time.sleep(.2)
        raise RuntimeError('accepted egg or new party PK6 was not verified')
    finally:
        c.release_all(); c.close()
