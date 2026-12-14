"""Supervised nickname cursor initialization and NO selection gate."""
from __future__ import annotations
import time
from .research.xy_nickname_dynamic_resolver import resolve

def initialize_and_select_no(read, move_down, *, screen_confirmed=False,
                             stop=lambda: False, resamples=3, delay=.08):
    """Return a verified NO state or UNKNOWN; movement is explicitly gated."""
    last=None
    for _ in range(max(1,resamples)):
        if stop(): return {'state':'STOPPED','reason':'STOP requested'}
        last=resolve(read)
        if last['state'] in ('YES','NO'): break
        if last['state'] not in ('CURSOR_UNINITIALIZED','UNKNOWN'):
            return last
        time.sleep(max(0,delay))
    if last and last.get('state')=='NO': return last
    if not screen_confirmed:
        return {'state':'UNKNOWN','reason':'cursor movement requires nickname-screen confirmation','last':last}
    if stop(): return {'state':'STOPPED','reason':'STOP requested'}
    if not move_down(): return {'state':'UNKNOWN','reason':'guarded cursor movement failed','last':last}
    time.sleep(max(0,delay)); result=resolve(read)
    return result if result.get('state')=='NO' else {'state':'UNKNOWN','reason':'NO was not verified after movement','last':result}

def confirm_no_and_exit(read, press_a, menu_exited, *, stop=lambda: False):
    """Confirm an already-selected NO exactly once, then require menu exit."""
    if stop(): return {'state':'STOPPED','reason':'STOP requested'}
    current=resolve(read)
    if current.get('state')!='NO':
        return {'state':'UNKNOWN','reason':'NO was not revalidated before A','last':current}
    if not press_a(): return {'state':'UNKNOWN','reason':'guarded A failed','last':current}
    if stop(): return {'state':'STOPPED','reason':'STOP requested after A'}
    if not menu_exited(): return {'state':'UNKNOWN','reason':'nickname menu did not exit','last':current}
    return {'state':'FIELD_PENDING','reason':'NO confirmed once; await authoritative Field gate'}

def normalize_post_confirmation_transition(result, *, confirm_sent=False,
                                            exit_observation=None):
    """Preserve a successful NO A while the nickname object is transitional.

    The first guarded A is irreversible.  A resolver that still sees the
    nickname object immediately afterward is inconclusive, rather than proof
    that the input failed.  Promote only this narrow case to a supervised
    post-nickname transition; callers must still identify/confirm the
    transfer message before sending its dismiss A.
    """
    normalized=dict(result or {})
    if (normalized.get('state') == 'UNKNOWN' and
            normalized.get('reason') == 'nickname menu did not exit' and
            bool(confirm_sent) and
            isinstance(exit_observation, dict) and
            exit_observation.get('state') == 'NICKNAME_STILL_ACTIVE'):
        normalized['state']='POST_NICKNAME_TRANSITION'
        normalized['reason']='nickname confirmation A accepted; exit observation is transitional'
    normalized['confirm_a_sent']=bool(confirm_sent)
    if isinstance(exit_observation, dict):
        normalized['exit_observation']=dict(exit_observation)
    return normalized

def verify_nickname_exit(read, *, samples=2, delay=.08, stop=lambda: False):
    """Require repeated readable post-NO observations before declaring exit.

    A single resolver UNKNOWN is ambiguous. Repeated UNKNOWN results with a
    readable anchor are still only an exit candidate; callers must combine this
    with a positive next-state detector before declaring Field.
    """
    seen=[]
    for _ in range(max(2,int(samples))):
        if stop(): return {'state':'STOPPED','reason':'STOP requested','samples':seen}
        result=resolve(read); seen.append(result)
        if result.get('state') != 'UNKNOWN':
            return {'state':'NICKNAME_STILL_ACTIVE','reason':'nickname resolver remains valid','samples':seen}
        reason=str(result.get('reason',''))
        if any(token in reason.lower() for token in ('short read','read callback','unavailable')):
            return {'state':'UNKNOWN','reason':'nickname pointer read was not reliable','samples':seen}
        if _ + 1 < max(2,int(samples)): time.sleep(max(0,delay))
    return {'state':'NICKNAME_EXIT_CANDIDATE','reason':'repeated resolver rejection; next-state evidence still required','samples':seen}
