"""Fail-closed post-capture screen gates.

The current Y 1.5 captures do not expose a verified RAM-only Pokédex marker;
the supervised controller may use explicit operator confirmation until one is
found.  No screen is inferred from battle teardown alone.
"""
from __future__ import annotations
from dataclasses import dataclass
from .research.xy_nickname_dynamic_resolver import resolve as resolve_nickname
from .research.xy_registration_detector import stable_observation
from .dialogue_reader import read_current_dialogue

@dataclass(frozen=True)
class PostCaptureObservation:
    state: str
    reason: str
    automatic: bool = False
    evidence: dict = None

def detect_pokedex(read=None) -> PostCaptureObservation:
    if not callable(read):
        return PostCaptureObservation('UNKNOWN', 'registration read callback unavailable', False, {})
    try:
        result = stable_observation(read, count=2)
    except Exception as exc:
        return PostCaptureObservation('UNKNOWN', f'registration observation failed: {exc}', False, {})
    state = result.get('state')
    if state == 'REGISTRATION_CANDIDATE' and result.get('stable'):
        return PostCaptureObservation(
            'POKEDEX_REGISTRATION',
            'two fresh matching Y 1.5 registration observations; observation-only',
            False, result)
    if state == 'NICKNAME':
        return PostCaptureObservation('NICKNAME_PROMPT', 'tested nickname tuple observed', False, result)
    if state == 'TRANSFER':
        return PostCaptureObservation('TRANSFER', 'tested transfer tuple observed', False, result)
    return PostCaptureObservation('UNKNOWN', result.get('reason', 'registration state not recognized'), False, result)

def detect_nickname(read=None) -> PostCaptureObservation:
    """Detect the dynamically owned Y 1.5 nickname menu candidate.

    The resolver validates the active anchor, vtable, selection-record
    backlink and two-option flags. It is intentionally separate from the
    cursor value: 0/0 is an uninitialized prompt, not a selection.
    """
    if not callable(read):
        return PostCaptureObservation('UNKNOWN','nickname read callback unavailable',False)
    result=resolve_nickname(read)
    if result.get('state') in ('YES','NO'):
        return PostCaptureObservation('NICKNAME_PROMPT',
            'dynamic nickname ownership and two-option record validated',True)
    if result.get('state') == 'CURSOR_UNINITIALIZED':
        # A valid two-option record with 0/0 flags is also seen during the
        # first-time Pokédex flow.  It is not enough to authorize nickname
        # input; the supervised registration checkpoint must advance first.
        return PostCaptureObservation('UNKNOWN',
            'nickname candidate is uninitialized; registration may still be active',False)
    return PostCaptureObservation('UNKNOWN',result.get('reason','nickname resolver rejected state'),False)

def detect_postcapture_screen(read=None) -> PostCaptureObservation:
    """Identify a known post-capture screen before consulting cursor state.

    The six-field process/child tuple identifies the nickname screen even when
    its logical cursor is still uninitialized (0/0).  That is screen identity,
    not permission to press a key: callers must still run the nickname cursor
    initializer and require a verified YES/NO state before input.
    """
    # Prefer text from the dynamically owned child.  The six-field tuple can
    # look transfer-like while the visible screen is still the nickname
    # question; the owned message stream distinguishes those states directly.
    dialogue = read_current_dialogue(read)
    if dialogue.verified:
        mapped = {
            'POKEDEX_REGISTRATION': 'POKEDEX_REGISTRATION',
            'NICKNAME_PROMPT': 'NICKNAME_PROMPT',
            'TRANSFER_TO_BOX': 'TRANSFER',
        }.get(dialogue.message_id)
        if mapped:
            return PostCaptureObservation(mapped, dialogue.reason, True,
                                          dialogue.evidence)
    tuple_state = detect_pokedex(read)
    # A short-lived nickname object can coexist with a transfer-like child
    # tuple while the process chain is settling. Prefer the independently
    # owned dynamic nickname resolver before authorizing any transfer A.
    if tuple_state.state == 'TRANSFER':
        nickname_state = detect_nickname(read)
        if nickname_state.state == 'NICKNAME_PROMPT':
            return nickname_state
    if tuple_state.state in ('POKEDEX_REGISTRATION', 'NICKNAME_PROMPT', 'TRANSFER'):
        return tuple_state
    return detect_nickname(read)

def registration_advance_authorized(observation: PostCaptureObservation) -> bool:
    """Return whether exactly one registration A may be authorized."""
    return bool(observation and observation.state == 'POKEDEX_REGISTRATION'
                and observation.evidence and observation.evidence.get('stable') is True)

def registration_transition_valid(observation: PostCaptureObservation) -> bool:
    """Accept only a fresh known post-registration screen after the A."""
    return bool(observation and observation.state in ('NICKNAME_PROMPT', 'TRANSFER'))

def operator_gate(screen: str) -> PostCaptureObservation:
    allowed={'POKEDEX_REGISTRATION','NICKNAME_PROMPT','FIELD'}
    if screen not in allowed:
        return PostCaptureObservation('UNKNOWN','unsupported operator screen confirmation',False)
    return PostCaptureObservation(screen,'operator-confirmed supervised checkpoint',False)


def capture_success_candidate(observation: PostCaptureObservation, *, encounter_identity: str, throw_sequence: int, observed_sequence: int) -> dict:
    """Mark a fresh known post-capture screen as candidate-only evidence."""
    if not observation or observation.state not in ('POKEDEX_REGISTRATION','NICKNAME_PROMPT','TRANSFER'):
        return {'status':'UNKNOWN','reason':'screen is not a known post-capture state'}
    if observed_sequence <= throw_sequence:
        return {'status':'UNKNOWN','reason':'post-capture observation is stale'}
    if not observation.evidence or observation.evidence.get('stable') is not True:
        return {'status':'UNKNOWN','reason':'post-capture evidence is not stable'}
    return {'status':'CAPTURE_SUCCESS_CANDIDATE','encounter_identity':encounter_identity,
            'throw_sequence':throw_sequence,'sequence':observed_sequence,
            'screen':observation.state,'evidence':observation.evidence,
            'automatic_capture_proof':False}
