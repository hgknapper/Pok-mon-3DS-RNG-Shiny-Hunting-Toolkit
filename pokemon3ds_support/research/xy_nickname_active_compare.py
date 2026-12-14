"""Read-only active-process snapshots for Pokémon Y 1.5 nickname research.

Unlike the original nickname recorder, this tool starts at the verified
process-manager root and follows only current, aligned heap pointers.  It does
not write guest RAM, send input, or scan an unbounded address range.  Invoke it
once per operator-confirmed YES/NO/YES state and compare the resulting raw
files with :mod:`xy_nickname_active_compare_report`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import time
from pathlib import Path

from pokemon3ds_support.detection import detect_live
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.wild_gdb_lock import WildGDBReadLock

ROOT = 0x005EDA08
CONTEXT_SIZE = 0x200
MAX_CHILDREN = 32
CHILD_SIZE = 0x300


def valid_pointer(value: int) -> bool:
    return 0x08000000 <= value < 0x09000000 and value % 4 == 0


def u32(raw: bytes, offset: int = 0) -> int:
    if offset < 0 or offset + 4 > len(raw):
        raise ValueError("short pointer record")
    return struct.unpack_from("<I", raw, offset)[0]


def pointer_words(raw: bytes):
    for offset in range(0, len(raw) - 3, 4):
        value = u32(raw, offset)
        if valid_pointer(value):
            yield offset, value


def save(folder: Path, label: str, address: int, raw: bytes) -> dict:
    filename = f"{label}_{address:08X}_{len(raw):X}.bin"
    (folder / filename).write_bytes(raw)
    return {"label": label, "address": hex(address), "size": len(raw),
            "file": filename, "sha256": hashlib.sha256(raw).hexdigest()}


def _read(reader, folder, files, failures, label, address, size):
    if not valid_pointer(address) and address != ROOT:
        failures.append({"label": label, "address": hex(address), "size": size,
                         "error": "invalid pointer"})
        return None
    try:
        raw = reader(address, size)
    except Exception as exc:  # preserve an honest failed-read record
        failures.append({"label": label, "address": hex(address), "size": size,
                         "error": str(exc)})
        return None
    files.append(save(folder, label, address, raw))
    return raw


def resolve_tree(reader, folder):
    """Resolve and capture manager/handle/process plus bounded child objects."""
    files, failures, tree = [], [], {}
    root_raw = _read(reader, folder, files, failures, "process_root", ROOT, 4)
    if root_raw is None:
        return tree, files, failures
    context_ptr = u32(root_raw)
    tree["context"] = hex(context_ptr)
    context = _read(reader, folder, files, failures, "process_context", context_ptr,
                    CONTEXT_SIZE) if valid_pointer(context_ptr) else None
    if context is None:
        return tree, files, failures
    manager_ptr = u32(context, 0x14)
    tree["manager"] = hex(manager_ptr)
    manager = _read(reader, folder, files, failures, "process_manager", manager_ptr,
                    0x80) if valid_pointer(manager_ptr) else None
    handle_ptr = u32(manager, 0x10) if manager else 0
    tree["handle"] = hex(handle_ptr)
    handle = _read(reader, folder, files, failures, "process_handle", handle_ptr,
                   0x80) if valid_pointer(handle_ptr) else None
    process_ptr = u32(handle, 0x0C) if handle else 0
    tree["process"] = hex(process_ptr)
    process = _read(reader, folder, files, failures, "active_process", process_ptr,
                    0x400) if valid_pointer(process_ptr) else None
    if process is None:
        return tree, files, failures
    tree["lifecycle"] = handle[0] if handle else None
    seen = {context_ptr, manager_ptr, handle_ptr, process_ptr}
    children = []
    for offset, ptr in pointer_words(process):
        if ptr in seen or ptr in [int(x, 16) for x in tree.values() if isinstance(x, str) and x.startswith("0x")]:
            continue
        if len(children) >= MAX_CHILDREN:
            break
        child_label = f"process_child_{len(children):02d}_off_{offset:03X}"
        child = _read(reader, folder, files, failures, child_label, ptr, CHILD_SIZE)
        children.append({"offset": hex(offset), "address": hex(ptr),
                         "read": child is not None})
        seen.add(ptr)
    tree["children"] = children
    # The older FieldmapProc/message-manager path is captured only when its
    # current pointers are live; stale pointers are never reused.
    field_ptr = u32(context, 0x48)
    tree["field"] = hex(field_ptr)
    if valid_pointer(field_ptr):
        field = _read(reader, folder, files, failures, "field_process", field_ptr,
                       0x220)
        if field:
            manager2 = u32(field, 0x194)
            tree["message_manager"] = hex(manager2)
            if valid_pointer(manager2):
                _read(reader, folder, files, failures, "message_manager", manager2,
                      0x200)
    return tree, files, failures


def capture(session: str | Path, stage: str) -> dict:
    if stage not in {"YES_A", "NO_B", "YES_C"}:
        raise ValueError("stage must be YES_A, NO_B, or YES_C")
    identity = detect_live()
    if identity.get("profile") != "XY_Y_1.5":
        raise RuntimeError("live game must be verified Pokémon Y 1.5")
    profile = load_profile(identity["profile"])
    root = Path(session); root.mkdir(parents=True, exist_ok=True)
    folder = root / f"{time.strftime('%Y%m%dT%H%M%S')}_{stage}"
    folder.mkdir()
    with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
        selection = g.select(); validate_executable(g, profile)
        tree, files, failures = resolve_tree(g.read, folder)
        # Retain the prior bounded context solely as a comparison control.
        context = _read(g.read, folder, files, failures, "bounded_context_control",
                        0x08C67000, 0x200)
        report = {"stage": stage, "captured_at": time.time(),
                  "identity": {k: identity.get(k) for k in ("game", "version", "profile", "title_id")},
                  "gdb": selection, "process_tree": tree, "files": files,
                  "read_failures": failures, "bounded_control_sha256":
                  hashlib.sha256(context).hexdigest() if context is not None else None,
                  "read_only": True, "gameplay_input_sent": False,
                  "interpretation": "Observed bytes only; stage meaning is operator supplied."}
    (folder / "capture.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    manifest = root / "session_manifest.json"
    try: data = json.loads(manifest.read_text())
    except FileNotFoundError: data = {"version": 1, "captures": []}
    data["captures"].append({"stage": stage, "folder": folder.name,
                              "captured_at": report["captured_at"]})
    manifest.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True)
    parser.add_argument("--stage", required=True, choices=("YES_A", "NO_B", "YES_C"))
    args = parser.parse_args()
    print(json.dumps(capture(args.session, args.stage), indent=2, sort_keys=True))
