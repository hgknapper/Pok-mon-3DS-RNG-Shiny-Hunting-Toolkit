import struct
import unittest

from pokemon3ds_support.breeding_movement import (
    BreedingMovementAdapter, BreedingLane, BreedingLaneController, read_profile_position,
)
from pokemon3ds_support.wild_movement import MovementSettings


class BreedingMovementTests(unittest.TestCase):
    def _adapter(self, states, sent=None):
        sent = sent if sent is not None else []
        it = iter(states)
        return BreedingMovementAdapter(
            settings=MovementSettings(sprint=False, direction='Horizontal — 1 Left → 1 Right'),
            observer=lambda: next(it), send=lambda direction: sent.append(direction),
            allowed_area=((0, 10), (0, 10)), max_cycles=1), sent

    def test_existing_egg_stops_before_input(self):
        states = [{'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
                   'position': (1, 2, 3), 'facing': 0, 'egg_ready': 1}]
        adapter, sent = self._adapter(states)
        result = adapter.run_cycle()
        self.assertEqual(result.status, 'EGG_READY')
        self.assertEqual(sent, [])

    def test_unknown_area_fails_closed(self):
        states = [{'state': 'OVERWORLD', 'location_valid': False, 'position_valid': True,
                   'position': (1, 2, 3), 'facing': 0, 'egg_ready': 0}]
        adapter, sent = self._adapter(states)
        self.assertEqual(adapter.run_cycle().status, 'UNKNOWN')
        self.assertEqual(sent, [])

    def test_egg_ready_after_pulse_interrupts_cycle(self):
        states = [
            {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
             'position': (1, 2, 3), 'facing': 0, 'egg_ready': 0},
            {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
             'position': (1, 2, 2), 'facing': 0, 'egg_ready': 0},
            {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
             'position': (1, 2, 2), 'facing': 0, 'egg_ready': 1},
            {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
             'position': (1, 2, 2), 'facing': 0, 'egg_ready': 1},
        ]
        adapter, sent = self._adapter(states)
        result = adapter.run_cycle()
        self.assertEqual(result.status, 'EGG_READY')
        self.assertEqual(sent, ['LEFT'])

    def test_return_route_fails_closed_until_at_start(self):
        state = {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
                 'position': (1, 2, 3), 'facing': 0, 'egg_ready': 0}
        adapter = BreedingMovementAdapter(
            settings=MovementSettings(sprint=False, direction='Horizontal — 1 Left → 1 Right'),
            observer=lambda: dict(state), send=lambda _: None,
            allowed_area=((0, 10), (0, 10)), max_cycles=1)
        self.assertEqual(adapter.begin().status, 'READY')
        self.assertEqual(adapter.return_to_start().status, 'AT_START')

    def test_return_to_attendant_requires_existing_egg(self):
        """The lane is a post-generation return route, never an egg generator."""
        state = {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
                 'position': (10449.0, 2.0, 9171.0), 'facing': 3, 'egg_ready': 0}
        sent = []
        adapter = BreedingMovementAdapter(
            settings=MovementSettings(sprint=False), observer=lambda: dict(state),
            send=sent.append)
        result = BreedingLaneController(adapter).return_to_attendant()
        self.assertEqual(result.status, 'UNKNOWN')
        self.assertIn('egg-ready=1', result.reason)
        self.assertEqual(sent, [])

    def test_return_step_allows_verified_existing_egg(self):
        state = {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
                 'position': (10449.0, 2.0, 9171.0), 'facing': 3, 'egg_ready': 1}
        sent = []
        adapter = BreedingMovementAdapter(
            settings=MovementSettings(sprint=False), observer=lambda: dict(state),
            send=sent.append, allowed_area=((10359.0, 10467.0), (9171.0, 9171.0)))
        result = adapter.step('LEFT', allow_ready=True)
        self.assertIn(result.status, ('MOVED', 'TURNED'))
        self.assertEqual(sent, ['LEFT'])

    def test_profile_position_is_double_read(self):
        profile = {'id': 'XY_Y_1.5', 'player': {
            'position_addresses': [0x100, 0x104, 0x108], 'direction_address': 0x10C,
            'position_status': 'scoped'}}
        data = {0x100: struct.pack('<f', 8253), 0x104: struct.pack('<f', 147),
                0x108: struct.pack('<f', 9891), 0x10C: b'\x00'}
        self.assertEqual(read_profile_position(lambda a, n: data[a], profile).xyz,
                         (8253.0, 147.0, 9891.0))

    def test_supervised_attendant_anchor(self):
        state = {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
                 'position': (10359.0, 2.0000152587890625, 9171.0),
                 'facing': 2, 'egg_ready': 1}
        adapter = BreedingMovementAdapter(
            settings=MovementSettings(sprint=False), observer=lambda: dict(state),
            send=lambda _: None, target_position=state['position'], target_facing=2)
        self.assertEqual(adapter.at_target().status, 'AT_TARGET')

    def test_attendant_target_allows_float_height_tolerance(self):
        state = {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
                 'position': (10359.0, 2.0000152587890625, 9171.0),
                 'facing': 2, 'egg_ready': 1}
        adapter = BreedingMovementAdapter(settings=MovementSettings(sprint=False),
                                          observer=lambda: dict(state), send=lambda _: None,
                                          target_position=(10359.0, 2.0, 9171.0), target_facing=2)
        self.assertEqual(adapter.at_target().status, 'AT_TARGET')

    def test_observed_lane_geometry(self):
        lane = BreedingLane()
        self.assertEqual(lane.tile_count, 6)
        self.assertTrue(lane.contains((10449.0, 2.0, 9171.0)))
        self.assertTrue(lane.contains((10450.0, 2.0, 9171.0)))
        self.assertFalse(lane.contains((10450.0, 2.0, 9172.0)))
        self.assertFalse(lane.is_tile((10450.0, 2.0, 9171.0)))

    def test_lane_watcher_stops_on_existing_egg(self):
        state = {'state': 'OVERWORLD', 'location_valid': True, 'position_valid': True,
                 'position': (10359.0, 2.0, 9171.0), 'facing': 0, 'egg_ready': 1}
        adapter = BreedingMovementAdapter(settings=MovementSettings(sprint=False),
                                          observer=lambda: dict(state), send=lambda _: None)
        result = BreedingLaneController(adapter).run_until_egg()
        self.assertEqual(result.status, 'EGG_READY')


if __name__ == '__main__':
    unittest.main()
