import struct
import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.research.xy_nickname_recursive_compare import recursive_objects


class RecursiveNicknameCompareTests(unittest.TestCase):
    def test_depth_and_provenance_bounds(self):
        blobs = {}
        def make(addr):
            b=bytearray(0x300); blobs[addr]=b; return b
        a=make(0x08100000); b=make(0x08101000); c=make(0x08102000)
        struct.pack_into('<I',a,0x10,0x08101000)
        struct.pack_into('<I',b,0x20,0x08102000)
        struct.pack_into('<I',c,0x30,0x08100000)  # cycle must be ignored
        def read(addr,size):
            if addr in blobs: return bytes(blobs[addr][:size])
            raise OSError('unmapped')
        with tempfile.TemporaryDirectory() as td:
            nodes, files, failures, overlaps=recursive_objects(read,Path(td),[0x08100000])
        self.assertEqual([n['depth'] for n in nodes],[0,1,2])
        self.assertEqual(nodes[1]['parent_offset'],'0x10')
        self.assertEqual(nodes[2]['parent_offset'],'0x20')
        self.assertFalse(failures)
        self.assertFalse(overlaps)


if __name__=='__main__': unittest.main()
