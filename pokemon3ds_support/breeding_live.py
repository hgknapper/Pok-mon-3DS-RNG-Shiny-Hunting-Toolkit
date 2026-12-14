"""Read-only live waiting-egg prediction for the verified XY Y1.5 profile."""
from __future__ import annotations

import struct
from typing import Any

from .pokemon import decode, decrypt
from .research.xy_breeding_egg_rng_compare import predict_waiting_egg
from .research.xy_breeding_egg_model import normalize_pk6_ivs
from .breeding_movement import BreedingLane, read_profile_position

P1_OCCUPIED, P1_PK6 = 0x08C7FF44, 0x08C7FF4C
P2_OCCUPIED, P2_PK6 = 0x08C80034, 0x08C8003C
EGG_READY, EGG_SEED = 0x08C80124, 0x08C8012C
ITEMS, ITEM_BYTES = 0x08C67564, 0xC00
DITTO, DESTINY_KNOT, EVERSTONE, SHINY_CHARM = 132, 280, 229, 632
SUPPORTED_BREEDING_PROFILES = frozenset(('XY_Y_1.5', 'XY_X_1.5'))


class BreedingReadError(RuntimeError):
    pass


def read_live_breeding_setup(g, trainer: dict[str, Any] | None, profile: dict[str, Any], *, require_position: bool = True) -> dict[str, Any]:
    """Validate the live breeding prerequisites without requiring an egg.

    This is the startup read used by the GUI/controller.  It accepts either
    egg-ready value, but never treats an unstable or unsupported value as
    valid.  Parent identity, modifiers, trainer identity and mapped lane
    position are all derived from RAM.
    """
    if not isinstance(trainer, dict) or not all(isinstance(trainer.get(k), int) for k in ('tid', 'sid', 'tsv')):
        raise BreedingReadError('trainer identity unavailable or invalid')
    if int(trainer['tsv']) != ((int(trainer['tid']) ^ int(trainer['sid'])) >> 4):
        raise BreedingReadError('trainer TSV is inconsistent with TID/SID')
    p1 = _parent(g, P1_OCCUPIED, P1_PK6, 1)
    p2 = _parent(g, P2_OCCUPIED, P2_PK6, 2)
    if (p1['species'] == DITTO) == (p2['species'] == DITTO):
        raise BreedingReadError('expected exactly one Ditto parent for this profile')
    raw_items = g.read(ITEMS, ITEM_BYTES)
    charm = any(struct.unpack_from('<H', raw_items, off)[0] == SHINY_CHARM
                and struct.unpack_from('<H', raw_items, off + 2)[0] > 0
                for off in range(0, ITEM_BYTES, 4))
    ready_a, ready_b = g.read(EGG_READY, 1)[0], g.read(EGG_READY, 1)[0]
    if ready_a not in (0, 1) or ready_a != ready_b:
        raise BreedingReadError('egg-ready state is unstable or invalid')
    seed_a, seed_b = g.read(EGG_SEED, 8), g.read(EGG_SEED, 8)
    if seed_a != seed_b:
        raise BreedingReadError('daycare seed is not stable')
    pos = read_profile_position(g.read, profile)
    lane = BreedingLane()
    # Lane-safe and attendant-ready are different states.  A ready egg at
    # x=10377 is safe for walking but is not yet at the NPC interaction tile.
    position_verified = lane.contains(pos.xyz) and pos.facing == 2
    attendant_position_verified = (
        all(abs(float(pos.xyz[i]) - float(lane.attendant[i])) <= 0.05 for i in range(3))
        and pos.facing == 2
    )
    if require_position and not position_verified:
        raise BreedingReadError('player is outside the verified daycare lane')
    male = p2 if p1['species'] == DITTO else p1
    female = p1 if p1['species'] == DITTO else p2
    return {'parents_verified': True, 'modifiers_verified': True, 'trainer_verified': True,
            'position_verified': position_verified,
            'attendant_position_verified': attendant_position_verified,
            'profile_verified': profile.get('id') in SUPPORTED_BREEDING_PROFILES,
            'egg_ready': ready_a, 'seed_display': f'{int.from_bytes(seed_a[4:], "little"):08X}{int.from_bytes(seed_a[:4], "little"):08X}',
            'masuda': int(male['language_id']) != int(female['language_id']),
            'shiny_charm': charm, 'destiny_knot': int(p1['held_item_id']) == DESTINY_KNOT or int(p2['held_item_id']) == DESTINY_KNOT,
            'everstone': int(p1['held_item_id']) == EVERSTONE or int(p2['held_item_id']) == EVERSTONE,
            'parent1': p1, 'parent2': p2, 'position': pos.xyz, 'facing': pos.facing}


