"""Small, source-independent Gen 6 shiny predicates.

The game compares the full 16-bit PID xor with TID/SID.  Keeping this in one
module prevents the GUI and the egg PID reroll code from drifting apart.
"""
from __future__ import annotations


def gen6_shiny_values(pid: int, tid: int, sid: int) -> dict[str, int | bool]:
    """Return the verified Gen 6 shiny values for one PID and trainer IDs."""
    pid = int(pid) & 0xFFFFFFFF
    tid = int(tid) & 0xFFFF
    sid = int(sid) & 0xFFFF
    pid_xor = ((pid >> 16) ^ (pid & 0xFFFF)) & 0xFFFF
    shiny_xor = (pid_xor ^ tid ^ sid) & 0xFFFF
    return {
        "pid_xor": pid_xor,
        "shiny_xor": shiny_xor,
        "psv": pid_xor >> 4,
        "tsv": (tid ^ sid) >> 4,
        "shiny": shiny_xor < 16,
    }


def is_gen6_shiny(pid: int, tid: int, sid: int) -> bool:
    return bool(gen6_shiny_values(pid, tid, sid)["shiny"])
