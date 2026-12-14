"""ORAS Poké Ball ordering derived from the live Items pocket.

This mirrors the XY geometry helper while keeping the AS cursor observation
separate.  It calculates the displayed row/column from the currently positive
legal ball records; it never converts a row into a Bag input without a live
cursor observation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping
import hashlib

from .encounter_catching import ORAS_LEGAL_BALLS, parse_oras_items_pocket


@dataclass(frozen=True)
class ORASBallPosition:
    item_id: int
    name: str
    quantity: int
    inventory_slot: int
    ordinal: int
    page: int
    row: int
    column: int
    eligible: bool


def plan_navigation(start: ORASBallPosition, target: ORASBallPosition) -> tuple[str, ...]:
    """Return conceptual D-pad moves between known ORAS pocket positions.

    Like the XY planner, this uses the live item order only; it does not claim
    that the Bag opened at a particular row or that a cursor moved correctly.
    A caller must supply a verified starting position and re-read the cursor
    after every action before authorizing A.
    """
    actions = []
    if start.page < target.page:
        if start.column == 0:
            actions.append("RIGHT")
        actions.extend(["RIGHT"] * (target.page - start.page))
        current_column = 1
    elif start.page > target.page:
        if start.column == 1:
            actions.append("LEFT")
        actions.extend(["LEFT"] * (start.page - target.page))
        current_column = 0
    else:
        current_column = start.column
    if target.row > start.row:
        actions.extend(["DOWN"] * (target.row - start.row))
    elif target.row < start.row:
        actions.extend(["UP"] * (start.row - target.row))
    if target.column > current_column:
        actions.extend(["RIGHT"] * (target.column - current_column))
    elif target.column < current_column:
        actions.extend(["LEFT"] * (current_column - target.column))
    return tuple(actions)


def single_page_normalized_plan(target: ORASBallPosition,
                                *, max_items: int = 6) -> dict:
    """Plan a conservative one-page reset from an unknown retained cursor.

    Repeated UP/LEFT is only safe when the live pocket is known to occupy one
    page.  The result remains a plan and never authorizes A by itself.
    """
    if target.page != 1 or target.ordinal >= max_items:
        return {"status": "UNKNOWN", "reason": "pocket is not provably one page",
                "actions": (), "input_authorized": False}
    actions = ("UP", "UP", "UP", "LEFT", "LEFT", "LEFT")
    if target.row > 1:
        actions += ("DOWN",) * (target.row - 1)
    if target.column:
        actions += ("RIGHT",)
    return {"status": "ORAS_SINGLE_PAGE_PLAN", "actions": actions,
            "target": target.name, "input_authorized": False,
            "requires_post_move_identity_check": True}


def calculate_positions(records: Iterable[Mapping], *, allow_master_ball: bool = False,
                        reserve: int = 0) -> tuple[ORASBallPosition, ...]:
    result = []
    # Some AS inventory snapshots expose mirrored/stale records for the same
    # item at later offsets.  A displayed pocket contains one row per item;
    # merge repeated IDs while preserving the first positive record's order.
    merged = {}
    for record in records:
        item_id = int(record["item_id"])
        quantity = int(record["quantity"])
        if item_id not in ORAS_LEGAL_BALLS or quantity <= 0:
            continue
        if item_id in merged:
            merged[item_id]["quantity"] += quantity
            continue
        merged[item_id] = {
            "item_id": item_id,
            "name": str(record.get("name", ORAS_LEGAL_BALLS[item_id])),
            "quantity": quantity,
            "slot_index": int(record.get("slot_index", -1)),
        }
    for record in merged.values():
        item_id = record["item_id"]
        quantity = record["quantity"]
        ordinal = len(result)
        result.append(ORASBallPosition(
            item_id=item_id,
            name=record["name"],
            quantity=quantity,
            inventory_slot=record["slot_index"],
            ordinal=ordinal,
            page=ordinal // 6 + 1,
            row=(ordinal % 6) // 2 + 1,
            column=ordinal % 2,
            eligible=quantity > reserve and (item_id != 1 or allow_master_ball),
        ))
    return tuple(result)


def positions_from_raw(raw: bytes, *, allow_master_ball: bool = False,
                      reserve: int = 0) -> tuple[ORASBallPosition, ...]:
    return calculate_positions(parse_oras_items_pocket(raw),
                                allow_master_ball=allow_master_ball,
                                reserve=reserve)


def read_live_snapshot(read, *, allow_master_ball: bool = False,
                       reserve: int = 0, samples: int = 2,
                       interval: float = 0.0) -> dict:
    """Read and validate the live ORAS ball pocket without selecting an item.

    The returned order is the order represented by the positive inventory
    records, and geometry is only a display aid.  It is deliberately not a
    Bag cursor claim: callers still need a separately verified cursor before
    sending a selection input.
    """
    if samples < 2 or samples > 5:
        raise ValueError("samples must be between 2 and 5")
    observations = []
    for _ in range(samples):
        raw = read(0x08C6EC70, 0xC00)
        records = parse_oras_items_pocket(raw)
        material = repr(tuple((r["item_id"], r["quantity"], r["slot_index"])
                              for r in records)).encode()
        observations.append({
            "sha256": hashlib.sha256(material).hexdigest(),
            "records": records,
        })
        if interval:
            import time
            time.sleep(interval)
    stable = len({o["sha256"] for o in observations}) == 1
    records = observations[-1]["records"]
    positions = calculate_positions(records, allow_master_ball=allow_master_ball,
                                    reserve=reserve)
    return {
        "status": "ORAS_BALL_INVENTORY_STABLE" if stable else "ORAS_BALL_INVENTORY_UNSTABLE",
        "stable": stable,
        "records": records,
        "positions": tuple(p.__dict__ for p in positions),
        "inventory": {p.name: p.quantity for p in positions},
        "eligible": [p.name for p in positions if p.eligible],
        "cursor_verified": False,
        "input_authorized": False,
        "samples": [{"sha256": o["sha256"]} for o in observations],
    }



@dataclass(frozen=True)
class ORASPocketCursor:
    """Operator-verified current Bag position; no RAM cursor claim."""
    page: int
    row: int
    column: int
    item_id: int | None = None


def _step_cursor(cursor: ORASPocketCursor, action: str):
    page, row, column = cursor.page, cursor.row, cursor.column
    if action == "DOWN" and row < 3:
        row += 1
    elif action == "UP" and row > 1:
        row -= 1
    elif action == "RIGHT" and column == 0:
        column = 1
    elif action == "LEFT" and column == 1:
        column = 0
    elif action == "RIGHT" and column == 1:
        page += 1
    elif action == "LEFT" and column == 0 and page > 1:
        page -= 1
    else:
        return None
    return ORASPocketCursor(page, row, column)


class ORASBallPocketNavigator:
    """XY-style order navigator using an operator-verified initial cursor.

    ORAS inventory order supplies the physical row/column geometry. The
    initial highlighted item and each post-input item are supplied by a
    supervised observer; no unverified RAM cursor byte is used.
    """
    def __init__(self, *, send_direction, observe_cursor, pocket_ready,
                 stop_requested=lambda: False):
        self.send_direction = send_direction
        self.observe_cursor = observe_cursor
        self.pocket_ready = pocket_ready
        self.stop_requested = stop_requested

    def navigate(self, start: ORASPocketCursor, target: ORASBallPosition) -> dict:
        if self.stop_requested() or not self.pocket_ready():
            return {"status": "POCKET_UNVERIFIED", "gameplay_input_sent": False}
        current = start
        start_position = ORASBallPosition(0, "", 0, -1, 0, current.page,
                                          current.row, current.column, False)
        actions = plan_navigation(start_position, target)
        for action in actions:
            if self.stop_requested():
                return {"status": "STOPPED", "gameplay_input_sent": False}
            expected = _step_cursor(current, action)
            if expected is None or not self.send_direction(action):
                return {"status": "INPUT_OR_BOUNDARY_ERROR",
                        "gameplay_input_sent": False}
            observed = self.observe_cursor()
            if observed is None or (observed.page, observed.row, observed.column) != (
                    expected.page, expected.row, expected.column):
                return {"status": "POSITION_UNVERIFIED",
                        "gameplay_input_sent": True}
            current = ORASPocketCursor(observed.page, observed.row,
                                       observed.column, observed.item_id)
        final = self.observe_cursor()
        if final is None or final.item_id != target.item_id:
            return {"status": "TARGET_UNVERIFIED", "gameplay_input_sent": bool(actions)}
        return {"status": "HIGHLIGHTED", "gameplay_input_sent": bool(actions),
                "page": final.page, "row": final.row,
                "column": final.column, "item_id": final.item_id}

    def navigate_from_verified_anchor(self, target: ORASBallPosition, *,
                                      anchor: ORASPocketCursor,
                                      inventory_stable: bool = True) -> dict:
        """Navigate using the XY order-mapped method.

        ``anchor`` is an operator-verified highlighted row when the pocket is
        opened.  The displayed inventory order supplies the target geometry;
        no RAM cursor byte is consulted.  This is intentionally a separate
        entry point so callers cannot accidentally treat an unverified Bag
        opening as an anchor.  When a post-input observer is available,
        :meth:`navigate` remains the stronger gate.
        """
        if not inventory_stable:
            return {"status": "POCKET_UNVERIFIED", "gameplay_input_sent": False}
        if self.stop_requested() or not self.pocket_ready():
            return {"status": "POCKET_UNVERIFIED", "gameplay_input_sent": False}
        start = ORASBallPosition(0, "", 0, -1, 0, anchor.page,
                                 anchor.row, anchor.column, False)
        actions = plan_navigation(start, target)
        for action in actions:
            if self.stop_requested():
                return {"status": "STOPPED", "gameplay_input_sent": False}
            if _step_cursor(anchor, action) is None or not self.send_direction(action):
                return {"status": "INPUT_OR_BOUNDARY_ERROR",
                        "gameplay_input_sent": bool(actions)}
            anchor = _step_cursor(anchor, action)
            if not self.pocket_ready():
                return {"status": "POCKET_LOST", "gameplay_input_sent": True}
        return {"status": "HIGHLIGHTED_BY_ORDER", "gameplay_input_sent": bool(actions),
                "page": anchor.page, "row": anchor.row,
                "column": anchor.column, "item_id": target.item_id,
                "verification": "operator_anchor_plus_stable_inventory_order"}


def oras_bag_category_plan(*, anchor: str, target: str = "POKE_BALLS") -> dict:
    """Return the supervised ORAS Bag-category route.

    On the verified AS battle UI, opening Bag retains the ``LAST USED ITEM``
    category.  The route to Poké Balls is two rows up and one column right.
    This is an order/UI plan, not a cursor-RAM claim.
    """
    if anchor != "LAST_USED_ITEM" or target != "POKE_BALLS":
        return {"status": "UNKNOWN", "actions": (), "input_authorized": False}
    return {"status": "ORAS_CATEGORY_PLAN", "actions": ("UP", "UP", "RIGHT"),
            "anchor": anchor, "target": target, "input_authorized": False}

def selection_plan(snapshot: Mapping, preferred: Iterable[str]) -> dict:
    """Resolve preferred ball names to the live displayed order.

    This is intentionally a plan only.  It refuses to authorize input until a
    separate live cursor reader proves the highlighted row and its ownership.
    """
    if snapshot.get("status") != "ORAS_BALL_INVENTORY_STABLE":
        return {"status": "UNKNOWN", "reason": "unstable ORAS inventory",
                "input_authorized": False}
    by_name = {p.get("name"): p for p in snapshot.get("positions", ())}
    selected = []
    for name in preferred:
        row = by_name.get(str(name))
        if row and row.get("eligible"):
            selected.append(dict(row))
    return {"status": "ORAS_BALL_SELECTION_PLAN", "selected": selected,
            "cursor_verified": bool(snapshot.get("cursor_verified")),
            "input_authorized": False}


def exact_ball_consumption(before: Mapping, after: Mapping, item_id: int) -> bool:
    """An unstable/absent snapshot must never count as a successful throw."""
    from .xy_ball_position import verify_ball_consumption
    if item_id not in ORAS_LEGAL_BALLS:
        return False
    if any(s.get('status') != 'ORAS_BALL_INVENTORY_STABLE'
           or s.get('stable') is not True or 'records' not in s
           for s in (before, after)):
        return False
    return verify_ball_consumption(before['records'], after['records'], item_id)[
        'state'] == 'BALL_CONSUMPTION_VERIFIED'
