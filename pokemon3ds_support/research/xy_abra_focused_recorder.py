"""Focused read-only recorder for supervised X/Y battle outcome research.

Dynamic battle heap pointers are session objects. Every sample revalidates the
live DllBattle signatures, root, root-to-application link, and application
owner before any saved UI, ActionSelect, or text-object address is read.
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

WILD_SLOT = 0x081FF744
EXPECTED = {"species": 63, "pid": 3275581823, "ec": 1806269639}
MODULE_BASE = 0x00736D44
MODULE_SIZE = 0x00737784 + 16 - MODULE_BASE
MOD_A_OFFSET = 0
MOD_B_OFFSET = 0x00737784 - MODULE_BASE
TEXT_OBJECT_SIZE = 0x300
TEXT_BLOCK_STRIDE = 0x180
TEXT_NAME_LENGTH_OFFSET = 0x9E
TEXT_NAME_OFFSET = 0xD4
MAX_NAME_CHARACTERS = 32

PROMPTS = {
    "pokeball": "READY — THROW POKÉ BALL NOW",
    "faint": "READY — ATTACK ABRA NOW",
    "normal_attack": "READY — USE A NON-FAINTING ATTACK NOW",
    "repeat_attack": "READY — ATTACK 1, WAIT FOR THE MENU, THEN ATTACK 2",
    "switch": "READY — SWITCH TO BULBASAUR NOW",
    "capture": "READY — THROW POKÉ BALL FOR A CAPTURE TEST NOW",
    "breakout": "READY — THROW POKÉ BALL FOR A BREAKOUT TEST NOW",
}


def _u32(raw: bytes, offset: int = 0) -> int:
    if len(raw) < offset + 4:
        raise ValueError("short u32")
    return struct.unpack_from("<I", raw, offset)[0]


def _is_pointer(value: int) -> bool:
    return 0x08000000 <= value < 0x09000000 and value % 4 == 0


def _module_is_battle(raw: bytes) -> bool:
    return (
        len(raw) == MODULE_SIZE
        and raw[MOD_A_OFFSET:MOD_A_OFFSET + 16] == ActionSelectReader.BATTLE_SIGNATURE[1]
        and raw[MOD_B_OFFSET:MOD_B_OFFSET + 16] == ActionSelectReader.COMMAND_SIGNATURE[1]
    )


def decode_length_bounded_name(raw: bytes, block_offset: int = 0) -> dict:
    """Decode one substitution name using its length, never stale suffixes."""
    length_at = block_offset + TEXT_NAME_LENGTH_OFFSET
    name_at = block_offset + TEXT_NAME_OFFSET
    if length_at >= len(raw):
        return {"status": "UNKNOWN", "reason": "length_out_of_range"}
    length = raw[length_at]
    if length > MAX_NAME_CHARACTERS or name_at + (length * 2) > len(raw):
        return {"status": "UNKNOWN", "length": length, "reason": "invalid_length"}
    encoded = raw[name_at:name_at + (length * 2)]
    try:
        name = encoded.decode("utf-16le")
    except UnicodeDecodeError:
        return {"status": "UNKNOWN", "length": length, "reason": "invalid_utf16"}
    return {"status": "OK", "length": length, "name": name}


def _pointer_fields(raw: bytes) -> list[dict]:
    result = []
    for offset in range(0, len(raw) - 3, 4):
        value = _u32(raw, offset)
        if _is_pointer(value):
            result.append({"offset": offset, "address": value})
    return result


def _write_record(stream, address: int, raw: bytes):
    offset = stream.tell()
    stream.write(struct.pack("<II", address, len(raw)))
    stream.write(raw)
    return {
        "address": address,
        "size": len(raw),
        "stream_offset": offset,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "status": "OK",
    }


def _read_record(g, stream, records: list, name: str, address: int, size: int):
    try:
        raw = g.read(address, size)
        if len(raw) != size:
            raise ValueError(f"short read: {len(raw)} of {size}")
        records.append({"name": name, **_write_record(stream, address, raw)})
        return raw, None
    except (OSError, ValueError, TimeoutError) as exc:
        records.append({
            "name": name,
            "address": address,
            "size": size,
            "status": "ERROR",
            "error": str(exc),
        })
        return None, exc


def _party_identities(raw: bytes, stride: int, slots: int) -> list[dict]:
    result = []
    for index in range(slots):
        block = raw[index * stride:(index + 1) * stride]
        try:
            mon = decode(block[:232])
            result.append({"slot": index, "species": mon["species"],
                           "pid": mon["pid"], "ec": mon["ec"],
                           "status": "VALID_PK6"})
        except (ValueError, struct.error):
            result.append({"slot": index, "status": "EMPTY_OR_INVALID"})
    return result


def record(
    session: str | Path,
    mode: str,
    seconds: float = 90.0,
    require_saved_abra: bool = True,
    capture_party: bool = False,
):
    if mode not in PROMPTS:
        raise ValueError(f"mode must be one of: {', '.join(PROMPTS)}")
    identity = detect_live()
    if identity.get("profile") not in {"XY_X_1.5", "XY_Y_1.5"}:
        raise RuntimeError("live game must be verified Pokémon X/Y 1.5")
    profile = load_profile(identity["profile"])
    folder = Path(session)
    folder.mkdir(parents=True, exist_ok=False)
    started_utc, started_mono = time.time(), time.monotonic()
    count = errors = provenance_failures = 0
    party_evidence = []
    party_address = profile.get("party", {}).get("address")
    party_stride = profile.get("party", {}).get("stride", 484)
    party_slots = profile.get("party", {}).get("slots", 6)
    party_stream = (folder / "party_samples.bin").open("wb") if capture_party else None

    def snapshot_party(g, label):
        if not capture_party or party_stream is None or not party_address:
            return
        size = party_stride * party_slots
        first = g.read(party_address, size)
        second = g.read(party_address, size)
        entries = []
        for suffix, raw in (("1", first), ("2", second)):
            offset = _write_record(party_stream, party_address, raw)["stream_offset"]
            entries.append({"label": f"{label}_{suffix}", "address": party_address,
                            "size": len(raw), "stream_offset": offset,
                            "sha256": hashlib.sha256(raw).hexdigest(),
                            "identities": _party_identities(raw, party_stride, party_slots)})
        party_stream.flush()
        party_evidence.append({"label": label, "address": party_address,
                               "size": size, "stride": party_stride,
                               "slots": party_slots, "reads": entries,
                               "double_read_equal": first == second,
                               "profile_status": profile.get("party", {}).get("status")})

    try:
      with (
        WildGDBReadLock(timeout=.1),
        GDB() as g,
        (folder / "samples.bin").open("wb") as stream,
        (folder / "samples.jsonl").open("w") as index,
      ):
        selection = g.select()
        validate_executable(g, profile)
        slot = g.read(WILD_SLOT, 484)
        mon = decode(slot[:232])
        actual = {key: mon[key] for key in EXPECTED}
        if require_saved_abra and actual != EXPECTED:
            raise RuntimeError(f"restored encounter is not the saved Abra: {actual}")
        if not require_saved_abra and not actual["species"]:
            raise RuntimeError("slot 0 does not contain a verified opponent")
        snapshot_party(g, "party_before")
        cursor = ActionSelectReader(g.read, lambda address: g.read(address, 16)).sample()
        if cursor is UNKNOWN:
            raise RuntimeError("verified battle command menu is unavailable")

        print(PROMPTS[mode], flush=True)
        while time.monotonic() - started_mono < seconds:
            before = time.monotonic()
            records: list[dict] = []
            values: dict = {"battle_provenance_valid": False}

            module_raw, exc = _read_record(
                g, stream, records, "module_signatures", MODULE_BASE, MODULE_SIZE
            )
            errors += int(exc is not None)
            root_raw, exc = _read_record(
                g, stream, records, "battle_root", ActionSelectReader.ROOT, 4
            )
            errors += int(exc is not None)

            module_ok = module_raw is not None and _module_is_battle(module_raw)
            current_root = _u32(root_raw) if root_raw is not None else 0
            values.update(
                module_battle=module_ok,
                battle_root=current_root,
                initial_battle_root=cursor.root,
            )

            # Root/module identity is the provenance boundary. Never touch a
            # saved battle heap address after teardown or root replacement.
            root_matches = module_ok and current_root == cursor.root
            current_app = 0
            app_header = None
            if root_matches:
                app_link, exc = _read_record(
                    g, stream, records, "root_application_link", current_root + 0x14, 4
                )
                errors += int(exc is not None)
                current_app = _u32(app_link) if app_link is not None else 0
                values["current_application"] = current_app
                if current_app == cursor.application:
                    app_header, exc = _read_record(
                        g, stream, records, "application_header", current_app, 0x1B4
                    )
                    errors += int(exc is not None)

            app_valid = bool(
                app_header is not None
                and _u32(app_header) == ActionSelectReader.APP_VPTR
                and _u32(app_header, 0x0C) == current_root
                and _u32(app_header, 0x190) == cursor.ui_owner
            )
            text_object = _u32(app_header, 0x68) if app_valid else 0
            provenance_valid = app_valid
            text_object_valid = app_valid and _is_pointer(text_object)
            values.update(
                application_valid=app_valid,
                battle_text_object=text_object,
                battle_text_object_valid=text_object_valid,
                battle_provenance_valid=provenance_valid,
            )

            if provenance_valid:
                ui_header, exc = _read_record(
                    g, stream, records, "ui_owner_header", cursor.ui_owner, 0x90
                )
                errors += int(exc is not None)
                current_action = _u32(ui_header, 0x7C) if ui_header is not None else 0
                ui_valid = bool(
                    ui_header is not None
                    and _u32(ui_header) == current_app
                    and current_action == cursor.action_select
                    and _u32(ui_header, 0x88) == current_action
                )
                values.update(ui_owner_valid=ui_valid, current_action_select=current_action)
                if ui_header is not None:
                    values.update(ui_38=ui_header[0x38], ui_3c=ui_header[0x3C],
                                  ui_41=ui_header[0x41])

                dynamic_regions = [
                    ("opponent_slot", WILD_SLOT, 484),
                    ("application_candidates", current_app + 0x680, 0x60),
                ]
                if text_object_valid:
                    dynamic_regions.append(
                        ("battle_text_substitution", text_object, TEXT_OBJECT_SIZE)
                    )
                if ui_valid:
                    dynamic_regions.append(
                        ("action_select_object", cursor.action_select, 0x2A0)
                    )
                for name, address, size in dynamic_regions:
                    raw, exc = _read_record(g, stream, records, name, address, size)
                    errors += int(exc is not None)
                    if raw is None:
                        continue
                    if name == "opponent_slot":
                        values.update(
                            opponent_hp_candidate=struct.unpack_from("<H", raw, 0xF0)[0],
                            opponent_slot_f0_f7=raw[0xF0:0xF8].hex(),
                            opponent_ec=_u32(raw),
                        )
                    elif name == "application_candidates":
                        values.update(app_6a4=raw[0x24], app_6b8=raw[0x38])
                    elif name == "action_select_object":
                        action_valid = (
                            _u32(raw) == ActionSelectReader.ACTION_VPTR
                            and _u32(raw, 0x11C) == cursor.navigation_child
                        )
                        values["action_select_valid"] = action_valid
                        values["action_27c"] = struct.unpack_from("<H", raw, 0x27C)[0]
                        if action_valid:
                            nav, nav_exc = _read_record(
                                g, stream, records, "command_navigation",
                                cursor.navigation_child, 0x18,
                            )
                            errors += int(nav_exc is not None)
                            if nav is not None:
                                values.update(command_current=nav[0x14],
                                              command_previous=nav[0x15])
                    elif name == "battle_text_substitution":
                        values["battle_text_names"] = [
                            decode_length_bounded_name(raw, 0),
                            decode_length_bounded_name(raw, TEXT_BLOCK_STRIDE),
                        ]
                        values["battle_text_pointer_fields"] = _pointer_fields(raw)
            else:
                provenance_failures += 1
                values["dynamic_regions_skipped"] = True

            row = {
                "sequence": count,
                "utc": time.time(),
                "monotonic": time.monotonic(),
                "duration_seconds": time.monotonic() - before,
                "values": values,
                "records": records,
            }
            index.write(json.dumps(row, sort_keys=True) + "\n")
            index.flush()
            stream.flush()
            count += 1
        if capture_party:
            snapshot_party(g, "party_after_recording")
    finally:
        if party_stream is not None:
            party_stream.close()

    manifest = {
        "status": "READ_ONLY_ABRA_FOCUSED_CAPTURE_COMPLETE",
        "mode": mode,
        "started_at": started_utc,
        "ended_at": time.time(),
        "duration_seconds": time.monotonic() - started_mono,
        "samples": count,
        "read_errors": errors,
        "provenance_failures": provenance_failures,
        "identity": {key: identity.get(key) for key in ("game", "version", "profile", "title_id")},
        "opponent": actual,
        "required_saved_abra": require_saved_abra,
        "party_evidence": party_evidence,
        "initial_dynamic": {
            "battle_root": cursor.root,
            "application": cursor.application,
            "ui_owner": cursor.ui_owner,
            "action_select": cursor.action_select,
            "navigation_child": cursor.navigation_child,
        },
        "battle_text_parent": "current verified application + 0x68",
        "battle_text_layout": {
            "object_size": TEXT_OBJECT_SIZE,
            "block_stride": TEXT_BLOCK_STRIDE,
            "name_length_offset": TEXT_NAME_LENGTH_OFFSET,
            "name_utf16le_offset": TEXT_NAME_OFFSET,
        },
        "stream_format": "repeated little-endian <address:u32,size:u32,raw:size>; indexed by samples.jsonl",
        "safety": {"read_only_guest_ram": True, "gameplay_input_sent": False},
        "gdb": selection,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print("COMPLETE", flush=True)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True)
    parser.add_argument("--mode", required=True, choices=tuple(PROMPTS))
    parser.add_argument("--seconds", type=float, default=90.0)
    parser.add_argument("--allow-any-opponent", action="store_true")
    parser.add_argument("--capture-party", action="store_true")
    args = parser.parse_args()
    print(json.dumps(record(
        args.session,
        args.mode,
        args.seconds,
        require_saved_abra=not args.allow_any_opponent,
        capture_party=args.capture_party,
    ), indent=2, sort_keys=True))
