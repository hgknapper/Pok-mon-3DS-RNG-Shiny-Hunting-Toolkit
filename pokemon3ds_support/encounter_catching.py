"""Reusable Wild target policy and fail-closed automatic catch coordinator.

The policy is production-ready and consumes the already decoded PK6 records.
The coordinator is transport/UI agnostic: a live backend must prove every
menu, save-state and result transition.  The current X/Y production backend
intentionally advertises those capabilities as unavailable because the local
RAM database still marks them UNRESOLVED.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import struct
import json
import os
import time
import uuid
from pathlib import Path
from typing import Callable, Mapping, Protocol, Sequence

IV_NAMES = ("HP", "Attack", "Defense", "SpAttack", "SpDefense", "Speed")
TARGET_REASONS = (
    "SHINY", "CATCH_EVERY_ENCOUNTER", "IV_MINIMUM_STAT", "IV_TOTAL",
    "IV_MINIMUM_STAT_AND_TOTAL",
)
XY_ITEMS_BASE = 0x08C67564
XY_ITEMS_LENGTH = 0x640
ORAS_ITEMS_BASE = 0x08C6EC70
ORAS_ITEMS_LENGTH = 0xC00
# The live AS pocket has a larger surrounding allocation, but the usable item
# record table follows the Gen-6 400-slot layout.  Records beyond that table
# are mirrored/adjacent data and must not become inventory quantities.
ORAS_ITEM_SLOT_COUNT = 400
XY_ITEM_ENTRY_SIZE = 4
XY_ITEM_SLOT_COUNT = 400
XY_LEGAL_BALLS = {
    1: "Master Ball", 2: "Ultra Ball", 3: "Great Ball", 4: "Poké Ball",
    6: "Net Ball", 7: "Dive Ball", 8: "Nest Ball", 9: "Repeat Ball",
    10: "Timer Ball", 11: "Luxury Ball", 12: "Premier Ball",
    13: "Dusk Ball", 14: "Heal Ball", 15: "Quick Ball",
}
XY_BALL_IDS = {name: item_id for item_id, name in XY_LEGAL_BALLS.items()}
XY_BALLS = tuple(XY_LEGAL_BALLS.values())
# ORAS has the same Gen 6 standard shop/map ball set as XY. Safari Ball is
# intentionally excluded: although the item ID exists in the game's data,
# it is not normally obtainable as an item in ORAS. Event-only balls
# (Cherish, Dream, Beast, etc.) and later-generation specialty balls are also
# excluded from the normal inventory list.
ORAS_LEGAL_BALLS = {
    1: "Master Ball", 2: "Ultra Ball", 3: "Great Ball", 4: "Poké Ball",
    6: "Net Ball", 7: "Dive Ball", 8: "Nest Ball", 9: "Repeat Ball",
    10: "Timer Ball", 11: "Luxury Ball", 12: "Premier Ball", 13: "Dusk Ball",
    14: "Heal Ball", 15: "Quick Ball",
}
ORAS_BALLS = tuple(ORAS_LEGAL_BALLS.values())
XY_BALL_MECHANICS = {
    "Master Ball": "guaranteed", "Ultra Ball": "2x", "Great Ball": "1.5x",
    "Poké Ball": "1x", "Net Ball": "3x Water/Bug", "Dive Ball": "3.5x when applicable",
    "Nest Ball": "level-dependent", "Repeat Ball": "3x previously caught",
    "Timer Ball": "turn-dependent up to 4x", "Luxury Ball": "1x",
    "Premier Ball": "1x", "Dusk Ball": "3.5x when applicable",
    "Heal Ball": "1x", "Quick Ball": "5x first turn",
}
DEFAULT_BALL_PRIORITY = ("Quick Ball", "Ultra Ball", "Great Ball", "Poké Ball")
CATCH_OUTCOMES = {
    "CAUGHT", "BROKE_FREE", "TARGET_FAINTED", "PLAYER_WIPED", "PLAYER_PARTY_WIPED", "NO_BALLS",
    "TARGET_FLED", "TARGET_LOST_UNCLASSIFIED", "MENU_ERROR", "UNKNOWN",
}


def _integer(value, *, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be {minimum}..{maximum}")
    return value


def validate_ball_priority(values: Sequence[str], *, game: str = "XY",
                           allow_master_ball: bool = False) -> tuple[str, ...]:
    allowed = XY_BALLS if game == "XY" else ORAS_BALLS if game in ("ORAS", "Omega Ruby", "Alpha Sapphire") else None
    if allowed is None:
        raise ValueError(f"unsupported automatic-catch game: {game}")
    result = tuple(str(value).strip() for value in values if str(value).strip())
    if not result:
        raise ValueError("at least one Poké Ball priority is required")
    if len(set(result)) != len(result):
        raise ValueError("ball priority cannot contain duplicates")
    unsupported = [value for value in result if value not in allowed]
    if unsupported:
        raise ValueError(f"unsupported {game} ball: " + ", ".join(unsupported))
    # Master Ball may remain visible in a saved priority, but the selector
    # excludes it unless the explicit session opt-in is true.
    return result


def parse_xy_items_pocket(raw: bytes) -> tuple[dict, ...]:
    """Decode the supplied X/Y v1.5 Items-pocket candidate layout.

    This parser deliberately returns only legitimate X/Y Bag balls. Unknown,
    hacked-only and zero-quantity entries remain in the raw evidence but can
    never become automatic-catch choices.
    """
    if not isinstance(raw, (bytes, bytearray)) or len(raw) != XY_ITEMS_LENGTH:
        raise ValueError(f"X/Y Items pocket must be exactly {XY_ITEMS_LENGTH} bytes")
    balls = []
    for slot in range(XY_ITEM_SLOT_COUNT):
        item_id, quantity = struct.unpack_from("<HH", raw, slot * XY_ITEM_ENTRY_SIZE)
        name = XY_LEGAL_BALLS.get(item_id)
        if name is not None and quantity > 0:
            balls.append({"item_id": item_id, "name": name, "slot_index": slot,
                          "slot_address": XY_ITEMS_BASE + slot * XY_ITEM_ENTRY_SIZE,
                          "quantity": quantity})
    return tuple(balls)


def parse_oras_items_pocket(raw: bytes) -> tuple[dict, ...]:
    """Decode the ORAS Items-pocket layout from the local AS/OR reference.

    The record encoding is the same item-id/quantity pair as XY, but the
    pocket is 0xC00 bytes and begins at the ORAS-specific base.  This remains
    a reader-only capability until a live positive inventory comparison is
    captured on the target OR/AS update.
    """
    if not isinstance(raw, (bytes, bytearray)) or len(raw) != ORAS_ITEMS_LENGTH:
        raise ValueError(f"ORAS Items pocket must be exactly {ORAS_ITEMS_LENGTH} bytes")
    balls = []
    for slot in range(ORAS_ITEM_SLOT_COUNT):
        item_id, quantity = struct.unpack_from("<HH", raw, slot * XY_ITEM_ENTRY_SIZE)
        name = ORAS_LEGAL_BALLS.get(item_id)
        if name is not None and quantity > 0:
            balls.append({"item_id": item_id, "name": name, "slot_index": slot,
                          "slot_address": ORAS_ITEMS_BASE + slot * XY_ITEM_ENTRY_SIZE,
                          "quantity": quantity})
    return tuple(balls)


def oras_ball_inventory(raw: bytes, *, allow_master_ball: bool = False) -> dict[str, int]:
    inventory: dict[str, int] = {}
    for record in parse_oras_items_pocket(raw):
        if record["name"] == "Master Ball" and not allow_master_ball:
            continue
        inventory[record["name"]] = inventory.get(record["name"], 0) + record["quantity"]
    return inventory


class ORASItemsPocketReader:
    """Read-only ORAS inventory adapter; no menu or gameplay assumptions."""
    def __init__(self, read):
        self.read = read

    def records(self) -> tuple[dict, ...]:
        return parse_oras_items_pocket(self.read(ORAS_ITEMS_BASE, ORAS_ITEMS_LENGTH))

    def inventory(self, *, allow_master_ball: bool = False) -> dict[str, int]:
        return oras_ball_inventory(self.read(ORAS_ITEMS_BASE, ORAS_ITEMS_LENGTH),
                                   allow_master_ball=allow_master_ball)


def xy_ball_inventory(raw: bytes, *, allow_master_ball: bool = False) -> dict[str, int]:
    """Aggregate supported positive quantities for policy selection."""
    inventory: dict[str, int] = {}
    for record in parse_xy_items_pocket(raw):
        if record["name"] == "Master Ball" and not allow_master_ball:
            continue
        inventory[record["name"]] = inventory.get(record["name"], 0) + record["quantity"]
    return inventory


class XYItemsPocketReader:
    """One-request target-time reader for the supplied, not-yet-live-verified layout."""
    def __init__(self, read):
        self.read = read

    def records(self) -> tuple[dict, ...]:
        return parse_xy_items_pocket(self.read(XY_ITEMS_BASE, XY_ITEMS_LENGTH))

    def inventory(self, *, allow_master_ball: bool = False) -> dict[str, int]:
        result: dict[str, int] = {}
        for record in self.records():
            if record["name"] == "Master Ball" and not allow_master_ball:
                continue
            result[record["name"]] = result.get(record["name"], 0) + record["quantity"]
        return result


class TargetHistory:
    """Small durable log for verified non-shiny IV/test targets and catches."""
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            value = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {"version": 1, "events": []}
        if not isinstance(value, dict) or not isinstance(value.get("events"), list):
            raise ValueError("invalid Wild target history")
        return value

    def _save(self, value: Mapping) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
        os.replace(temporary, self.path)

    def record(self, *, encounter_id: str, capture_directory: str,
               target: Mapping) -> str:
        value = self._load()
        fingerprint = target.get("fingerprint")
        for event in value["events"]:
            if (event.get("encounter_id") == encounter_id
                    and event.get("fingerprint") == fingerprint
                    and event.get("slot") == target.get("slot")):
                return event["event_id"]
        pokemon = dict(target.get("pokemon") or {})
        event_id = uuid.uuid4().hex
        event = {"event_id": event_id, "found_at": time.time(),
                 "encounter_id": encounter_id, "capture_directory": capture_directory,
                 "slot": target.get("slot"), "fingerprint": fingerprint,
                 "pokemon": pokemon, "ivs": pokemon.get("ivs"),
                 "iv_total": sum(pokemon.get("ivs", {}).values()) if
                 isinstance(pokemon.get("ivs"), Mapping) and
                 all(isinstance(v, int) and not isinstance(v, bool)
                     for v in pokemon["ivs"].values()) else None,
                 "target_reasons": list(target.get("reasons") or ()),
                 "catch_status": "FOUND", "catch_metadata": {}}
        value["events"].append(event)
        self._save(value)
        return event_id

    def update(self, event_id: str, status: str, metadata: Mapping | None = None) -> bool:
        value = self._load()
        for event in value["events"]:
            if event.get("event_id") == event_id:
                event["catch_status"] = status
                if metadata:
                    event["catch_metadata"] = dict(metadata)
                self._save(value)
                return True
        return False

    def summary(self) -> Mapping:
        value = self._load()
        return {"total_targets": len(value["events"]),
                "events": list(value["events"])}


@dataclass(frozen=True)
class WildTargetPolicy:
    catch_every_encounter: bool = False
    minimum_iv_per_stat: int | None = None
    minimum_iv_total: int | None = None

    def __post_init__(self):
        if self.minimum_iv_per_stat is not None:
            _integer(self.minimum_iv_per_stat, name="Minimum IV per stat", minimum=0, maximum=31)
        if self.minimum_iv_total is not None:
            _integer(self.minimum_iv_total, name="Minimum total IV", minimum=0, maximum=186)


@dataclass(frozen=True)
class CatchPolicy:
    auto_catch: bool = False
    create_pre_catch_state: bool = True
    save_after_catch: bool = False
    ball_priority: tuple[str, ...] = DEFAULT_BALL_PRIORITY
    prefer_quick_ball_first_turn: bool = True
    allow_master_ball: bool = False
    max_ball_attempts: int = 20
    max_reload_recoveries: int = 2

    def __post_init__(self):
        object.__setattr__(self, "ball_priority", validate_ball_priority(
            self.ball_priority, allow_master_ball=self.allow_master_ball))
        _integer(self.max_ball_attempts, name="maximum ball attempts", minimum=1, maximum=999)
        _integer(self.max_reload_recoveries, name="maximum reload recoveries", minimum=0, maximum=10)
        # The live Y 1.5 guarded worker verifies its target, throw, outcome,
        # post-capture route and Field return directly.  It never creates or
        # reloads a save state, so a Wild shiny handoff must not be rejected
        # merely because this legacy backend preference is off.


@dataclass(frozen=True)
class TargetEvaluation:
    status: str
    target: bool
    classification: str
    reasons: tuple[str, ...] = ()
    targets: tuple[Mapping, ...] = ()
    reason: str = ""

    def as_dict(self) -> dict:
        return {"status": self.status, "target": self.target,
                "classification": self.classification,
                "reasons": list(self.reasons),
                "targets": [dict(row) for row in self.targets],
                "reason": self.reason}


def _ivs(pokemon: Mapping) -> tuple[int, ...] | None:
    values = pokemon.get("ivs") if isinstance(pokemon, Mapping) else None
    if not isinstance(values, Mapping):
        return None
    result = []
    for name in IV_NAMES:
        value = values.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 31:
            return None
        result.append(value)
    return tuple(result)


def evaluate_targets(decision: Mapping, policy: WildTargetPolicy) -> TargetEvaluation:
    """Evaluate only tracker-established current opponents using decoded PK6 IVs."""
    classification = str(decision.get("classification", "UNKNOWN"))
    opponents = decision.get("current_opponents")
    if classification not in {"SINGLE", "HORDE"} or not isinstance(opponents, list):
        return TargetEvaluation("UNKNOWN", False, classification,
                                reason="current opponent ownership is unresolved")
    expected = 1 if classification == "SINGLE" else 5
    if len(opponents) != expected:
        return TargetEvaluation("UNKNOWN", False, classification,
                                reason="current opponent count does not match classification")
    targets, aggregate = [], []
    for row in opponents:
        pokemon = row.get("pokemon") if isinstance(row, Mapping) else None
        if not isinstance(pokemon, Mapping) or not isinstance(pokemon.get("shiny"), bool):
            return TargetEvaluation("UNKNOWN", False, classification,
                                    reason="current opponent shiny status is incomplete")
        reasons = []
        if pokemon["shiny"]:
            reasons.append("SHINY")
        if classification == "SINGLE" and policy.catch_every_encounter:
            reasons.append("CATCH_EVERY_ENCOUNTER")
        if policy.minimum_iv_per_stat is not None or policy.minimum_iv_total is not None:
            ivs = _ivs(pokemon)
            if ivs is None:
                # A shiny is already a target without relying on IVs; otherwise
                # missing requested IV evidence cannot authorize Run.
                if not reasons:
                    return TargetEvaluation("UNKNOWN", False, classification,
                                            reason="enabled IV target could not be evaluated from all six IVs")
            else:
                minimum_pass = (policy.minimum_iv_per_stat is not None
                                and min(ivs) >= policy.minimum_iv_per_stat)
                total_pass = (policy.minimum_iv_total is not None
                              and sum(ivs) >= policy.minimum_iv_total)
                if minimum_pass and total_pass:
                    reasons.append("IV_MINIMUM_STAT_AND_TOTAL")
                elif minimum_pass:
                    reasons.append("IV_MINIMUM_STAT")
                elif total_pass:
                    reasons.append("IV_TOTAL")
        if reasons:
            item = {"slot": row.get("slot"), "fingerprint": row.get("fingerprint"),
                    "pokemon": dict(pokemon), "reasons": reasons}
            targets.append(item)
            for reason in reasons:
                if reason not in aggregate:
                    aggregate.append(reason)
    return TargetEvaluation("TARGET" if targets else "NON_TARGET", bool(targets),
                            classification, tuple(aggregate), tuple(targets),
                            "target criteria passed" if targets else "no enabled target criterion passed")


class CatchBackend(Protocol):
    def capabilities(self) -> Mapping: ...
    def verify_target(self, target: Mapping) -> bool: ...
    def create_save_state(self, target: Mapping) -> object: ...
    def verify_save_state(self, checkpoint: object) -> bool: ...
    def inventory(self) -> Mapping[str, int]: ...
    def first_turn(self) -> bool: ...
    def wait_command_menu(self, target: Mapping) -> bool: ...
    def enter_ball_pocket(self) -> bool: ...
    def select_ball(self, ball: str) -> bool: ...
    def throw_ball(self, ball: str) -> bool: ...
    def await_result(self, target: Mapping) -> str: ...
    def verify_caught(self, target: Mapping) -> bool: ...
    def reload_save_state(self, checkpoint: object) -> bool: ...
    def reestablish_target(self, target: Mapping) -> bool: ...
    def save_in_game(self) -> bool: ...
    def release_all(self) -> None: ...


REQUIRED_LIVE_CAPABILITIES = (
    "save_state_create_verify", "ball_inventory", "ball_menu_cursor",
    "catch_result_state", "target_battle_identity",
)


class UnavailableXYCatchBackend:
    """Production guard until X/Y catch/menu/save-state signals are verified."""
    def capabilities(self) -> Mapping:
        return {"ready": False, "missing": list(REQUIRED_LIVE_CAPABILITIES),
                "reason": "X/Y ball-menu, catch-result and save-state verification signals are unresolved"}
    def release_all(self): pass


class AutoCatchController:
    """Bounded, ball-only catching state machine over a verified backend."""
    def __init__(self, backend: CatchBackend, *, stop: Callable[[], bool] = lambda: False,
                 history_updater: Callable[[str, str], object] | None = None):
        self.backend, self.stop, self.history_updater = backend, stop, history_updater

    @staticmethod
    def _result(status: str, **values) -> dict:
        return {"status": status, **values}

    @staticmethod
    def _choose_ball(policy: CatchPolicy, inventory: Mapping[str, int], *, first_turn: bool) -> str | None:
        candidates = list(policy.ball_priority)
        if first_turn and policy.prefer_quick_ball_first_turn and "Quick Ball" in candidates:
            candidates.remove("Quick Ball"); candidates.insert(0, "Quick Ball")
        for ball in candidates:
            if ball == "Master Ball" and not policy.allow_master_ball:
                continue
            quantity = inventory.get(ball)
            if isinstance(quantity, int) and not isinstance(quantity, bool) and quantity > 0:
                return ball
        return None

    def run(self, *, evaluation: TargetEvaluation, catch_policy: CatchPolicy,
            encounter: Mapping, history_event_ids: Sequence[str] = ()) -> Mapping:
        attempts, reloads, used = 0, 0, []
        try:
            if not evaluation.target:
                return self._result("NOT_TARGET", attempts=0)
            if evaluation.classification != "SINGLE":
                return self._result("PRESERVED_HORDE_TARGET", reason="Auto Catch is disabled for Hordes", attempts=0)
            if not catch_policy.auto_catch:
                return self._result("PRESERVED_TARGET", reason="Auto Catch is disabled", attempts=0)
            if self.stop():
                return self._result("USER_STOPPED", attempts=0)
            capabilities = self.backend.capabilities()
            if capabilities.get("ready") is not True:
                return self._result("AUTO_CATCH_UNAVAILABLE", reason=capabilities.get("reason"),
                                    missing=list(capabilities.get("missing") or ()), attempts=0,
                                    gameplay_input_sent=False)
            target = evaluation.targets[0]
            if not self.backend.verify_target(target):
                return self._result("TARGET_IDENTITY_UNCERTAIN", attempts=0)
            checkpoint = self.backend.create_save_state(target)
            if checkpoint is None or not self.backend.verify_save_state(checkpoint):
                return self._result("SAVE_STATE_UNVERIFIED", attempts=0)
            for event_id in history_event_ids:
                if self.history_updater:
                    self.history_updater(event_id, "CATCH PENDING")
            first_turn = bool(self.backend.first_turn())
            while attempts < catch_policy.max_ball_attempts:
                if self.stop():
                    return self._result("USER_STOPPED", attempts=attempts, balls_used=used)
                if not self.backend.verify_target(target):
                    return self._result("TARGET_IDENTITY_UNCERTAIN", attempts=attempts, balls_used=used)
                if not self.backend.wait_command_menu(target):
                    return self._result("MENU_ERROR", attempts=attempts, balls_used=used)
                inventory = self.backend.inventory()
                ball = self._choose_ball(catch_policy, inventory, first_turn=first_turn)
                if ball is None:
                    return self._result("NO_BALLS", reason="No configured Poké Balls available",
                                        attempts=attempts, balls_used=used)
                if not self.backend.enter_ball_pocket() or not self.backend.select_ball(ball):
                    return self._result("MENU_ERROR", attempts=attempts, balls_used=used)
                if not self.backend.verify_target(target) or not self.backend.throw_ball(ball):
                    return self._result("TARGET_IDENTITY_UNCERTAIN", attempts=attempts, balls_used=used)
                attempts += 1; used.append(ball); first_turn = False
                outcome = self.backend.await_result(target)
                if outcome not in CATCH_OUTCOMES:
                    outcome = "UNKNOWN"
                if outcome == "CAUGHT":
                    if not self.backend.verify_caught(target):
                        return self._result("OUTCOME_UNKNOWN", attempts=attempts, balls_used=used)
                    for event_id in history_event_ids:
                        if self.history_updater:
                            self.history_updater(event_id, "CAUGHT — VERIFIED")
                    if catch_policy.save_after_catch and not self.backend.save_in_game():
                        return self._result("CAUGHT_SAVE_UNVERIFIED", attempts=attempts, balls_used=used,
                                            caught=True)
                    return self._result("CAUGHT_VERIFIED", attempts=attempts, balls_used=used,
                                        ball_used=ball, caught=True)
                if outcome == "BROKE_FREE":
                    continue
                if outcome in {"TARGET_FAINTED", "PLAYER_WIPED", "PLAYER_PARTY_WIPED", "TARGET_FLED",
                               "TARGET_LOST_UNCLASSIFIED"}:
                    if reloads >= catch_policy.max_reload_recoveries:
                        return self._result("RECOVERY_LIMIT_REACHED", outcome=outcome,
                                            attempts=attempts, balls_used=used)
                    reloads += 1
                    if (not self.backend.reload_save_state(checkpoint)
                            or not self.backend.reestablish_target(target)
                            or not self.backend.verify_target(target)):
                        return self._result("RELOAD_RECOVERY_UNVERIFIED", outcome=outcome,
                                            attempts=attempts, balls_used=used)
                    first_turn = bool(self.backend.first_turn())
                    continue
                if outcome == "NO_BALLS":
                    return self._result("NO_BALLS", attempts=attempts, balls_used=used)
                return self._result(outcome, attempts=attempts, balls_used=used)
            return self._result("ATTEMPT_LIMIT_REACHED", attempts=attempts, balls_used=used)
        finally:
            self.backend.release_all()


# Backward-compatible scaffold name used by old tests/imports.
class CatchController:
    def __init__(self, profile): self.profile = profile
    def catch(self, observation, *, auto_catch=False):
        if observation.encounter_type != "SINGLE":
            return {"status": "HANDOFF", "reason": "Auto Catch is disabled for hordes"}
        if not auto_catch:
            return {"status": "HANDOFF", "reason": "manual catch requested"}
        return {"status": "AUTO_CATCH_UNAVAILABLE",
                "reason": "verified live catching backend is unavailable", "gameplay_input_sent": False}
