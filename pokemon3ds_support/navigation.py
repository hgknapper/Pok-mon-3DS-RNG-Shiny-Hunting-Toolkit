"""Navigation outcomes are observations, never inferred from a button pulse."""
from enum import Enum

class NavigationOutcome(str, Enum):
    TURN_ONLY='TURN_ONLY'
    MOVED_ONE_TILE='MOVED_ONE_TILE'
    EVENT_TRIGGERED='EVENT_TRIGGERED'
    BLOCKED='BLOCKED'
    UNKNOWN='UNKNOWN'

def classify_navigation(*, event_started=False, before_tile=None, after_tile=None,
                        before_facing=None, after_facing=None, blocked_observed=False):
    """Tiles must come from a verified observer. Missing coordinates stay UNKNOWN.

    Camera-relative screen pixels are not tile coordinates. BLOCKED requires an
    explicit obstacle observation; absence of displacement alone is insufficient.
    """
    if event_started:return NavigationOutcome.EVENT_TRIGGERED
    if before_tile is None or after_tile is None:return NavigationOutcome.UNKNOWN
    delta=sum(abs(a-b) for a,b in zip(before_tile,after_tile))
    if len(before_tile)!=2 or len(after_tile)!=2:raise ValueError('Need two-dimensional tile coordinates')
    if delta==1:return NavigationOutcome.MOVED_ONE_TILE
    if delta==0:
        if before_facing is not None and after_facing is not None and before_facing!=after_facing:
            return NavigationOutcome.TURN_ONLY
        if blocked_observed:return NavigationOutcome.BLOCKED
    return NavigationOutcome.UNKNOWN
