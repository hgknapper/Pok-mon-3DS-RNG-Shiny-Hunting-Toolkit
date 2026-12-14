import struct
import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.research.xy_nickname_active_compare import resolve_tree, valid_pointer


class ActiveNicknameCompareTests(unittest.TestCase):
    def test_pointer_guard(self):
        self.assertTrue(valid_pointer(0x08C61000))
        self.assertFalse(valid_pointer(0x006A9000))
        self.assertFalse(valid_pointer(0x08C61002))

    def test_process_chain_and_child_are_bounded(self):
        blobs = {}
        def blob(addr, size=0x400):
            blobs[addr] = bytearray(size)
            return blobs[addr]
        root = blob(0x005EDA08, 4); struct.pack_into('<I', root, 0, 0x08C61000)
        ctx = blob(0x08C61000, 0x200); struct.pack_into('<I', ctx, 0x14, 0x08C62000)
        mgr = blob(0x08C62000, 0x80); struct.pack_into('<I', mgr, 0x10, 0x08C63000)
        handle = blob(0x08C63000, 0x80); handle[0] = 2; struct.pack_into('<I', handle, 0x0C, 0x08C64000)
        proc = blob(0x08C64000, 0x400); struct.pack_into('<I', proc, 0x20, 0x08C65000)
        blob(0x08C65000, 0x300)
        def read(addr, size):
            for base, data in blobs.items():
                if base <= addr and addr + size <= base + len(data):
                    return bytes(data[addr-base:addr-base+size])
            raise OSError('unmapped')
        with tempfile.TemporaryDirectory() as td:
            tree, files, failures = resolve_tree(read, Path(td))
        self.assertEqual(tree['process'], hex(0x08C64000))
        self.assertEqual(len(tree['children']), 1)
        self.assertFalse(failures)
        self.assertTrue(any(x['label'] == 'active_process' for x in files))

    def test_unmapped_chain_records_failure(self):
        def read(addr, size):
            if addr == 0x005EDA08: return struct.pack('<I', 0x08C61000)
            raise OSError('unmapped')
        with tempfile.TemporaryDirectory() as td:
            tree, files, failures = resolve_tree(read, Path(td))
        self.assertTrue(failures)
        self.assertEqual(tree['context'], hex(0x08C61000))


if __name__ == '__main__':
    unittest.main()
