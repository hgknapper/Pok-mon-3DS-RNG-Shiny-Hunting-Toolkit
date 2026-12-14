import unittest

from pokemon3ds_support.oras_catch_backend import ORASCatchBackend


class OrasCatchBackendTests(unittest.TestCase):
    def test_missing_callbacks_fail_closed(self):
        backend = ORASCatchBackend(read=lambda _a, _s: bytes(0xC00))
        self.assertFalse(backend.capabilities()['ready'])
        self.assertFalse(backend.enter_ball_pocket())

    def test_capabilities_require_all_live_gates(self):
        fn = lambda *args: True
        backend = ORASCatchBackend(
            read=lambda _a, _s: bytes(0xC00), send_direction=fn,
            press_a=fn, pocket_ready=fn, opening_anchor=object(),
            category_anchor='LAST_USED_ITEM',
            open_bag=fn, wait_command_menu=fn, verify_target=fn,
            first_turn=fn, await_result=fn, verify_caught=fn,
            create_save_state=fn, verify_save_state=fn,
            verify_ball_consumption=fn)
        self.assertTrue(backend.capabilities()['ready'])

    def test_throw_requires_selected_ball(self):
        backend = ORASCatchBackend(read=lambda _a, _s: bytes(0xC00), press_a=lambda: True)
        self.assertFalse(backend.throw_ball('Poké Ball'))

    def test_throw_requires_two_a_presses_and_consumption_proof(self):
        calls = []
        backend = ORASCatchBackend(
            read=lambda _a, _s: bytes(0xC00), press_a=lambda: calls.append('A') or True,
            verify_ball_consumption=lambda ball: calls.append(('consumed', ball)) or True)
        backend._selected = 'Premier Ball'
        self.assertTrue(backend.throw_ball('Premier Ball'))
        self.assertEqual(calls, ['A', 'A', ('consumed', 'Premier Ball')])

    def test_category_anchor_routes_to_pokeballs(self):
        calls = []
        backend = ORASCatchBackend(
            read=lambda _a, _s: bytes(0xC00), open_bag=lambda: True,
            category_anchor='LAST_USED_ITEM', send_direction=lambda a: calls.append(a) or True,
            press_a=lambda: calls.append('A') or True, pocket_ready=lambda: True)
        self.assertTrue(backend.enter_ball_pocket())
        self.assertEqual(calls, ['UP', 'UP', 'RIGHT', 'A'])


if __name__ == '__main__':
    unittest.main()
