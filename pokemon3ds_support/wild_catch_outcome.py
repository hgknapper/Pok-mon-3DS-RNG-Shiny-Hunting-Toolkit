"""Fail-closed Auto Catch outcome adjudication over verified evidence.

This module assigns no RAM addresses. A future live reader must first produce
the explicit, encounter-bound evidence consumed here. Resident PK6 data or a
Field transition alone can never prove a catch.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

FLEE_MOVES = {18: "WHIRLWIND", 46: "ROAR", 100: "TELEPORT",
              509: "CIRCLE_THROW", 525: "DRAGON_TAIL"}


@dataclass(frozen=True)
class CatchOutcome:
    status: str
    reason: str
    move_id: int | None = None
    move_name: str | None = None
    recovery_required: bool = False

    def as_dict(self) -> dict:
        return {"status": self.status, "reason": self.reason,
                "move_id": self.move_id, "move_name": self.move_name,
                "recovery_required": self.recovery_required}


def _bound(event: Mapping | None, encounter_identity: str,
           minimum_sequence: int) -> bool:
    return bool(isinstance(event, Mapping)
                and event.get("encounter_identity") == encounter_identity
                and isinstance(event.get("sequence"), int)
                and event["sequence"] > minimum_sequence)


def classify_catch_outcome(*, encounter_identity: str,
                           throw_sequence: int,
                           capture: Mapping | None = None,
                           target_hp: Mapping | None = None,
                           player_party: Mapping | None = None,
                           move_event: Mapping | None = None,
                           field_verified: bool = False,
                           battle_verified: bool = False,
                           same_target_active: bool = False,
                           same_target_identity_verified: bool = False,
                           new_command_menu_ready: bool = False,
                           contradictory: bool = False) -> CatchOutcome:
    """Apply outcome priority to independently verified, current evidence."""
    if contradictory or not encounter_identity or not isinstance(throw_sequence, int):
        return CatchOutcome("UNKNOWN", "evidence is contradictory or unbound")

    if isinstance(capture, Mapping) and capture.get("verified") is True:
        if (_bound(capture, encounter_identity, throw_sequence)
                and capture.get("pid_ec_match") is True):
            return CatchOutcome("CAUGHT", "positive capture evidence matches the bound target")
        return CatchOutcome("UNKNOWN", "capture evidence is stale or does not match the target")

    if isinstance(target_hp, Mapping) and target_hp.get("verified") is True:
        if not _bound(target_hp, encounter_identity, throw_sequence):
            return CatchOutcome("UNKNOWN", "target HP evidence is stale or belongs to another encounter")
        if target_hp.get("current_hp") == 0 and target_hp.get("faint_confirmed") is True:
            return CatchOutcome("TARGET_FAINTED", "same target reached zero HP and faint was confirmed",
                                recovery_required=True)

    if isinstance(player_party, Mapping) and player_party.get("verified") is True:
        if not _bound(player_party, encounter_identity, throw_sequence):
            return CatchOutcome("UNKNOWN", "party evidence is stale or belongs to another encounter")
        hps = player_party.get("current_hp")
        if (isinstance(hps, Sequence) and not isinstance(hps, (str, bytes)) and hps
                and all(isinstance(hp, int) and hp == 0 for hp in hps)
                and player_party.get("whiteout_confirmed") is True):
            return CatchOutcome("PLAYER_PARTY_WIPED", "all party members are at zero HP and whiteout is confirmed",
                                recovery_required=True)

    move_current = _bound(move_event, encounter_identity, throw_sequence)
    if move_current and move_event.get("side") == "OPPONENT":
        move_id = move_event.get("move_id")
        name = FLEE_MOVES.get(move_id)
        if (name and move_event.get("executed") is True
                and move_event.get("resolved_successfully") is True and field_verified):
            return CatchOutcome("TARGET_FLED", f"target successfully used {name}",
                                move_id=move_id, move_name=name, recovery_required=True)

    if battle_verified and same_target_active and new_command_menu_ready:
        if same_target_identity_verified:
            return CatchOutcome("BROKE_FREE", "same encounter identity returned to a fresh command menu")
        hp_current = (isinstance(target_hp, Mapping)
                      and target_hp.get("verified") is True
                      and _bound(target_hp, encounter_identity, throw_sequence)
                      and isinstance(target_hp.get("current_hp"), int)
                      and target_hp["current_hp"] > 0)
        if not hp_current:
            return CatchOutcome("UNKNOWN", "returned menu lacks fresh positive target HP evidence")
        return CatchOutcome("BROKE_FREE", "same positive-HP target returned to a new command menu")

    if field_verified:
        return CatchOutcome("TARGET_LOST_UNCLASSIFIED",
                            "Field returned without positive capture or classified flee evidence",
                            recovery_required=True)
    return CatchOutcome("UNKNOWN", "no authoritative terminal or retry state was established")
