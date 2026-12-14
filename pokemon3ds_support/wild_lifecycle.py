"""Module-gated, fail-closed lifecycle assessment for Wild Encounter.

This is deliberately an evidence combiner, not a new RAM-address profile.  It
uses the observed Field -> Battle module transition plus a prior overworld
resident-PK6 baseline to decide whether a *supervised* single encounter has
fresh data.  It never substitutes a retained PK6 record for an active enemy,
and it does not make the unattended hunter available.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Mapping, Sequence

from .wild_module_state import (
    GAME_IDENTITY_VERIFIED,
    BATTLE_MODULE_VERIFIED,
    BATTLE_MODULE_UNLOADED_OR_REPLACED,
)


OVERWORLD = "OVERWORLD"
WALKING = "WALKING"
BATTLE_LOADING = "BATTLE_LOADING"
BATTLE_TRANSITION_CANDIDATE = "BATTLE_TRANSITION_CANDIDATE"
BATTLE_MENU_READY = "BATTLE_MENU_READY"
INSPECTING = "INSPECTING"
SHINY = "SHINY"
NON_SHINY = "NON_SHINY"
ESCAPING = "ESCAPING"
UNKNOWN = "UNKNOWN"


def _number(value):
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError:
            return None
    return value if isinstance(value, int) else None


def _pointer_present(sample: Mapping, name: str) -> bool:
    return bool(_number(sample.get(name)))


def _valid_slot(slot: Mapping | None) -> bool:
    decoded = slot.get("decoded") if isinstance(slot, Mapping) else None
    return bool(isinstance(decoded, Mapping) and decoded.get("checksum_valid") is True
                and isinstance(decoded.get("species"), int) and decoded["species"] > 0
                and isinstance(decoded.get("ec"), int) and isinstance(decoded.get("pid"), int)
                and isinstance(slot.get("raw_sha256"), str))


def _identity(slot: Mapping | None):
    if not _valid_slot(slot):
        return None
    decoded = slot["decoded"]
    return (slot.get("slot"), decoded["species"], decoded["ec"], decoded["pid"], slot["raw_sha256"])


def _shiny(slot: Mapping | None):
    """Return a genuine Gen 6 shiny decision, never a truthiness default."""
    if not _valid_slot(slot):
        return None
    value = slot["decoded"].get("shiny")
    return value if isinstance(value, bool) else None


@dataclass(frozen=True)
class LifecycleResult:
    state: str
    reason: str
    game_identity: str
    module_state: str
    freshness: str
    current_enemy: str
    opposing_count: int | None
    run_eligible: bool
    supervised_only: bool
    slots: tuple

    def as_dict(self):
        return asdict(self)


class ModuleGatedWildLifecycle:
    """Assess a bounded recorder sample against an immutable overworld baseline.

    ``baseline`` is an overworld sample from the same recorder session.
    ``transition`` is the final Battle sample from the observed Field->Battle
    transition.  The transition record lets an existing battle be recognised
    only while both session provenance and the exact PK6 identity still match.
    """

    def __init__(self, baseline: Mapping | None = None, transition: Mapping | None = None):
        self.baseline = dict(baseline or {})
        self.transition = dict(transition or {})

    @staticmethod
    def _identity_ok(sample: Mapping) -> bool:
        return sample.get("game_identity", {}).get("status") == GAME_IDENTITY_VERIFIED

    @staticmethod
    def _battle_context(sample: Mapping) -> bool:
        return (_pointer_present(sample, "application") and _pointer_present(sample, "ui_owner")
                and _pointer_present(sample, "action_select") and _pointer_present(sample, "navigation_child"))

    @staticmethod
    def _slot_map(sample: Mapping):
        return {row.get("slot"): row for row in sample.get("slots", ()) if isinstance(row, Mapping)}

    @staticmethod
    def _same_session(sample: Mapping, transition: Mapping) -> bool:
        """Use stable verified provenance, never a transient GDB stop packet."""
        left = sample.get("session_provenance") or sample.get("active_windows")
        right = transition.get("session_provenance") or transition.get("active_windows")
        # Window data can contain cursor geometry, so compare the unique window id only.
        def window_id(value):
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and len(value) == 1:
                row = value[0]
                return row.get("id") if isinstance(row, Mapping) else None
            if isinstance(value, Mapping):
                return value.get("window_id")
            return None
        a, b = window_id(left), window_id(right)
        return bool(a and b and a == b)

    def assess(self, sample: Mapping, *, supervised_single: bool = False,
               supervised_menu_ready: bool = False) -> LifecycleResult:
        game = sample.get("game_identity", {}).get("status", "UNKNOWN")
        module = sample.get("battle_module", {}).get("status", "UNKNOWN")
        slots = self._slot_map(sample)
        slot0 = slots.get(0)
        candidate = _identity(slot0)
        slot_rows = tuple({"slot": index, "valid_pk6": _valid_slot(slots.get(index)),
                           "identity": _identity(slots.get(index))} for index in range(5))

        if game != GAME_IDENTITY_VERIFIED:
            return LifecycleResult(UNKNOWN, "game identity is not verified", game, module, "UNKNOWN",
                                   "UNKNOWN", None, False, False, slot_rows)

        if module == BATTLE_MODULE_UNLOADED_OR_REPLACED:
            if self._battle_context(sample):
                return LifecycleResult(UNKNOWN, "Field module is present while battle UI pointers remain live", game, module,
                                       "UNKNOWN", "UNKNOWN", None, False, False, slot_rows)
            return LifecycleResult(OVERWORLD, "DllField/replacement observed; resident PK6 remains baseline-only", game, module,
                                   "RESIDENT_BASELINE", "NOT_CURRENT", None, False, False, slot_rows)

        if module != BATTLE_MODULE_VERIFIED:
            return LifecycleResult(UNKNOWN, "battle module state is unresolved", game, module, "UNKNOWN",
                                   "UNKNOWN", None, False, False, slot_rows)
        if not self._battle_context(sample):
            return LifecycleResult(BATTLE_LOADING, "DllBattle is mapped but battle application/UI is not ready", game, module,
                                   "UNKNOWN", "UNKNOWN", None, False, False, slot_rows)
        if candidate is None:
            return LifecycleResult(BATTLE_LOADING, "battle UI exists but slot 0 has no valid stable PK6", game, module,
                                   "PENDING", "UNKNOWN", None, False, False, slot_rows)

        baseline_slot = self._slot_map(self.baseline).get(0)
        baseline_id = _identity(baseline_slot)
        transition_slots = self._slot_map(self.transition)
        transition_id = _identity(transition_slots.get(0))
        transition_matches = bool(transition_id and candidate == transition_id and self._same_session(sample, self.transition))
        changed_from_overworld = bool(baseline_slot and candidate != baseline_id)
        if not (transition_matches and changed_from_overworld):
            return LifecycleResult(INSPECTING, "valid resident PK6 lacks matching Field-to-Battle transition provenance", game, module,
                                   "UNKNOWN", "UNKNOWN", None, False, False, slot_rows)

        # The resident five-slot buffer does not encode occupancy.  A production
        # detector therefore stays in INSPECTING.  A supervisor may establish a
        # visibly ordinary single battle for one bounded escape experiment.
        shiny = _shiny(slot0)
        additional_valid = tuple(index for index in range(1, 5) if _valid_slot(slots.get(index)))
        additional_shiny = tuple(index for index in additional_valid if _shiny(slots.get(index)) is True)
        if shiny is None:
            return LifecycleResult(UNKNOWN, "fresh slot 0 lacks an explicit Boolean shiny result", game, module,
                                   "TRANSITION_MATCHED", "SUPERVISED_CURRENT", None, False, False, slot_rows)
        if shiny is True or additional_shiny:
            where = "slot 0" if shiny is True else "additional slot(s) " + ", ".join(map(str, additional_shiny))
            return LifecycleResult(SHINY, f"fresh {where} is shiny; preserve battle", game, module,
                                   "TRANSITION_MATCHED", "SUPERVISED_CURRENT", 1 if supervised_single else None,
                                   False, True, slot_rows)
        if additional_valid:
            return LifecycleResult(INSPECTING,
                                   "additional valid opposing PK6 record(s) prevent supervised single-battle eligibility: "
                                   + ", ".join(map(str, additional_valid)), game, module,
                                   "TRANSITION_MATCHED", "SUPERVISED_CURRENT", None, False, False, slot_rows)
        if shiny is False:
            pass
        else:  # Defensive: retain fail-closed behaviour if the type contract changes.
            return LifecycleResult(UNKNOWN, "slot 0 shiny result is malformed", game, module,
                                   "TRANSITION_MATCHED", "SUPERVISED_CURRENT", None, False, False, slot_rows)
        # The other records are still unresolved data, not proven empty.  A
        # fresh supervised ordinary-single review can scope this one experiment
        # without upgrading the automated Horde/occupancy detector.
        if not supervised_single:
            return LifecycleResult(INSPECTING, "slot 0 freshness matches the transition, but opposing count/occupancy is unresolved", game,
                                   module, "TRANSITION_MATCHED", "SUPERVISED_CURRENT", None, False, False, slot_rows)
        if not supervised_menu_ready:
            return LifecycleResult(INSPECTING, "ordinary single battle is supervised, but menu readiness is not supervised", game,
                                   module, "TRANSITION_MATCHED", "SUPERVISED_CURRENT", 1, False, True, slot_rows)
        return LifecycleResult(NON_SHINY,
                               "fresh non-shiny slot 0 in supervised ordinary single battle; one RUN may be considered",
                               game, module, "TRANSITION_MATCHED", "SUPERVISED_CURRENT", 1,
                               True, True, slot_rows)


class ModuleGatedWildEncounterStateMachine:
    """Small coordinator around the read-only lifecycle assessment.

    It models the route gates without owning input.  A caller must separately
    supply the grass observer, supervised menu confirmation, and the guarded
    route adapter.  This prevents a valid cursor byte or resident PK6 from
    starting movement or authorising RUN by itself.
    """

    def __init__(self, lifecycle: ModuleGatedWildLifecycle, release=lambda: None):
        self.lifecycle = lifecycle
        self.release = release
        self.state = UNKNOWN
        self.last = None

    def _set(self, result: LifecycleResult):
        self.last = result
        self.state = result.state
        if result.state in (UNKNOWN, SHINY):
            self.release()
        return result

    def inspect(self, sample: Mapping, *, grass_verified: bool = False,
                supervised_single: bool = False, supervised_menu_ready: bool = False):
        result = self.lifecycle.assess(sample, supervised_single=supervised_single,
                                       supervised_menu_ready=supervised_menu_ready)
        if result.state == OVERWORLD:
            if not grass_verified:
                return self._set(LifecycleResult(UNKNOWN, "overworld lacks a verified grass position",
                                                 result.game_identity, result.module_state, result.freshness,
                                                 result.current_enemy, None, False, False, result.slots))
            # Movement is only entered by a caller after it has started RAM
            # observation.  Returning OVERWORLD here keeps startup read-only.
        return self._set(result)

    def walking_started(self):
        if self.state != OVERWORLD:
            self.release()
            self.state = UNKNOWN
            return UNKNOWN
        self.state = WALKING
        return WALKING

    def battle_transition(self, sample: Mapping):
        """Call immediately after movement releases its keys on a credible transition."""
        result = self.lifecycle.assess(sample)
        if result.state in (BATTLE_LOADING, INSPECTING, SHINY, NON_SHINY):
            return self._set(result)
        self.release()
        self.state = UNKNOWN
        return self._set(LifecycleResult(UNKNOWN, "credible Field-to-Battle transition was not confirmed",
                                         result.game_identity, result.module_state, result.freshness,
                                         result.current_enemy, result.opposing_count, False,
                                         result.supervised_only, result.slots))

    def begin_escape(self, *, cursor_index: int | None, menu_active: bool):
        """Gate an already-authorised route adapter; does not emit any input."""
        if self.last is None or self.last.state != NON_SHINY or not self.last.run_eligible:
            self.release()
            self.state = UNKNOWN
            return UNKNOWN
        if cursor_index != 3 or not menu_active:
            self.release()
            self.state = UNKNOWN
            return UNKNOWN
        self.state = ESCAPING
        return ESCAPING

    def escape_returned(self, sample: Mapping, *, grass_verified: bool):
        result = self.lifecycle.assess(sample)
        if result.state == OVERWORLD and grass_verified:
            return self._set(result)
        self.release()
        self.state = UNKNOWN
        return UNKNOWN
