"""Title-specific ORAS Wild identity gates for installed update 7280.

This gate validates title/update/code identity and the stable trainer/wild
candidate sources. It deliberately does not authorize gameplay until a
separate battle-menu owner has been verified.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .oras_wild import ORAS_CANDIDATE_ADDRESSES

PROFILE = Path(__file__).with_name('profiles') / 'ORAS_AS_UPDATE_7280.json'


def load_as_profile() -> dict:
    return json.loads(PROFILE.read_text())


def load_oras_profile(game: str) -> dict:
    names = {'Alpha Sapphire': 'ORAS_AS_UPDATE_7280.json',
             'Omega Ruby': 'ORAS_OR_UPDATE_7280.json'}
    if game not in names:
        raise ValueError('Unsupported ORAS game')
    return json.loads((PROFILE.parent / names[game]).read_text())


def verify_as_wild_identity(read, identity: dict, profile: dict | None = None,
                            *, include_battle: bool = True) -> dict:
    # Legacy name retained for callers; select by the actual live title.
    if profile is None:
        try:
            profile = load_oras_profile(identity.get('game'))
        except ValueError as exc:
            return {'status': 'GAME_IDENTITY_INVALID', 'reason': str(exc), 'input_authorized': False}
    if identity.get('game') != profile['game'] or identity.get('title_id') != profile['title_id']:
        return {'status': 'GAME_IDENTITY_INVALID', 'reason': 'live title mismatch'}
    evidence = identity.get('update_evidence') or {}
    contents = evidence.get('contents') or []
    if len(contents) != 1 or contents[0].get('sha256') != profile['identity']['app_sha256']:
        return {'status': 'GAME_IDENTITY_INVALID', 'reason': 'installed ORAS update hash mismatch'}
    points=[]
    try:
        for item in profile['battle_fingerprints']:
            if not include_battle and item['name'] != 'setup_wild':
                continue
            raw=read(item['address'],16)
            digest=hashlib.sha256(raw).hexdigest()
            points.append({'name':item['name'],'address':hex(item['address']),
                           'expected_sha256':item['sha256'],'actual_sha256':digest,
                           'match':digest == item['sha256']})
        trainer_raw=read(profile['trainer']['tid_sid_address'],4)
        process_spec = profile.get('battle_process') or {}
        process_raw = read(process_spec['main_process_pointer'], 4) if process_spec else b''
        process_vtable = int.from_bytes(process_raw, 'little') if process_raw else None
        battle_owner = (process_vtable == process_spec.get('main_process_vtable')) if process_spec else False
    except Exception as exc:
        return {'status': 'RAM_READ_FAILED',
                'reason': f'bounded ORAS identity read failed: {exc}',
                'fingerprints': points, 'input_authorized': False}
    tid=int.from_bytes(trainer_raw[:2],'little'); sid=int.from_bytes(trainer_raw[2:4],'little')
    return {
        'status': 'ORAS_WILD_IDENTITY_VERIFIED' if all(p['match'] for p in points) else 'GAME_IDENTITY_INVALID',
        'reason': 'ORAS update and bounded code fingerprints match' if all(p['match'] for p in points) else 'ORAS code fingerprint mismatch',
        'profile_id': profile['id'],
        'validation_scope': 'battle' if include_battle else 'main executable',
        'fingerprints': points,
        'trainer': {'tid':tid,'sid':sid,'tsv':(tid ^ sid) >> 4},
        'wild': {'address':hex(ORAS_CANDIDATE_ADDRESSES['wild_base']), 'stride':ORAS_CANDIDATE_ADDRESSES['wild_stride'],
                 'slots':ORAS_CANDIDATE_ADDRESSES['wild_slots'], 'ownership_verified':False},
        'battle_process': {'address': hex(process_spec.get('main_process_pointer')) if process_spec else None,
                           'observed_vtable': hex(process_vtable) if process_vtable is not None else None,
                           'expected_vtable': hex(process_spec.get('main_process_vtable')) if process_spec else None,
                           'battle_owner_candidate': battle_owner},
        'input_authorized': False,
    }
