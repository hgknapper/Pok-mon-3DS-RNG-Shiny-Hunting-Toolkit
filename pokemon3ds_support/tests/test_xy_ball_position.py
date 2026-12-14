import struct
import unittest

from pokemon3ds_support.encounter_catching import XY_ITEMS_LENGTH
from pokemon3ds_support.xy_ball_position import (PocketCursor, XYBallPocketNavigator,
                                                  XYAutoCatchBagNavigator, calculate_positions,
                                                  next_reserve_ball, plan_navigation,
                                                  positions_from_raw, reserve_eligible_positions,
                                                  verify_ball_consumption)


ORDER = [4, 12, 3, 2, 15, 1, 11, 14, 8, 6, 7, 9, 10, 13]


def records(order=ORDER):
    return [{"item_id": item, "quantity": 999, "slot_index": i} for i, item in enumerate(order)]


class BallPositionTests(unittest.TestCase):
    def test_fourteen_positions_match_verified_layout(self):
        positions = calculate_positions(records())
        self.assertEqual([(p.name, p.page, p.row, p.column) for p in positions], [
            ("Poké Ball", 1, 1, 0), ("Premier Ball", 1, 1, 1),
            ("Great Ball", 1, 2, 0), ("Ultra Ball", 1, 2, 1),
            ("Quick Ball", 1, 3, 0), ("Master Ball", 1, 3, 1),
            ("Luxury Ball", 2, 1, 0), ("Heal Ball", 2, 1, 1),
            ("Nest Ball", 2, 2, 0), ("Net Ball", 2, 2, 1),
            ("Dive Ball", 2, 3, 0), ("Repeat Ball", 2, 3, 1),
            ("Timer Ball", 3, 1, 0), ("Dusk Ball", 3, 1, 1),
        ])

    def test_order_is_preserved_and_master_geometry_is_retained(self):
        p = calculate_positions(records())
        self.assertEqual([x.item_id for x in p], ORDER)
        self.assertFalse(p[5].eligible)
        self.assertTrue(calculate_positions(records(), allow_master_ball=True)[5].eligible)

    def test_three_ball_reserve_threshold(self):
        rows = records()
        rows[3]['quantity'] = 4       # Ultra remains eligible.
        rows[4]['quantity'] = 3       # Quick is reserved.
        rows[6]['quantity'] = 4       # Luxury is the next eligible fallback.
        p = calculate_positions(rows)
        self.assertIn(2, [item.item_id for item in reserve_eligible_positions(p)])
        self.assertNotIn(15, [item.item_id for item in reserve_eligible_positions(p)])
        self.assertEqual(next_reserve_ball(p, 2).item_id, 11)

    def test_no_reserve_fallback_when_all_remaining_are_low(self):
        rows = records()
        for row in rows:
            row['quantity'] = 3
        p = calculate_positions(rows)
        self.assertEqual(reserve_eligible_positions(p), ())
        self.assertIsNone(next_reserve_ball(p, 2))

    def test_zero_quantity_is_excluded_and_reindexes_display(self):
        p = calculate_positions(records([4, 12, 3, 2, 15, 1, 11, 14, 8, 6, 7, 9, 10, 13])[:3] +
                                [{"item_id": 6, "quantity": 0, "slot_index": 3},
                                 {"item_id": 2, "quantity": 4, "slot_index": 4}])
        self.assertEqual([x.item_id for x in p], [4, 12, 3, 2])
        self.assertEqual((p[-1].page, p[-1].row, p[-1].column), (1, 2, 1))

    def test_raw_parser_and_alternate_order(self):
        raw = bytearray(XY_ITEMS_LENGTH)
        for i, item in enumerate([15, 4, 13, 3]):
            struct.pack_into("<HH", raw, i * 4, item, 7)
        p = positions_from_raw(bytes(raw))
        self.assertEqual([x.item_id for x in p], [15, 4, 13, 3])
        self.assertEqual([(x.page, x.row, x.column) for x in p], [(1, 1, 0), (1, 1, 1), (1, 2, 0), (1, 2, 1)])

    def test_same_page_navigation(self):
        p = calculate_positions(records())
        self.assertEqual(plan_navigation(p[0], p[2]).actions, ("DOWN",))
        self.assertEqual(plan_navigation(p[0], p[1]).actions, ("RIGHT",))
        self.assertTrue(plan_navigation(p[0], p[2]).verified)

    def test_retry_from_persisted_target_position_requires_no_substitute_move(self):
        p = calculate_positions(records())
        ultra = next(item for item in p if item.name == "Ultra Ball")
        # Reopening the Y 1.5 pocket preserves the last highlighted item after
        # a breakout. A retry therefore starts at the previously verified
        # target geometry and must not fall back to the first inventory item.
        self.assertEqual(plan_navigation(ultra, ultra).actions, ())
        self.assertEqual(ultra.item_id, 2)

    def test_page_crossing_requires_verification(self):
        p = calculate_positions(records())
        plan = plan_navigation(p[0], p[6])
        self.assertTrue(plan.verified)
        self.assertEqual(plan.actions, ("RIGHT", "RIGHT", "LEFT"))

    def test_reverse_page_crossing_preserves_left_column(self):
        p = calculate_positions(records())
        plan = plan_navigation(p[6], p[0])
        self.assertEqual(plan.actions, ("LEFT",))

    def test_incomplete_final_page_and_inventory_change(self):
        p = calculate_positions(records(ORDER[:8]))
        self.assertEqual([(x.page, x.row, x.column) for x in p[-2:]], [(2, 1, 0), (2, 1, 1)])
        changed = calculate_positions(records([4, 12, 15]))
        self.assertEqual([(x.page, x.row, x.column) for x in changed], [(1, 1, 0), (1, 1, 1), (1, 2, 0)])

    def test_supervised_navigator_verifies_each_step_and_final_item(self):
        p = calculate_positions(records())
        current = PocketCursor(1, 1, 0, 4)
        sent = []
        def observe(): return current_state[0]
        current_state = [current]
        def send(action):
            nonlocal current_state
            from pokemon3ds_support.xy_ball_position import _step
            nxt = _step(current_state[0], action)
            current_state[0] = PocketCursor(nxt.page, nxt.row, nxt.column,
                                             p[next(i for i,x in enumerate(p) if (x.page,x.row,x.column)==(nxt.page,nxt.row,nxt.column))].item_id
                                             if any((x.page,x.row,x.column)==(nxt.page,nxt.row,nxt.column) for x in p) else None)
            sent.append(action); return True
        nav = XYBallPocketNavigator(send_direction=send, observe_cursor=observe,
                                    pocket_ready=lambda: True)
        result = nav.navigate(current, p[5])
        self.assertEqual(result["status"], "HIGHLIGHTED")
        self.assertEqual(sent, ["DOWN", "DOWN", "RIGHT"])

    def test_open_stage_requires_verified_initial_cursor(self):
        p = calculate_positions(records())
        nav = XYBallPocketNavigator(send_direction=lambda _: True,
                                    observe_cursor=lambda: None,
                                    pocket_ready=lambda: True)
        result = nav.open_and_highlight(enter_pocket=lambda: True, target=p[0])
        self.assertEqual(result["status"], "INITIAL_CURSOR_UNKNOWN")

    def test_complete_bag_open_sequence_is_gated(self):
        calls = []
        pocket = XYBallPocketNavigator(send_direction=lambda _: True,
                                       observe_cursor=lambda: PocketCursor(1, 1, 0, 4),
                                       pocket_ready=lambda: True)
        c = XYAutoCatchBagNavigator(
            command_ready=lambda: True,
            navigate_to_bag=lambda: calls.append("bag") or True,
            press_a=lambda: calls.append("A") or True,
            observe_bag_open=lambda: calls.append("bag_open") or True,
            send_right=lambda: calls.append("RIGHT") or True,
            observe_ball_pocket_selected=lambda: calls.append("pocket_selected") or True,
            observe_ball_pocket=lambda: calls.append("pocket_open") or True,
            pocket_navigator=pocket)
        self.assertEqual(c.open_ball_pocket()["status"], "BALL_POCKET_OPEN")
        self.assertEqual(calls, ["bag", "A", "bag_open", "RIGHT", "pocket_selected", "A", "pocket_open"])

    def test_incomplete_final_page_does_not_shift_master_geometry(self):
        p = calculate_positions(records(ORDER[:7]))
        self.assertEqual((p[5].page, p[5].row, p[5].column), (1, 3, 1))
        self.assertEqual((p[6].page, p[6].row, p[6].column), (2, 1, 0))

    def test_selection_and_throw_are_separate_gates(self):
        pocket = XYBallPocketNavigator(send_direction=lambda _: True,
                                       observe_cursor=lambda: PocketCursor(1, 1, 0, 4),
                                       pocket_ready=lambda: True)
        c = XYAutoCatchBagNavigator(command_ready=lambda: True,
            navigate_to_bag=lambda: True, press_a=lambda: True,
            observe_bag_open=lambda: True, send_right=lambda: True,
            observe_ball_pocket_selected=lambda: True, observe_ball_pocket=lambda: True,
            pocket_navigator=pocket)
        target = calculate_positions(records())[0]
        stages=[]
        result=c.select_and_throw(target=target, verify_highlight=lambda _: True,
            verify_selected_state=lambda: stages.append("selected") or True,
            verify_throw_state=lambda: stages.append("thrown") or True)
        self.assertEqual(result["status"], "BALL_THROW_STARTED")
        self.assertEqual(stages, ["selected", "thrown"])

    def test_ball_consumption_requires_exact_selected_ball_decrement(self):
        before = records([4, 2])
        after = records([4, 2])
        after[0]["quantity"] = 998
        verified = verify_ball_consumption(before, after, 4)
        self.assertEqual(verified["state"], "BALL_CONSUMPTION_VERIFIED")
        self.assertEqual(verified["before_quantity"], 999)
        self.assertEqual(verified["after_quantity"], 998)

    def test_ball_consumption_rejects_unchanged_or_wrong_ball(self):
        before = records([4, 2])
        unchanged = verify_ball_consumption(before, records([4, 2]), 4)
        self.assertEqual(unchanged["state"], "BALL_QUANTITY_UNCHANGED")
        wrong = records([4, 2])
        wrong[1]["quantity"] = 998
        self.assertEqual(verify_ball_consumption(before, wrong, 4)["state"],
                         "BALL_QUANTITY_UNCHANGED")


if __name__ == "__main__":
    unittest.main()
