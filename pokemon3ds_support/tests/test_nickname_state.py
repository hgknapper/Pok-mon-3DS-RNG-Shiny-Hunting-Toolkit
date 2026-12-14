import struct
import unittest
from unittest.mock import Mock

from pokemon3ds_support.nickname_state import observe_nickname_state


class NicknameStateTests(unittest.TestCase):
    def test_unknown_fails_closed(self):
        self.assertEqual(observe_nickname_state(lambda a, n: b'\0' * n)['state'], 'UNKNOWN')

    def test_existing_bounded_chain_reports_candidate_yes_no(self):
        context = bytearray(0x200)
        event = bytearray(0xD0)
        menu = bytearray(0xD0)
        struct.pack_into('<I', context, 0x1C, 0x08803000)
        struct.pack_into('<I', event, 0, 0x5991A8)
        struct.pack_into('<I', event, 0x90, 0x08804000)
        struct.pack_into('<I', menu, 0, 0x5987C0)
        struct.pack_into('<I', menu, 0x44, 0x08804000)
        struct.pack_into('<I', menu, 0xBC, 1)
        struct.pack_into('<I', menu, 0xC4, 2)
        def read(address, size):
            if address == 0x08C67000: return bytes(context[:size])
            if address == 0x08C6701C: return struct.pack('<I', 0x08803000)
            if address == 0x08803000: return bytes(event[:size])
            if address == 0x08803090: return struct.pack('<I', 0x08804000)
            if address == 0x08804000: return bytes(menu[:size])
            raise ValueError('unexpected read')
        result = observe_nickname_state(read)
        self.assertEqual(result['state'], 'NICKNAME_YES_NO')
        self.assertEqual(result['confidence'], 'candidate')
        self.assertEqual(result['cursor'], 1)


if __name__ == '__main__':
    unittest.main()