def _parent(g, occupied_addr: int, record_addr: int, slot: int) -> dict[str, Any]:
    if g.read(occupied_addr, 1)[0] == 0:
        raise BreedingReadError(f'daycare parent {slot} is empty')
    first, second = g.read(record_addr, 232), g.read(record_addr, 232)
    if first != second:
        raise BreedingReadError(f'daycare parent {slot} is not stable')
    decoded = decode(first)
    plain = decrypt(first)
    # Gen 6 PK6: held item at +0x0A, language byte at +0xE3.
    decoded.update(held_item_id=struct.unpack_from('<H', plain, 0x0A)[0],
                   language_id=plain[0xE3], daycare_slot=slot)
    return decoded


def predict_live_waiting_egg(g, trainer: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read and predict one currently waiting egg; never sends input."""
    if not isinstance(trainer, dict) or not all(isinstance(trainer.get(k), int) for k in ('tid', 'sid', 'tsv')):
        raise BreedingReadError('trainer identity unavailable or invalid; shiny status is UNKNOWN')
    if int(trainer['tsv']) != ((int(trainer['tid']) ^ int(trainer['sid'])) >> 4):
        raise BreedingReadError('trainer TSV is inconsistent with TID/SID; shiny status is UNKNOWN')
    ready = bool(g.read(EGG_READY, 1)[0])
    if not ready:
        raise BreedingReadError('no egg is currently ready')
    p1 = _parent(g, P1_OCCUPIED, P1_PK6, 1)
    p2 = _parent(g, P2_OCCUPIED, P2_PK6, 2)
    if (p1['species'] == DITTO) == (p2['species'] == DITTO):
        raise BreedingReadError('expected exactly one Ditto parent for this profile')
    male = p2 if p1['species'] == DITTO else p1
    female = p1 if p1['species'] == DITTO else p2
    raw_items = g.read(ITEMS, ITEM_BYTES)
    charm = any(struct.unpack_from('<H', raw_items, off)[0] == SHINY_CHARM
                and struct.unpack_from('<H', raw_items, off + 2)[0] > 0
                for off in range(0, ITEM_BYTES, 4))
    seed_raw = g.read(EGG_SEED, 8)
    seed_check = g.read(EGG_SEED, 8)
    if seed_raw != seed_check:
        raise BreedingReadError('daycare seed is not stable')
    masuda = int(male['language_id']) != int(female['language_id'])
    destiny = int(p1['held_item_id']) == DESTINY_KNOT or int(p2['held_item_id']) == DESTINY_KNOT
    everstone = int(p1['held_item_id']) == EVERSTONE or int(p2['held_item_id']) == EVERSTONE
    if not destiny:
        raise BreedingReadError('Destiny Knot is not detected')
    if everstone:
        raise BreedingReadError('Everstone branch is not enabled in this predictor')
    prediction = predict_waiting_egg(seed_raw, normalize_pk6_ivs(male['ivs']),
                                     normalize_pk6_ivs(female['ivs']),
                                     masuda=masuda, shiny_charm=charm,
                                     destiny_knot=destiny, tsv=int(trainer['tsv']),
                                     tid=int(trainer['tid']), sid=int(trainer['sid']))
    return {
        'egg_ready': ready, 'seed_display': f'{int.from_bytes(seed_raw[4:], "little"):08X}{int.from_bytes(seed_raw[:4], "little"):08X}',
        'masuda': masuda, 'shiny_charm': charm, 'destiny_knot': destiny,
        'everstone': everstone, 'male': male, 'female': female,
        'prediction': prediction, 'read_only': True, 'gameplay_input_sent': False,
        'trainer': {'tid': int(trainer['tid']), 'sid': int(trainer['sid']), 'tsv': int(trainer['tsv']),
                    'source': trainer.get('source'), 'sha256': trainer.get('sha256')},
    }
