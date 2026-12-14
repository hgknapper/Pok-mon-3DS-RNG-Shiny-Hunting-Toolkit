"""Isolated Horde-lab five-slot identity, ownership and shiny-history logic.

This module is deliberately lab-only.  It has no input side effects: the copied
Wild coordinator calls it during stable inspection, before it can authorize RUN.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Iterable, Mapping

VISIBLE_HISTORY_LIMIT = 30
SLOT_COUNT = 5


def _decoded(slot: Mapping | None) -> Mapping:
    return slot.get("decoded", {}) if isinstance(slot, Mapping) else {}


def _explicit_invalid(slot: Mapping | None) -> bool:
    """True only for a decoder-established invalid/corrupt retained record."""
    d = _decoded(slot)
    return isinstance(d, Mapping) and (bool(d.get("error")) or d.get("checksum_valid") is False)


def slot_fingerprint(slot: Mapping) -> str | None:
    """Stable PID/EC-led individual identity; excludes mutable battle bytes.

    PID and EC are the primary comparison. Species and other decoder-supported
    immutable values corroborate them; raw encrypted bytes remain evidence but
    are intentionally not identity because battle-side bytes can change.
    """
    d = _decoded(slot)
    required = ("species", "ec", "pid", "nature", "shiny")
    if (not isinstance(d, Mapping) or not all(key in d for key in required)
            or d.get("checksum_valid") is not True
            or not isinstance(d.get("ec"), int) or not isinstance(d.get("pid"), int)):
        return None
    if not isinstance(d.get("shiny"), bool):
        return None
    canonical = {
        "species": d["species"], "ec": d["ec"], "pid": d["pid"],
        "nature": d["nature"], "shiny": d["shiny"], "ability": d.get("ability", "UNKNOWN"),
        "ability_id": d.get("ability_id", "UNKNOWN"),
        "ivs": d.get("ivs", "UNKNOWN"), "evs": d.get("evs", "UNKNOWN"),
        "tid": d.get("tid", "UNKNOWN"), "sid": d.get("sid", "UNKNOWN"),
    }
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _stable_slot(first: Mapping | None, second: Mapping | None, index: int) -> Mapping:
    """Resolve one slot only when two reads agree exactly on its identity."""
    first_fp, second_fp = slot_fingerprint(first or {}), slot_fingerprint(second or {})
    if first_fp is not None and first_fp == second_fp:
        return {"slot": index, "validity": "VALID", "fingerprint": first_fp,
                "pokemon": dict(_decoded(second)), "raw_sha256": second.get("raw_sha256")}
    if _explicit_invalid(first) and _explicit_invalid(second):
        return {"slot": index, "validity": "INVALID", "fingerprint": None,
                "pokemon": None, "raw_sha256": None}
    return {"slot": index, "validity": "UNKNOWN", "fingerprint": None,
            "pokemon": None, "raw_sha256": None}


class TemporarySlotSuppressor:
    """Five slot-local, process-lifetime duplicate flags; never persisted."""
    def __init__(self, slots: int = SLOT_COUNT):
        self.flags: list[str | None] = [None] * slots

    def observe(self, index: int, slot: Mapping, *, current_opponent: bool) -> Mapping:
        fp = slot_fingerprint(slot)
        if fp is None:
            # A torn/unknown read must not erase a known shiny flag.
            return {"slot": index, "state": "UNKNOWN", "notify": False, "fingerprint": None}
        prior = self.flags[index]
        if prior is not None and prior != fp:
            # A proven replacement ends suppression for only this slot.
            self.flags[index] = None
        shiny = _decoded(slot).get("shiny")
        if shiny is not True:
            return {"slot": index, "state": "VALID_NON_SHINY", "notify": False, "fingerprint": fp}
        if not current_opponent:
            return {"slot": index, "state": "SHINY_RETAINED", "notify": False, "fingerprint": fp}
        if self.flags[index] == fp:
            # Notification suppression never turns an active shiny into a
            # RUN-eligible opponent; the decision keeps current_shiny_slots.
            return {"slot": index, "state": "SHINY_DUPLICATE_SUPPRESSED", "notify": False, "fingerprint": fp}
        self.flags[index] = fp
        return {"slot": index, "state": "SHINY_NEW", "notify": True, "fingerprint": fp}


class FiveSlotSnapshotTracker:
    """Session-local verified resident snapshot and current-opponent inference.

    A baseline is two stable full-region reads taken while Field is verified.
    At a new verified battle, a stable slot replacement is the evidence that a
    record is current.  Equal retained records are never counted again.
    """
    def __init__(self):
        self.previous: list[Mapping] | None = None
        self.last_verified_encounter: str | None = None

    @staticmethod
    def _slots(row: Mapping) -> list[Mapping]:
        values = row.get("slots") if isinstance(row, Mapping) else None
        return list(values) if isinstance(values, (list, tuple)) else []

    def establish_baseline(self, first: Mapping, second: Mapping, *, encounter_id: str = "FIELD_BASELINE") -> Mapping:
        slots = [_stable_slot(self._slots(first)[i] if i < len(self._slots(first)) else {},
                              self._slots(second)[i] if i < len(self._slots(second)) else {}, i)
                 for i in range(SLOT_COUNT)]
        if any(slot["validity"] == "UNKNOWN" for slot in slots):
            return {"ready": False, "reason": "five-slot Field baseline is incomplete or unstable", "slots": slots}
        self.previous = slots
        self.last_verified_encounter = encounter_id
        return {"ready": True, "reason": "two stable Field resident snapshots recorded", "slots": slots}

    def decide(self, first: Mapping, second: Mapping, *, suppressor: TemporarySlotSuppressor,
               history: "HordeHistory | None" = None, encounter_id: str = "", capture_dir: str = "") -> Mapping:
        current = [_stable_slot(self._slots(first)[i] if i < len(self._slots(first)) else {},
                                self._slots(second)[i] if i < len(self._slots(second)) else {}, i)
                   for i in range(SLOT_COUNT)]
        if self.previous is None:
            return {"status": "UNKNOWN", "reason": "no verified five-slot baseline; current-opponent ownership is uncertain",
                    "classification": "UNKNOWN", "slots": current, "new_slots": [], "retained_slots": [],
                    "escape_authorized": False, "inspected_new_count": 0, "new_shiny_events": []}
        if any(slot["validity"] == "UNKNOWN" for slot in current):
            return {"status": "UNKNOWN", "reason": "five-slot observation is incomplete or inconsistent",
                    "classification": "UNKNOWN", "slots": current, "new_slots": [], "retained_slots": [],
                    "escape_authorized": False, "inspected_new_count": 0, "new_shiny_events": []}

        new_slots, retained_slots = [], []
        for index, now in enumerate(current):
            old = self.previous[index]
            if now["validity"] != "VALID":
                continue
            if old["validity"] == "VALID" and old["fingerprint"] == now["fingerprint"]:
                retained_slots.append(index)
            else:
                new_slots.append(index)
        # Only the observed one-or-five replacement patterns are supported.
        # Zero means no fresh opponent ownership; 2..4 is unresolved rather
        # than an opportunity to guess an occupancy mask.
        if len(new_slots) == 1:
            classification = "SINGLE"
        elif len(new_slots) == SLOT_COUNT:
            classification = "HORDE"
        else:
            classification = "UNKNOWN"

        slot_outcomes, events, current_shiny = [], [], []
        for index, now in enumerate(current):
            if now["validity"] != "VALID":
                slot_outcomes.append({"slot": index, "state": "INVALID_OR_EMPTY", "current_opponent": False})
                continue
            source = self._slots(second)[index]
            active = index in new_slots and classification != "UNKNOWN"
            outcome = suppressor.observe(index, source, current_opponent=active)
            outcome["current_opponent"] = active
            slot_outcomes.append(outcome)
            if active and now["pokemon"].get("shiny") is True:
                current_shiny.append(index)
            if outcome["notify"] and history is not None:
                events.append(history.add_shiny(slot=index, fingerprint=now["fingerprint"],
                    pokemon=now["pokemon"], encounter_id=encounter_id, capture_dir=capture_dir))

        # Do not advance snapshot ownership through an unresolved battle. A
        # later encounter must compare against the last known ownership state,
        # rather than treating an ambiguous resident mix as historical truth.
        if classification == "UNKNOWN":
            return {"status": "UNKNOWN", "reason": "slot replacements do not establish a supported one- or five-opponent encounter",
                    "classification": classification, "slots": current, "slot_outcomes": slot_outcomes,
                    "new_slots": new_slots, "retained_slots": retained_slots, "current_shiny_slots": current_shiny,
                    "escape_authorized": False, "inspected_new_count": 0, "new_shiny_events": events}
        # Commit only after one-or-five current-opponent ownership is resolved.
        self.previous = current
        self.last_verified_encounter = encounter_id
        if current_shiny:
            if history is not None:
                history.record_inspected(len(new_slots))
            return {"status": "SHINY_FOUND", "reason": "new active shiny opponent(s) confirmed",
                    "classification": classification, "slots": current, "slot_outcomes": slot_outcomes,
                    "new_slots": new_slots, "retained_slots": retained_slots, "current_shiny_slots": current_shiny,
                    "escape_authorized": False, "inspected_new_count": len(new_slots), "new_shiny_events": events,
                    "current_opponents": [current[i] for i in new_slots]}
        if history is not None:
            history.record_inspected(len(new_slots))
        return {"status": "NON_SHINY", "reason": "all newly generated current opponents are explicit non-shiny",
                "classification": classification, "slots": current, "slot_outcomes": slot_outcomes,
                "new_slots": new_slots, "retained_slots": retained_slots, "current_shiny_slots": [],
                "escape_authorized": True, "inspected_new_count": len(new_slots), "new_shiny_events": events,
                "current_opponents": [current[i] for i in new_slots]}


class HordeHistory:
    """Atomic permanent event history, separate from temporary slot flags."""
    def __init__(self, path: str | Path):
        self.path = Path(path); self.path.parent.mkdir(parents=True, exist_ok=True); self.data = self._load()

    def _load(self):
        try:
            raw = json.loads(self.path.read_text())
            if isinstance(raw, Mapping) and isinstance(raw.get("events"), list): return dict(raw)
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        return {"version": 1, "events": [], "pokemon_inspected": 0}

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, indent=2, sort_keys=True) + "\n")
        os.replace(temporary, self.path)

    def record_inspected(self, count: int):
        self.data["pokemon_inspected"] = int(self.data.get("pokemon_inspected", 0)) + max(0, int(count)); self.save()

    def add_shiny(self, *, slot: int, fingerprint: str, pokemon: Mapping, encounter_id: str,
                  capture_dir: str, game_revision: str = "XY_Y_1.5") -> Mapping:
        event = {"event_id": str(uuid.uuid4()), "discovery_number": len(self.data["events"]) + 1,
                 "found_at": time.time(), "slot": slot, "fingerprint": fingerprint,
                 "pokemon": dict(pokemon), "encounter_id": encounter_id, "capture_dir": capture_dir,
                 "game_revision": game_revision, "catch_status": "FOUND"}
        self.data["events"].append(event); self.save(); return event

    def update_catch_status(self, event_id: str, status: str):
        if status not in {"FOUND", "CATCH PENDING", "CAUGHT — VERIFIED", "NOT CAUGHT", "OUTCOME UNKNOWN"}:
            raise ValueError("unsupported catch status")
        for event in self.data["events"]:
            if event.get("event_id") == event_id:
                event["catch_status"] = status; self.save(); return event
        raise KeyError(event_id)

    def summary(self):
        total, inspected = len(self.data["events"]), int(self.data.get("pokemon_inspected", 0))
        return {"total_shinies": total, "pokemon_inspected": inspected,
                "observed_rate_denominator": inspected / total if total else None,
                "visible_events": list(reversed(self.data["events"][-VISIBLE_HISTORY_LIMIT:]))}


def inspect_five_slots(first: Mapping, second: Mapping, *, current_slots: Iterable[int], suppressor: TemporarySlotSuppressor,
                       history: HordeHistory | None = None, encounter_id: str = "", capture_dir: str = "") -> Mapping:
    """Compatibility helper for prior fixtures; the tracker is the live path."""
    tracker = FiveSlotSnapshotTracker()
    tracker.previous = [_stable_slot({}, {}, index) for index in range(SLOT_COUNT)]
    # Explicit callers supply ownership; preserve old conservative semantics.
    slots = []
    for index in range(SLOT_COUNT):
        one = (first.get("slots") or [{}] * SLOT_COUNT)[index]
        two = (second.get("slots") or [{}] * SLOT_COUNT)[index]
        stable = _stable_slot(one, two, index)
        active = index in set(current_slots)
        if stable["validity"] != "VALID":
            slots.append({"slot": index, "state": "UNKNOWN_OR_UNSTABLE", "current_opponent": active}); continue
        outcome = suppressor.observe(index, two, current_opponent=active); outcome["current_opponent"] = active; slots.append(outcome)
    inspected = len(set(current_slots))
    if history is not None and inspected: history.record_inspected(inspected)
    return {"slots": slots, "inspected_current_opponents": inspected,
            "new_shiny_events": [], "active_opponent_count": inspected,
            "horde_confirmed": inspected == SLOT_COUNT,
            "ownership_note": "compatibility helper; live path uses FiveSlotSnapshotTracker"}
