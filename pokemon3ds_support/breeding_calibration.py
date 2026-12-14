"""Bounded breeding calibration data model and storage diff helpers.

This module is deliberately research-only.  It does not open a GDB session or
send input.  A live driver must supply verified egg-offer/menu observations,
the guarded input controller, and pre/post party/PC snapshots before calling
these helpers.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
import json
import struct
from pathlib import Path
from typing import Any, Iterable, Mapping

from .pokemon import decode, decode_nickname

PARTY_STRIDE = 484
PARTY_SLOTS = 6
PK6_SIZE = 232
PC_STRIDE = PK6_SIZE
PC_SLOTS = 31 * 30

DAYCARE_EGG_READY = 0x08C80124
DAYCARE_EGG_SEED = 0x08C8012C
DAYCARE_PARENT1_OCCUPIED = 0x08C7FF44
DAYCARE_PARENT1_PK6 = 0x08C7FF4C
DAYCARE_PARENT2_OCCUPIED = 0x08C80034
DAYCARE_PARENT2_PK6 = 0x08C8003C


class CalibrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ParentModifiers:
    masuda: bool
    masuda_reason: str
    shiny_charm: bool
    shiny_charm_reason: str
    parent1_language: int
    parent2_language: int
    parent1_held_item: int
    parent2_held_item: int
    destiny_knot: bool
    everstone: bool


@dataclass(frozen=True)
class StorageIdentity:
    storage: str
    slot: int
    species: int
    pid: int
    ec: int
    egg: bool
    nickname: str
    raw_sha256: str

    @property
    def key(self) -> tuple[int, int, int, bool]:
        return self.species, self.pid, self.ec, self.egg


def _decode_storage(raw: bytes, storage: str, stride: int, count: int) -> list[StorageIdentity]:
    import hashlib

    if len(raw) < stride * count:
        raise CalibrationError(f'{storage} snapshot is truncated')
    result: list[StorageIdentity] = []
    for slot in range(count):
        block = raw[slot * stride:slot * stride + PK6_SIZE]
        try:
            pokemon = decode(block)
            nickname = decode_nickname(block)
        except (ValueError, struct.error):  # type: ignore[name-defined]
            continue
        result.append(StorageIdentity(storage, slot, pokemon['species'], pokemon['pid'],
                                     pokemon['ec'], pokemon['egg'], nickname,
                                     hashlib.sha256(block).hexdigest()))
    return result


def decode_storage_snapshots(party: bytes, pc: bytes) -> list[StorageIdentity]:
    """Decode valid PK6 records from bounded party and PC snapshots."""
    return (_decode_storage(party, 'party', PARTY_STRIDE, PARTY_SLOTS) +
            _decode_storage(pc, 'pc', PC_STRIDE, PC_SLOTS))


def find_new_egg(before: Iterable[StorageIdentity], after: Iterable[StorageIdentity]) -> StorageIdentity:
    before_keys = {record.key for record in before if record.egg}
    candidates = [record for record in after if record.egg and record.key not in before_keys]
    if len(candidates) != 1:
        raise CalibrationError(f'expected exactly one new egg, found {len(candidates)}')
    return candidates[0]


def derive_parent_modifiers(parent1: Mapping[str, Any], parent2: Mapping[str, Any],
                            *, shiny_charm: bool, shiny_charm_source: str) -> ParentModifiers:
    """Derive Gen 6 breeding facts from validated daycare PK6 records."""
    language1 = int(parent1['language_id'])
    language2 = int(parent2['language_id'])
    if language1 == 0 or language2 == 0:
        raise CalibrationError('parent language is invalid/unknown')
    item1, item2 = int(parent1['held_item_id']), int(parent2['held_item_id'])
    return ParentModifiers(
        masuda=language1 != language2,
        masuda_reason=f'validated parent languages 0x{language1:02X} and 0x{language2:02X}',
        shiny_charm=bool(shiny_charm),
        shiny_charm_reason=shiny_charm_source,
        parent1_language=language1,
        parent2_language=language2,
        parent1_held_item=item1,
        parent2_held_item=item2,
        destiny_knot=item1 == 280 or item2 == 280,
        everstone=item1 == 229 or item2 == 229,
    )


@dataclass
class CalibrationDataset:
    path: Path
    max_eggs: int = 5

    def __post_init__(self) -> None:
        if self.max_eggs < 1 or self.max_eggs > 10:
            raise ValueError('max_eggs must be between 1 and 10')
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, fixture: Mapping[str, Any]) -> int:
        rows = []
        if self.path.exists():
            rows = [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]
        if len(rows) >= self.max_eggs:
            raise CalibrationError('calibration sample limit reached')
        row = dict(fixture)
        row['sample_index'] = len(rows)
        with self.path.open('a') as stream:
            stream.write(json.dumps(row, sort_keys=True) + '\n')
        return row['sample_index']


def fixture_from_observation(*, pre: Mapping[str, Any], post: Mapping[str, Any],
                             egg: StorageIdentity, parents: Mapping[str, Any],
                             modifiers: ParentModifiers) -> dict[str, Any]:
    """Build the machine-readable tuple used by the offline seed solver."""
    return {
        'pre_seed': pre['seed'], 'post_seed': post['seed'],
        'pre_main_rng': pre.get('main_rng'), 'post_main_rng': post.get('main_rng'),
        'parents': dict(parents), 'modifiers': asdict(modifiers),
        'child': asdict(egg),
    }
