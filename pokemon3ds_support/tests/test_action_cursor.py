import unittest
from pathlib import Path

from pokemon3ds_support.action_cursor import (ActionSelectReader, ActionCursor,
                                              BattlePhasePointers, UNKNOWN)


class FakeMemory:
    def __init__(self):
        self.mem = {}
        self.put(0x08156410, (0x081FB1F8).to_bytes(4, 'little'))
        self.put(0x081FB1F8 + 0x14, (0x083E60B8).to_bytes(4, 'little'))
        app = bytearray(0x1B4)
        app[0:4] = (0x00783FC0).to_bytes(4, 'little')
        app[0x0C:0x10] = (0x081FB1F8).to_bytes(4, 'little')
        app[0x190:0x194] = (0x08515904).to_bytes(4, 'little')
        self.put(0x083E60B8, app)
        owner = bytearray(0x90)
        owner[0:4] = (0x083E60B8).to_bytes(4, 'little')
        owner[0x7C:0x80] = (0x0856BD64).to_bytes(4, 'little')
        owner[0x88:0x8C] = (0x0856BD64).to_bytes(4, 'little')
        self.put(0x08515904, owner)
        action = bytearray(0x120)
        action[0:4] = (0x00784284).to_bytes(4, 'little')
        action[0x11C:0x120] = (0x08571090).to_bytes(4, 'little')
        self.put(0x0856BD64, action)
        self.put(0x08571090, bytes([0] * 0x14 + [0, 1, 0, 0]))

    def put(self, address, data):
        self.mem[address] = bytes(data)

    def read(self, address, size):
        for base, data in self.mem.items():
            if base <= address and address + size <= base + len(data):
                return data[address - base:address - base + size]
        raise IOError('unmapped')


class ActionCursorTests(unittest.TestCase):
    def setUp(self):
        self.memory = FakeMemory()
        self.reader = ActionSelectReader(self.memory.read, lambda address: {
            0x00736D44: bytes.fromhex("70402de908d04de2b010d1e10040a0e1"),
            0x00737784: bytes.fromhex("f8402de90040a0e1d45084e20d0091e8"),
        }[address])

    def test_resolves_session_chain(self):
        result = self.reader.sample()
        self.assertIsInstance(result, ActionCursor)
        self.assertEqual((result.index, result.previous), (0, 1))
        self.assertEqual(result.navigation_child, 0x08571090)

    def test_invalid_vptr_is_unknown(self):
        self.memory.mem[0x0856BD64] = (0).to_bytes(4, 'little') + self.memory.mem[0x0856BD64][4:]
        self.assertEqual(self.reader.sample(), UNKNOWN)

    def test_phase_pointers_survive_actionselect_disappearing(self):
        # The application/UI owners remain valid even when ActionSelect has
        # been torn down during a capture result.
        self.memory.mem[0x0856BD64] = (0).to_bytes(4, 'little') + self.memory.mem[0x0856BD64][4:]
        result = self.reader.phase_pointers()
        self.assertIsInstance(result, BattlePhasePointers)
        self.assertEqual((result.root, result.application, result.ui_owner),
                         (0x081FB1F8, 0x083E60B8, 0x08515904))

    def test_phase_fields_remain_readable_without_menu(self):
        # Replay the known capture phases while ActionSelect is invalid.
        self.memory.mem[0x0856BD64] = (0).to_bytes(4, 'little') + self.memory.mem[0x0856BD64][4:]
        expected = [2, 3, 1, 2, 3, 4, 8, 1, 2]
        observed = []
        for value in expected:
            app = bytearray(0x6BC)
            app[:len(self.memory.mem[0x083E60B8])] = self.memory.mem[0x083E60B8]
            app[0x6A4:0x6A8] = (value).to_bytes(4, 'little')
            app[0x6B8:0x6BC] = (value).to_bytes(4, 'little')
            self.memory.mem[0x083E60B8] = bytes(app)
            phase = self.reader.phase_pointers()
            self.assertIsInstance(phase, BattlePhasePointers)
            observed.append(int.from_bytes(self.memory.read(phase.application + 0x6B8, 4), 'little'))
        self.assertEqual(observed, expected)

    def test_out_of_range_index_is_unknown(self):
        self.memory.mem[0x08571090] = bytes([0] * 0x14 + [4, 1, 0, 0])
        self.assertEqual(self.reader.sample(), UNKNOWN)

    def test_fingerprint_mismatch_is_unknown(self):
        reader = ActionSelectReader(self.memory.read, lambda address: b'bad')
        self.assertEqual(reader.sample(), UNKNOWN)

    def test_missing_fingerprint_provider_is_unknown(self):
        self.assertEqual(ActionSelectReader(self.memory.read).sample(), UNKNOWN)

    def test_replaced_child_is_unknown(self):
        action = bytearray(self.memory.mem[0x0856BD64])
        action[0x11C:0x120] = (0x08571094).to_bytes(4, 'little')
        self.memory.put(0x0856BD64, action)
        self.assertEqual(self.reader.sample(), UNKNOWN)

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_v24_capture_fixture_resolves_chain(self):
        """Replay the preserved A/FIGHT capture instead of relying only on synthetic bytes."""
        base = Path(__file__).resolve().parents[1] / 'captures' / 'v24'
        manifest = __import__('json').loads((base / 'A_after1.json').read_text())
        blobs = {}
        for record in manifest['reads'].values():
            blobs[record['address']] = (base / record['file']).read_bytes()

        class CaptureMemory:
            def read(self, address, size):
                # The original capture split the large application header into
                # its first 0x20 bytes and the +0x190 UI pointer.
                if address == 0x083E60B8 and size == 0x1B4:
                    out = bytearray(0x1B4)
                    out[:0x20] = blobs[0x083E60B8]
                    out[0x190:0x194] = blobs[0x083E6248]
                    return bytes(out)
                for start, data in blobs.items():
                    if start <= address and address + size <= start + len(data):
                        return data[address - start:address - start + size]
                raise IOError(f'fixture range missing: {address:#x}+{size:#x}')

        expected = {
            0x00736D44: bytes.fromhex('70402de908d04de2b010d1e10040a0e1'),
            0x00737784: bytes.fromhex('f8402de90040a0e1d45084e20d0091e8'),
        }
        result = ActionSelectReader(CaptureMemory().read, expected.get).sample()
        self.assertIsInstance(result, ActionCursor)
        self.assertEqual((result.index, result.previous), (0, 1))
        self.assertEqual(result.navigation_child, 0x08571090)


if __name__ == '__main__':
    unittest.main()
