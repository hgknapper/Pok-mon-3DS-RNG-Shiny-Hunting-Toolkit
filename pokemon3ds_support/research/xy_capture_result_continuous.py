"""Continuous read-only Y 1.5 capture-result research recorder.

This tool never sends input or writes guest memory.  It records the validated
battle/application/UI chain at a bounded cadence and attempts to resolve the
static parent-object relationship ``parent+0x18`` and ``parent+0x4464`` only
through pointers obtained from that chain.  Pattern matches are always marked
CANDIDATE; this recorder never promotes a capture flag to a classifier rule.
"""
from __future__ import annotations
import argparse, hashlib, json, struct, time
from pathlib import Path
from typing import Any

from pokemon3ds_support.action_cursor import ActionSelectReader, UNKNOWN
from pokemon3ds_support.detection import detect_live
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.research.dialogue_pane_probe import PromptAckGDB
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.wild_gdb_lock import WildGDBReadLock
from pokemon3ds_support.wild_module_state import observe_battle_module

ROOT = ActionSelectReader.ROOT
MODULE_READS = ((0x00736D44, 16, "battle_fingerprint"),
                (0x00737784, 16, "command_fingerprint"))
WILD_BASE, WILD_SIZE = 0x081FF744, 2420
PARTY_BASE, PARTY_SIZE = 0x08CE1CF8, 484 * 6
POINTER_MIN, POINTER_MAX = 0x08000000, 0x09000000


def valid_pointer(value: int) -> bool:
    return POINTER_MIN <= value < POINTER_MAX and value % 4 == 0


def u32(raw: bytes, offset: int = 0) -> int:
    if len(raw) < offset + 4:
        raise ValueError("short u32")
    return int.from_bytes(raw[offset:offset + 4], "little")


def pointer_fields(raw: bytes, base: int, source: str, limit: int = 32) -> list[dict[str, Any]]:
    """Return only aligned guest pointers from a validated captured object."""
    out = []
    for off in range(0, max(0, len(raw) - 3), 4):
        value = u32(raw, off)
        if valid_pointer(value):
            out.append({"source": source, "field": base + off,
                        "offset": off, "pointer": value})
            if len(out) >= limit:
                break
    return out


def derive_result_addresses(parent: int) -> dict[str, int]:
    """Pure static relationship from the Y 1.5 disassembly."""
    if not valid_pointer(parent):
        raise ValueError("invalid parent pointer")
    return {"parent_plus_18": parent + 0x18,
            "result_record": parent + 0x4464,
            "capture_boolean": parent + 0x4465}


def classify_parent_record(raw: bytes) -> str:
    if len(raw) != 3:
        return "UNAVAILABLE"
    if raw[0] == 0x0A and raw[1] in (0, 1) and raw[2] in (0, 1):
        return "CANDIDATE_INITIAL_OR_RESULT"
    return "CANDIDATE_UNMATCHED"


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_save(root: Path, sample_id: int, label: str, address: int, raw: bytes) -> dict:
    filename = f"{sample_id:05d}_{label}_{address:08X}_{len(raw):X}.bin"
    (root / filename).write_bytes(raw)
    return {"label": label, "address": address, "size": len(raw),
            "sha256": _sha(raw), "file": filename}


def _phase_reader(g):
    reader = ActionSelectReader(
        g.read,
        lambda address: g.read(address, 16),
    )
    return reader


def _safe_read(g, address: int, size: int):
    if not valid_pointer(address) and not (0x00100000 <= address < 0x09000000):
        raise ValueError("address outside bounded guest range")
    raw = g.read(address, size)
    if len(raw) != size:
        raise ValueError("short memory response")
    return raw


