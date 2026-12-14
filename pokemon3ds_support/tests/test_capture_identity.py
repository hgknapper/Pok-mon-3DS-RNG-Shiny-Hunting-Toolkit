import unittest
from pokemon3ds_support.capture_identity import *
from pokemon3ds_support.pokemon import decrypt
from pathlib import Path

ROOT=(Path(__file__).resolve().parents[1] if Path(__file__).parent.name in ('tests', 'research') else Path(__file__).resolve().parent) / 'captures/xy_pc_storage_field_check_20261001T1219'
from pokemon3ds_support.tests.synthetic_pk6 import record
RAW=bytes(232*6)+record(species=676,pid=0x06E3F260,ec=0x4A5DEBE5)+bytes(232*(930-7))
class IdentityTests(unittest.TestCase):
 def test_synthetic_storage_record_decodes(self):
  b=StorageBaseline.from_raw(RAW,profile={'title_id':Y15_TITLE_ID,'version':'1.5'})
  t=TargetIdentity(676,0x06E3F260,0x4A5DEBE5,'enc')
  self.assertIn((676,0x06E3F260,0x4A5DEBE5),b.identities)
  slots={i:RAW[i*232:(i+1)*232] for i in range(930)}
  o=stable_target_observation(t,StorageBaseline({'title_id':Y15_TITLE_ID,'version':'1.5'},'pc',tuple(),frozenset(),0),lambda i:slots[i],candidate_indices=[6],sequence=2,baseline_sequence=1,timestamp=2.0)
  self.assertEqual(o.status,'VERIFIED_NEW_TARGET')
 def test_baseline_duplicate_is_rejected(self):
  b=StorageBaseline.from_raw(RAW,profile={'title_id':Y15_TITLE_ID,'version':'1.5'})
  t=TargetIdentity(676,0x06E3F260,0x4A5DEBE5,'enc')
  slots={i:RAW[i*232:(i+1)*232] for i in range(930)}
  o=stable_target_observation(t,b,lambda i:slots[i],candidate_indices=[6],sequence=2,baseline_sequence=1,timestamp=2)
  self.assertEqual(o.status,'UNKNOWN')
 def test_unstable_and_stale_reads_fail(self):
  t=TargetIdentity(676,0x06E3F260,0x4A5DEBE5,'enc'); calls=[0]
  def read(i): calls[0]+=1; return RAW[6*232:(7*232)] if calls[0]==1 else b'bad'
  b=StorageBaseline.from_raw(bytes(len(RAW)),profile={'title_id':Y15_TITLE_ID,'version':'1.5'})
  self.assertEqual(stable_target_observation(t,b,read,candidate_indices=[6],sequence=1,baseline_sequence=1,timestamp=1).status,'UNKNOWN')
 def test_layout_requires_explicit_current_validation(self):
  ok,reason=validate_y15_storage_layout({'title_id':Y15_TITLE_ID,'version':'1.5'},base=HISTORICAL_PC_BASE,explicit_verified=False)
  self.assertFalse(ok)
if __name__=='__main__': unittest.main()
