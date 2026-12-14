"""Phase-1 Wild Encounter configuration and fail-closed lifecycle scaffold."""
from dataclasses import dataclass
from .battle_observer import BattleObserver, classify_slots, validate_lifecycle
from .encounter_catching import CatchController
from .encounter_preservation import EncounterPreserver
from .wild_movement import MovementSettings, DIRECTIONS

METHODS=('Automatic walking/spinning','Sweet Scent — repeated Horde encounters','Honey — where supported and verified')
READY_PHASE='PHASE 1 — GUI / scaffold only'

@dataclass(frozen=True)
class WildEncounterConfig:
    method: str = METHODS[0]
    target: str = 'Any Pokémon'
    auto_catch: bool = False
    stop_perfect_ivs: bool = False
    catch_every_encounter: bool = False
    minimum_iv_per_stat: int | None = None
    minimum_iv_total: int | None = None
    create_pre_catch_state: bool = True
    save_after_catch: bool = True
    ball_priority: tuple[str, ...] = ('Quick Ball','Ultra Ball','Great Ball','Poké Ball')
    prefer_quick_ball_first_turn: bool = True
    allow_master_ball: bool = False
    sprint: bool = True
    movement_direction: str = DIRECTIONS[0]

def validate_config(config, profile=None):
    if config.method not in METHODS: raise ValueError('Unsupported encounter method')
    if config.movement_direction not in DIRECTIONS: raise ValueError('Unsupported movement direction')
    from .encounter_catching import CatchPolicy, WildTargetPolicy
    WildTargetPolicy(catch_every_encounter=config.catch_every_encounter,
                     minimum_iv_per_stat=config.minimum_iv_per_stat,
                     minimum_iv_total=config.minimum_iv_total)
    CatchPolicy(auto_catch=config.auto_catch,
                create_pre_catch_state=config.create_pre_catch_state,
                save_after_catch=config.save_after_catch,
                ball_priority=tuple(config.ball_priority),
                prefer_quick_ball_first_turn=config.prefer_quick_ball_first_turn,
                allow_master_ball=config.allow_master_ball)
    if profile is not None and (profile.get('wild_encounter') or {}).get('status') != 'VERIFIED':
        raise ValueError('Wild Encounter is unavailable: no verified battle RAM profile for '+str(profile.get('id')))
    return config

class WildEncounterHunt:
    def __init__(self, config, profile, stop=lambda:False, event=None):
        self.config=validate_config(config,profile); self.profile=profile; self.stop=stop; self.event=event or (lambda *a:None)
        self.observer=BattleObserver(profile); self.preserver=EncounterPreserver(profile); self.catcher=CatchController(profile)

    def run_once(self):
        if self.stop(): return {'status':'STOPPED','reason':'stop requested'}
        raise NotImplementedError('Encounter generation and battle RAM addresses await research')

def dispatch_validated_slots(slots, context=None):
    observation=classify_slots(slots)
    if not observation.verified: return {'status':'AMBIGUOUS','observation':observation}
    lifecycle=validate_lifecycle(context,observation.enemies)
    observation=observation.__class__(observation.encounter_type,observation.enemies,observation.verified,observation.reason,lifecycle)
    if lifecycle!='ACTIVE_WILD_BATTLE': return {'status':'AMBIGUOUS','observation':observation,'reason':'battle ownership/lifecycle is unverified'}
    # A complete, independently validated record is required for every slot.
    for p in observation.enemies:
        if not isinstance(p,dict) or p.get('verified') is not True or not isinstance(p.get('species'),int) or not isinstance(p.get('pid'),int) or not isinstance(p.get('shiny'),bool):
            return {'status':'AMBIGUOUS','observation':observation,'reason':'incomplete enemy validation'}
    shiny=tuple(p for p in observation.enemies if p['shiny'])
    return {'status':'HANDOFF' if shiny else 'ESCAPE_ELIGIBLE','observation':observation,'shiny':shiny,
            'auto_catch': observation.encounter_type=='SINGLE'}
