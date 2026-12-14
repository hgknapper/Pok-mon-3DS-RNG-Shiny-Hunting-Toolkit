"""Research-only XY battle-Bag position mapping and navigation planning.

This module calculates geometry from the live Items-pocket order. It never
sends controller input and is intentionally not wired to ball throwing.
Cross-page navigation is marked as requiring live landing-position validation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from .encounter_catching import XY_LEGAL_BALLS, parse_xy_items_pocket

BALL_RESERVE_QUANTITY = 3


@dataclass(frozen=True)
class BallPosition:
    item_id: int
    name: str
    quantity: int
    inventory_slot: int
    ordinal: int
    page: int
    row: int
    column: int
    eligible: bool


@dataclass(frozen=True)
class NavigationPlan:
    actions: tuple[str, ...]
    verified: bool
    reason: str | None = None


@dataclass(frozen=True)
class PocketCursor:
    """Observed cursor geometry; page is one-based, row is one-based."""
    page: int
    row: int
    column: int
    item_id: int | None = None


def _step(cursor: PocketCursor, action: str) -> PocketCursor | None:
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
    return PocketCursor(page, row, column)


def calculate_positions(records: Iterable[Mapping], *, allow_master_ball: bool = False,
                        exclude_zero: bool = True) -> tuple[BallPosition, ...]:
    """Map positive legal inventory records in stored order to Bag geometry.

    The observed layout is row-major: positions 1/2 are row 0, 3/4 row 1,
    and 5/6 row 2. Zero-quantity records are excluded by default because the
    game does not display unavailable entries; callers may disable filtering
    while researching a new layout. Master Ball remains in its physical slot,
    but is ineligible unless explicitly enabled.
    """
    result = []
    for record in records:
        item_id = int(record["item_id"])
        quantity = int(record["quantity"])
        if item_id not in XY_LEGAL_BALLS:
            continue
        if exclude_zero and quantity <= 0:
            continue
        ordinal = len(result)
        result.append(BallPosition(
            item_id=item_id,
            name=str(record.get("name", XY_LEGAL_BALLS[item_id])),
            quantity=quantity,
            inventory_slot=int(record.get("slot_index", record.get("inventory_slot", -1))),
            ordinal=ordinal,
            page=ordinal // 6 + 1,
            row=(ordinal % 6) // 2 + 1,
            column=ordinal % 2,
            eligible=quantity > 0 and (item_id != 1 or allow_master_ball),
        ))
    return tuple(result)


def positions_from_raw(raw: bytes, *, allow_master_ball: bool = False,
                      exclude_zero: bool = True) -> tuple[BallPosition, ...]:
    return calculate_positions(parse_xy_items_pocket(raw),
                                allow_master_ball=allow_master_ball,
                                exclude_zero=exclude_zero)


def verify_ball_consumption(before_records: Iterable[Mapping],
                            after_records: Iterable[Mapping],
                            item_id: int) -> dict:
    """Verify that one specific ball was consumed by a proposed throw.

    Keyboard delivery is not evidence that the game accepted a Bag selection.
    The Items-pocket layout is already used by the supervised worker, so an
    exact quantity change for the selected item is a small, bounded proof that
    an in-game use occurred.  This deliberately says nothing about capture
    success; it only gates entry to the post-throw outcome monitor.
    """
    def quantities(records):
        result: dict[int, int] = {}
        for record in records:
            try:
                key = int(record["item_id"])
                quantity = int(record["quantity"])
            except (KeyError, TypeError, ValueError):
                continue
            result[key] = result.get(key, 0) + quantity
        return result

    target = int(item_id)
    before = quantities(before_records)
    after = quantities(after_records)
    before_quantity = before.get(target)
    after_quantity = after.get(target, 0)
    evidence = {
        "item_id": target,
        "before_quantity": before_quantity,
        "after_quantity": after_quantity,
    }
    if before_quantity is None or before_quantity <= 0:
        return {"state": "BALL_NOT_PRESENT_BEFORE_THROW", **evidence}
    if after_quantity == before_quantity - 1:
        return {"state": "BALL_CONSUMPTION_VERIFIED", **evidence}
    if after_quantity == before_quantity:
        return {"state": "BALL_QUANTITY_UNCHANGED", **evidence}
    return {"state": "BALL_QUANTITY_UNEXPECTED", **evidence}


def reserve_eligible_positions(positions: Sequence[BallPosition], *, minimum=BALL_RESERVE_QUANTITY + 1):
    """Return usable balls while preserving their physical Bag order.

    Geometry is calculated before this filter; reserving low-quantity balls
    must never renumber or hide their Bag positions.
    """
    return tuple(p for p in positions if p.eligible and p.quantity >= int(minimum))


def next_reserve_ball(positions: Sequence[BallPosition], current_item_id: int):
    """Find the next reserve-safe ball after the current item, without wrap."""
    ordered = tuple(positions)
    try:
        start = next(i for i, p in enumerate(ordered) if p.item_id == int(current_item_id))
    except (StopIteration, TypeError, ValueError):
        return None
    for candidate in ordered[start + 1:]:
        if candidate.eligible and candidate.quantity >= BALL_RESERVE_QUANTITY + 1:
            return candidate
    return None


def plan_navigation(start: BallPosition, target: BallPosition) -> NavigationPlan:
    """Return safe conceptual movement for a known cursor position.

    Page transitions preserve row and the right/left column as confirmed by the
    operator. The caller must still observe and validate every resulting cursor
    state before continuing.
    """
    actions: list[str] = []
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
    # After a page transition the confirmed landing column is fixed by the
    # direction. The row is preserved; move vertically only after arrival.
    actions.extend(["DOWN"] * (target.row - start.row) if target.row >= start.row
                   else ["UP"] * (start.row - target.row))
    actions.extend(["RIGHT"] * (target.column - current_column) if target.column >= current_column
                   else ["LEFT"] * (current_column - target.column))
    return NavigationPlan(tuple(actions), True)


class XYBallPocketNavigator:
    """Fail-closed, callback-based navigator for supervised research.

    The callbacks own the existing controller, stop handling and menu/state
    checks. This class never presses A and is not connected to production
    AutoCatchController.
    """
    def __init__(self, *, send_direction, observe_cursor, pocket_ready,
                 stop_requested=lambda: False):
        self.send_direction = send_direction
        self.observe_cursor = observe_cursor
        self.pocket_ready = pocket_ready
        self.stop_requested = stop_requested

    def navigate(self, start: PocketCursor, target: BallPosition) -> dict:
        if not self.pocket_ready():
            return {"status": "POCKET_UNVERIFIED", "gameplay_input_sent": False}
        current = start
        for action in plan_navigation(
                BallPosition(0, "", 0, -1, 0, current.page, current.row, current.column, False),
                target).actions:
            if self.stop_requested():
                return {"status": "STOPPED", "gameplay_input_sent": False}
            expected = _step(current, action)
            if expected is None or not self.send_direction(action):
                return {"status": "INPUT_OR_BOUNDARY_ERROR", "gameplay_input_sent": False}
            observed = self.observe_cursor()
            if observed is None or (observed.page, observed.row, observed.column) != (
                    expected.page, expected.row, expected.column):
                return {"status": "POSITION_UNVERIFIED", "gameplay_input_sent": True}
            current = PocketCursor(observed.page, observed.row, observed.column, observed.item_id)
        final = self.observe_cursor()
        if final is None or final.item_id != target.item_id:
            return {"status": "TARGET_UNVERIFIED", "gameplay_input_sent": True}
        return {"status": "HIGHLIGHTED", "gameplay_input_sent": True,
                "page": final.page, "row": final.row, "column": final.column,
                "item_id": final.item_id}

    def open_and_highlight(self, *, enter_pocket, target: BallPosition) -> dict:
        """Run an established, externally-verified pocket-open callback, then navigate.

        ``enter_pocket`` owns battle-menu BAG selection, RIGHT, A, and all
        state checks. This method never implements or guesses those controls.
        """
        if self.stop_requested() or not self.pocket_ready():
            return {"status": "POCKET_UNVERIFIED", "gameplay_input_sent": False}
        if not enter_pocket():
            return {"status": "POCKET_OPEN_FAILED", "gameplay_input_sent": False}
        observed = self.observe_cursor()
        if observed is None:
            return {"status": "INITIAL_CURSOR_UNKNOWN", "gameplay_input_sent": True}
        return self.navigate(observed, target)


class XYAutoCatchBagNavigator:
    """Guarded Bag → Poké Balls navigation, with throwing kept behind gates.

    All callbacks are supplied by the existing controller/state observer. This
    class does not know keyboard mappings and never presses A by itself unless
    the caller explicitly invokes a staged method.
    """
    def __init__(self, *, command_ready, navigate_to_bag, press_a,
                 observe_bag_open, send_right, observe_ball_pocket_selected,
                 observe_ball_pocket, pocket_navigator: XYBallPocketNavigator,
                 stop_requested=lambda: False):
        self.command_ready = command_ready
        self.navigate_to_bag = navigate_to_bag
        self.press_a = press_a
        self.observe_bag_open = observe_bag_open
        self.send_right = send_right
        self.observe_ball_pocket_selected = observe_ball_pocket_selected
        self.observe_ball_pocket = observe_ball_pocket
        self.pocket_navigator = pocket_navigator
        self.stop_requested = stop_requested

    def open_ball_pocket(self) -> dict:
        """Perform BAG → A → RIGHT → A with a verification barrier at each stage."""
        if self.stop_requested() or not self.command_ready():
            return {"status": "COMMAND_MENU_UNVERIFIED", "gameplay_input_sent": False}
        if not self.navigate_to_bag():
            return {"status": "BAG_SELECTION_FAILED", "gameplay_input_sent": False}
        if self.stop_requested() or not self.press_a() or not self.observe_bag_open():
            return {"status": "BAG_OPEN_UNVERIFIED", "gameplay_input_sent": True}
        if self.stop_requested() or not self.send_right() or not self.observe_ball_pocket_selected():
            return {"status": "BALL_POCKET_SELECTION_UNVERIFIED", "gameplay_input_sent": True}
        if self.stop_requested() or not self.press_a() or not self.observe_ball_pocket():
            return {"status": "BALL_POCKET_OPEN_UNVERIFIED", "gameplay_input_sent": True}
        return {"status": "BALL_POCKET_OPEN", "gameplay_input_sent": True}

    def open_and_highlight(self, *, target: BallPosition, initial_cursor=None) -> dict:
        opened = self.open_ball_pocket()
        if opened["status"] != "BALL_POCKET_OPEN":
            return opened
        inventory_result = initial_cursor() if callable(initial_cursor) else initial_cursor
        if inventory_result is None:
            return {"status": "INITIAL_CURSOR_UNKNOWN", "gameplay_input_sent": True}
        if isinstance(inventory_result, tuple) and len(inventory_result) == 2:
            start, positions = inventory_result
        else:
            return {"status": "INVENTORY_POSITION_UNKNOWN", "gameplay_input_sent": True}
        result = self.pocket_navigator.navigate(start, target)
        result["inventory_positions"] = len(positions)
        return result

    def select_and_throw(self, *, target: BallPosition, verify_highlight,
                         verify_selected_state, verify_throw_state) -> dict:
        """Separate guarded A/A stage; no A is sent unless each gate passes."""
        if self.stop_requested() or not verify_highlight(target):
            return {"status": "HIGHLIGHT_UNVERIFIED", "gameplay_input_sent": False}
        if not self.press_a() or not verify_selected_state():
            return {"status": "BALL_SELECTION_UNVERIFIED", "gameplay_input_sent": True}
        if self.stop_requested() or not self.press_a() or not verify_throw_state():
            return {"status": "BALL_THROW_UNVERIFIED", "gameplay_input_sent": True}
        return {"status": "BALL_THROW_STARTED", "gameplay_input_sent": True}
