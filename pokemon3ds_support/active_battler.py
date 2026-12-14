"""Conservative active-player identity binding for Pokémon Y 1.5.

This module joins already-validated command-menu and party observations.  It
never treats a dialogue argument as an identity without a unique stable party
nickname match, and it remains candidate-only until the profile's command-menu
mapping has passed a manual switched-battler comparison.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

UNKNOWN = "UNKNOWN"
CANDIDATE = "CANDIDATE"
VERIFIED = "VERIFIED"

# Established by the 2026-10-04 supervised Y Europe 1.5 command-menu
# comparison: Quilladin -> Bulbasaur after an operator switch, with two fresh
# equal substitution records and unique stable party-name matches at each menu.
XY_Y15_COMMAND_PROMPT_NAME_MAPPING_VERIFIED = True


@dataclass(frozen=True)
class ActiveBattlerIdentity:
    state: str = UNKNOWN
    party_slot: int | None = None
    species: int | None = None
    nickname: str | None = None
    pid: int | None = None
    ec: int | None = None
    encounter: dict | None = None
    evidence_source: str = ""
    reason: str = ""

    @property
    def identity_verified(self) -> bool:
        return self.state == VERIFIED

    def as_dict(self):
        return asdict(self)

    def valid_for_encounter(self, encounter: dict | None) -> bool:
        if not self.identity_verified or not isinstance(encounter, dict) or not isinstance(self.encounter, dict):
            return False
        keys = ("species", "pid", "ec")
        return all(self.encounter.get(key) == encounter.get(key) for key in keys)


def bind_command_menu_name(command_menu, substitutions, party_slots, encounter=None, *,
                           command_name_mapping_verified: bool = False) -> ActiveBattlerIdentity:
    """Bind a unique party nickname only from fresh command-menu evidence.

    ``command_name_mapping_verified`` is profile evidence, not an operator
    checkbox.  It stays false until the two-stage manual comparison establishes
    that the stable name records follow the command-menu's active battler.
    """
    if command_menu is None or command_menu == UNKNOWN:
        return ActiveBattlerIdentity(reason="validated ActionSelect command menu is unavailable")
    if getattr(substitutions, "state", UNKNOWN) != CANDIDATE:
        return ActiveBattlerIdentity(reason="stable battle name substitutions are unavailable")
    evidence = getattr(substitutions, "evidence", None) or {}
    if not evidence.get("stable"):
        return ActiveBattlerIdentity(reason="battle name substitutions are not fresh and stable")
    names = tuple(name for name in getattr(substitutions, "candidate_names", ()) if isinstance(name, str) and name)
    if len(names) != 2 or len(set(names)) != 1:
        return ActiveBattlerIdentity(reason="two substitution records do not agree on one bounded command-menu name")
    name = names[0]
    matches = []
    for entry in party_slots or ():
        pokemon = entry.get("pokemon") if isinstance(entry, dict) else None
        if (isinstance(entry, dict) and entry.get("core_stable") and entry.get("status") == "decoded_candidate"
                and isinstance(pokemon, dict) and (entry.get("nickname") or pokemon.get("nickname")) == name):
            matches.append(entry)
    if len(matches) != 1:
        return ActiveBattlerIdentity(
            reason=("no stable party nickname matches the command name" if not matches
                    else "command name matches multiple party nicknames"),
            nickname=name,
            evidence_source="ActionSelect + application+0x68 + stable party PK6")
    pokemon = matches[0]["pokemon"]
    state = VERIFIED if command_name_mapping_verified else CANDIDATE
    return ActiveBattlerIdentity(
        state=state, party_slot=matches[0].get("slot"), species=pokemon.get("species"),
        nickname=name, pid=pokemon.get("pid"), ec=pokemon.get("ec"),
        encounter=dict(encounter) if isinstance(encounter, dict) else None,
        evidence_source="ActionSelect + application+0x68 stable equal records + unique stable party nickname",
        reason=("unique party nickname match after profile command-menu mapping validation"
                if state == VERIFIED else
                "unique party nickname match; profile command-menu mapping has not yet been live-validated"),
    )
