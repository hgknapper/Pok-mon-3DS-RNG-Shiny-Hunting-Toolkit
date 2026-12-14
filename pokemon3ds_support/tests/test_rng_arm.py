"""Compare Python algorithms against the user's captured X 1.0 instructions.
Independent machine-code oracle; no emulator RAM writes.
"""
from pathlib import Path
import random
import unittest
try:
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_SP, UC_ARM_REG_LR
    AVAILABLE=True
except ImportError:
    AVAILABLE=False
from pokemon3ds_support.rng import MT19937, TinyMT32
CAPTURE=Path(__file__).resolve().parents[1]/'captures/20260916T222654.842170Z'

@unittest.skipUnless(AVAILABLE and CAPTURE.exists(),'requires Unicorn and live code capture')
class MachineCodeTests(unittest.TestCase):
    def compare(self,model,address,name,size):
        code=(CAPTURE/f'00000_{name}_{address:08X}.bin').read_bytes()
        arm=Uc(UC_ARCH_ARM,UC_MODE_ARM)
        arm.mem_map(address&~4095,8192)
        arm.mem_write(address,code)
        arm.mem_map(0x2000000,0x10000)
        arm.mem_map(0x3000000,4096)
        arm.mem_write(0x2000000,model.to_bytes())
        for _ in range(100):
            arm.reg_write(UC_ARM_REG_R0,0x2000000)
            arm.reg_write(UC_ARM_REG_SP,0x200F000)
            arm.reg_write(UC_ARM_REG_LR,0x3000000)
            arm.emu_start(address,0x3000000,count=500)
            expected=model.next()
            self.assertEqual(arm.reg_read(UC_ARM_REG_R0),expected)
            self.assertEqual(bytes(arm.mem_read(0x2000000,size)),model.to_bytes())
    def test_mt_outputs_and_states(self):
        for seed in (0,1,5489,0xFFFFFFFF):
            model=MT19937.seeded(seed)
            for _ in range(600): model.next()
            self.compare(model,0x119C4C,'mt_generate',2500)
    def test_tiny_outputs_and_states(self):
        randomizer=random.Random(1927)
        for _ in range(4):
            self.compare(TinyMT32([randomizer.getrandbits(32) for _ in range(4)]),0x163CC4,'tinymt_prng',16)
    def test_standard_mt_vector(self):
        model=MT19937.seeded(5489)
        self.assertEqual([model.next() for _ in range(5)], [3499211612,581869302,3890346734,3586334585,545404204])
