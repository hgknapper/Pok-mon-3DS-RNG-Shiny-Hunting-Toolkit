"""Reusable two-positive Field-return gate for post-capture adapters."""
from __future__ import annotations
import time
from .wild_supervised_sequence import settled_overworld

def transfer_message_action_needed(sample, *, already_sent=False):
    """Return whether the single post-nickname transfer-message A is needed."""
    return (not already_sent and
            not (isinstance(sample, dict) and settled_overworld(sample)))

def automatic_transfer_transition_allowed(state, *, first_a_sent,
                                          stop_requested=False):
    """Gate the single automatic transfer-message A.

    This is deliberately narrower than a generic post-capture transition:
    only a verified first nickname A may authorize it, and STOP always wins.
    """
    return (not stop_requested and bool(first_a_sent) and
            state in ('FIELD_PENDING', 'POST_NICKNAME_TRANSITION'))

def verify_two_positive_field(observe, *, stop=lambda: False, timeout=25.0,
                              sleep=time.sleep):
    """Require two fresh settled-overworld observations after the handoff."""
    deadline=time.monotonic()+float(timeout); positives=[]
    while time.monotonic() < deadline:
        if stop(): return {'state':'STOPPED','reason':'STOP requested','observations':positives}
        sample=observe()
        if isinstance(sample,dict) and settled_overworld(sample):
            marker=sample.get('sample_monotonic',sample.get('monotonic'))
            # A caller must publish a fresh marker for each read.  Falling
            # back to the host clock would allow a reused/cached mapping to
            # masquerade as the second independent Field observation.
            if not isinstance(marker, (int, float)):
                sleep(.05)
                continue
            if not positives or marker != positives[-1].get('marker'):
                positives.append({'marker':marker,'sample':sample})
                if len(positives) >= 2:
                    return {'state':'FIELD_RETURN_VERIFIED','observations':positives}
        sleep(.05)
    return {'state':'FIELD_RETURN_UNVERIFIED','reason':'two positive Field observations were not obtained',
            'observations':positives}
