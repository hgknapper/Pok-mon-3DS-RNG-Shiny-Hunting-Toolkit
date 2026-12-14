from pokemon3ds_support.tests.synthetic_pk6 import record, party as make_party
import unittest
from pathlib import Path
from pokemon3ds_support.gui import reader_profile,read_party,calibration_control_ready
P=Path(__file__).resolve().parents[1]
class GuiProfiles(unittest.TestCase):
 def test_both_revisions_use_their_own_party_base(self):
  for version,folder,a,b,ec in [('1.0','20260921T135926.658273Z','00087_party.bin','00087_party_confirm.bin',0xca10f324),('1.5','20260921T171419.671713Z','party_first.bin','party_second.bin',0x42cd0842)]:
   trainer={'tid':12345,'sid':20255};info={'title_id':'0004000000055D00','version':version,'profile':'XY_X_'+version,'trainer':trainer};profile=reader_profile(info)
   class Memory:
    def __init__(self):self.blocks=iter([make_party(record(ec=ec)),make_party(record(ec=ec))]);self.addresses=[]
    def read(self,address,size):self.addresses.append(address);return next(self.blocks)
   memory=Memory();party=read_party(memory,trainer,profile)
   self.assertEqual(memory.addresses,[0x8ce1ce8 if version=='1.0' else 0x8ce1cf8]*2)
   self.assertTrue(party[0]['core_stable']);self.assertEqual(party[0]['pokemon']['ec'],ec)
 def test_unknown_or_mismatched_revision_is_rejected(self):
  for profile,version in [(None,'unknown'),('XY_X_1.5','1.0'),('XY_X_1.3','1.3')]:
   with self.assertRaises(ValueError):reader_profile({'profile':profile,'version':version,'title_id':'0004000000055D00','trainer':{'tid':1}})
 def test_missing_trainer_fails_closed(self):
  with self.assertRaises(ValueError):reader_profile({'profile':'XY_X_1.5','version':'1.5','title_id':'0004000000055D00'})
 def test_calibration_control_is_x15_rng_normal_idle_only(self):
  info={'profile':'XY_X_1.5'}
  self.assertTrue(calibration_control_ready(info,'RNG Manipulation','Normal'))
  for method,speed,busy,predicting,reader in [
      ('Soft Reset','Normal',False,False,False),('RNG Manipulation','2x (Experimental)',False,False,False),
      ('RNG Manipulation','Normal',True,False,False),('RNG Manipulation','Normal',False,True,False),
      ('RNG Manipulation','Normal',False,False,True)]:
   self.assertFalse(calibration_control_ready(info,method,speed,busy,predicting,reader))
  self.assertFalse(calibration_control_ready({'profile':'XY_X_1.0'},'RNG Manipulation','Normal'))
