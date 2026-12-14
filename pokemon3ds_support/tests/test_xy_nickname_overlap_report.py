import json
import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.research.xy_nickname_overlap_report import analyze

class OverlapReportTests(unittest.TestCase):
    def test_detects_unstable_duplicate_and_depth_limit(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td); d=root/'20260101T000000_YES_A'; d.mkdir()
            (d/'capture.json').write_text(json.dumps({'stage':'YES_A','limits':{'max_nodes':2},'recursive_nodes':[{'depth':0},{'depth':1}]}))
            (d/'a_08C00000_4.bin').write_bytes(b'AAAA')
            (d/'b_08C00000_4.bin').write_bytes(b'AAAB')
            out=analyze(root)
        self.assertTrue(out['overlaps'][0]['unstable'])
        self.assertTrue(out['actual_depth']['YES_A']['node_limit_reached'])

if __name__=='__main__': unittest.main()
