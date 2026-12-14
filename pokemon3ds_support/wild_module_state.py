"""Read-only identity and dynamic CRO-state checks for Pokémon Y Wild research."""

from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from pathlib import Path


GAME_IDENTITY_VERIFIED = "GAME_IDENTITY_VERIFIED"
GAME_IDENTITY_INVALID = "GAME_IDENTITY_INVALID"
BATTLE_MODULE_VERIFIED = "BATTLE_MODULE_VERIFIED"
BATTLE_MODULE_UNLOADED_OR_REPLACED = "BATTLE_MODULE_UNLOADED_OR_REPLACED"
MODULE_STATE_UNKNOWN = "MODULE_STATE_UNKNOWN"

HEADER = 0x006A9000
CODE_BASE = HEADER + 0x180
BATTLE_POINTS = (0x00736D44, 0x00737784)
MODULES = Path(__file__).resolve().parent / "research" / "v16_analysis"
BATTLE_FILE = MODULES / "DllBattle.cro.update.bin"
FIELD_FILE = MODULES / "DllField.cro.update.bin"


def _source_stat_signature(path: Path) -> tuple[int, int, int, int, int]:
    """Notice replacement or edits of a local reference CRO before reuse."""
    stat = path.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@lru_cache(maxsize=32)
def _cached_source_span(path_string: str, signature: tuple, offset: int, length: int) -> bytes:
    """Cache only verified-reference *slices*, never dynamic guest RAM bytes.

    The same two reference CROs were being reread four times per Wild
    observation; two module signature comparisons still use fresh GDB reads.
    """
    path = Path(path_string)
    raw = path.read_bytes()
    if _source_stat_signature(path) != signature:
        raise RuntimeError("reference CRO changed during source read")
    if offset < 0 or offset + length > len(raw):
        raise ValueError(f"source offset outside {path.name}: {offset:#x}")
    return raw[offset:offset + length]


def _source_bytes(path: Path, guest: int, length: int = 16) -> bytes:
    raw_offset = guest - CODE_BASE + 0x180
    signature = _source_stat_signature(path)
    return _cached_source_span(str(path), signature, raw_offset, length)



def _source_hash(path: Path, guest: int) -> str:
    """Public release uses digests, never requires redistributed game code."""
    import json
    module = 'Battle' if path == BATTLE_FILE else 'Field' if path == FIELD_FILE else None
    if module is None:
        raise ValueError('unknown module fingerprint')
    hashes = json.loads((Path(__file__).parent / 'data/xy_dynamic_module_hashes.json').read_text())
    return hashes[module][str(guest)]


def _reference_matches(raw: bytes, expected) -> bool:
    if not isinstance(raw, bytes) or len(raw) != 16:
        return False
    # Byte expectations are reserved for run-local X signatures/synthetic tests.
    return raw == expected if isinstance(expected, bytes) else hashlib.sha256(raw).hexdigest() == expected


def _loader_events(log_text: str):
    events = []
    pattern = re.compile(r"(?:LoadCRO.*CRO \"(?P<load>DllBattle|DllField)\" loaded at (?P<address>0x[0-9A-Fa-f]+)|UnloadCRO.*Unloading CRO \"(?P<unload>DllBattle|DllField)\")")
    for line in log_text.splitlines():
        match = pattern.search(line)
        if not match:
            continue
        events.append({"line": line, "kind": "load" if match.group("load") else "unload",
                       "module": match.group("load") or match.group("unload"),
                       "address": match.group("address")})
    return events


def verify_game_identity(read, identity, profile):
    """Verify the selected X/Y 1.5 title plus bounded main-code bytes.

    This establishes only the installed executable identity.  Battle-module
    and heap ownership remain independently checked by the caller.
    """
    try:
        if (identity.get("game") != profile.get("game")
                or identity.get("profile") != profile.get("id")):
            return {"status": GAME_IDENTITY_INVALID, "reason": "live title/profile mismatch", "fingerprints": []}
        update = identity.get("update_evidence", {})
        contents = update.get("contents", [])
        installed_hash = contents[0].get("sha256") if len(contents) == 1 else None
        if installed_hash != profile["identity"]["app_sha256"]:
            return {"status": GAME_IDENTITY_INVALID, "reason": "installed update content hash mismatch", "fingerprints": []}
        rows = []
        fingerprints = profile.get("fingerprints", [])
        # Y explicitly marks its live gates. X's older profile predates that
        # field, so every bounded X identity fingerprint is required instead.
        use_explicit_live_gates = any(item.get("live_gate") for item in fingerprints)
        for item in fingerprints:
            if use_explicit_live_gates and not item.get("live_gate"):
                continue
            actual = read(item["address"], item["size"])
            digest = hashlib.sha256(actual).hexdigest()
            rows.append({"address": hex(item["address"]), "size": item["size"],
                         "expected_sha256": item["sha256"], "actual_sha256": digest,
                         "match": digest == item["sha256"]})
        if not rows or not all(row["match"] for row in rows):
            return {"status": GAME_IDENTITY_INVALID, "reason": "stable main-code fingerprint mismatch", "fingerprints": rows}
        return {"status": GAME_IDENTITY_VERIFIED,
                "game": profile.get("game"), "profile": profile.get("id"),
                "reason": ("live "+str(profile.get("game"))+" 1.5 identity, installed update and stable main-code fingerprints match"),
                "fingerprints": rows}
    except Exception as exc:
        return {"status": GAME_IDENTITY_INVALID, "reason": f"identity read failure: {exc}", "fingerprints": []}


def observe_battle_module(read, log_text: str):
    """Classify only the dynamic DllBattle/DllField allocation at the known loader base."""
    try:
        battle = [_source_hash(BATTLE_FILE, point) for point in BATTLE_POINTS]
        field = [_source_hash(FIELD_FILE, point) for point in BATTLE_POINTS]
        actual = [read(point, 16) for point in BATTLE_POINTS]
    except Exception as exc:
        return {"status": MODULE_STATE_UNKNOWN, "reason": f"module observation read/source failure: {exc}", "points": [], "loader_events": []}
    events = _loader_events(log_text)
    relevant = [event for event in events if event["module"] in ("DllBattle", "DllField")]
    latest = relevant[-1] if relevant else None
    points = [{"guest": hex(point), "raw_offset": hex(point - CODE_BASE + 0x180),
               "actual": got.hex(), "battle_expected_sha256": expected_b, "field_expected_sha256": expected_f,
               "battle_match": _reference_matches(got, expected_b), "field_match": _reference_matches(got, expected_f)}
              for point, got, expected_b, expected_f in zip(BATTLE_POINTS, actual, battle, field)]
    at_expected_header = latest and latest.get("address") and int(latest["address"], 16) == HEADER
    if all(row["battle_match"] for row in points) and latest and latest["kind"] == "load" and latest["module"] == "DllBattle" and at_expected_header:
        return {"status": BATTLE_MODULE_VERIFIED, "reason": "live bytes match update DllBattle and loader's latest relevant event is its load", "points": points, "loader_events": relevant[-6:]}
    if all(row["field_match"] for row in points) and latest and latest["kind"] == "load" and latest["module"] == "DllField" and at_expected_header:
        return {"status": BATTLE_MODULE_UNLOADED_OR_REPLACED, "reason": "live bytes match DllField at the reused loader allocation after DllBattle unload", "points": points, "loader_events": relevant[-6:]}
    return {"status": MODULE_STATE_UNKNOWN, "reason": "live module bytes and loader sequence are insufficient or inconsistent", "points": points, "loader_events": relevant[-6:]}
