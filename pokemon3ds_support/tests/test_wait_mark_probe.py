"""Read-only resolver safety; synthetic success is NOT live readiness proof."""
import json
import struct
import unittest
from pathlib import Path
from pokemon3ds_support.research.wait_mark_probe import sample, stable

ROOT=Path(__file__).resolve().parents[1]/'captures/state_gui_20260921T174359Z'

class Memory:
    def __init__(self):
        report=json.loads((ROOT/'wait_01_null_cache_record/report.json').read_text())
        self.data={(int(k.split(':')[0],16),int(k.split(':')[1])):bytes.fromhex(v)
                   for k,v in report['last_targeted_reads'].items()}
        self.calls=[]
    def read(self,a,n):
        self.calls.append((a,n))
        return self.data[a,n]
    def put(self,a,value):self.data[a,4]=struct.pack('<I',value)
    def cached_child(self):
        self.put(0x823a894,0x9000000)
        self.put(0x9000000+133*4,0x9001000)
        self.data[0x90010b7,1]=b'\x01'

class WaitMarkSafety(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_real_null_cache_is_unknown(self):
        memory=Memory()
        with self.assertRaisesRegex(ValueError,'UNKNOWN cache'):stable(memory)
        self.assertNotIn((0xb7,1),memory.calls)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_out_of_bounds_index_does_not_read_array(self):
        memory=Memory();memory.cached_child()
        memory.data[0x847fd64,6]=struct.pack('<Ih',136,2)
        with self.assertRaisesRegex(ValueError,'bounds'):sample(memory)
        self.assertNotIn((0x9000000+136*4,4),memory.calls)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_missing_child_is_unknown(self):
        memory=Memory();memory.cached_child();memory.put(0x9000000+133*4,0)
        with self.assertRaisesRegex(ValueError,'UNKNOWN pointer'):sample(memory)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_candidate_double_read_preserves_raw_bit(self):
        memory=Memory();memory.cached_child()
        value=stable(memory)
        self.assertEqual((value['bit'],value['marker_lifecycle'],value['index'],value['count']),(1,2,133,136))
        self.assertEqual(memory.calls.count((0x90010b7,1)),2)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_torn_flag_is_unknown(self):
        class Torn(Memory):
            def read(self,a,n):
                result=super().read(a,n)
                if a==0x90010b7:self.data[a,n]=b'\x00'
                return result
        memory=Torn();memory.cached_child()
        with self.assertRaisesRegex(ValueError,'unstable'):stable(memory)
