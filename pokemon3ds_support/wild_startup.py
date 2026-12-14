"""Fail-closed startup/recovery state machine for Wild Encounter.

This module only coordinates verified observers and callbacks.  It does not
provide battle RAM addresses or enable the GUI Start button.
"""
from dataclasses import dataclass

STARTING = 'STARTING'
OVERWORLD = 'OVERWORLD'
BATTLE_DETECTED = 'BATTLE DETECTED'
NON_SHINY = 'NON-SHINY'
RETURNING_TO_GRASS = 'RETURNING TO GRASS'
HUNTING = 'HUNTING'
SHINY_FOUND = 'SHINY FOUND'
UNKNOWN = 'UNKNOWN'

@dataclass(frozen=True)
class StartupResult:
    status: str
    reason: str = ''
    actions: tuple = ()
    battle: object = None

class WildEncounterStartup:
    """Coordinate startup from overworld or an already-active battle.

    ``battle_handler`` is the same callback used after movement encounters. It
    must return a mapping with ``status`` equal to ``SHINY``, ``NON-SHINY`` or
    ``UNKNOWN`` and independently validated gate fields.
    """
    def __init__(self, observe, battle_handler, movement=None, stop=lambda: False):
        self.observe = observe
        self.battle_handler = battle_handler
        self.movement = movement
        self.stop = stop
        self.actions = []

    def _sample(self):
        if self.stop():
            raise RuntimeError('STOP requested')
        value = self.observe()
        if not isinstance(value, dict):
            raise ValueError('observer returned no verified state')
        return value

    def _battle(self, initial):
        if initial.get('state') != 'ACTIVE_WILD_BATTLE' or initial.get('verified') is not True:
            return StartupResult(UNKNOWN, 'active battle was not independently verified', tuple(self.actions), initial)
        self.actions.append(BATTLE_DETECTED)
        result = self.battle_handler(initial)
        if not isinstance(result, dict):
            return StartupResult(UNKNOWN, 'battle handler returned no decision', tuple(self.actions), initial)
        decision = result.get('status')
        evidence = result.get('evidence')
        if not isinstance(evidence, dict) or evidence.get('battle', {}).get('verified') is not True:
            return StartupResult(UNKNOWN, 'battle classification evidence is incomplete', tuple(self.actions), result)
        if decision == 'SHINY':
            if evidence.get('enemy', {}).get('verified') is not True:
                return StartupResult(UNKNOWN, 'shiny decision lacks current enemy evidence', tuple(self.actions), result)
            self.actions.append(SHINY_FOUND)
            return StartupResult(SHINY_FOUND, result.get('reason', 'shiny preserved'), tuple(self.actions), result)
        if decision != 'NON-SHINY':
            return StartupResult(UNKNOWN, result.get('reason', 'battle observation is unknown'), tuple(self.actions), result)
        required = ('enemy', 'menu', 'escape', 'overworld', 'grass')
        missing = [key for key in required if evidence.get(key, {}).get('verified') is not True]
        if evidence.get('enemy', {}).get('all_slots') is not True:
            missing.append('enemy.all_slots')
        if missing:
            return StartupResult(UNKNOWN, 'non-shiny recovery gate failed: ' + ', '.join(missing), tuple(self.actions), result)
        self.actions.extend((NON_SHINY, RETURNING_TO_GRASS))
        if self.movement is None:
            return StartupResult(UNKNOWN, 'movement controller unavailable after verified escape', tuple(self.actions), result)
        resumed=self.movement()
        if (not isinstance(resumed,dict) or resumed.get('state')!='OVERWORLD' or
            resumed.get('verified') is not True or resumed.get('observation',{}).get('location_valid') is not True or
            resumed.get('observation',{}).get('position_valid') is not True):
            return StartupResult(UNKNOWN, 'returned overworld/grass position was not freshly verified', tuple(self.actions), resumed)
        self.actions.append(HUNTING)
        return StartupResult(HUNTING, result.get('reason', 'non-shiny battle escaped; grass verified'), tuple(self.actions), resumed)

    def run(self):
        try:
            self.actions = [STARTING]
            state = self._sample()
            kind = state.get('state')
            if kind == 'ACTIVE_WILD_BATTLE':
                return self._battle(state)
            if kind != 'OVERWORLD':
                return StartupResult(UNKNOWN, 'startup state is not verified overworld or active battle', tuple(self.actions), state)
            if state.get('location_valid') is not True or state.get('position_valid') is not True:
                return StartupResult(UNKNOWN, 'validated grass location/position is missing', tuple(self.actions), state)
            self.actions.append(OVERWORLD)
            if self.movement is None:
                return StartupResult(OVERWORLD, 'overworld and grass route verified; movement not started', tuple(self.actions), state)
            movement_result = self.movement()
            if self.stop():
                return StartupResult(UNKNOWN, 'STOP requested during movement startup', tuple(self.actions), movement_result)
            if not isinstance(movement_result, dict):
                return StartupResult(UNKNOWN, 'movement controller returned no state', tuple(self.actions), movement_result)
            if movement_result.get('state') == 'BATTLE':
                resampled=self._sample()
                if resampled.get('state') != 'ACTIVE_WILD_BATTLE' or resampled.get('verified') is not True:
                    return StartupResult(UNKNOWN, 'movement reported possible battle but resample was not verified ACTIVE_WILD_BATTLE', tuple(self.actions), resampled)
                return self._battle(resampled)
            if (movement_result.get('state') != 'OVERWORLD' or movement_result.get('verified') is not True or
                movement_result.get('observation',{}).get('location_valid') is not True or
                movement_result.get('observation',{}).get('position_valid') is not True):
                return StartupResult(UNKNOWN, 'movement ended in an unverified state', tuple(self.actions), movement_result)
            self.actions.append(HUNTING)
            return StartupResult(HUNTING, 'grass movement active', tuple(self.actions), movement_result)
        except (BaseException,) as exc:
            return StartupResult(UNKNOWN, str(exc), tuple(self.actions), None)
