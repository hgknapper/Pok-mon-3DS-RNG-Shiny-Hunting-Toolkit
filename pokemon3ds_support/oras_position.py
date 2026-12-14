"""Bounded Alpha Sapphire overworld position reader for update 7280."""
from __future__ import annotations

import math
import struct

ORAS_POSITION = {
    "map": 0x08187BD4,
    "x": 0x08187BF4,
    "y": 0x08187BFC,
    "z": 0x08187BF8,
}


def read_position(read) -> dict:
    """Read map and world coordinates without claiming facing semantics."""
    map_id = int.from_bytes(read(ORAS_POSITION["map"], 4), "little")
    values = {}
    for name in ("x", "y", "z"):
        raw = read(ORAS_POSITION[name], 4)
        if len(raw) != 4:
            raise ValueError("short ORAS position read")
        value = struct.unpack("<f", raw)[0]
        if not math.isfinite(value) or abs(value) > 1e7:
            raise ValueError("invalid ORAS position value")
        values[name] = value
    return {"map_id": map_id, "position": (values["x"], values["y"], values["z"]),
            "position_valid": map_id != 0, "facing": None,
            "facing_verified": False, "source": ORAS_POSITION.copy()}


def read_stable_position(read, samples: int = 2) -> dict:
    if samples < 2 or samples > 5:
        raise ValueError("samples must be between 2 and 5")
    rows = [read_position(read) for _ in range(samples)]
    stable = len({(r["map_id"], r["position"]) for r in rows}) == 1
    result = dict(rows[-1])
    result["stable"] = stable
    result["samples"] = rows
    result["status"] = "ORAS_POSITION_STABLE" if stable else "ORAS_POSITION_UNSTABLE"
    return result
