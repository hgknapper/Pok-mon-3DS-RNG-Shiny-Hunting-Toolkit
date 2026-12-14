"""Compact, read-only EXPH timeline recorder for one Auto Catch attempt.

The recorder owns neither a GDB connection nor input.  The live Auto Catch
worker supplies its existing selected GDB ``read`` callback, so observation and
guarded inputs remain serialized through the one owner.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time

from .dialogue_reader import (EXPERIENCE_CHILD_OFFSET, EXPERIENCE_CHILD_VTABLE,
                              EXPERIENCE_OWNER_TAG, EXPERIENCE_PROCESS_VTABLE)
from .research.xy_registration_negative_control import CHILD_SIZE, ptr, resolve_process, u32


class BattleDialogueRecorder:
    """Persist one bounded raw EXPH snapshot per sampling opportunity."""

    def __init__(self, read, folder: Path):
        self.read = read
        self.folder = Path(folder) / "battle_dialogue_timeline"
        self.folder.mkdir(parents=True, exist_ok=False)
        self.rows: list[dict] = []
        self.inputs: list[dict] = []
        self.started_at = time.time()
        self.started_monotonic = time.monotonic()
        self._last_monotonic: float | None = None
        self._index = 0
        self._journal = (self.folder / "samples.jsonl").open("w", encoding="utf-8")

    @staticmethod
    def _write_raw(folder: Path, stem: str, raw: bytes) -> dict:
        name = stem + ".bin"
        (folder / name).write_bytes(raw)
        return {"file": name, "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest()}

    def sample(self, stage: str, *, application_address: int | None = None,
               ui_owner_address: int | None = None,
               capture_phase: bool = False) -> dict:
        now_mono = time.monotonic()
        row = {"index": self._index, "stage": str(stage), "timestamp": time.time(),
               "monotonic": now_mono, "interval_since_previous": (
                   None if self._last_monotonic is None else now_mono - self._last_monotonic),
               "gameplay_input_sent": False}
        self._last_monotonic = now_mono
        self._index += 1
        try:
            chain, context_raw, manager_raw, handle_raw = resolve_process(self.read)
            process = chain["process"]
            process_raw = self.read(process, 0x100)
            child = u32(process_raw, EXPERIENCE_CHILD_OFFSET)
            row["chain"] = {key: hex(value) for key, value in chain.items()}
            row["process"] = hex(process)
            row["process_raw"] = self._write_raw(self.folder, f"{row['index']:04d}_process", process_raw)
            row["context_sha256"] = hashlib.sha256(context_raw).hexdigest()
            row["manager_sha256"] = hashlib.sha256(manager_raw).hexdigest()
            row["handle_sha256"] = hashlib.sha256(handle_raw).hexdigest()
            if not ptr(child):
                row["status"] = "NO_EXPH_CHILD"
                row["child"] = hex(child)
            else:
                child_raw = self.read(child, CHILD_SIZE)
                row["child"] = hex(child)
                row["raw"] = self._write_raw(self.folder, f"{row['index']:04d}_exph_{child:08X}", child_raw)
                vtable, raw_id, mirror, tag, kind = (u32(child_raw, offset)
                    for offset in (0x00, 0x08, 0x74, 0x38, 0x4C))
                row.update(vtable=hex(vtable), runtime_message_id=hex(raw_id),
                           mirror_message_id=hex(mirror), owner_tag=hex(tag),
                           message_kind=hex(kind))
                row["status"] = ("VALID_EXPH" if
                    vtable == EXPERIENCE_CHILD_VTABLE and tag == EXPERIENCE_OWNER_TAG and
                    raw_id == mirror else "EXPH_OWNER_REJECTED")
            if application_address is not None:
                app_size = 0x6BC if capture_phase else 0x6C
                app = self.read(int(application_address), app_size)
                sub = u32(app, 0x68)
                row["application"] = hex(int(application_address))
                if capture_phase:
                    row["application_raw"] = self._write_raw(
                        self.folder, f"{row['index']:04d}_application_{int(application_address):08X}", app)
                    row["application_phase"] = {
                        "+0x6A4": hex(u32(app, 0x6A4)),
                        "+0x6B8": hex(u32(app, 0x6B8)),
                    }
                if ptr(sub):
                    raw_sub = self.read(sub, 0x4C)
                    row["substitution"] = {"address": hex(sub),
                        "raw": self._write_raw(self.folder, f"{row['index']:04d}_substitution_{sub:08X}", raw_sub),
                        "owner_+0x04": hex(u32(raw_sub, 0x04)),
                        "owner_+0x48": hex(u32(raw_sub, 0x48))}
            if ui_owner_address is not None:
                ui_raw = self.read(int(ui_owner_address), 0x90)
                row["ui_owner"] = hex(int(ui_owner_address))
                row["ui_raw"] = self._write_raw(
                    self.folder, f"{row['index']:04d}_ui_{int(ui_owner_address):08X}", ui_raw)
                row["ui_state"] = {
                    "+0x38": hex(u32(ui_raw, 0x38)),
                    "+0x3C": hex(u32(ui_raw, 0x3C)),
                    "+0x41": hex(ui_raw[0x41]),
                }
        except Exception as exc:
            row["status"] = "READ_ERROR"
            row["error"] = str(exc)
        self.rows.append(row)
        self._journal.write(json.dumps(row, sort_keys=True) + "\n")
        self._journal.flush()
        return row

    def record_input(self, button: str, event, *, stage: str) -> None:
        row = {"timestamp": time.time(), "monotonic": time.monotonic(), "button": str(button),
               "stage": str(stage), "guarded_event": event,
               "accepted": bool(event) and not bool((event or {}).get("cancelled", False))}
        self.inputs.append(row)

    def close(self) -> dict:
        if not self._journal.closed:
            self._journal.close()
        intervals = [row["interval_since_previous"] for row in self.rows
                     if isinstance(row.get("interval_since_previous"), (int, float))]
        ended_at = time.time()
        summary = {"started_at": self.started_at, "ended_at": ended_at,
                   "duration_seconds": time.monotonic() - self.started_monotonic,
                   "sample_count": len(self.rows), "input_count": len(self.inputs),
                   "valid_exph_samples": sum(row.get("status") == "VALID_EXPH" for row in self.rows),
                   "interval_seconds": {"minimum": min(intervals) if intervals else None,
                                        "maximum": max(intervals) if intervals else None,
                                        "average": sum(intervals) / len(intervals) if intervals else None},
                   "raw_folder": str(self.folder), "samples": self.rows, "inputs": self.inputs}
        (self.folder / "timeline.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
        return summary
