"""Offline movement pattern and guarded controller for Wild Encounter.

The controller is deliberately inert until battle and position observers are
verified for the active profile.
"""
from dataclasses import dataclass

DIRECTIONS=(
    'Horizontal — 1 Left → 1 Right',
    'Vertical — 1 Up → 1 Down',
    'Horizontal — 4 Left → 4 Right',
    'Vertical — 4 Up → 4 Down',
    'Horizontal — 8 Left → 8 Right',
    'Vertical — 8 Up → 8 Down',
)
@dataclass(frozen=True)
class MovementSettings:
    sprint: bool = True
    # Keep the established four-pulse route as the default even though the
    # shorter routes appear first in the GUI selector.
    direction: str = 'Horizontal — 4 Left → 4 Right'

@dataclass(frozen=True)
class MovementResult:
    """Explicit handoff contract from movement to encounter startup."""
    state: str
    status: str
    reason: str = ''
    verified: bool = False

def pattern(direction):
    if direction==DIRECTIONS[0]: axes,count=('LEFT','RIGHT'),1
    elif direction==DIRECTIONS[1]: axes,count=('UP','DOWN'),1
    elif direction==DIRECTIONS[2]: axes,count=('LEFT','RIGHT'),4
    elif direction==DIRECTIONS[3]: axes,count=('UP','DOWN'),4
    elif direction==DIRECTIONS[4]: axes,count=('LEFT','RIGHT'),8
    elif direction==DIRECTIONS[5]: axes,count=('UP','DOWN'),8
    else: raise ValueError('Unsupported movement direction')
    return tuple(key for axis in axes for key in (axis,)*count)

class MovementController:
    def __init__(self, settings, observer, send=None, sprint_control=None, stop=lambda:False,
                 hunting_area=None, max_cycles=None, max_no_effects=4):
        if settings.direction not in DIRECTIONS: raise ValueError('Unsupported movement direction')
        self.settings=settings; self.observer=observer; self.send=send; self.sprint_control=sprint_control; self.stop=stop
        self.hunting_area=hunting_area; self.max_cycles=max_cycles
        self.max_no_effects=max_no_effects; self.no_effects=0; self.sprint_held=False; self._running=False
    def release(self):
        if self.sprint_held and self.sprint_control: self.sprint_control(False)
        self.sprint_held=False
    def begin_session(self):
        """Keep session-held controls (such as sprint) across pulses."""
        self._running = True
    def end_session(self):
        """End a continuous pulse session and release held controls."""
        self._running = False
        self.release()
    def step(self, direction):
        try:
            if self.stop(): return 'STOPPED'
            before=self.observer()
            if not self._valid_overworld(before): return 'UNEXPECTED_STATE'
            if self.settings.sprint and not self.sprint_held:
                if not self.sprint_control: return 'UNSUPPORTED_SPRINT'
                self.sprint_control(True); self.sprint_held=True
            if not self.send: return 'DISABLED'
            self.send(direction)
            after=self.observer()
            if after.get('state')=='BATTLE': return 'BATTLE'
            if not self._valid_overworld(after): return 'UNEXPECTED_STATE'
            if after.get('position')!=before.get('position'): self.no_effects=0; return 'MOVED'
            if after.get('facing')!=before.get('facing'): self.no_effects=0; return 'TURNED'
            self.no_effects+=1
            return 'STALL' if self.no_effects>=self.max_no_effects else 'NO_EFFECT'
        finally:
            if not self._running: self.release()
    def _valid_overworld(self, sample):
        if not isinstance(sample,dict) or sample.get('state')!='OVERWORLD': return False
        pos=sample.get('position')
        if not isinstance(pos,(tuple,list)) or len(pos)!=2 or not all(isinstance(x,(int,float)) for x in pos): return False
        if self.hunting_area is not None:
            (xmin,xmax),(ymin,ymax)=self.hunting_area
            if not (xmin<=pos[0]<=xmax and ymin<=pos[1]<=ymax): return False
        return True
    def run_pattern(self):
        cycles=0
        try:
            self._running=True
            while self.max_cycles is None or cycles<self.max_cycles:
                for direction in pattern(self.settings.direction):
                    result=self.step(direction)
                    if result in ('STOPPED','BATTLE','UNEXPECTED_STATE','UNSUPPORTED_SPRINT','DISABLED','STALL'): return result
                cycles+=1
            return 'PATTERN_COMPLETE'
        except BaseException:
            self.release()
            raise
        finally:
            self._running=False
            # A completed bounded test cycle and every exceptional path release
            # sprint; a live caller may retain it only while this call runs.
            self.release()

    def run_result(self):
        """Return a mapping contract suitable for WildEncounterStartup."""
        outcome=self.run_pattern()
        if outcome=='BATTLE':
            return MovementResult('BATTLE','BATTLE_DETECTED','movement observer reported a possible battle; resample required',False).__dict__
        if outcome=='PATTERN_COMPLETE':
            try: observation=self.observer()
            except BaseException: observation=None
            verified=(isinstance(observation,dict) and observation.get('state')=='OVERWORLD'
                      and observation.get('location_valid') is True and observation.get('position_valid') is True)
            return {'state':'OVERWORLD','status':'HUNTING' if verified else 'UNKNOWN',
                    'reason':'fresh grass position verified' if verified else 'fresh grass/location validation missing',
                    'verified':verified,'observation':observation}
        return MovementResult('UNKNOWN',outcome,'movement did not establish a safe continuation',False).__dict__
