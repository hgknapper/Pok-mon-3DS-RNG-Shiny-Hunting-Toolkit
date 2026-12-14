import struct
import unittest

from pokemon3ds_support.encounter_catching import ORAS_ITEMS_LENGTH
from pokemon3ds_support.oras_ball_position import (positions_from_raw, read_live_snapshot,
                                                    selection_plan, plan_navigation,
                                                    single_page_normalized_plan,
                                                    ORASPocketCursor, ORASBallPocketNavigator,
                                                    oras_bag_category_plan)


class OrasBallPositionTests(unittest.TestCase):
    def test_positive_records_keep_inventory_order_and_geometry(self):
        raw = bytearray(ORAS_ITEMS_LENGTH)
        struct.pack_into('<HH', raw, 0, 12, 3)
        struct.pack_into('<HH', raw, 4, 8, 1)
        struct.pack_into('<HH', raw, 8, 2, 34)
        rows = positions_from_raw(bytes(raw))
        self.assertEqual([row.name for row in rows], ['Premier Ball', 'Nest Ball', 'Ultra Ball'])
        self.assertEqual([(row.row, row.column) for row in rows], [(1, 0), (1, 1), (2, 0)])
        self.assertTrue(all(row.eligible for row in rows))

    def test_master_ball_requires_explicit_permission(self):
        raw = bytearray(ORAS_ITEMS_LENGTH)
        struct.pack_into('<HH', raw, 0, 1, 1)
        self.assertFalse(positions_from_raw(bytes(raw))[0].eligible)
        self.assertTrue(positions_from_raw(bytes(raw), allow_master_ball=True)[0].eligible)

    def test_live_snapshot_reports_order_and_keeps_cursor_unverified(self):
        raw = bytearray(0xC00)
        struct.pack_into('<HH', raw, 0, 12, 3)
        struct.pack_into('<HH', raw, 4, 8, 1)
        calls = []
        def read(address, size):
            calls.append((address, size))
            return bytes(raw)
        result = read_live_snapshot(read)
        self.assertEqual(result['status'], 'ORAS_BALL_INVENTORY_STABLE')
        self.assertEqual(result['eligible'], ['Premier Ball', 'Nest Ball'])
        self.assertEqual([p['page'] for p in result['positions']], [1, 1])
        self.assertFalse(result['cursor_verified'])
        self.assertFalse(result['input_authorized'])
        self.assertEqual(len(calls), 2)

    def test_mirrored_records_merge_without_duplicate_display_rows(self):
        raw = bytearray(0xC00)
        struct.pack_into('<HH', raw, 0, 12, 3)
        struct.pack_into('<HH', raw, 4, 2, 4)
        struct.pack_into('<HH', raw, 0x200, 2, 7)
        rows = positions_from_raw(bytes(raw))
        self.assertEqual([row.name for row in rows], ['Premier Ball', 'Ultra Ball'])
        self.assertEqual(rows[1].quantity, 11)

    def test_selection_plan_is_ordered_but_never_authorizes_input(self):
        raw = bytearray(0xC00)
        struct.pack_into('<HH', raw, 0, 12, 3)
        struct.pack_into('<HH', raw, 4, 8, 1)
        snapshot = read_live_snapshot(lambda _a, _s: bytes(raw))
        plan = selection_plan(snapshot, ['Nest Ball', 'Premier Ball'])
        self.assertEqual([r['name'] for r in plan['selected']], ['Nest Ball', 'Premier Ball'])
        self.assertFalse(plan['input_authorized'])

    def test_navigation_uses_live_order_geometry(self):
        raw = bytearray(0xC00)
        struct.pack_into('<HH', raw, 0, 12, 3)
        struct.pack_into('<HH', raw, 4, 8, 1)
        struct.pack_into('<HH', raw, 8, 2, 34)
        positions = positions_from_raw(bytes(raw))
        self.assertEqual(plan_navigation(positions[0], positions[2]), ('DOWN',))

    def test_single_page_plan_resets_retained_cursor_without_authorizing_a(self):
        raw = bytearray(0xC00)
        struct.pack_into('<HH', raw, 0, 12, 3)
        struct.pack_into('<HH', raw, 4, 8, 1)
        positions = positions_from_raw(bytes(raw))
        result = single_page_normalized_plan(positions[1])
        self.assertEqual(result['status'], 'ORAS_SINGLE_PAGE_PLAN')
        self.assertFalse(result['input_authorized'])
        self.assertEqual(result['actions'], ('UP','UP','UP','LEFT','LEFT','LEFT','RIGHT'))

    def test_xy_style_navigator_uses_operator_verified_cursor_and_post_move_item(self):
        raw = bytearray(0xC00)
        struct.pack_into('<HH', raw, 0, 12, 3)
        struct.pack_into('<HH', raw, 4, 2, 34)
        positions = positions_from_raw(bytes(raw))
        observed = ORASPocketCursor(1, 1, 1, positions[1].item_id)
        sent = []
        nav = ORASBallPocketNavigator(
            send_direction=lambda action: sent.append(action) or True,
            observe_cursor=lambda: observed,
            pocket_ready=lambda: True)
        result = nav.navigate(ORASPocketCursor(1, 1, 0, positions[0].item_id), positions[1])
        self.assertEqual(result['status'], 'HIGHLIGHTED')
        self.assertEqual(sent, ['RIGHT'])
        self.assertEqual(result['item_id'], positions[1].item_id)

    def test_xy_style_navigator_stops_when_post_move_item_is_wrong(self):
        raw = bytearray(0xC00)
        struct.pack_into('<HH', raw, 0, 12, 3)
        struct.pack_into('<HH', raw, 4, 2, 34)
        positions = positions_from_raw(bytes(raw))
        nav = ORASBallPocketNavigator(
            send_direction=lambda _action: True,
            observe_cursor=lambda: ORASPocketCursor(1, 1, 1, positions[0].item_id),
            pocket_ready=lambda: True)
        result = nav.navigate(ORASPocketCursor(1, 1, 0, positions[0].item_id), positions[1])
        self.assertEqual(result['status'], 'TARGET_UNVERIFIED')

    def test_xy_order_method_works_from_operator_verified_anchor_without_ram_cursor(self):
        raw = bytearray(ORAS_ITEMS_LENGTH)
        struct.pack_into('<HH', raw, 0, 12, 3)
        struct.pack_into('<HH', raw, 4, 2, 34)
        positions = positions_from_raw(bytes(raw))
        sent = []
        nav = ORASBallPocketNavigator(
            send_direction=lambda action: sent.append(action) or True,
            observe_cursor=lambda: None,
            pocket_ready=lambda: True)
        result = nav.navigate_from_verified_anchor(
            positions[1], anchor=ORASPocketCursor(1, 1, 0), inventory_stable=True)
        self.assertEqual(result['status'], 'HIGHLIGHTED_BY_ORDER')
        self.assertEqual(sent, ['RIGHT'])
        self.assertEqual(result['item_id'], positions[1].item_id)

    def test_verified_oras_category_route(self):
        result = oras_bag_category_plan(anchor='LAST_USED_ITEM')
        self.assertEqual(result['status'], 'ORAS_CATEGORY_PLAN')
        self.assertEqual(result['actions'], ('UP', 'UP', 'RIGHT'))
        self.assertFalse(result['input_authorized'])


if __name__ == '__main__':
    unittest.main()
