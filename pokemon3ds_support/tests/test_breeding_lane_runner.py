import struct
import unittest

from pokemon3ds_support.breeding_lane_runner import BreedingEggReadyWatcher
from pokemon3ds_support.breeding_movement import BreedingLane


class BreedingLaneRunnerTests(unittest.TestCase):
    def test_watcher_requires_two_ready_samples(self):
        ready = [0, 1, 1]
        lane = BreedingLane()
        profile = {'event': {'pointer_address': 0x200, 'flag_address': 0x204}}
        def read(address, size):
            if address == 0x08C80124:
                return bytes([ready.pop(0) if ready else 1])
            if address == 0x08C8012C:
                return b'12345678'
            if address == 0x200 or address == 0x204:
                return struct.pack('<I', 0)
            if address == 0x08C67190:
                return struct.pack('<fff', 10359.0, 2.0, 9171.0) + b'\x00' * (size - 12)
            raise AssertionError(hex(address))
        watcher = BreedingEggReadyWatcher(read=read, profile=profile, lane=lane,
                                          stop=lambda: True, player_base=0x08C67190)
        self.assertEqual(watcher._sample()['egg_ready'], 0)
        self.assertEqual(watcher._sample()['egg_ready'], 0)
        self.assertEqual(watcher._sample()['egg_ready'], 1)


if __name__ == '__main__':
    unittest.main()