def _record_sample(g, root: Path, sample_id: int, phase_reader, log_text: str):
    started = time.monotonic()
    sample: dict[str, Any] = {"sample": sample_id, "utc": time.time(),
                              "monotonic": started, "reads": [],
                              "pointer_provenance": [], "errors": []}
    def read_save(label: str, address: int, size: int, provenance: str):
        try:
            raw = _safe_read(g, address, size)
            sample["reads"].append(_read_save(root, sample_id, label, address, raw))
            sample["pointer_provenance"].append({"label": label, "address": address,
                                                  "source": provenance, "valid": True})
            return raw
        except Exception as exc:
            sample["errors"].append({"label": label, "address": address, "size": size,
                                     "source": provenance, "error": str(exc)})
            return None

    for address, size, label in MODULE_READS:
        read_save(label, address, size, "verified DllBattle fingerprint address")
    phase = phase_reader.phase_pointers()
    sample["battle_phase"] = "BATTLE_POINTERS_VALID" if phase is not UNKNOWN else "BATTLE_OR_TRANSITION_UNKNOWN"
    sample["module_state"] = observe_battle_module(g.read, log_text)
    roots: list[tuple[str, int]] = []
    raw_root = read_save("root_global", ROOT, 0x20, "ActionSelectReader.ROOT")
    if raw_root is not None:
        root_ptr = u32(raw_root)
        sample["root_pointer"] = {"address": ROOT, "value": root_ptr,
                                   "valid": valid_pointer(root_ptr)}
        if valid_pointer(root_ptr):
            roots.append(("battle_root", root_ptr))
            root_raw = read_save("battle_root", root_ptr, 0x300, "root_global[0]")
            if root_raw is not None:
                app_ptr = u32(root_raw, 0x14)
                sample["application_pointer"] = {"value": app_ptr, "valid": valid_pointer(app_ptr),
                                                  "source": f"{root_ptr:#x}+0x14"}
                if valid_pointer(app_ptr): roots.append(("application", app_ptr))
    if phase is not UNKNOWN:
        roots.extend((("phase_root", phase.root), ("phase_application", phase.application),
                      ("phase_ui_owner", phase.ui_owner)))
        read_save("battle_application", phase.application, 0x800, "validated application pointer")
        read_save("ui_owner", phase.ui_owner, 0x400, "validated UI-owner pointer")
    # Existing battle records remain available after ActionSelect disappears.
    read_save("wild_slots", WILD_BASE, WILD_SIZE, "validated Y 1.5 wild-slot candidate")
    read_save("party_context", PARTY_BASE, PARTY_SIZE, "validated Y 1.5 party candidate")

    # Resolve only one-hop pointers from validated objects. This is bounded and
    # provenance-labelled; it is not a blind heap scan.
    tested: set[int] = set()
    candidate_parents: list[dict[str, Any]] = []
    for source, address in roots[:8]:
        if address in tested: continue
        tested.add(address)
        raw = read_save(f"owner_{source}", address, 0x300,
                        f"validated pointer {source}")
        if raw is None: continue
        for link in pointer_fields(raw, address, source, limit=24):
            ptr = link["pointer"]
            if ptr in tested: continue
            tested.add(ptr)
            record = read_save("parent_result_candidate", ptr + 0x4464, 3,
                               f"one-hop pointer {source}+0x{link['offset']:x}")
            state = read_save("parent_state_candidate", ptr + 0x18, 1,
                              f"one-hop pointer {source}+0x{link['offset']:x}")
            item = {**link, "candidate_parent": ptr,
                    "derived": derive_result_addresses(ptr),
                    "record_class": classify_parent_record(record or b""),
                    "state_byte": state.hex() if state is not None else None}
            candidate_parents.append(item)
    sample["parent_resolution"] = {
        "status": "CANDIDATE_ONLY" if candidate_parents else "UNRESOLVED",
        "static_chain": "0x0070FEA8 -> 0x006D7AE4 -> 0x006D7CE0 -> 0x006DA564",
        "candidates": candidate_parents,
        "note": "No candidate is trusted as parent without independent owner evidence.",
    }
    sample["read_seconds"] = time.monotonic() - started
    return sample


def record(seconds: float = 120.0, rate: float = 10.0, out: str | Path | None = None):
    if not (1 <= seconds <= 120): raise ValueError("seconds must be 1..120")
    if not (1 <= rate <= 20): raise ValueError("rate must be 1..20 Hz")
    identity = detect_live(); profile = load_profile(identity.get("profile"))
    if identity.get("title_id") != profile.get("title_id") or identity.get("version") != profile.get("version"):
        raise ValueError("game/revision/profile mismatch")
    root = Path(out or (Path(__file__).resolve().parents[1] / "captures" /
                        ("xy_capture_result_continuous_" + time.strftime("%Y%m%dT%H%M%S"))))
    root.mkdir(parents=True, exist_ok=False)
    manifest = {"status": "RUNNING", "read_only": True, "game_identity":
                {k: identity.get(k) for k in ("game", "version", "profile", "title_id")},
                "duration_seconds": seconds, "target_hz": rate,
                "target_chain": "0x0070FEA8 -> 0x006D7AE4 -> 0x006D7CE0 -> 0x006DA564 -> 0x006D8488",
                "candidate_fields": {"parent_plus_18": 0x18, "result_record": 0x4464,
                                     "capture_boolean": 0x4465}, "samples": 0, "missed_intervals": 0}
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    timeline = []
    index_path = root / "samples.jsonl"
    previous_state = None
    with WildGDBReadLock(timeout=5), PromptAckGDB() as g:
        g.select(); validate_executable(g, profile)
        phase_reader = _phase_reader(g)
        log_path = Path.home() / ".local/share/azahar-emu/log/azahar_log.txt"
        deadline = time.monotonic() + seconds
        next_due = time.monotonic()
        sample_id = 0
        with index_path.open("w") as index:
            while time.monotonic() < deadline:
                now = time.monotonic()
                if now < next_due: time.sleep(next_due - now)
                actual = time.monotonic()
                if actual > next_due + (1.5 / rate): manifest["missed_intervals"] += 1
                log_text = log_path.read_text(errors="replace") if log_path.exists() else ""
                sample = _record_sample(g, root, sample_id, phase_reader, log_text)
                sample["scheduled_monotonic"] = next_due
                sample["sample_lateness_seconds"] = actual - next_due
                state = sample.get("battle_phase")
                if state != previous_state:
                    timeline.append({"utc": sample["utc"], "sample": sample_id,
                                     "from": previous_state, "to": state})
                    previous_state = state
                index.write(json.dumps(sample, sort_keys=True) + "\n"); index.flush()
                sample_id += 1; manifest["samples"] = sample_id
                next_due += 1.0 / rate
                (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    manifest["status"] = "COMPLETE"; manifest["timeline"] = "timeline.json"; manifest["completed_at"] = time.time()
    (root / "timeline.json").write_text(json.dumps(timeline, indent=2) + "\n")
    (root / "analysis_report.md").write_text(
        "# Continuous capture-result recording\n\n"
        f"Samples: {manifest['samples']} at target {rate:g} Hz; missed intervals: {manifest['missed_intervals']}.\n\n"
        "Candidate parent fields were read only through provenance-labelled one-hop pointers. "
        "No candidate is promoted without independent owner validation.\n")
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seconds", type=float, default=120.0)
    p.add_argument("--rate", type=float, default=10.0)
    p.add_argument("--out")
    a = p.parse_args()
    result = record(a.seconds, a.rate, a.out)
    print(json.dumps(result, indent=2), flush=True)
