"""Bounded recursive extension for Y 1.5 active-process nickname captures.

It reuses the verified process root chain, then follows aligned pointers from
the active process and its children for at most three levels and 64 objects.
Every read carries parent address/offset/depth provenance; no pointer is used
after it fails validation and no guest memory is written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import time
from collections import deque
from pathlib import Path

from pokemon3ds_support.detection import detect_live
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.wild_gdb_lock import WildGDBReadLock
from pokemon3ds_support.research.xy_nickname_active_compare import (
    ROOT, valid_pointer, resolve_tree, save, _read,
)

MAX_DEPTH = 3
MAX_NODES = 64
NODE_SIZE = 0x300
TARGET_OBJECT = 0x0059BC48
TARGET_CHILD = 0x0059BA3C


def recursive_objects(reader, folder, seeds, max_nodes=MAX_NODES):
    files, failures, nodes, overlaps = [], [], [], []
    seen = set(seeds)
    queue = deque((address, 0, None, None) for address in seeds)
    while queue and len(nodes) < max_nodes:
        address, depth, parent, parent_offset = queue.popleft()
        label = f"recursive_d{depth:02d}_{address:08X}"
        raw = _read(reader, folder, files, failures, label, address, NODE_SIZE)
        # Repeat each recursive object once.  A disagreement is evidence of
        # volatility and is never eligible as a cursor candidate.
        try:
            repeat = reader(address, NODE_SIZE)
            if raw is not None and repeat != raw:
                overlaps.append({"address": hex(address), "size": NODE_SIZE,
                                 "first_sha256": hashlib.sha256(raw).hexdigest(),
                                 "second_sha256": hashlib.sha256(repeat).hexdigest(),
                                 "changed_offsets": [hex(i) for i, (a, b) in enumerate(zip(raw, repeat)) if a != b][:256]})
        except Exception as exc:
            failures.append({"label": label + "_repeat", "address": hex(address),
                             "size": NODE_SIZE, "error": str(exc)})
        nodes.append({"address": hex(address), "depth": depth,
                      "parent": hex(parent) if parent is not None else None,
                      "parent_offset": hex(parent_offset) if parent_offset is not None else None,
                      "read": raw is not None})
        if raw is None or depth >= MAX_DEPTH:
            continue
        for offset in range(0, len(raw) - 3, 4):
            value = struct.unpack_from('<I', raw, offset)[0]
            if not valid_pointer(value) or value in seen:
                continue
            seen.add(value)
            queue.append((value, depth + 1, address, offset))
    return nodes, files, failures, overlaps


def targeted_seeds(reader, process_address: int):
    """Return the vtable-matched nickname wrapper and its two named branches."""
    raw = reader(process_address, 0x400)
    obj = struct.unpack_from('<I', raw, 0x2C)[0]
    if not valid_pointer(obj):
        return []
    wrapper = reader(obj, NODE_SIZE)
    if struct.unpack_from('<I', wrapper)[0] != TARGET_OBJECT:
        return []
    seeds = [obj]
    for offset in (0x44, 0xBC):
        ptr = struct.unpack_from('<I', wrapper, offset)[0]
        if valid_pointer(ptr): seeds.append(ptr)
    return list(dict.fromkeys(seeds))


def capture(session: str | Path, stage: str) -> dict:
    if stage not in {"YES_A", "NO_B", "YES_C"}:
        raise ValueError("stage must be YES_A, NO_B, or YES_C")
    identity = detect_live()
    if identity.get('profile') != 'XY_Y_1.5':
        raise RuntimeError('live game must be verified Pokémon Y 1.5')
    profile = load_profile(identity['profile'])
    root = Path(session); root.mkdir(parents=True, exist_ok=True)
    folder = root / f"{time.strftime('%Y%m%dT%H%M%S')}_{stage}"
    folder.mkdir()
    with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
        selection = g.select(); validate_executable(g, profile)
        tree, files, failures = resolve_tree(g.read, folder)
        process = int(tree['process'], 16) if isinstance(tree.get('process'), str) else 0
        seeds = targeted_seeds(g.read, process) if process else []
        nodes, extra_files, extra_failures, overlaps = recursive_objects(g.read, folder, seeds)
        files.extend(extra_files); failures.extend(extra_failures)
        report = {'stage': stage, 'captured_at': time.time(),
                  'identity': {k: identity.get(k) for k in ('game','version','profile','title_id')},
                  'gdb': selection, 'process_tree': tree, 'targeted_seeds':[hex(x) for x in seeds],
                  'recursive_nodes': nodes, 'overlap_checks': overlaps,
                  'files': files, 'read_failures': failures, 'limits':
                  {'max_depth': MAX_DEPTH, 'max_nodes': MAX_NODES, 'node_size': NODE_SIZE},
                  'read_only': True, 'gameplay_input_sent': False}
    (folder/'capture.json').write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
    return report


if __name__ == '__main__':
    p=argparse.ArgumentParser(); p.add_argument('--session',required=True); p.add_argument('--stage',required=True,choices=('YES_A','NO_B','YES_C'))
    a=p.parse_args(); print(json.dumps(capture(a.session,a.stage),indent=2,sort_keys=True))
