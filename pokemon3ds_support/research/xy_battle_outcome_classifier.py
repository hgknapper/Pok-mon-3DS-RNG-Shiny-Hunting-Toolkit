"""Conservative, offline classifier for recorded X/Y battle outcomes.

This module only consumes existing focused recorder sessions. It never connects
to GDB and never treats Field teardown alone as proof of capture or flee.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
from collections import Counter
from pathlib import Path

from pokemon3ds_support.wild_species import species_name

OUTCOMES = ("CAUGHT", "BROKE_FREE", "FAINTED", "FLED", "BATTLE_ACTIVE", "UNKNOWN")
KNOWN_EXPECTED = {
    "xy_abra_message_rolling_20261001T0851": "FLED",
    "xy_abra_pokeball_focused_20261001T0910": "FLED",
    "xy_abra_faint_focused_20261001T0920": "FAINTED",
    "xy_normal_attack_focused_20261001T0938": "FLED",
    "xy_switch_bulbasaur_teleport_focused_20261001T0952": "FLED",
    "xy_capture_any_focused_20261001T1005": "CAUGHT",
    "xy_repeat_attack_focused_20261001T1018": "BATTLE_ACTIVE",
    "xy_repeat_verification_switch_20261001T1032": "FLED",
    "xy_repeat_verification_pokeball_20261001T1035": "FLED",
    "xy_repeat_verification_faint_20261001T1038": "FAINTED",
}
MODULE_A_BATTLE = "70402de908d04de2b010d1e10040a0e1"
MODULE_B_BATTLE = "f8402de90040a0e1d45084e20d0091e8"


def _provenance(row):
    """Use the new gate, or derive a conservative legacy gate from signatures."""
    values = row.get("values", {})
    if "battle_provenance_valid" in values:
        return bool(values["battle_provenance_valid"])
    return (values.get("module_a") == MODULE_A_BATTLE
            and values.get("module_b") == MODULE_B_BATTLE
            and values.get("battle_root", 0) not in (0, None))


def _raw(stream, record):
    stream.seek(record["stream_offset"])
    header = stream.read(8)
    if len(header) != 8:
        raise ValueError("short raw-record header")
    address, size = struct.unpack("<II", header)
    data = stream.read(size)
    if address != record["address"] or size != record["size"] or len(data) != size:
        raise ValueError("raw-record address/size mismatch")
    if hashlib.sha256(data).hexdigest() != record["sha256"]:
        raise ValueError("raw-record SHA-256 mismatch")
    return data


def _transition_events(rows, key):
    events = []
    previous = object()
    for row in rows:
        if not _provenance(row):
            continue
        value = row.get("values", {}).get(key, "MISSING")
        if value != previous:
            events.append({"sequence": row["sequence"], "monotonic": row["monotonic"],
                           "value": value})
            previous = value
    return events


def _name_values(row):
    result = []
    for item in row.get("values", {}).get("battle_text_names", []):
        if item.get("status") == "OK":
            result.append(item.get("name", ""))
    return result


def _validate_rows(folder, manifest):
    rows = []
    errors = []
    stream_path = folder / "samples.bin"
    with stream_path.open("rb") as stream:
        for line_number, line in enumerate((folder / "samples.jsonl").read_text().splitlines(), 1):
            row = json.loads(line)
            for record in row.get("records", []):
                if record.get("status") != "OK":
                    continue
                try:
                    _raw(stream, record)
                except (OSError, ValueError) as exc:
                    errors.append({"line": line_number, "error": str(exc),
                                   "address": record.get("address")})
            rows.append(row)
    return rows, errors


def _identity_at(row, folder, stream):
    """Return the resident slot's raw identity fields when decodable."""
    for record in row.get("records", []):
        if record.get("name") != "opponent_slot" or record.get("status") != "OK":
            continue
        try:
            raw = _raw(stream, record)
            # PID/EC are the first two stable decoded words in the recorder's
            # validated PK6 representation; the manifest identity remains the
            # authoritative encounter binding for this offline report.
            return {"raw_sha256": hashlib.sha256(raw[:232]).hexdigest()}
        except (OSError, ValueError):
            return None
    return None


