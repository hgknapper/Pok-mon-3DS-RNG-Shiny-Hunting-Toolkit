"""Read-only state evidence. Equality is idle evidence, never RNG verification."""
import hashlib
import json
import struct
import time
from pathlib import Path
from .rng import MT19937, TinyMT32, distance
from .profiles import load_profile

MODELS = {'mt': MT19937, 'tiny': TinyMT32}
PROFILE = load_profile('XY_X_1.0')

def compare(before, after, kind, limit):
    model = MODELS[kind]
    model.from_bytes(before)
    model.from_bytes(after)
    if not any(before) or not any(after):
        return {'status': 'invalid_zero_state', 'advances': None}
    n = distance(before, after, model, limit)
    return {'status': 'unchanged' if n == 0 else 'exact_transition' if n else 'unmatched',
            'advances': n, 'search_limit': limit}

def replay(folder, kind, limit):
    folder = Path(folder)
    manifest = json.loads((folder/'manifest.json').read_text())
    reads = manifest['reads']
    if 'rng' in manifest:
        reads = [r for line in (folder/'rng_samples.jsonl').read_text().splitlines()
                 if (r := json.loads(line))['kind'] == kind]
    elif 'encounter' in manifest:
        reads = [json.loads(line)['rng'][kind] for line in
                 (folder/'encounter_samples.jsonl').read_text().splitlines()]
    if not reads:
        raise ValueError('Capture contains no RNG states to replay')
    previous = None
    results = []
    address = None
    gaps = 0
    for entry in reads:
        if 'error' in entry or entry.get('pointer_stable') is False:
            previous = None
            gaps += 1
            continue
        path = (folder/entry['file']).resolve()
        if not path.is_relative_to(folder.resolve()):
            raise ValueError('Capture file escapes directory')
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry['sha256']:
            raise ValueError('Capture hash mismatch')
        MODELS[kind].from_bytes(data)
        if address is not None and address != entry['address']:
            previous = None
            gaps += 1
        address = entry['address']
        if previous is not None:
            results.append(compare(previous, data, kind, limit))
        previous = data
    return {'capture': str(folder), 'kind': kind, 'comparisons': results,
            'gaps': gaps,
            'matched_advances':sum(x['advances'] or 0 for x in results),
            'continuous':not gaps and all(x['advances'] is not None for x in results),
            'positive_transitions': sum(x['status']=='exact_transition' for x in results),
            'caution': 'Non-atomic reads can tear; unchanged states do not verify an active RNG.'}

def sample(g, kind, profile=None):
    """Resolve gameplay objects, not the unused engine fallback RNG objects.

    X 1.0 callback 0x10D528 loads [0x5EB50C + 0x10] for MT.
    Initializer 0x108374 stores TinyMT at the same base + 0x14.
    A full MT read must fit one packet to reduce live-state tearing.
    """
    profile = PROFILE if profile is None else profile
    slot = profile['rng'].get(kind+'_pointer_slot')
    address = (struct.unpack('<I', g.read(slot,4))[0] if slot is not None
               else profile['rng'][kind+'_state_address'])
    size = 2500 if kind == 'mt' else 16
    if address < 0x100000 or address + size > 0x40000000 or address % 4:
        raise ValueError(f'Invalid {kind} pointer: {address:#x}')
    if g.chunk_size < size:
        raise ValueError('Full RNG state does not fit a single RSP memory request')
    b = g.read(address, size)
    pointer_stable = slot is None or struct.unpack('<I',g.read(slot,4))[0] == address
    MODELS[kind].from_bytes(b)
    if not any(b):
        raise ValueError('RNG state is all zero')
    return address, b, pointer_stable

def validate_executable(g, profile=None):
    # Self-contained profile; production reader does not depend on old capture files.
    profile = PROFILE if profile is None else profile
    if not profile.get('fingerprints'):
        raise ValueError('No executable fingerprint gate')
    regions=[region for region in profile['fingerprints'] if region.get('live_gate',True)]
    if not regions:
        if profile.get('provisional_identity_only') is True:
            return
        raise ValueError('No executable fingerprint gate')
    for region in regions:
        actual=g.read(region['address'],region['size'])
        if hashlib.sha256(actual).hexdigest()!=region['sha256']:
            raise ValueError(f"Executable fingerprint mismatch: {region['purpose']} at {region['address']:#x}")

def verify_live(g, out, count, interval, limit, profile=None):
    validate_executable(g,profile)
    previous = {}
    totals = {kind: 0 for kind in MODELS}
    with (out/'rng_samples.jsonl').open('w') as log:
        for index in range(count):
            for kind in MODELS:
                entry = {'sample': index, 'kind':kind, 'monotonic':time.monotonic()}
                try:
                    address, data, stable = sample(g,kind,profile)
                    filename = f'{index:05d}_{kind}_{address:08X}.bin'
                    (out/filename).write_bytes(data)
                    entry.update(address=address,file=filename,sha256=hashlib.sha256(data).hexdigest(),pointer_stable=stable,
                                 single_rsp_state_read=True)
                    if stable and kind in previous and previous[kind][0] == address:
                        entry['comparison'] = compare(previous[kind][1],data,kind,limit)
                        n = entry['comparison']['advances']
                        if n is None:
                            totals[kind] = None
                        elif totals[kind] is not None:
                            totals[kind] += n
                    elif kind in previous or not stable:
                        totals[kind] = None
                    entry['advances_since_first_sample'] = totals[kind]
                    predictor = MODELS[kind].from_bytes(data)
                    entry['next_outputs'] = [f'{predictor.next():08X}' for _ in range(8)]
                    if stable: previous[kind]=(address,data)
                    else: previous.pop(kind,None)
                except ValueError as exc:
                    entry['error']=str(exc)
                    previous.pop(kind,None)
                    totals[kind] = None
                log.write(json.dumps(entry)+'\n'); log.flush()
            if index+1<count: time.sleep(interval)
    return {'samples_file':'rng_samples.jsonl','coherent_snapshot':False}
