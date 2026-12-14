import struct
import unittest

from pokemon3ds_support.research.xy_registration_detector import (
    CANDIDATE_OFFSETS,
    EXPECTED_CHILD_VTABLE,
    NICKNAME_TUPLE,
    REGISTRATION_TUPLE,
    TRANSFER_TUPLE,
    observe,
    stable_observation,
)


class RegistrationDetectorTests(unittest.TestCase):
    def memory(self, values, child_values=REGISTRATION_TUPLE):
        mem = {}

        def put(addr, data):
            mem[addr] = bytes(data)

        def word(value):
            return struct.pack("<I", value)

        # ROOT -> context -> manager -> handle -> process.
        put(0x005EDA08, word(0x08010000))
        context = bytearray(0x200); struct.pack_into("<I", context, 0x14, 0x08011000)
        put(0x08010000, context)
        manager = bytearray(0x80); struct.pack_into("<I", manager, 0x10, 0x08012000)
        put(0x08011000, manager)
        handle = bytearray(0x80); struct.pack_into("<I", handle, 0x0C, 0x08013000)
        put(0x08012000, handle)
        process = bytearray(0x100); struct.pack_into("<I", process, 0x44, 0x08014000)
        put(0x08013000, process)
        child = bytearray(0x300); struct.pack_into("<I", child, 0, EXPECTED_CHILD_VTABLE)
        for off, value in zip(CANDIDATE_OFFSETS, child_values):
            struct.pack_into("<I", child, off, value)
        put(0x08014000, child)

        def read(addr, size):
            if addr not in mem:
                raise OSError(hex(addr))
            return mem[addr][:size]
        return read

    def test_registration_tuple(self):
        result = observe(self.memory({}))
        self.assertEqual(result["state"], "REGISTRATION_CANDIDATE")
        self.assertFalse(result["gameplay_input_sent"])

    def test_unknown_tuple_and_stable(self):
        result = stable_observation(self.memory({}, (1, 2, 3, 4, 5, 6)))
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertFalse(result["stable"])

    def test_nickname_and_transfer_controls(self):
        self.assertEqual(observe(self.memory({}, NICKNAME_TUPLE))["state"], "NICKNAME")
        self.assertEqual(observe(self.memory({}, TRANSFER_TUPLE))["state"], "TRANSFER")

    def test_changing_observation_is_unknown(self):
        readers = [self.memory({}, REGISTRATION_TUPLE),
                   self.memory({}, NICKNAME_TUPLE)]
        def read(addr, size):
            return readers.pop(0)(addr, size)
        result = stable_observation(read, count=2)
        self.assertEqual(result["state"], "UNKNOWN")
        self.assertFalse(result["stable"])

    def test_bad_vtable_fails_closed(self):
        read = self.memory({})
        original = read
        def bad(addr, size):
            data = bytearray(original(addr, size))
            if addr == 0x08014000:
                struct.pack_into("<I", data, 0, 0x0059BAE8)
            return bytes(data)
        result = observe(bad)
        self.assertEqual(result["state"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
