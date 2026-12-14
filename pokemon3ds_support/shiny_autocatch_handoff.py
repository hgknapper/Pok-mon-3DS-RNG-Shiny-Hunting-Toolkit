"""Immutable Wild-shiny to Auto-Catch handoff policy.

This module deliberately owns no GDB connection and emits no input.  It
normalises only a *fully resolved single shiny* from the Wild runner, and
records the small lifecycle needed by the GUI orchestrator.  Keeping this
logic transport-free makes it possible to test the no-restart contract without
pretending that a replay fixture is a live catch.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping


HUNTING = "HUNTING"
SHINY_HANDOFF = "SHINY_HANDOFF"
AUTO_CATCH = "AUTO_CATCH"
POST_CAPTURE = "POST_CAPTURE"
FIELD_RETURN = "FIELD_RETURN"
RESUMING_HUNT = "RESUMING_HUNT"
STOPPED = "STOPPED"


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _identity_from_opponent(row: Mapping, *, require_shiny: bool = True) -> dict | None:
    pokemon = _mapping(row.get("pokemon"))
    required = ("species", "pid", "ec")
    if not all(isinstance(pokemon.get(key), int) for key in required):
        return None
    if require_shiny and pokemon.get("shiny") is not True:
        return None
    result = {key: pokemon[key] for key in required}
    result["slot"] = row.get("slot")
    result["raw_sha256"] = row.get("raw_sha256")
    result["shiny_xor"] = pokemon.get("shiny_xor")
    return result


def extract_verified_single_target(report: Mapping, *, require_shiny: bool = True) -> tuple[dict | None, str]:
    """Return immutable exact target evidence or a deliberately narrow reason.

    The Wild runner's terminal snapshot retains the final cycle.  Do not fall
    back to a generic ``pokemon`` display row: it may omit PID/EC provenance.
    """
    result = _mapping(report.get("result"))
    cycle = _mapping(result.get("last_cycle"))
    decision = _mapping(cycle.get("five_slot_decision"))
    expected_status = "SHINY_FOUND" if require_shiny else "TARGET_FOUND"
    if result.get("status") != expected_status:
        return None, f"Wild run did not terminate on {expected_status}"
    classification = decision.get("classification")
    if classification == "HORDE":
        return None, "AUTO_CATCH_HORDE_UNSUPPORTED"
    if classification != "SINGLE":
        return None, "target encounter classification is not a verified SINGLE"
    opponents = decision.get("current_opponents")
    if not isinstance(opponents, list) or len(opponents) != 1:
        return None, "single target has no unique current-opponent record"
    target = _identity_from_opponent(_mapping(opponents[0]), require_shiny=require_shiny)
    if target is None:
        evidence = "species/PID/EC/shiny" if require_shiny else "species/PID/EC"
        return None, f"single target lacks verified {evidence} evidence"
    target.update({
        "encounter_type": "SINGLE",
        "source_cycle": cycle.get("run"),
        "source_capture_directory": report.get("capture_directory"),
        "provenance": "Wild FiveSlotSnapshotTracker two stable full observations",
    })
    return target, "VERIFIED_SINGLE_SHINY" if require_shiny else "VERIFIED_SINGLE_CATCH_EVERY_TARGET"


def extract_verified_single_shiny(report: Mapping) -> tuple[dict | None, str]:
    """Backward-compatible strict shiny-only target extractor."""
    return extract_verified_single_target(report, require_shiny=True)


def same_target(expected: Mapping, observed: Mapping) -> bool:
    """Exact battle-target comparison used before the first handoff input."""
    return (isinstance(expected, Mapping) and isinstance(observed, Mapping)
            and all(expected.get(key) == observed.get(key)
                    for key in ("species", "pid", "ec")))


@dataclass
class ShinyAutoCatchLifecycle:
    """Small explicit no-restart state machine for one Hunt GUI session."""
    source_mode: str
    frozen_plan: Mapping
    state: str = HUNTING
    events: list[dict] = field(default_factory=list)
    target: dict | None = None

    def mark(self, stage: str, **details):
        self.state = stage
        self.events.append({"stage": stage, **details})

    def begin_handoff(self, target: Mapping):
        self.target = dict(target)
        self.mark(SHINY_HANDOFF, target=dict(target))

    def catch_started(self):
        self.mark(AUTO_CATCH, target=dict(self.target or {}))

    def catch_complete(self, result: Mapping) -> bool:
        """Only complete catch *and* verified Field can reopen a hunt."""
        if (isinstance(result, Mapping) and result.get("status") == "COMPLETE"
                and result.get("post_capture_complete") is True):
            self.mark(POST_CAPTURE, catch_result=dict(result))
            self.mark(FIELD_RETURN, catch_result=dict(result))
            self.mark(RESUMING_HUNT, source_mode=self.source_mode)
            return True
        self.stop("AUTO_CATCH_INCOMPLETE", result=result)
        return False

    def stop(self, reason: str, **details):
        self.mark(STOPPED, reason=str(reason), **details)
