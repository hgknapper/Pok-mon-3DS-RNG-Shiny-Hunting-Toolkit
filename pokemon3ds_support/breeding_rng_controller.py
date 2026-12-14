"""Fail-closed orchestration for the calculated daycare shiny-egg loop.

The controller deliberately separates decisions from the live GDB/input
adapters.  It can therefore be replayed offline and cannot turn an unknown
daycare dialogue observation into an input.  A live adapter must provide
verified observations and guarded actions before the corresponding transition
is enabled.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


class BreedingRunState(str, Enum):
    STARTING = "STARTING"
    VERIFY_BREEDING_SETUP = "VERIFY_BREEDING_SETUP"
    CHECK_EGG_READY = "CHECK_EGG_READY"
    WALK_UNTIL_EGG_READY = "WALK_UNTIL_EGG_READY"
    RETURN_TO_ATTENDANT = "RETURN_TO_ATTENDANT"
    PREDICT_CURRENT_EGG = "PREDICT_CURRENT_EGG"
    PREPARE_REJECTION_DIALOGUE = "PREPARE_REJECTION_DIALOGUE"
    SEARCH_SHINY_RNG_TARGET = "SEARCH_SHINY_RNG_TARGET"
    TRACK_MAIN_MT = "TRACK_MAIN_MT"
    TRIGGER_CALIBRATED_REJECTION = "TRIGGER_CALIBRATED_REJECTION"
    VERIFY_NEXT_EGG_SEED = "VERIFY_NEXT_EGG_SEED"
    ACCEPT_SHINY_EGG = "ACCEPT_SHINY_EGG"
    VERIFY_COLLECTED_PK6 = "VERIFY_COLLECTED_PK6"
    SHINY_SUCCESS = "SHINY_SUCCESS"
    STOPPED = "STOPPED"
    ERROR_OR_UNCERTAIN = "ERROR_OR_UNCERTAIN"


@dataclass
class BreedingRun:
    state: BreedingRunState = BreedingRunState.STARTING
    eggs_generated: int = 0
    rejection_attempts: int = 0
    targets_hit: int = 0
    targets_missed: int = 0
    last_error: str | None = None
    last_signed_error: int | None = None
    current_seed: str | None = None
    target_seed: str | None = None
    history: list[dict[str, Any]] = field(default_factory=list)

    def transition(self, state: BreedingRunState, **evidence: Any) -> BreedingRunState:
        self.state = state
        row = {"state": state.value, **evidence}
        self.history.append(row)
        return state

    def stop(self, reason: str, *, uncertain: bool = False, **evidence: Any) -> BreedingRunState:
        self.last_error = reason
        return self.transition(BreedingRunState.ERROR_OR_UNCERTAIN if uncertain else BreedingRunState.STOPPED,
                               error=reason, **evidence)


class BreedingController:
    """Pure decision layer for the live daycare adapters.

    Methods accept already verified observations.  They never open GDB or
    press a key, which keeps the loop testable and makes unknown state fail
    closed.  The live worker should call these methods at guarded phase
    boundaries and perform the corresponding adapter action only after the
    returned state is explicit.
    """
    def __init__(self, run: BreedingRun | None = None):
        self.run = run or BreedingRun()

    def startup(self, context: Mapping[str, Any] | None) -> BreedingRunState:
        if not isinstance(context, Mapping):
            return self.run.stop("breeding context unavailable", uncertain=True)
        required = ("profile_verified", "parents_verified", "trainer_verified",
                    "modifiers_verified", "position_verified")
        missing = [key for key in required if context.get(key) is not True]
        if missing:
            return self.run.stop("breeding setup incomplete: " + ", ".join(missing), uncertain=True)
        return self.run.transition(BreedingRunState.CHECK_EGG_READY, setup=dict(context))

    def check_egg_ready(self, observation: Mapping[str, Any] | None) -> BreedingRunState:
        if not isinstance(observation, Mapping) or observation.get("egg_ready") not in (0, 1, False, True):
            return self.run.stop("egg-ready state unknown", uncertain=True)
        if bool(observation["egg_ready"]):
            return self.run.transition(BreedingRunState.RETURN_TO_ATTENDANT)
        return self.run.transition(BreedingRunState.WALK_UNTIL_EGG_READY)

    def walking_complete(self, observation: Mapping[str, Any] | None) -> BreedingRunState:
        if not isinstance(observation, Mapping) or observation.get("egg_ready") != 1:
            return self.run.stop("walking ended without verified egg-ready", uncertain=True)
        return self.run.transition(BreedingRunState.RETURN_TO_ATTENDANT)

    def predict_current(self, prediction: Mapping[str, Any] | None) -> BreedingRunState:
        if not isinstance(prediction, Mapping) or prediction.get("shiny") is None:
            return self.run.stop("current egg prediction is unknown", uncertain=True)
        self.run.current_seed = prediction.get("seed_display") or prediction.get("seed")
        self.run.transition(BreedingRunState.PREDICT_CURRENT_EGG, prediction=dict(prediction))
        if prediction.get("shiny") is True:
            return self.run.transition(BreedingRunState.ACCEPT_SHINY_EGG)
        return self.run.transition(BreedingRunState.PREPARE_REJECTION_DIALOGUE)

    def rejection_dialogue(self, observation: Mapping[str, Any] | None) -> BreedingRunState:
        # Only a verified final message is actionable. Generic menus and labels
        # cannot authorize a rejection.
        if not isinstance(observation, Mapping) or observation.get("verified") is not True:
            return self.run.stop("daycare rejection dialogue is unverified", uncertain=True)
        if observation.get("state") != "REJECTION_FINAL_DIALOGUE":
            return self.run.stop("not at verified final rejection dialogue", uncertain=True)
        return self.run.transition(BreedingRunState.SEARCH_SHINY_RNG_TARGET)

    def target_selected(self, target: Mapping[str, Any] | None) -> BreedingRunState:
        if not isinstance(target, Mapping) or target.get("attainable") is not True:
            return self.run.stop("no attainable shiny target", uncertain=True)
        self.run.target_seed = target.get("seed_display") or target.get("seed")
        return self.run.transition(BreedingRunState.TRACK_MAIN_MT, target=dict(target))

    def trigger_result(self, result: Mapping[str, Any] | None) -> BreedingRunState:
        if not isinstance(result, Mapping) or result.get("seed_verified") is not True:
            return self.run.stop("next egg seed is unverified", uncertain=True)
        self.run.rejection_attempts += 1
        self.run.eggs_generated += 1
        self.run.last_signed_error = result.get("signed_error")
        if result.get("target_hit") is True:
            self.run.targets_hit += 1
        else:
            self.run.targets_missed += 1
        return self.run.transition(BreedingRunState.VERIFY_NEXT_EGG_SEED, result=dict(result))

    def next_seed(self, prediction: Mapping[str, Any] | None) -> BreedingRunState:
        if not isinstance(prediction, Mapping) or prediction.get("shiny") is None:
            return self.run.stop("generated egg prediction is unknown", uncertain=True)
        self.run.current_seed = prediction.get("seed_display") or prediction.get("seed")
        if prediction.get("shiny") is True:
            return self.run.transition(BreedingRunState.WALK_UNTIL_EGG_READY)
        # A miss is recoverable: the current egg must become available before
        # another rejection can be attempted.
        return self.run.transition(BreedingRunState.WALK_UNTIL_EGG_READY, recoverable_miss=True)

    def collected(self, pokemon: Mapping[str, Any] | None, expected: Mapping[str, Any] | None) -> BreedingRunState:
        if not isinstance(pokemon, Mapping) or not isinstance(expected, Mapping):
            return self.run.stop("collected PK6 unavailable", uncertain=True)
        fields = ("species", "pid", "ec", "nature", "ivs", "shiny")
        if any(pokemon.get(key) != expected.get(key) for key in fields):
            return self.run.stop("collected egg does not match prediction", uncertain=True)
        return self.run.transition(BreedingRunState.SHINY_SUCCESS, pokemon=dict(pokemon))
