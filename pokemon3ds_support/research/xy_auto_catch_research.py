"""Bounded read-only X/Y Items-pocket and post-BAG UI capture.

This tool never sends controller input and never writes guest memory.  The
operator performs each reversible menu action, then runs one labelled capture.
Candidate fields remain research evidence until reversible three-ball evidence
is reviewed; they are not consumed by the automatic-catch backend.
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
from pokemon3ds_support.encounter_catching import (
    XY_ITEMS_BASE, XY_ITEMS_LENGTH, parse_xy_items_pocket,
)
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.wild_gdb_lock import WildGDBReadLock

LABELS = (
    "A_COMMAND_BAG_HIGHLIGHTED", "B_BAG_OPEN", "C_BALL_A",
    "D_BALL_B", "E_BALL_A_RETURN", "F_BALL_C", "G_OTHER_POCKET",
)


def _pointer(value: int) -> bool:
    return 0x08000000 <= value < 0x09000000 and value % 4 == 0


def _sha_write(root: Path, name: str, data: bytes) -> dict:
    path = root / name
    path.write_bytes(data)
    return {"file": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def _read_pointer(g, address: int) -> int | None:
    value = struct.unpack("<I", g.read(address, 4))[0]
    return value if _pointer(value) else None


def capture(session: str | Path, label: str) -> dict:
    if label not in LABELS:
        raise ValueError("label must be one of: " + ", ".join(LABELS))
    root = Path(session)
    root.mkdir(parents=True, exist_ok=True)
    identity = detect_live()
    if identity.get("profile") not in {"XY_X_1.5", "XY_Y_1.5"}:
        raise RuntimeError("live game must be verified Pokémon X/Y 1.5")
    profile = load_profile(identity["profile"])
    stamp = time.strftime("%Y%m%dT%H%M%S")
    folder = root / f"{stamp}_{label}"
    folder.mkdir(exist_ok=False)
    with WildGDBReadLock(timeout=.1), GDB() as g:
        selection = g.select()
        validate_executable(g, profile)
        raw_items = g.read(XY_ITEMS_BASE, XY_ITEMS_LENGTH)
        inventory = parse_xy_items_pocket(raw_items)
        files = {"items": _sha_write(folder, "xy_items_08C67564_640.bin", raw_items)}
        fingerprint = lambda address: g.read(address, 16)
        cursor = ActionSelectReader(g.read, fingerprint).sample()
        cursor_report = "UNKNOWN" if cursor is UNKNOWN else {
            "current": cursor.index, "previous": cursor.previous,
            "root": cursor.root, "application": cursor.application,
            "ui_owner": cursor.ui_owner, "action_select": cursor.action_select,
            "navigation_child": cursor.navigation_child,
        }
        # Preserve small structures rooted at the already-verified live battle
        # tree. Post-BAG candidates are discovered by reversible diffs, never
        # promoted merely because a pointer or byte changed once.
        dynamic = {}
        battle_root = _read_pointer(g, ActionSelectReader.ROOT)
        if battle_root is not None:
            application = _read_pointer(g, battle_root + 0x14)
            dynamic["battle_root"] = battle_root
            if application is not None:
                ui_owner = _read_pointer(g, application + 0x190)
                dynamic["application"] = application
                files["application"] = _sha_write(folder, "application.bin", g.read(application, 0x240))
                if ui_owner is not None:
                    dynamic["ui_owner"] = ui_owner
                    ui_data = g.read(ui_owner, 0x300)
                    files["ui_owner"] = _sha_write(folder, "ui_owner.bin", ui_data)
                    candidates = []
                    for offset in range(0, len(ui_data) - 3, 4):
                        value = struct.unpack_from("<I", ui_data, offset)[0]
                        if _pointer(value) and value not in {application, ui_owner}:
                            candidates.append((offset, value))
                    for number, (offset, address) in enumerate(candidates[:24]):
                        try:
                            data = g.read(address, 0x180)
                        except (OSError, ValueError, TimeoutError):
                            continue
                        key = f"ui_pointer_{number:02d}"
                        dynamic.setdefault("ui_pointer_candidates", []).append(
                            {"ui_offset": offset, "address": address, "key": key})
                        files[key] = _sha_write(folder, f"{key}_{address:08X}.bin", data)
    report = {
        "status": "READ_ONLY_CANDIDATE_CAPTURE", "label": label,
        "captured_at": time.time(), "identity": {k: identity.get(k) for k in
        ("game", "version", "profile", "title_id")}, "gdb": selection,
        "items_layout": {"base": XY_ITEMS_BASE, "length": XY_ITEMS_LENGTH,
                         "validation": "SUPPLIED_CANDIDATE_NOT_YET_VISUALLY_CONFIRMED"},
        "supported_ball_records": list(inventory), "action_select": cursor_report,
        "dynamic_tree": dynamic, "files": files,
        "safety": {"read_only_guest_ram": True, "gameplay_input_sent": False,
                   "screenshots": False},
    }
    (folder / "capture.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True,
                        help="existing/new dedicated research session directory")
    parser.add_argument("--label", required=True, choices=LABELS)
    args = parser.parse_args()
    print(json.dumps(capture(args.session, args.label), indent=2, sort_keys=True))
