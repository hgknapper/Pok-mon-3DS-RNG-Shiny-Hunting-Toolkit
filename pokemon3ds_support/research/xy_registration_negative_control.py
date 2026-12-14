"""Focused read-only registration-control observer for Pokémon Y 1.5.

The observer resolves the active process on every sample, follows child +0x44,
validates its vtable, and reads only the candidate registration fields. It never
sends input or scans unrelated memory.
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
EXPECTED_PROCESS = 0x08C61CDC
EXPECTED_CHILD_VTABLE = 0x006AC2E4
CHILD_OFFSET = 0x44
CHILD_SIZE = 0x300
CANDIDATE_OFFSETS = (0x08C, 0x094, 0x0A0, 0x138, 0x144, 0x1C0)


def ptr(value: int) -> bool:
    return 0x08000000 <= value < 0x09000000 and value % 4 == 0


def u32(raw: bytes, off: int = 0) -> int:
    return struct.unpack_from("<I", raw, off)[0]


def resolve_process(read):
    context = u32(read(ROOT, 4))
    if not ptr(context):
        raise RuntimeError(f"invalid context pointer {context:#x}")
    context_raw = read(context, 0x200)
    manager = u32(context_raw, 0x14)
    if not ptr(manager):
        raise RuntimeError(f"invalid process-manager pointer {manager:#x}")
    manager_raw = read(manager, 0x80)
    handle = u32(manager_raw, 0x10)
    if not ptr(handle):
        raise RuntimeError(f"invalid process handle pointer {handle:#x}")
    handle_raw = read(handle, 0x80)
    process = u32(handle_raw, 0x0C)
    if not ptr(process):
        raise RuntimeError(f"invalid active-process pointer {process:#x}")
    return {"context": context, "manager": manager, "handle": handle,
            "process": process}, context_raw, manager_raw, handle_raw


def sample(read, folder: Path, index: int):
    chain, context_raw, manager_raw, handle_raw = resolve_process(read)
    process_raw = read(chain["process"], 0x100)
    child = u32(process_raw, CHILD_OFFSET)
    if not ptr(child):
        return {"index": index, "timestamp": time.time(), "monotonic": time.monotonic(),
                "chain": {k: hex(v) for k, v in chain.items()},
                "child": hex(child), "exclusion": "MISSING_CHILD_POINTER",
                "gameplay_input_sent": False}
    child_raw = read(child, CHILD_SIZE)
    vtable = u32(child_raw)
    values = {f"+0x{off:03X}": u32(child_raw, off)
              for off in CANDIDATE_OFFSETS}
    filename = f"sample_{index:03d}_child_{child:08X}_300.bin"
    (folder / filename).write_bytes(child_raw)
    return {"index": index, "timestamp": time.time(), "monotonic": time.monotonic(),
            "chain": {k: hex(v) for k, v in chain.items()},
            "child": hex(child), "vtable": hex(vtable), "values": values,
            "exclusion": (None if vtable == EXPECTED_CHILD_VTABLE
                           else "UNEXPECTED_CHILD_VTABLE"),
            "raw": {"file": filename, "size": len(child_raw),
                    "sha256": hashlib.sha256(child_raw).hexdigest()},
            "process_head_sha256": hashlib.sha256(process_raw).hexdigest(),
            "context_sha256": hashlib.sha256(context_raw).hexdigest(),
            "manager_sha256": hashlib.sha256(manager_raw).hexdigest(),
            "handle_sha256": hashlib.sha256(handle_raw).hexdigest()}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--stage", required=True)
    ap.add_argument("--samples", type=int, default=4)
    ap.add_argument("--interval", type=float, default=0.15)
    args = ap.parse_args(argv)
    if not 1 <= args.samples <= 16 or not 0 <= args.interval <= 2:
        raise ValueError("bounded samples/interval required")
    identity = detect_live()
    if identity.get("profile") != "XY_Y_1.5":
        raise RuntimeError("Pokémon Y 1.5 is required")
    out = Path(args.out); out.mkdir(parents=True, exist_ok=False)
    rows, errors = [], []
    with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
        selection = g.select(); validate_executable(g, load_profile(identity["profile"]))
        for i in range(args.samples):
            try:
                rows.append(sample(g.read, out, i))
            except Exception as exc:
                errors.append({"index": i, "error": str(exc)})
            if i + 1 < args.samples and args.interval:
                time.sleep(args.interval)
    report = {"kind": "XY_REGISTRATION_NEGATIVE_CONTROL", "stage": args.stage,
              "identity": identity, "gdb": selection, "read_only": True,
              "gameplay_input_sent": False, "expected_process": hex(EXPECTED_PROCESS),
              "expected_child_vtable": hex(EXPECTED_CHILD_VTABLE),
              "candidate_offsets": [hex(x) for x in CANDIDATE_OFFSETS],
              "samples": rows, "errors": errors}
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({"stage": args.stage, "samples": len(rows),
                      "errors": len(errors), "out": str(out)}, indent=2))


if __name__ == "__main__":
    main()
