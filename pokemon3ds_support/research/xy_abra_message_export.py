"""Build a self-contained evidence ZIP from an Abra rolling RAM capture."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import zipfile
from pathlib import Path


def _load(root: Path):
    rows = [json.loads(line) for line in (root / "samples.jsonl").read_text().splitlines()]
    stream = (root / "samples.bin").read_bytes()
    data = {}
    for row in rows:
        for record in row["records"]:
            if record["status"] != "OK":
                continue
            offset = record["stream_offset"]
            address, size = struct.unpack_from("<II", stream, offset)
            data[(row["sequence"], address)] = stream[offset + 8:offset + 8 + size]
    return rows, stream, data


def _spans(before: bytes, after: bytes):
    indices = [i for i, (left, right) in enumerate(zip(before, after)) if left != right]
    spans = []
    for index in indices:
        if not spans or index != spans[-1][1]:
            spans.append([index, index + 1])
        else:
            spans[-1][1] += 1
    return [{"offset": start, "length": end - start,
             "before": before[start:end].hex(), "after": after[start:end].hex()}
            for start, end in spans]


def build(rolling: str | Path, initial: str | Path, output: str | Path):
    rolling, initial, output = Path(rolling), Path(initial), Path(output)
    staging = output.with_suffix("")
    if staging.exists() or output.exists():
        raise FileExistsError("refusing to replace an existing export")
    staging.mkdir(parents=True)
    rows, stream, data = _load(rolling)
    shutil.copytree(rolling, staging / "rolling_capture")
    shutil.copytree(initial, staging / "initial_labelled_capture")
    scripts = staging / "scripts"; scripts.mkdir()
    source = Path(__file__).resolve().parent
    for name in ("xy_catch_outcome_research.py", "xy_abra_message_recorder.py",
                 "xy_abra_message_export.py"):
        shutil.copy2(source / name, scripts / name)

    stages = {
        "ABRA_01_COMMAND_MENU": [6],
        "ABRA_02_TELEPORT_MESSAGE_CANDIDATE": [7, 8],
        "ABRA_03_FLEE_MESSAGE_CANDIDATE": [9],
        "ABRA_04_ESCAPE_ANIMATION_CANDIDATE": [10, 11, 12, 13],
        "ABRA_05_FIELD_RETURN": [14],
    }
    derived = staging / "derived_stage_samples"; derived.mkdir()
    stage_manifest = {}
    for label, sequences in stages.items():
        stage_folder = derived / label; stage_folder.mkdir()
        stage_manifest[label] = {"sequences": sequences, "files": []}
        for sequence in sequences:
            seq_folder = stage_folder / f"sample_{sequence:04d}"; seq_folder.mkdir()
            for (sample, address), raw in sorted(data.items()):
                if sample != sequence:
                    continue
                name = f"{address:08X}_{len(raw):X}.bin"
                (seq_folder / name).write_bytes(raw)
                stage_manifest[label]["files"].append({"sequence": sequence,
                    "address": address, "length": len(raw),
                    "file": str((seq_folder / name).relative_to(staging)),
                    "sha256": hashlib.sha256(raw).hexdigest()})
    (derived / "stage_manifest.json").write_text(json.dumps(stage_manifest, indent=2, sort_keys=True)+"\n")

    changes = []
    for left, right in ((6, 7), (7, 8), (8, 9), (9, 10), (13, 14)):
        addresses = sorted({address for sample, address in data if sample == left}
                           & {address for sample, address in data if sample == right})
        entry = {"from_sequence": left, "to_sequence": right, "objects": []}
        for address in addresses:
            before, after = data[(left, address)], data[(right, address)]
            if before != after:
                entry["objects"].append({"address": address, "length": len(before),
                                         "changed_spans": _spans(before, after)})
        changes.append(entry)
    (staging / "binary_difference_report.json").write_text(
        json.dumps({"comparisons": changes}, indent=2, sort_keys=True)+"\n")

    candidate = {
        "verification_status": "CANDIDATE_ONLY_ONE_ABRA_SEQUENCE",
        "battle_to_field": {"last_battle_sequence": 13, "first_field_sequence": 14,
                            "signature_addresses": [0x00736D44, 0x00737784]},
        "executed_move_candidate": {
            "dynamic_chain": "ActionSelect + 0x27C", "absolute_this_session": 0x085700D4,
            "encoding": "little-endian uint16", "values": {"6": 0, "7": 100,
            "8": 100, "9": 32, "12": 0}, "correlation": "100 is Teleport move ID",
            "confidence": "MEDIUM; needs normal-move and restored-Abra repetition"},
        "message_lifecycle_candidates": [
            {"dynamic_chain": "UI owner + 0x38", "values_6_to_15": [1,2,2,2,2,2,2,2,2,0]},
            {"dynamic_chain": "UI owner + 0x3C", "values_6_to_15": [0,1,2,5,5,5,5,5,5,0]},
            {"dynamic_chain": "UI owner + 0x41", "values_6_to_15": [0,6,6,11,11,11,11,11,11,0]},
            {"dynamic_chain": "battle application + 0x6A4", "values_6_to_15": [0,6,6,6,6,6,6,6,6,6]},
            {"dynamic_chain": "battle application + 0x6B8", "values_6_to_15": [2,3,3,3,7,10,3,6,2,2]},
        ],
        "text_search": "No ASCII or UTF-16LE Abra/Teleport/fled/used string was found in captured objects.",
        "limitations": ["Exact samples for the two top-screen messages are inferred from transition ordering.",
                        "No candidate is production-verified from one battle.",
                        "A normal move and a repeated save-state Abra sequence are required."],
    }
    (staging / "candidate_message_fields.json").write_text(json.dumps(candidate, indent=2, sort_keys=True)+"\n")
    readme = """# Pokémon X/Y Abra battle-message RAM research

