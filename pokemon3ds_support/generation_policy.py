"""Encounter modifier facts and adapter-owned generation semantics.

Detection reports facts only.  Encounter policies decide whether a fact is
relevant and how it changes RNG consumption; the core search never assigns a
global meaning to Shiny Charm, Masuda, chains, or encounter abilities.
"""
from dataclasses import dataclass,field,replace
from enum import Enum
from typing import Any,Callable

from .pokemon import shiny_xor


class ModifierState(str,Enum):
    TRUE='TRUE'
    FALSE='FALSE'
    UNKNOWN='UNKNOWN'
    NOT_APPLICABLE='NOT_APPLICABLE'


@dataclass(frozen=True)
class ModifierFact:
    state:ModifierState
    value:Any=None
    source:str=''

    def __post_init__(self):
        if not isinstance(self.state,ModifierState):raise TypeError('Modifier state must be explicit')
        if self.state in (ModifierState.UNKNOWN,ModifierState.NOT_APPLICABLE) and self.value is not None:
            raise ValueError('Unknown/not-applicable modifier cannot carry a value')

    @classmethod
    def true(cls,source='',value=True):return cls(ModifierState.TRUE,value,source)
    @classmethod
    def false(cls,source='',value=False):return cls(ModifierState.FALSE,value,source)
    @classmethod
    def unknown(cls,source=''):return cls(ModifierState.UNKNOWN,None,source)
    @classmethod
    def not_applicable(cls,source=''):return cls(ModifierState.NOT_APPLICABLE,None,source)


def _unknown():return ModifierFact.unknown('no verified detector')


@dataclass(frozen=True)
class EncounterModifiers:
    shiny_charm:ModifierFact=field(default_factory=_unknown)
    shiny_locked:ModifierFact=field(default_factory=_unknown)
    forced_shiny_mode:ModifierFact=field(default_factory=_unknown)
    shiny_roll_count:ModifierFact=field(default_factory=_unknown)
    guaranteed_perfect_ivs:ModifierFact=field(default_factory=_unknown)
    synchronize_active:ModifierFact=field(default_factory=_unknown)
    synchronize_nature:ModifierFact=field(default_factory=_unknown)
    cute_charm_active:ModifierFact=field(default_factory=_unknown)
    lead_ability:ModifierFact=field(default_factory=_unknown)
    masuda_active:ModifierFact=field(default_factory=_unknown)
    parent_languages:ModifierFact=field(default_factory=_unknown)
    friend_safari_active:ModifierFact=field(default_factory=_unknown)
    fishing_chain:ModifierFact=field(default_factory=_unknown)
    radar_state:ModifierFact=field(default_factory=_unknown)
    dexnav_state:ModifierFact=field(default_factory=_unknown)
    sos_chain:ModifierFact=field(default_factory=_unknown)

    def to_dict(self):
        return {name:dict(state=fact.state.value,value=fact.value,source=fact.source)
                for name,fact in self.__dict__.items()}


def detect_available_modifiers(*,save=None,party=None):
    """Return only facts supported by current verified readers.

    The current X/Y save reader has no verified Shiny Charm/event-work mapping,
    and the strict PK6 core does not decode a verified lead ability.  Inputs are
    accepted for future detectors but never guessed from bag/party heuristics.
    """
    return EncounterModifiers()


@dataclass(frozen=True)
class ShinyProbe:
    final_pid:int
    shiny_xor:int
    shiny:bool
    rolls_checked:int
    pid_rolls:tuple


class PredictionUnavailable(RuntimeError):pass


class GenerationPolicy:
    """Adapter-facing semantics used by the generic streaming search."""
    name='UNSPECIFIED'
    required_modifiers=()
    # Accelerated live approach is opt-in. Unknown/new encounter mechanisms
    # remain on the verified Normal precision path until live evidence shows
    # that Unthrottled is both useful and safe for their scene.
    supports_unthrottled_approach=False

    def __init__(self,modifiers=None):
        self.modifiers=modifiers or EncounterModifiers()

    def validate(self,shiny_required=True):
        locked=self.modifiers.shiny_locked
        if shiny_required and locked.state is ModifierState.TRUE:
            raise PredictionUnavailable('ENCOUNTER_SHINY_LOCKED')
        if shiny_required and locked.state is ModifierState.UNKNOWN and 'shiny_locked' in self.required_modifiers:
            raise PredictionUnavailable('UNKNOWN_REQUIRED_MODIFIER: shiny_locked')
        for name in self.required_modifiers:
            if getattr(self.modifiers,name).state is ModifierState.UNKNOWN:
                raise PredictionUnavailable(f'UNKNOWN_REQUIRED_MODIFIER: {name}')

    def probe_shiny(self,outputs,tid,sid):raise NotImplementedError
    def build_candidate(self,outputs,advance,snapshot,target,probe):raise NotImplementedError


class PIDRollPolicy(GenerationPolicy):
    """Reusable PID-roll selection; adapters supply offsets and final-roll rule.

    ``first_shiny_else_last`` models a common reroll shape, but no encounter is
    assigned that shape globally.  Its adapter must explicitly choose it.
    """
    def __init__(self,pid_offsets=(1,),selection='first_shiny_else_last',modifiers=None):
        super().__init__(modifiers)
        if not pid_offsets or any(type(x) is not int or x<0 for x in pid_offsets):
            raise ValueError('PID offsets must be nonnegative integers')
        if selection not in ('first_shiny_else_last','first','last'):
            raise ValueError('Unknown PID roll selection')
        self.pid_offsets=tuple(pid_offsets);self.selection=selection

    @property
    def required_output_count(self):return max(self.pid_offsets)+1

    def probe_shiny(self,outputs,tid,sid):
        rolls=tuple(outputs[offset] for offset in self.pid_offsets)
        selected=rolls[0]
        if self.selection=='last':selected=rolls[-1]
        elif self.selection=='first_shiny_else_last':
            selected=rolls[-1]
            for pid in rolls:
                if shiny_xor(pid,tid,sid)<16:
                    selected=pid;break
        xor=shiny_xor(selected,tid,sid)
        return ShinyProbe(selected,xor,xor<16,len(rolls),rolls)


def xy_starter_modifiers(detected=None):
    """Effective facts for the verified ordinary XY starter mechanism."""
    detected=detected or detect_available_modifiers()
    na=ModifierFact.not_applicable('not used by ordinary XY starter generation')
    return replace(detected,
        shiny_locked=ModifierFact.false('verified ordinary XY starter policy'),
        forced_shiny_mode=ModifierFact.false('verified ordinary XY starter policy'),
        shiny_roll_count=ModifierFact.true('verified single direct starter PID',1),
        guaranteed_perfect_ivs=ModifierFact.false('verified ordinary starter IV layout',0),
        synchronize_active=na,synchronize_nature=na,cute_charm_active=na,
        lead_ability=na,masuda_active=na,parent_languages=na,
        friend_safari_active=na,fishing_chain=na,radar_state=na,
        dexnav_state=na,sos_chain=na)
