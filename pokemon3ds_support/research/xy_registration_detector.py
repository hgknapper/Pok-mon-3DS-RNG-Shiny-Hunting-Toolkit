"""Read-only dynamic Pokédex-registration observation for Pokémon Y 1.5.

This module reports evidence only. It never sends input and does not authorize
registration advancement. The registration tuple is currently validated only
against the Abra registration, nickname and transfer-message controls.
"""
from __future__ import annotations

import struct

from pokemon3ds_support.research.xy_registration_negative_control import (
    CHILD_OFFSET,
    CANDIDATE_OFFSETS,
    EXPECTED_CHILD_VTABLE,
    ptr,
    resolve_process,
    u32,
)

REGISTRATION_TUPLE = (0x0C, 0x0A, 0, 0x00010000, 0x00030000, 0x133)
NICKNAME_TUPLE = (5, 0xFFFFFFFE, 1, 0x01010000, 0x00010000, 0)
TRANSFER_TUPLE = (0, 0, 1, 0x01010000, 0x00010000, 0)


def classify_tuple(values):
    """Classify only tuples supported by the current evidence corpus."""
    values = tuple(values)
    if values == REGISTRATION_TUPLE:
        return "REGISTRATION_CANDIDATE"
    if values == NICKNAME_TUPLE:
        return "NICKNAME"
    if values == TRANSFER_TUPLE:
        return "TRANSFER"
    return "UNKNOWN"


def observe(read):
    """Resolve and observe one sample using a caller-owned GDB read function."""
    chain, _context, _manager, _handle = resolve_process(read)
    process_raw = read(chain["process"], 0x100)
    child = u32(process_raw, CHILD_OFFSET)
    if not ptr(child):
        return {"state": "UNKNOWN", "reason": "child +0x44 is invalid",
                "chain": {k: hex(v) for k, v in chain.items()},
                "gameplay_input_sent": False}
    child_raw = read(child, 0x300)
    vtable = u32(child_raw)
    values = tuple(u32(child_raw, off) for off in CANDIDATE_OFFSETS)
    if vtable != EXPECTED_CHILD_VTABLE:
        state = "UNKNOWN"
        reason = f"unexpected child vtable {vtable:#x}"
    else:
        state = classify_tuple(values)
        reason = ("six-field tuple matches tested control"
                  if state != "UNKNOWN" else
                  "valid object, but tuple is not a tested state")
    return {"state": state, "reason": reason,
            "chain": {k: hex(v) for k, v in chain.items()},
            "child": hex(child), "vtable": hex(vtable),
            "fields": {f"+0x{off:03X}": value
                       for off, value in zip(CANDIDATE_OFFSETS, values)},
            "gameplay_input_sent": False}


def stable_observation(read, count=2):
    """Return two identical valid observations, or UNKNOWN with evidence."""
    if count < 2:
        raise ValueError("at least two observations are required")
    samples = []
    for _ in range(count):
        try:
            samples.append(observe(read))
        except Exception as exc:
            samples.append({"state": "UNKNOWN", "reason": str(exc),
                            "gameplay_input_sent": False})
    comparable = [tuple(s.get("fields", {}).values()) for s in samples
                  if s.get("state") != "UNKNOWN" and "fields" in s]
    stable = len(comparable) == len(samples) and len(set(comparable)) == 1
    if not stable:
        return {"state": "UNKNOWN", "reason": "stationary observations disagree",
                "stable": False, "samples": samples,
                "gameplay_input_sent": False}
    result = dict(samples[-1]); result.update(stable=True, samples=samples)
    return result
