"""Two-minute read-only rolling recorder for live X/Y battle-message research."""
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

WILD_BASE, WILD_SIZE = 0x081FF744, 2420
MAX_TARGETS = 64


def _pointer(value: int) -> bool:
    return 0x08000000 <= value < 0x09000000 and value % 4 == 0


def _words(raw: bytes):
    for offset in range(0, len(raw) - 3, 4):
        value = struct.unpack_from("<I", raw, offset)[0]
        if _pointer(value):
            yield offset, value


def _record(stream, address: int, raw: bytes) -> tuple[int, int, str]:
    offset = stream.tell()
    stream.write(struct.pack("<II", address, len(raw)))
    stream.write(raw)
    return offset, len(raw), hashlib.sha256(raw).hexdigest()


def record(session: str | Path, seconds: float = 120.0) -> dict:
    identity = detect_live()
    if identity.get("profile") not in {"XY_X_1.5", "XY_Y_1.5"}:
        raise RuntimeError("live game must be verified Pokémon X/Y 1.5")
    profile = load_profile(identity["profile"])
    folder = Path(session)
    folder.mkdir(parents=True, exist_ok=False)
    index_path = folder / "samples.jsonl"
    stream_path = folder / "samples.bin"
    targets: dict[int, dict] = {}
    samples = errors = app_rotation = 0
    started_utc = time.time()
    started_mono = time.monotonic()
    with WildGDBReadLock(timeout=.1), GDB() as g, stream_path.open("wb") as stream, index_path.open("w") as index:
        selection = g.select()
        validate_executable(g, profile)
        resident = g.read(WILD_BASE, WILD_SIZE)
        opponent = decode(resident[:232])
        if opponent.get("species") != 63:
            raise RuntimeError(f"slot 0 is not Abra (species={opponent.get('species')!r})")
        cursor = ActionSelectReader(g.read, lambda address: g.read(address, 16)).sample()
        if cursor is UNKNOWN:
            raise RuntimeError("verified ActionSelect battle command menu is unavailable")
        fixed = {
            ActionSelectReader.ROOT: 4,
            0x00736D44: 16,
            0x00737784: 16,
            WILD_BASE: WILD_SIZE,
            cursor.application: 0x800,
            cursor.ui_owner: 0x400,
            cursor.action_select: 0x180,
            cursor.navigation_child: 0x80,
        }
        print("READY — GO", flush=True)
        while time.monotonic() - started_mono < seconds:
            sample_started = time.monotonic()
            records = []
            current_raw: dict[int, bytes] = {}
            ui_targets = [(address, source) for address, source in targets.items()
                          if source["parent"] != cursor.application]
            app_targets = [(address, source) for address, source in targets.items()
                           if source["parent"] == cursor.application]
            selected = ui_targets
            if app_targets:
                selected += [app_targets[(app_rotation + step) % len(app_targets)]
                             for step in range(min(4, len(app_targets)))]
                app_rotation = (app_rotation + 4) % len(app_targets)
            addresses = list(fixed.items()) + [(address, 0x300) for address, _ in selected]
            seen = set()
            for address, size in addresses:
                if address in seen:
                    continue
                seen.add(address)
                try:
                    raw = g.read(address, size)
                    current_raw[address] = raw
                    offset, length, digest = _record(stream, address, raw)
                    records.append({"address": address, "size": size,
                                    "stream_offset": offset, "record_data_size": length,
                                    "sha256": digest, "status": "OK"})
                except (OSError, ValueError, TimeoutError) as exc:
                    errors += 1
                    records.append({"address": address, "size": size,
                                    "status": "ERROR", "error": str(exc)})
            # Discover battle-owned one-hop targets from the current app/UI.
            for parent in (cursor.ui_owner, cursor.action_select,
                           cursor.navigation_child, cursor.application):
                raw = current_raw.get(parent, b"")
                for parent_offset, address in _words(raw):
                    if address in fixed or address in targets or len(targets) >= MAX_TARGETS:
                        continue
                    targets[address] = {"parent": parent, "parent_offset": parent_offset,
                                        "first_sample": samples}
            row = {"sequence": samples, "utc": time.time(),
                   "monotonic": time.monotonic(),
                   "duration_seconds": time.monotonic() - sample_started,
                   "records": records, "target_count": len(targets),
                   "watched_target_count": len(selected)}
            index.write(json.dumps(row, sort_keys=True) + "\n"); index.flush(); stream.flush()
            samples += 1
    manifest = {
        "status": "READ_ONLY_ABRA_ROLLING_CAPTURE_COMPLETE",
        "started_at": started_utc, "ended_at": time.time(),
        "duration_seconds": time.monotonic() - started_mono,
        "samples": samples, "read_errors": errors,
        "identity": {key: identity.get(key) for key in ("game", "version", "profile", "title_id")},
        "opponent": {"species": opponent["species"], "pid": opponent["pid"], "ec": opponent["ec"]},
        "initial_action_select": cursor.__dict__, "gdb": selection,
        "targets": [{"address": address, **source} for address, source in targets.items()],
        "stream_format": "repeated little-endian <address:u32,size:u32,raw:size>; samples.jsonl gives offsets and hashes",
        "safety": {"read_only_guest_ram": True, "gameplay_input_sent": False},
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print("COMPLETE", flush=True)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", required=True)
    parser.add_argument("--seconds", type=float, default=120.0)
    args = parser.parse_args()
    print(json.dumps(record(args.session, args.seconds), indent=2, sort_keys=True))