This package contains an initial labelled command-menu capture and a 121.86-second read-only rolling capture of one Abra using Teleport and fleeing. No gameplay input or guest-memory write was performed by the recorder.

`rolling_capture/samples.bin` is the complete raw stream. Each record is little-endian `<address:u32, size:u32, raw:size>`. `samples.jsonl` supplies timestamps, stream offsets, lengths, status, and SHA-256 for every sample. `derived_stage_samples/` extracts representative raw records without removing anything from the original stream.

The user began the Teleport action after READY. Samples 0–6 are stable command-menu state. Battle UI changes begin at sample 7. Sample 14 is the first sample whose two DllBattle signature addresses both contain Field bytes. Message-stage labels between those boundaries are inferred and intentionally marked CANDIDATE.

The strongest current lead is a dynamic `ActionSelect + 0x27C` little-endian value: 0 before the action, 100 during samples 7–8, 32 at sample 9, and 0 later. Move ID 100 is Teleport. This is one correlation, not verification. UI-owner offsets +0x38, +0x3C and +0x41 also form coherent lifecycle sequences. No normal ASCII or UTF-16LE message text was present in the bounded objects.

Next validation: restore slot 4, repeat Abra while recording, then capture a different opponent's ordinary move. A true executed-move field should track the different move ID; a shared lifecycle field should retain its phase behavior. Do not wire these candidates into Auto Catch yet.
"""
    (staging / "README.md").write_text(readme)
    checks = []
    for path in sorted(staging.rglob("*")):
        if path.is_file():
            checks.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(staging)}")
    (staging / "SHA256SUMS").write_text("\n".join(checks)+"\n")
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(staging.rglob("*")):
            if path.is_file(): archive.write(path, path.relative_to(staging))
    with zipfile.ZipFile(output) as archive:
        bad = archive.testzip()
        if bad: raise RuntimeError(f"ZIP CRC failure: {bad}")
    return {"zip": str(output), "size": output.stat().st_size,
            "files": sum(1 for p in staging.rglob("*") if p.is_file())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rolling", required=True)
    parser.add_argument("--initial", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.rolling, args.initial, args.output), indent=2))
