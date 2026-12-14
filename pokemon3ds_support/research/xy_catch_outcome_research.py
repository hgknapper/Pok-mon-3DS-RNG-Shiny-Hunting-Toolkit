"""Read-only, labelled X/Y battle-outcome RAM research.

The operator advances the battle manually and invokes one capture per label.
This tool never sends input or writes guest RAM. Candidate offsets remain
unverified until reversible, encounter-bound evidence is reviewed.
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
MOVE_IDS = {18: "WHIRLWIND", 46: "ROAR", 100: "TELEPORT",
            509: "CIRCLE_THROW", 525: "DRAGON_TAIL"}
LABELS = (
    "A_COMMAND_READY_BEFORE_BALL", "B_BALL_THROWN", "C_BREAKOUT_MESSAGE",
    "D_OPPONENT_ACTION_START", "E_OPPONENT_ACTION_RESOLVED",
    "F_NEW_COMMAND_MENU", "G_FIELD_AFTER_LOSS", "H_CAPTURE_CONFIRMED",
    "I_OPPONENT_FAINT", "J_PLAYER_ACTIVE_FAINT", "K_PARTY_WHITEOUT",
    "ABRA_01_COMMAND_MENU", "ABRA_02_TELEPORT_MESSAGE",
    "ABRA_03_FLEE_MESSAGE", "ABRA_04_ESCAPE_ANIMATION",
    "ABRA_05_FIELD_RETURN", "CONTROL_01_NORMAL_MOVE_MESSAGE",
    "CONTROL_02_OTHER_BATTLE_MESSAGE",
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
            pokemon = decode(raw[slot * stride:slot * stride + 232])
        except (ValueError, struct.error):
            continue
        result.append({"slot": slot, "species": pokemon["species"],
                       "pid": pokemon["pid"], "ec": pokemon["ec"],
                       "checksum_valid": True})
    return result


def capture(session: str | Path, label: str) -> dict:
    if label not in LABELS:
        raise ValueError("invalid outcome-research label")
    identity = detect_live()
    if identity.get("profile") not in {"XY_X_1.5", "XY_Y_1.5"}:
        raise RuntimeError("live game must be verified Pokémon X/Y 1.5")
    profile = load_profile(identity["profile"])
    root = Path(session); root.mkdir(parents=True, exist_ok=True)
    folder = root / f"{time.strftime('%Y%m%dT%H%M%S')}_{label}"
    folder.mkdir(exist_ok=False)
    files, tree, read_failures = [], {}, []
    with WildGDBReadLock(timeout=.1), GDB() as g:
        selection = g.select(); validate_executable(g, profile)
        wild = g.read(WILD_BASE, WILD_SIZE)
        party = g.read(PARTY_BASE, PARTY_SIZE)
        files.append(_save(folder, "wild_resident_identity", WILD_BASE, wild))
        files.append(_save(folder, "party_stored_identity", PARTY_BASE, party))
        cursor = ActionSelectReader(g.read, lambda address: g.read(address, 16)).sample()
        cursor_report = "UNKNOWN" if cursor is UNKNOWN else {
            "current": cursor.index, "previous": cursor.previous,
            "root": cursor.root, "application": cursor.application,
            "ui_owner": cursor.ui_owner, "action_select": cursor.action_select,
            "navigation_child": cursor.navigation_child,
        }
        if cursor is not UNKNOWN:
            for key, address, size in (
                    ("action_select", cursor.action_select, 0x180),
                    ("action_navigation", cursor.navigation_child, 0x80)):
                try:
                    files.append(_save(folder, key, address, g.read(address, size)))
                except (OSError, ValueError, TimeoutError) as exc:
                    read_failures.append({"key": key, "address": address,
                                          "size": size, "error": str(exc)})
        log_text = LOG.read_text(errors="replace") if LOG.exists() else ""
        battle_module = observe_battle_module(g.read, log_text)
        root_pointer = struct.unpack("<I", g.read(ActionSelectReader.ROOT, 4))[0]
        if _valid_pointer(root_pointer):
            tree["root"] = root_pointer
            application = struct.unpack("<I", g.read(root_pointer + 0x14, 4))[0]
            if _valid_pointer(application):
                tree["application"] = application
                app = g.read(application, 0x800)
                files.append(_save(folder, "battle_application", application, app))
                ui_owner = struct.unpack_from("<I", app, 0x190)[0]
                if _valid_pointer(ui_owner):
                    tree["ui_owner"] = ui_owner
                    ui = g.read(ui_owner, 0x400)
                    files.append(_save(folder, "ui_owner", ui_owner, ui))
                # Bounded one-hop candidates from the verified battle
                # application. They are candidates, not current-Pokémon/HP
                # ownership proof. The identical keys across labels make
                # reversible state diffs deterministic.
                seen = {root_pointer, application, ui_owner}
                candidates = []
                for offset in range(0, len(app) - 3, 4):
                    pointer = struct.unpack_from("<I", app, offset)[0]
                    if _valid_pointer(pointer) and pointer not in seen:
                        seen.add(pointer); candidates.append((offset, pointer))
                for index, (offset, pointer) in enumerate(candidates[:32]):
                    try:
                        raw = g.read(pointer, 0x300)
                    except (OSError, ValueError, TimeoutError):
                        read_failures.append({"key": f"app_pointer_{index:02d}",
                                              "address": pointer, "size": 0x300,
                                              "error": "read failed"})
                        continue
                    key = f"app_pointer_{index:02d}"
                    tree.setdefault("application_pointer_candidates", []).append(
                        {"key": key, "application_offset": offset, "address": pointer})
                    files.append(_save(folder, key, pointer, raw))
                if _valid_pointer(ui_owner):
                    ui_candidates = []
                    for offset in range(0, len(ui) - 3, 4):
                        pointer = struct.unpack_from("<I", ui, offset)[0]
                        if _valid_pointer(pointer) and pointer not in seen:
                            seen.add(pointer); ui_candidates.append((offset, pointer))
                    for index, (offset, pointer) in enumerate(ui_candidates[:32]):
                        key = f"ui_pointer_{index:02d}"
                        try:
                            raw = g.read(pointer, 0x300)
                        except (OSError, ValueError, TimeoutError) as exc:
                            read_failures.append({"key": key, "address": pointer,
                                                  "size": 0x300, "error": str(exc)})
                            continue
                        tree.setdefault("ui_pointer_candidates", []).append(
                            {"key": key, "ui_offset": offset, "address": pointer})
                        files.append(_save(folder, key, pointer, raw))
    report = {"status": "READ_ONLY_OUTCOME_CANDIDATE_CAPTURE", "label": label,
              "captured_at": time.time(), "identity": {k: identity.get(k) for k in
              ("game", "version", "profile", "title_id")}, "gdb": selection,
              "resident_opponents": _identities(wild, 5),
              "stored_party": _identities(party, 6), "action_select": cursor_report,
              "battle_module": battle_module,
              "dynamic_tree": tree, "files": files, "read_failures": read_failures,
              "known_move_ids": MOVE_IDS,
              "unresolved": ["executed move/side/result", "live opponent HP",
                             "live party HP/whiteout", "positive capture result"],
              "safety": {"read_only_guest_ram": True, "gameplay_input_sent": False,
                         "screenshots": False}}
    (folder / "capture.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    manifest_path = root / "session_manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text())
    except FileNotFoundError:
        manifest = {"version": 1, "captures": []}
    manifest["captures"].append({"label": label, "folder": folder.name,
                                 "captured_at": report["captured_at"]})
    temporary = manifest_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    temporary.replace(manifest_path)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True)
    parser.add_argument("--label", required=True, choices=LABELS)
    args = parser.parse_args()
    print(json.dumps(capture(args.session, args.label), indent=2, sort_keys=True))
