"""Guarded ORAS catch backend using the live pocket order.

This adapter deliberately contains no game-specific cursor RAM assumption. A
caller supplies the existing GDB owner, input controller, and supervised Bag
anchor. Every consequential action remains behind an observation callback.
"""
from __future__ import annotations

from typing import Callable, Mapping

from .encounter_catching import ORAS_ITEMS_BASE, ORAS_ITEMS_LENGTH
from .oras_ball_position import ORASBallPocketNavigator, ORASPocketCursor, read_live_snapshot


class ORASCatchBackend:
    """Callback adapter for ``AutoCatchController``.

    The callbacks are intentionally explicit so an ORAS UI reader cannot be
    silently replaced by a stale XY implementation. Missing callbacks keep
    the backend unavailable and therefore send zero gameplay input.
    """
    def __init__(self, *, read, send_direction=None, press_a=None,
                 pocket_ready=None, observe_cursor=None, opening_anchor=None,
                 category_anchor=None,
                 open_bag=None, wait_command_menu=None, verify_target=None,
                 first_turn=None, await_result=None, verify_caught=None,
                 create_save_state=None, verify_save_state=None,
                 reload_save_state=None, reestablish_target=None,
                 save_in_game=None, release_all=None, allow_master_ball=False,
                 reserve=0, verify_ball_consumption=None):
        self.read = read
        self.send_direction = send_direction
        self.press_a = press_a
        self.pocket_ready = pocket_ready
        self.observe_cursor = observe_cursor
        self.opening_anchor = opening_anchor
        self.category_anchor = category_anchor
        self.open_bag = open_bag
        self.wait_command_menu_cb = wait_command_menu
        self.verify_target_cb = verify_target
        self.first_turn_cb = first_turn
        self.await_result_cb = await_result
        self.verify_caught_cb = verify_caught
        self.create_save_state_cb = create_save_state
        self.verify_save_state_cb = verify_save_state
        self.reload_save_state_cb = reload_save_state
        self.reestablish_target_cb = reestablish_target
        self.save_in_game_cb = save_in_game
        self.release_all_cb = release_all or (lambda: None)
        self.verify_ball_consumption_cb = verify_ball_consumption
        self.allow_master_ball = allow_master_ball
        self.reserve = reserve
        self._before_inventory = None
        self._selected = None

    def capabilities(self) -> Mapping:
        required = {
            "ball_inventory": self.read is not None,
            "ball_menu_cursor": self.opening_anchor is not None and self.pocket_ready is not None,
            "bag_category_route": self.category_anchor == "LAST_USED_ITEM" and self.send_direction is not None,
            "catch_result_state": self.await_result_cb is not None,
            "target_battle_identity": self.verify_target_cb is not None,
            "save_state_create_verify": self.create_save_state_cb is not None and self.verify_save_state_cb is not None,
            "ball_consumption": self.verify_ball_consumption_cb is not None,
        }
        missing = [name for name, present in required.items() if not present]
        return {"ready": not missing, "missing": missing,
                "reason": "ORAS callback gate incomplete" if missing else "ORAS callback gate ready"}

    def verify_target(self, target):
        return bool(self.verify_target_cb and self.verify_target_cb(target))

    def create_save_state(self, target):
        return self.create_save_state_cb(target) if self.create_save_state_cb else None

    def verify_save_state(self, checkpoint):
        return bool(self.verify_save_state_cb and self.verify_save_state_cb(checkpoint))

    def inventory(self):
        snapshot = read_live_snapshot(self.read, allow_master_ball=self.allow_master_ball,
                                      reserve=self.reserve)
        if snapshot.get("status") != "ORAS_BALL_INVENTORY_STABLE":
            return {}
        self._before_inventory = snapshot
        return snapshot.get("inventory", {})

    def first_turn(self):
        return bool(self.first_turn_cb and self.first_turn_cb())

    def wait_command_menu(self, target):
        return bool(self.wait_command_menu_cb and self.wait_command_menu_cb(target))

    def enter_ball_pocket(self):
        if not self.open_bag or not self.open_bag():
            return False
        if self.category_anchor == "LAST_USED_ITEM":
            from .oras_ball_position import oras_bag_category_plan
            plan = oras_bag_category_plan(anchor=self.category_anchor)
            if plan.get("status") != "ORAS_CATEGORY_PLAN" or not self.send_direction:
                return False
            for action in plan["actions"]:
                if not self.send_direction(action):
                    return False
            if not self.press_a or not self.press_a():
                return False
        return bool(self.pocket_ready and self.pocket_ready())

    def select_ball(self, ball):
        if not self._before_inventory or not self.send_direction or not self.opening_anchor:
            return False
        target = next((row for row in self._before_inventory.get("positions", ())
                       if row.get("name") == ball and row.get("eligible")), None)
        if not target:
            return False
        # The stronger observer-backed route is preferred when available.
        from .oras_ball_position import ORASBallPosition
        target_position = ORASBallPosition(**target)
        if self.observe_cursor:
            nav = ORASBallPocketNavigator(
                send_direction=self.send_direction,
                observe_cursor=self.observe_cursor,
                pocket_ready=self.pocket_ready)
            result = nav.navigate(self.opening_anchor, target_position)
        else:
            nav = ORASBallPocketNavigator(
                send_direction=self.send_direction,
                observe_cursor=lambda: None,
                pocket_ready=self.pocket_ready)
            result = nav.navigate_from_verified_anchor(
                target_position, anchor=self.opening_anchor,
                inventory_stable=self._before_inventory.get("stable", False))
        self._selected = ball if result.get("status") in {"HIGHLIGHTED", "HIGHLIGHTED_BY_ORDER"} else None
        return self._selected == ball

    def throw_ball(self, ball):
        if ball != self._selected or not self.press_a:
            return False
        # ORAS opens a selected ball's detail page first; a second A confirms
        # the visible USE action.  Never collapse this into one unverified
        # press, since the first press does not consume inventory.
        if not self.press_a():
            return False
        if not self.press_a():
            return False
        if self.verify_ball_consumption_cb is not None:
            return bool(self.verify_ball_consumption_cb(ball))
        # Without an inventory-decrement observer the throw is unverified.
        return False

    def await_result(self, target):
        return self.await_result_cb(target) if self.await_result_cb else "UNKNOWN"

    def verify_caught(self, target):
        return bool(self.verify_caught_cb and self.verify_caught_cb(target))

    def reload_save_state(self, checkpoint):
        return bool(self.reload_save_state_cb and self.reload_save_state_cb(checkpoint))

    def reestablish_target(self, target):
        return bool(self.reestablish_target_cb and self.reestablish_target_cb(target))

    def save_in_game(self):
        return bool(self.save_in_game_cb and self.save_in_game_cb())

    def release_all(self):
        self.release_all_cb()
