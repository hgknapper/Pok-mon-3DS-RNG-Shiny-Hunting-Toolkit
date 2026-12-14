"""Read-only battle observations for Wild Encounter.

No RAM offsets are supplied here until they are validated per installed profile.
"""
from dataclasses import dataclass

LIFECYCLE_STATES=('OVERWORLD','ENTERING_BATTLE','ACTIVE_WILD_BATTLE','EXITING_BATTLE','UNKNOWN')

@dataclass(frozen=True)
class EncounterObservation:
    encounter_type: str
    enemies: tuple
    verified: bool = False
    reason: str = ''
    lifecycle: str = 'UNKNOWN'

class BattleObserver:
    def __init__(self, profile, reader=None):
        self.profile = profile
        self.reader = reader
        spec = profile.get('wild_encounter') or {}
        if spec.get('status') != 'VERIFIED':
            raise ValueError('Wild encounter RAM profile is not verified for '+str(profile.get('id')))

    def read(self):
        raise NotImplementedError('Battle RAM observation is awaiting revision-specific research')

def validate_lifecycle(context, enemies=()):
    """Require independent context evidence; PK6 presence cannot establish battle ownership."""
    if not isinstance(context,dict) or context.get('verified') is not True:
        return 'UNKNOWN'
    state=context.get('lifecycle')
    if state not in LIFECYCLE_STATES: return 'UNKNOWN'
    if state=='ACTIVE_WILD_BATTLE':
        if context.get('ownership')!='WILD' or not enemies: return 'UNKNOWN'
    return state

def classify_slots(slots):
    """Classify already validated occupied slots; never infers from the UI method."""
    if slots is None: return EncounterObservation('UNKNOWN',(),False,'missing slot read')
    occupied=tuple(slot for slot in slots if slot is not None)
    if not occupied: return EncounterObservation('UNKNOWN',(),False,'no validated occupied enemy slots')
    if any(not isinstance(slot,dict) or slot.get('occupied') is False for slot in occupied):
        return EncounterObservation('INCOMPLETE',occupied,False,'partially read enemy slots')
    return EncounterObservation('HORDE' if len(occupied)>1 else 'SINGLE',occupied,True)
