import unittest
from unittest.mock import Mock,patch
from pathlib import Path
from pokemon3ds_support.oras_level import read_level_stats,advance_level_stats
class LevelTests(unittest.TestCase):
 def memory(self):
  import struct
  m={}
  def word(a,v):m.update({a+i:b for i,b in enumerate(struct.pack('<I',v))})
  parent=0x08200000;root=parent+0xd4;panel=0x8472918;ex=0x83f90d8;action=0x852fc74
  for a,v in [(0x8c69214,0x7d85d0),(0x8c69214+0x34,parent),(parent,0x5de4ac),(root,0x7d87e0),(parent+0x44,ex),(ex,0x45585048),(ex+0x14,0x40000),(ex+0x3c,0xee),(ex+0x40,1),(ex+0x50,0x137),(root+0x19c,panel),(panel,root),(panel+0x18,5),(panel+0x1c,1),(root+0x190,action),(action,root),(action+0x194,0)]:word(a,v)
  for off,obj in [(0x1e0,0x08300000),(0x1e4,0x08300100)]:
   word(root+off,obj);word(obj,0x5de3bc);word(obj+4,obj+0x40);word(obj+8,4)
   m.update({obj+0x40+i:b for i,b in enumerate(b'HP:1'+bytes(28))})
  return m,lambda a,n:bytes(m[a+i] for i in range(n))
 def test_synthetic_totals(self):
  _,read=self.memory();self.assertEqual(read_level_stats(read)['status'],'AS_LEVEL_STATS_VERIFIED')
 def test_negative_gates(self):
  for address,value in ((0x8472918+0x1c,0),(0x83f90d8+0x3c,0xef),(0x8c69214,0),(0x852fc74+0x194,1)):
   with self.subTest(address=address):
    m,read=self.memory();m[address]=value;self.assertEqual(read_level_stats(read)['status'],'UNKNOWN')
 def test_ignored_input_stops_once(self):
  o=dict(status='AS_LEVEL_STATS_VERIFIED',panel=1,fingerprint='gain');press=Mock()
  with patch('pokemon3ds_support.oras_level.read_level_stats',return_value=o):
   with self.assertRaisesRegex(RuntimeError,'INPUT_UNVERIFIED'):advance_level_stats(Mock(),press,lambda:False,lambda _:None,set())
  self.assertEqual(press.call_count,1)
 def test_stop(self):
  read=Mock();press=Mock()
  with self.assertRaisesRegex(RuntimeError,'USER_STOPPED'):advance_level_stats(read,press,lambda:True,lambda _:None,set())
  read.assert_not_called();press.assert_not_called()
 def test_changed_page_and_stale_reuse(self):
  a=dict(status='AS_LEVEL_STATS_VERIFIED',panel=1,fingerprint='gain');b={**a,'fingerprint':'total'};seen=set();press=Mock()
  with patch('pokemon3ds_support.oras_level.read_level_stats',side_effect=[a,a,b]):self.assertTrue(advance_level_stats(Mock(),press,lambda:False,lambda _:None,seen))
  self.assertEqual(press.call_count,1)
  with patch('pokemon3ds_support.oras_level.read_level_stats',return_value=a):
   with self.assertRaisesRegex(RuntimeError,'PAGE_STUCK'):advance_level_stats(Mock(),press,lambda:False,lambda _:None,seen)
  self.assertEqual(press.call_count,1)
 def test_owner_change(self):
  a=dict(status='AS_LEVEL_STATS_VERIFIED',panel=1,fingerprint='gain');press=Mock()
  with patch('pokemon3ds_support.oras_level.read_level_stats',side_effect=[a,{**a,'panel':2}]):
   with self.assertRaisesRegex(RuntimeError,'OWNER_CHANGED'):advance_level_stats(Mock(),press,lambda:False,lambda _:None,set())
  press.assert_not_called()
