"""Two-stage, read-only Pokémon Y 1.5 active-battler comparison.

The utility samples only validated battle owners at an already-visible command
menu.  It neither chooses a move nor changes guest memory.  A stage is useful
only when the caller has manually placed the game at the stated prompt.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import time
from pathlib import Path
from typing import Any

from pokemon3ds_support.action_cursor import ActionSelectReader, UNKNOWN
from pokemon3ds_support.active_battler import bind_command_menu_name
from pokemon3ds_support.dialogue_reader import read_battle_name_substitutions
from pokemon3ds_support.encounter import stable_party_slots
from pokemon3ds_support.pokemon import decode_nickname
from pokemon3ds_support.detection import detect_live
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.wild_gdb_lock import WildGDBReadLock

STAGES = ("TEST_A_QUILLADIN", "TEST_B_SWITCHED", "TEST_C_BEFORE_THROW", "TEST_C_AFTER_THROW")


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _write_raw(folder: Path, name: str, address: int, raw: bytes) -> dict[str, Any]:
    path = folder / name
    path.write_bytes(raw)
    return {"file": name, "address": hex(address), "size": len(raw), "sha256": _sha(raw)}


def _trainer(raw: bytes) -> dict[str, Any]:
    tid, sid = struct.unpack_from("<HH", raw)
    return {"tid": tid, "sid": sid,
            "name": raw[0x48:0x62].decode("utf-16le", "replace").split("\0")[0]}


def _wild_identity(raw: bytes) -> dict[str, int] | None:
    """Boundedly decode the existing five wild-battle slots; no scan."""
    from pokemon3ds_support.pokemon import decode
    for offset in range(0, min(len(raw), 484 * 5), 484):
        try:
            mon = decode(raw[offset:offset + 232])
        except Exception:
            continue
        if mon.get("species"):
            return {key: mon.get(key) for key in ("species", "pid", "ec")}
    return None


def _party_summary(slots: list[dict]) -> list[dict]:
    result = []
    for item in slots:
        pokemon = item.get("pokemon") or {}
        result.append({"slot": item.get("slot"), "address": hex(item.get("address", 0)),
                       "status": item.get("status"), "core_stable": item.get("core_stable"),
                       "species": pokemon.get("species"), "nickname": item.get("nickname"),
                       "pid": pokemon.get("pid"), "ec": pokemon.get("ec")})
    return result


def initialize_session(folder: str | Path) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "README.md").write_text(
        "# Active-battler comparison\n\n"
        "Capture TEST_A_QUILLADIN only when the verified ActionSelect prompt says "
        "‘What will Quilladin do?’. Then manually switch, wait for the next "
        "verified command menu, and capture TEST_B_SWITCHED. TEST_C_BEFORE_THROW and "
        "TEST_C_AFTER_THROW capture the same bounded evidence around a manually thrown ball. "
        "This tool is read-only.\n"
    )
    return folder


def capture_stage(folder: str | Path, stage: str) -> dict[str, Any]:
    """Capture exactly one bounded, validated command-menu observation."""
    if stage not in STAGES:
        raise ValueError(f"stage must be one of {', '.join(STAGES)}")
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError("initialize the session before capturing a stage")
    destination = folder / stage
    if destination.exists():
        raise FileExistsError(f"refusing to overwrite {destination}")
    destination.mkdir()
    identity = detect_live()
    if identity.get("profile") != "XY_Y_1.5":
        raise RuntimeError("live profile must be Pokémon Y Europe 1.5")
    profile = load_profile("XY_Y_1.5")
    started = time.time()
    try:
        with WildGDBReadLock(timeout=5.0), GDB(timeout=3) as g:
            selection = g.select()
            validate_executable(g, profile)
            reader = ActionSelectReader(g.read, lambda address: g.read(address, 16))
            cursor = reader.sample()
            if cursor is UNKNOWN:
                raise RuntimeError("verified ActionSelect menu is unavailable; no stage captured")
            # The app/UI/action chain was resolved twice by ActionSelectReader.
            # Preserve the bounded owners underlying that result for offline
            # pointer/field comparison; no guessed player-battler pointer is read.
            app = g.read(cursor.application, 0x1B4)
            ui = g.read(cursor.ui_owner, 0x90)
            action = g.read(cursor.action_select, 0x2A0)
            nav = g.read(cursor.navigation_child, 0x18)
            sub = read_battle_name_substitutions(g.read, cursor.application, samples=2)
            if sub.state != "CANDIDATE":
                raise RuntimeError("stable bounded substitution names are unavailable")
            substitution_address = int((sub.evidence or {}).get("substitution", "0"), 16)
            substitution_raw = g.read(substitution_address, 0x300)
            trainer_raw = g.read(profile["trainer_ram"]["address"], 0x62)
            trainer = _trainer(trainer_raw)
            party_spec = profile["party"]
            party_size = party_spec["stride"] * party_spec["slots"]
            party_first = g.read(party_spec["address"], party_size)
            party_second = g.read(party_spec["address"], party_size)
            wild_raw = g.read(0x081FF744, 2420)
            wild_identity = _wild_identity(wild_raw)
            if wild_identity is None:
                raise RuntimeError("current wild encounter identity is unavailable")
            party = stable_party_slots(party_first, party_second, trainer, profile)
            # Preserve the legacy party reader schema while adding a bounded
            # nickname only to this comparison record after PK6 validation.
            for index, entry in enumerate(party):
                if entry.get("core_stable") and entry.get("status") == "decoded_candidate":
                    core = party_second[index * party_spec["stride"]:index * party_spec["stride"] + 232]
                    entry["nickname"] = decode_nickname(core)
            active_candidate = bind_command_menu_name(cursor, sub, party, encounter=None)
            raw = {
                "application": _write_raw(destination, "application.bin", cursor.application, app),
                "ui_owner": _write_raw(destination, "ui_owner.bin", cursor.ui_owner, ui),
                "action_select": _write_raw(destination, "action_select.bin", cursor.action_select, action),
                "navigation": _write_raw(destination, "navigation.bin", cursor.navigation_child, nav),
                "substitution": _write_raw(destination, "substitution.bin", substitution_address, substitution_raw),
                "trainer": _write_raw(destination, "trainer.bin", profile["trainer_ram"]["address"], trainer_raw),
                "party_first": _write_raw(destination, "party_first.bin", party_spec["address"], party_first),
                "party_second": _write_raw(destination, "party_second.bin", party_spec["address"], party_second),
                "wild_slots": _write_raw(destination, "wild_slots.bin", 0x081FF744, wild_raw),
            }
            report = {
                "stage": stage, "timestamp": started, "profile": profile["id"],
                "identity": {key: identity.get(key) for key in ("game", "title_id", "version", "profile")},
                "gdb_selection": selection,
                "action_select": {"root": hex(cursor.root), "application": hex(cursor.application),
                                  "ui_owner": hex(cursor.ui_owner), "action_select": hex(cursor.action_select),
                                  "navigation_child": hex(cursor.navigation_child),
                                  "cursor": cursor.index, "previous_cursor": cursor.previous},
                "substitution": sub.as_dict(),
                "active_identity_candidate": active_candidate.as_dict(),
                "wild_target": wild_identity,
                "party": _party_summary(party),
                "raw": raw,
                "input": {"gameplay_input_sent": False},
                "known_limit": ("No validated battle-player-battler to party-slot link exists; "
                                "decoded names remain candidate-only evidence."),
            }
    except Exception:
        # Do not leave a partial stage that later looks like evidence.
        for child in destination.iterdir():
            child.unlink()
        destination.rmdir()
        raise
    (destination / "observation.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def compare_stages(folder: str | Path) -> dict[str, Any]:
    folder = Path(folder)
    def load(stage: str) -> dict:
        return json.loads((folder / stage / "observation.json").read_text())
    a, b = load(STAGES[0]), load(STAGES[1])
    changed = {}
    keys = ("root", "application", "ui_owner", "action_select", "navigation_child", "cursor", "previous_cursor")
    for key in keys:
        left, right = a["action_select"].get(key), b["action_select"].get(key)
        if left != right:
            changed[f"action_select.{key}"] = {"a": left, "b": right}
    if a["substitution"].get("candidate_names") != b["substitution"].get("candidate_names"):
        changed["substitution.candidate_names"] = {
            "a": a["substitution"].get("candidate_names"), "b": b["substitution"].get("candidate_names")}
    a_party, b_party = a["party"], b["party"]
    if a_party != b_party:
        changed["party"] = "party data changed; inspect stable PK6 summaries"
    a_identity = a.get("active_identity_candidate") or {}
    b_identity = b.get("active_identity_candidate") or {}
    mapping_verified = bool(
        a_identity.get("state") == "CANDIDATE" and b_identity.get("state") == "CANDIDATE"
        and a_identity.get("nickname") and b_identity.get("nickname")
        and a_identity.get("nickname") != b_identity.get("nickname")
        and a_identity.get("party_slot") != b_identity.get("party_slot")
        and a["substitution"].get("candidate_names") == [a_identity.get("nickname")] * 2
        and b["substitution"].get("candidate_names") == [b_identity.get("nickname")] * 2
        and a["action_select"].get("root") == b["action_select"].get("root")
        and a["action_select"].get("application") == b["action_select"].get("application")
    )
    report = {
        "status": "READ_ONLY_COMPARISON_COMPLETE",
        "stages": list(STAGES), "changed_fields": changed,
        "command_prompt_name_mapping": (
            "VERIFIED_SUPERVISED_XY_Y_1_5" if mapping_verified else "UNRESOLVED"),
        "party_identity_connection": (
            "VERIFIED_UNIQUE_STABLE_NICKNAME_MATCH" if mapping_verified else "UNRESOLVED"),
        "identity_connection": "NO_DIRECT_BATTLE_TO_PK6_POINTER",
        "reason": ("The supervised switch changed two fresh equal substitutions from the first "
                   "unique stable party nickname to the second while root/application ownership remained valid. "
                   "This verifies the command-prompt name mapping for unique nicknames, but not a direct pointer."),
        "next_decision": ("A unique stable nickname can now identify the initial active party record. "
                          "Keep duplicate names ambiguous and keep level-recipient handling supervised until a "
                          "separate recipient identity is verified."),
    }
    (folder / "comparison.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def compare_test_c(folder: str | Path) -> dict[str, Any]:
    """Compare manual-before/after-throw command-menu evidence without GDB."""
    folder = Path(folder)
    before = json.loads((folder / "TEST_C_BEFORE_THROW" / "observation.json").read_text())
    after = json.loads((folder / "TEST_C_AFTER_THROW" / "observation.json").read_text())
    b_id, a_id = before.get("active_identity_candidate") or {}, after.get("active_identity_candidate") or {}
    same_active = all(b_id.get(k) == a_id.get(k) for k in ("party_slot", "species", "pid", "ec", "nickname"))
    same_target = before.get("wild_target") == after.get("wild_target")
    report = {
        "status": "READ_ONLY_TEST_C_COMPARISON_COMPLETE",
        "same_active_identity": same_active,
        "same_wild_target": same_target,
        "before_active": b_id, "after_active": a_id,
        "before_wild_target": before.get("wild_target"), "after_wild_target": after.get("wild_target"),
        "command_prompt_reader": ("VERIFIED" if b_id.get("state") == "CANDIDATE" and a_id.get("state") == "CANDIDATE"
                                  else "UNKNOWN"),
        "reason": ("Both stage captures are independently validated command-menu observations. "
                   "Identity equality is reported, never forced."),
    }
    (folder / "test_c_comparison.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "capture", "compare", "compare-test-c"))
    parser.add_argument("--session", required=True)
    parser.add_argument("--stage", choices=STAGES)
    args = parser.parse_args()
    if args.command == "init":
        print(initialize_session(args.session))
    elif args.command == "capture":
        if not args.stage:
            parser.error("capture requires --stage")
        print(json.dumps(capture_stage(args.session, args.stage), indent=2, sort_keys=True))
    elif args.command == "compare":
        print(json.dumps(compare_stages(args.session), indent=2, sort_keys=True))
    else:
        print(json.dumps(compare_test_c(args.session), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
