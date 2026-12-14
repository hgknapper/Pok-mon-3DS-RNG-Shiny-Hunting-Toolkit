"""Read-only Gen-6 party EXP and level derivation for XY Y 1.5.

The stored PK6 core owns experience at decrypted offset 0x10.  This module
derives the displayed level from that value and the Gen-6 personal-table
growth-rate byte.  It never reads the unstable party tail.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, asdict

from .pokemon import decode, decrypt

# Generated from the local Gen-6 ORAS personal table (0x50-byte entries,
# growth rate at +0x15). Growth curves are species properties shared by XY.
# Entries 0..825 cover the local table; XY callers accept species 1..721.
_GROWTH_RATES = (0, 3, 3, 3, 3, 3, 3, 3, 3, 3, 0, 0, 0, 0, 0, 0, 3, 3, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 3, 3, 3, 3, 3, 4, 4, 0, 0, 4, 4, 0, 0, 3, 3, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 5, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 5, 5, 3, 3, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 5, 3, 3, 3, 0, 0, 0, 0, 0, 0, 0, 5, 5, 0, 0, 0, 0, 0, 0, 0, 5, 5, 4, 0, 0, 0, 0, 0, 0, 5, 5, 0, 0, 0, 0, 0, 5, 5, 5, 5, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 5, 5, 5, 5, 5, 5, 5, 5, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 0, 0, 0, 0, 4, 4, 4, 4, 0, 5, 5, 0, 4, 4, 4, 4, 0, 0, 3, 3, 3, 3, 4, 4, 0, 3, 3, 3, 3, 4, 3, 3, 0, 0, 0, 0, 0, 3, 0, 4, 0, 0, 0, 0, 0, 0, 3, 0, 4, 4, 0, 0, 3, 5, 3, 0, 0, 0, 0, 5, 5, 4, 0, 0, 4, 5, 5, 5, 5, 0, 0, 0, 0, 5, 4, 0, 0, 0, 0, 0, 5, 4, 5, 5, 5, 5, 5, 5, 5, 5, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 3, 3, 3, 3, 3, 3, 3, 0, 0, 5, 5, 5, 0, 0, 2, 2, 5, 5, 5, 1, 1, 1, 3, 3, 3, 2, 2, 4, 0, 4, 4, 3, 4, 5, 5, 5, 0, 0, 5, 5, 0, 0, 1, 2, 3, 2, 2, 5, 5, 2, 2, 0, 0, 0, 4, 4, 4, 3, 3, 3, 3, 3, 1, 1, 1, 2, 4, 4, 0, 0, 2, 2, 0, 0, 1, 1, 1, 1, 1, 1, 0, 3, 4, 4, 4, 4, 5, 4, 3, 0, 0, 0, 3, 3, 3, 1, 1, 1, 5, 4, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 0, 0, 3, 3, 3, 3, 3, 3, 3, 1, 1, 1, 1, 0, 0, 0, 3, 3, 0, 0, 0, 0, 0, 0, 0, 4, 2, 2, 0, 0, 4, 3, 4, 4, 4, 0, 0, 0, 0, 0, 0, 4, 3, 0, 5, 5, 5, 5, 3, 3, 5, 5, 5, 5, 0, 0, 5, 1, 1, 5, 5, 5, 3, 0, 0, 5, 0, 0, 0, 4, 0, 0, 0, 3, 5, 0, 5, 0, 4, 0, 0, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 3, 5, 5, 3, 3, 3, 3, 3, 3, 3, 3, 3, 0, 0, 3, 3, 3, 0, 0, 0, 0, 0, 0, 0, 0, 4, 4, 3, 3, 3, 0, 0, 3, 3, 3, 0, 0, 0, 0, 4, 3, 3, 3, 3, 3, 3, 0, 0, 3, 3, 3, 3, 3, 3, 0, 0, 0, 0, 0, 3, 3, 3, 3, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 3, 4, 4, 3, 3, 3, 3, 3, 3, 0, 0, 5, 5, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 4, 0, 0, 0, 0, 3, 3, 3, 5, 5, 5, 0, 0, 3, 3, 3, 5, 5, 5, 0, 0, 0, 0, 0, 0, 3, 3, 0, 0, 0, 0, 0, 0, 5, 5, 5, 5, 0, 0, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 3, 3, 3, 3, 3, 3, 3, 3, 3, 0, 0, 3, 3, 3, 0, 0, 0, 3, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 5, 5, 5, 4, 0, 0, 0, 0, 0, 0, 0, 0, 5, 5, 5, 5, 5, 5, 5, 5, 5, 0, 0, 3, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 5, 5, 5, 5, 5, 5, 5, 3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 5, 3, 3, 3, 3, 5, 5, 3, 0, 5, 5, 4, 5, 0, 5, 5, 3, 5, 0, 3, 0, 5, 3, 3, 5, 4, 5, 5, 5, 5, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 3, 3, 1, 5, 4, 5, 0, 0, 3, 0, 5, 5, 5, 5, 5, 0, 0, 0, 0, 0, 0, 5, 0, 0, 5, 0)


def experience_for_level(level: int, growth_rate: int) -> int:
    """Return the Gen-6 cumulative experience threshold for ``level``."""
    if not 1 <= int(level) <= 100:
        raise ValueError("level must be 1..100")
    n = int(level)
    if growth_rate == 0:   # medium fast
        return n ** 3
    if growth_rate == 1:   # erratic
        if n <= 50:
            return n ** 3 * (100 - n) // 50
        if n <= 68:
            return n ** 3 * (150 - n) // 100
        if n <= 98:
            return n ** 3 * (1911 - 10 * n) // 1500
        return n ** 3 * (160 - n) // 100
    if growth_rate == 2:   # fluctuating
        if n <= 15:
            return n ** 3 * (((n + 1) // 3) + 24) // 50
        if n <= 36:
            return n ** 3 * (n + 14) // 50
        return n ** 3 * ((n // 2) + 32) // 50
    if growth_rate == 3:   # medium slow
        return max(0, (6 * n ** 3) // 5 - 15 * n ** 2 + 100 * n - 140)
    if growth_rate == 4:   # fast
        return 4 * n ** 3 // 5
    if growth_rate == 5:   # slow
        return 5 * n ** 3 // 4
    raise ValueError("unknown Gen-6 growth rate")


def level_from_experience(experience: int, growth_rate: int) -> int:
    if not 0 <= int(experience) <= 1_640_000:
        raise ValueError("experience outside Gen-6 range")
    return max(level for level in range(1, 101)
               if experience_for_level(level, growth_rate) <= experience)


@dataclass(frozen=True)
class PartyLevelSnapshot:
    species: int
    pid: int
    ec: int
    experience: int
    level: int
    growth_rate: int

    def as_dict(self):
        return asdict(self)


def read_party_level(core: bytes) -> PartyLevelSnapshot:
    """Validate one stored PK6 core and return its stable EXP-derived level."""
    p = decode(core)
    raw = decrypt(core)
    species = int(p["species"])
    if species >= len(_GROWTH_RATES):
        raise ValueError("species has no local Gen-6 growth-rate entry")
    growth_rate = _GROWTH_RATES[species]
    experience = struct.unpack_from("<I", raw, 0x10)[0]
    return PartyLevelSnapshot(species=species, pid=int(p["pid"]), ec=int(p["ec"]),
                              experience=experience,
                              level=level_from_experience(experience, growth_rate),
                              growth_rate=growth_rate)


def same_party_identity(snapshot: PartyLevelSnapshot | dict | None, identity: object) -> bool:
    if snapshot is None or identity is None:
        return False
    get = (lambda key: snapshot.get(key) if isinstance(snapshot, dict) else getattr(snapshot, key, None))
    return all(get(key) == getattr(identity, key, None) for key in ("species", "pid", "ec"))


def active_level_increased(baseline: PartyLevelSnapshot | dict | None,
                           current: PartyLevelSnapshot | dict | None, identity: object) -> bool:
    """Require exact persistent identity and a strictly higher derived level."""
    if not same_party_identity(baseline, identity) or not same_party_identity(current, identity):
        return False
    get = lambda source, key: source.get(key) if isinstance(source, dict) else getattr(source, key, None)
    return isinstance(get(baseline, "level"), int) and isinstance(get(current, "level"), int) and get(current, "level") > get(baseline, "level")


def active_level_message_matches(baseline: PartyLevelSnapshot | dict | None,
                                 identity: object,
                                 candidate_names: object) -> bool:
    """Verify a live XY level-up substitution against the bound active party slot.

    XY can retain the pre-level PK6 experience until after the level-up panels
    are dismissed.  Consequently, an owned level-up message needs a separate
    pre-input proof: the verified active nickname and exactly the next derived
    level must both occur among the bounded substitution arguments.
    """
    if not same_party_identity(baseline, identity):
        return False
    nickname = getattr(identity, "nickname", None)
    if not isinstance(nickname, str) or not nickname:
        return False
    get = lambda source, key: source.get(key) if isinstance(source, dict) else getattr(source, key, None)
    level = get(baseline, "level")
    if not isinstance(level, int) or not 1 <= level < 100:
        return False
    if not isinstance(candidate_names, (tuple, list)):
        return False
    names = tuple(item.strip() for item in candidate_names
                  if isinstance(item, str) and item.strip())
    # The validated XY substitution reader exposes exactly the two arguments
    # for this message. Extra/stale arguments are not safe evidence.
    return len(names) == 2 and set(names) == {nickname, str(level + 1)}
