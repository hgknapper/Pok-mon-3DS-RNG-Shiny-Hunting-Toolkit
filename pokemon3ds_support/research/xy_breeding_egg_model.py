"""Small, offline Gen 6 Egg6 model used by the breeding research tools.

This module deliberately does not read RAM or send input. The daycare seed is
the direct key for the currently waiting (frame ``-1``) egg in the public Gen 6
tooling. Collection/rejection advances the egg stream; the post-accept seed
belongs to subsequent state and must not be used for the egg just accepted.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

NATURES = (
    "Hardy", "Lonely", "Brave", "Adamant", "Naughty", "Bold", "Docile",
    "Relaxed", "Impish", "Lax", "Timid", "Hasty", "Serious", "Jolly",
    "Naive", "Modest", "Mild", "Quiet", "Bashful", "Rash", "Calm",
    "Gentle", "Sassy", "Careful", "Quirky",
)


def normalize_pk6_ivs(decoded: dict) -> tuple[int, ...]:
    """Return IVs in Egg6 order: HP, Atk, Def, SpA, SpD, Spe.

    The local PK6 decoder exposes Speed before Special Attack/Special Defense.
    Keeping that conversion in one place avoids comparing unlike arrays.
    """
    return tuple(int(decoded[k]) for k in
                 ("HP", "Attack", "Defense", "SpAttack", "SpDefense", "Speed"))


@dataclass(frozen=True)
class EggFrame:
    key_words: tuple[int, int]
    frame: int
    seed_source: str


def stored_seed_frame(raw_seed: bytes, *, source: str = "daycare_seed") -> EggFrame:
    """Describe the stored seed as the currently waiting frame -1 egg."""
    if len(raw_seed) != 8:
        raise ValueError("Gen 6 daycare seed must be exactly 8 bytes")
    low = int.from_bytes(raw_seed[:4], "little")
    high = int.from_bytes(raw_seed[4:], "little")
    return EggFrame((low, high), -1, source)


def next_frame(key_words: Sequence[int], *, source: str = "derived_next_key") -> EggFrame:
    """Create an explicitly derived next-frame descriptor.

    This function does not advance an RNG.  A caller may only use it after it
    has supplied a key obtained from a verified frame transition (for example,
    the two Main-MT outputs used by the reference tool).
    """
    if len(key_words) != 2:
        raise ValueError("an Egg6 key has two uint32 words")
    return EggFrame((int(key_words[0]) & 0xffffffff,
                     int(key_words[1]) & 0xffffffff), 0, source)
