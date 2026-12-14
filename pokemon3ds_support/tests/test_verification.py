import unittest
from pokemon3ds_support.rng import MT19937,TinyMT32
from pokemon3ds_support.verification import compare,sample
from pokemon3ds_support.verification import replay,validate_executable,PROFILE
from pathlib import Path

class VerificationTests(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_replay_real_encounter_capture(self):
        folder=Path(__file__).parents[1]/'captures/20260920T222448.998704Z'
        for kind,total in [('mt',1592),('tiny',174)]:
            report=replay(folder,kind,10000)
            self.assertEqual(report['matched_advances'],total)
            self.assertTrue(report['continuous'])
    def test_fingerprint_rejects_wrong_build(self):
        class Fake:
            def read(self,address,size):return bytes(size)
        with self.assertRaisesRegex(ValueError,'fingerprint'):validate_executable(Fake())
    def test_transition_and_limit(self):
        for kind,model in [('mt',MT19937.seeded(123)),('tiny',TinyMT32([1,2,3,4]))]:
            before=model.to_bytes()
            for _ in range(7): model.next()
            after=model.to_bytes()
            self.assertEqual(compare(before,after,kind,7)['advances'],7)
            self.assertEqual(compare(before,after,kind,6)['status'],'unmatched')
            self.assertEqual(compare(before,before,kind,7)['status'],'unchanged')
    def test_zero_invalid(self):
        self.assertEqual(compare(bytes(2500),bytes(2500),'mt',1)['status'],'invalid_zero_state')
    def test_torn_and_changed_pointer(self):
        class Fake:
            chunk_size = 4096
            def __init__(self,values): self.values=iter(values)
            def read(self,*args): return next(self.values)
        a=TinyMT32([1,2,3,4]).to_bytes()
        ptr=(0x8000000).to_bytes(4,'little')
        self.assertFalse(sample(Fake([ptr,a,(0x8000010).to_bytes(4,'little')]),'tiny')[2])
        self.assertTrue(sample(Fake([ptr,a,ptr]),'tiny')[2])
        with self.assertRaises(ValueError): sample(Fake([bytes(4)]),'tiny')
