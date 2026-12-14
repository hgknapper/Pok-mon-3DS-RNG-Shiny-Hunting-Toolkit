"""Operator-stepped, read-only Pokémon Y 1.5 nickname-screen captures.

Each invocation records one labelled state. It never sends controller input,
advances dialogue, writes guest RAM, or scans unbounded memory. Dynamic
ActionSelect/application/UI pointers are resolved afresh for every stage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import time
from pathlib import Path

from pokemon3ds_support.action_cursor import ActionSelectReader, UNKNOWN
from pokemon3ds_support.detection import detect_live
from pokemon3ds_support.pokemon import decode
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.wild_gdb_lock import WildGDBReadLock
from pokemon3ds_support.wild_module_state import observe_battle_module

WILD_BASE, WILD_SIZE = 0x081FF744, 2420
PARTY_BASE, PARTY_SIZE = 0x08CE1CF8, 484 * 6
STAGES = (
    "BATTLE_MENU", "BALL_THROW", "CAPTURE_SUCCESS", "NICKNAME_PROMPT",
    "NICKNAME_PROMPT_YES", "NICKNAME_PROMPT_NO", "NICKNAME_ENTRY",
    "POKEDEX_NICKNAME_PROMPT", "POKEDEX_NICKNAME_YES", "POKEDEX_NICKNAME_NO",
    "POKEDEX_REGISTRATION", "OVERWORLD",
)
LOG = Path.home() / ".local/share/azahar-emu/log/azahar_log.txt"


def _valid_pointer(value: int) -> bool:
    return 0x08000000 <= value < 0x09000000 and value % 4 == 0


def _save(folder: Path, key: str, address: int, raw: bytes) -> dict:
    name = f"{key}_{address:08X}_{len(raw):X}.bin"
    (folder / name).write_bytes(raw)
    return {"key": key, "address": address, "size": len(raw), "file": name,
            "sha256": hashlib.sha256(raw).hexdigest()}


def _identities(raw: bytes, count: int, stride: int = 484) -> list[dict]:
    result = []
    for slot in range(count):
        try:
            p = decode(raw[slot * stride:slot * stride + 232])
        except (ValueError, struct.error):
            continue
        result.append({"slot": slot, "species": p["species"], "pid": p["pid"],
                       "ec": p["ec"], "checksum_valid": True})
    return result


def capture(session: str | Path, stage: str) -> dict:
    if stage not in STAGES:
        raise ValueError(f"stage must be one of {STAGES}")
    identity = detect_live()
    if identity.get("profile") != "XY_Y_1.5":
        raise RuntimeError("live game must be verified Pokémon Y 1.5")
    profile = load_profile(identity["profile"])
    root = Path(session); root.mkdir(parents=True, exist_ok=True)
    folder = root / f"{time.strftime('%Y%m%dT%H%M%S')}_{stage}"
    folder.mkdir(exist_ok=False)
    files = []
    with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
        selection = g.select()
        validate_executable(g, profile)
        wild = g.read(WILD_BASE, WILD_SIZE)
        party = g.read(PARTY_BASE, PARTY_SIZE)
        files += [_save(folder, "wild_resident_identity", WILD_BASE, wild),
                  _save(folder, "party_stored_identity", PARTY_BASE, party)]
        # Existing bounded field/dialogue context used by the starter route.
        # It is recorded here as a candidate only; no state is inferred from
        # the object type without stage comparison.
        context = g.read(0x08C67000, 0x200)
        files.append(_save(folder, "field_dialogue_context", 0x08C67000, context))
        event_pointer = struct.unpack_from("<I", context, 0x1C)[0]
        context_report = {"address": 0x08C67000, "size": 0x200,
                          "event_pointer": event_pointer,
                          "event_flag": struct.unpack_from("<I", context, 0x28)[0]}
        if _valid_pointer(event_pointer):
            event_head = g.read(event_pointer, 0x94)
            event_type = struct.unpack_from("<I", event_head, 0)[0]
            menu_pointer = struct.unpack_from("<I", event_head, 0x90)[0]
            context_report.update({"event_type": event_type, "menu_pointer": menu_pointer})
            if _valid_pointer(menu_pointer):
                menu = g.read(menu_pointer, 0xD0)
                files.append(_save(folder, "nickname_menu_candidate", menu_pointer, menu))
                context_report["menu_candidate"] = {
                    "address": menu_pointer,
                    "type": struct.unpack_from("<I", menu, 0)[0],
                    "cursor": struct.unpack_from("<I", menu, 0xBC)[0],
                    "count": struct.unpack_from("<I", menu, 0xC4)[0],
                }
        cursor = ActionSelectReader(g.read, lambda address: g.read(address, 16)).sample()
        cursor_report = "UNKNOWN" if cursor is UNKNOWN else {
            "current": cursor.index, "previous": cursor.previous,
            "root": cursor.root, "application": cursor.application,
            "ui_owner": cursor.ui_owner, "action_select": cursor.action_select,
            "navigation_child": cursor.navigation_child,
        }
        if cursor is not UNKNOWN:
            files += [_save(folder, "action_select", cursor.action_select, g.read(cursor.action_select, 0x180)),
                      _save(folder, "action_navigation", cursor.navigation_child, g.read(cursor.navigation_child, 0x80)),
                      _save(folder, "battle_application", cursor.application, g.read(cursor.application, 0x800)),
                      _save(folder, "ui_owner", cursor.ui_owner, g.read(cursor.ui_owner, 0x400))]
        root_raw = g.read(ActionSelectReader.ROOT, 4)
        root_pointer = struct.unpack("<I", root_raw)[0]
        root_record = _save(folder, "battle_root_pointer", ActionSelectReader.ROOT, root_raw)
        files.append(root_record)
        module = observe_battle_module(g.read, LOG.read_text(errors="replace") if LOG.exists() else "")
        report = {
            "status": "READ_ONLY_NICKNAME_STAGE_CAPTURE", "stage": stage,
            "captured_at": time.time(), "identity": {k: identity.get(k) for k in
            ("game", "version", "profile", "title_id")}, "gdb": selection,
            "resident_opponents": _identities(wild, 5),
            "stored_party": _identities(party, 6), "action_select": cursor_report,
            "field_dialogue_context": context_report,
            "battle_module": module, "root_pointer_valid": _valid_pointer(root_pointer),
            "files": files,
            "read_only": True, "gameplay_input_sent": False,
            "interpretation": "Observed bytes only; stage meaning is operator supplied.",
        }
    (folder / "capture.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    manifest_path = root / "session_manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text())
    except FileNotFoundError:
        manifest = {"version": 1, "captures": []}
    manifest["captures"].append({"stage": stage, "folder": folder.name,
                                  "captured_at": report["captured_at"]})
    manifest_path.with_suffix(".tmp").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    manifest_path.with_suffix(".tmp").replace(manifest_path)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True, type=Path)
    parser.add_argument("--stage", required=True, choices=STAGES)
    args = parser.parse_args()
    print(json.dumps(capture(args.session, args.stage), indent=2, sort_keys=True))
