import unittest
from pokemon3ds_support.research.xy_nickname_mapped_compare import parse_ranges, estimate_ranges

class MappedCompareTests(unittest.TestCase):
    def test_explicit_aligned_ranges(self):
        self.assertEqual(parse_ranges(['0x08000000:0x2000']),[(0x08000000,0x2000)])
        self.assertEqual(parse_ranges(['0x09000000:0x1000']),[(0x09000000,0x1000)])
        self.assertEqual(estimate_ranges([(0x08000000,0x2000)])['chunks_all_stages'],6)
    def test_rejects_unbounded_or_unaligned(self):
        for value in ('0x08000001:0x1000','0x08000000:0x2100000','0x07000000:0x1000'):
            with self.assertRaises(ValueError): parse_ranges([value])

if __name__=='__main__': unittest.main()