def classify_session(folder: str | Path, expected: str | None = None) -> dict:
    folder = Path(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    stream_hash = hashlib.sha256((folder / "samples.bin").read_bytes()).hexdigest()
    rows, integrity_errors = _validate_rows(folder, manifest)
    valid = [r for r in rows if _provenance(r)]
    values = [r.get("values", {}) for r in valid]
    module_events = _transition_events(rows, "module_battle")
    ui41 = _transition_events(rows, "ui_41")
    app6a4 = _transition_events(rows, "app_6a4")
    app6b8 = _transition_events(rows, "app_6b8")
    text_events = []
    last_text = object()
    for row in valid:
        names = _name_values(row)
        if names != last_text:
            text_events.append({"sequence": row["sequence"], "monotonic": row["monotonic"],
                                "names": names})
            last_text = names

    # A command-menu return is only actionable when the menu was absent in the
    # preceding valid sample and the chain was revalidated; a retained cursor
    # byte is never enough.
    menu_returns = []
    previous_menu = None
    previous_valid = None
    for row in valid:
        current = row.get("values", {}).get("command_current", "MISSING")
        if previous_valid is not None and previous_menu == "MISSING" and current != "MISSING":
            menu_returns.append({"sequence": row["sequence"], "monotonic": row["monotonic"],
                                 "command": current})
        previous_menu, previous_valid = current, row

    field_transition = None
    seen_battle = False
    for row in rows:
        values_row = row.get("values", {})
        if _provenance(row):
            seen_battle = True
        elif seen_battle:
            field_transition = {"sequence": row["sequence"], "monotonic": row["monotonic"],
                                "reason": "battle provenance ended"}
            break

    ball_attempts = [event for event in ui41 if event["value"] == 4]
    faint_marker = any(event["value"] == 10 for event in ui41) or any(
        event["value"] == 10 for event in app6a4
    )
    target_name = ""
    identity = manifest.get("opponent", {})
    try:
        target_name = species_name(identity.get("species"))
    except Exception:
        target_name = ""
    target_name = target_name or ""
    target_text_seen = any(target_name and target_name in name for event in text_events
                           for name in event["names"])
    flee_candidate = bool(field_transition and not faint_marker and
                          any(event["value"] == 11 for event in ui41) and target_text_seen)

    # Determine whether the final ball attempt was followed by a validated
    # menu. A menu after an earlier attempt is not enough to call the whole
    # session caught; the final attempt still needs capture proof.
    last_ball = ball_attempts[-1] if ball_attempts else None
    menu_after_last_ball = bool(last_ball and any(
        event["sequence"] > last_ball["sequence"] for event in menu_returns
    ))
    if integrity_errors:
        prediction, reason = "UNKNOWN", "raw evidence integrity failure"
    elif faint_marker and field_transition:
        prediction, reason = "FAINTED", "validated faint marker followed by Field transition"
    elif last_ball and menu_after_last_ball:
        prediction, reason = "BROKE_FREE", "same-battle validated command-menu return after final ball attempt"
    elif last_ball and field_transition:
        prediction, reason = "UNKNOWN", "Field followed ball attempt but no positive capture PID/EC evidence"
    elif field_transition and flee_candidate:
        prediction, reason = "FLED", "ordered phase-11/text-target candidate followed by Field transition"
    elif valid and not field_transition:
        prediction, reason = "BATTLE_ACTIVE", "battle provenance remains valid and no terminal transition is recorded"
    else:
        prediction, reason = "UNKNOWN", "insufficient or contradictory outcome evidence"

    return {
        "session": folder.name,
        "source": str(folder),
        "stream_sha256": stream_hash,
        "samples": len(rows),
        "valid_battle_samples": len(valid),
        "integrity_errors": integrity_errors,
        "expected": expected,
        "predicted": prediction,
        "correct": expected == prediction if expected else None,
        "reason": reason,
        "evidence": {
            "module_events": module_events,
            "ui_41": ui41,
            "app_6a4": app6a4,
            "app_6b8": app6b8,
            "text_events": text_events,
            "menu_returns": menu_returns,
            "field_transition": field_transition,
            "ball_attempts": ball_attempts,
            "faint_marker": faint_marker,
            "flee_candidate": flee_candidate,
            "target_name": target_name,
        },
        "limitations": [
            "No production message ID is verified",
            "No live opponent HP field is verified",
            "Positive capture requires party/PC PID/EC evidence not present in these focused streams",
        ],
    }


def discover_sessions(root: str | Path) -> list[Path]:
    root = Path(root)
    return sorted(path for path in root.glob("xy_*/")
                  if (path / "manifest.json").exists()
                  and (path / "samples.jsonl").exists()
                  and (path / "samples.bin").exists())


def classify_many(sessions: list[str | Path]) -> dict:
    unique = {}
    for path in sessions:
        folder = Path(path)
        manifest = json.loads((folder / "manifest.json").read_text())
        digest = hashlib.sha256((folder / "samples.bin").read_bytes()).hexdigest()
        if digest not in unique:
            unique[digest] = folder
    reports = []
    for folder in unique.values():
        reports.append(classify_session(folder, KNOWN_EXPECTED.get(folder.name)))
    matrix = {actual: Counter() for actual in OUTCOMES}
    for report in reports:
        if report["expected"] in matrix:
            matrix[report["expected"]][report["predicted"]] += 1
    matrix = {actual: dict(predicted) for actual, predicted in matrix.items()}
    return {
        "status": "OFFLINE_BATTLE_OUTCOME_CLASSIFICATION",
        "unique_sessions": len(reports),
        "deduplication": {digest: str(path) for digest, path in unique.items()},
        "reports": reports,
        "confusion_matrix": matrix,
        "coverage": {
            "correct": sum(r["correct"] is True for r in reports),
            "incorrect": sum(r["correct"] is False for r in reports),
            "unknown_predictions": sum(r["predicted"] == "UNKNOWN" for r in reports),
            "unlabelled": sum(r["expected"] is None for r in reports),
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = classify_many(discover_sessions(args.root))
    encoded = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(encoded)
    else:
        print(encoded, end="")
