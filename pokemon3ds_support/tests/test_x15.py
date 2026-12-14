from pokemon3ds_support.tests.synthetic_pk6 import tmd
import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from pokemon3ds_support.detection import read_tmd, installed_revision
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.verification import sample, validate_executable, compare
from pokemon3ds_support.profile_reader import inspect_profile
from pokemon3ds_support.encounter import stable_party_slots

CAPTURE=Path(__file__).resolve().parents[1]/'captures/x15_20260921T164202Z'

class X15Tests(unittest.TestCase):
    def test_real_update_metadata(self):
        t=read_tmd(tmd())
        self.assertEqual((t['title_id'],t['title_version']),('0004000E00055D00',5232))
        self.assertEqual(t['contents'][0]['id'],'00000004')

    def test_truncated_unknown_tmd(self):
        for b in (b'',bytes(5000),tmd()[:-1]):
            with self.assertRaises(ValueError):read_tmd(b)

    def test_installed_update_fail_closed(self):
        original=tmd()
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'00000000.tmd';p.write_bytes(original)
            with self.assertRaisesRegex(ValueError,'title mismatch'):
                installed_revision([str(p)],'0004000E00055E00')
            b=bytearray(original);struct.pack_into('>H',b,0x1dc,999);p.write_bytes(b)
            with self.assertRaisesRegex(ValueError,'Unrecognized'):
                installed_revision([str(p)],'0004000E00055D00')
            p.write_bytes(original);(p.parent/'00000004.app').write_bytes(b'bad')
            with self.assertRaisesRegex(ValueError,'hash/size mismatch'):
                installed_revision([str(p)],'0004000E00055D00')

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_x10_profile_preserved(self):
        p=Path(__file__).resolve().parents[1]
        self.assertEqual((p/'profiles/XY_X_1.0.json').read_bytes(),
                         (p/'backups/x15_20260921T164202Z/XY_X_1.0.json').read_bytes())

    def test_no_unknown_profile_or_automation(self):
        with self.assertRaises(ValueError):load_profile('XY_X_1.4')
        self.assertFalse(load_profile('XY_X_1.5')['features']['automated_hunts'])

    def test_live_code_gate_rejects_wrong_revision(self):
        class Wrong:
            def read(self,a,n):return bytes(n)
        with self.assertRaisesRegex(ValueError,'fingerprint mismatch'):
            validate_executable(Wrong(),load_profile('XY_X_1.5'))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError,'fingerprint mismatch'):
                inspect_profile(Wrong(),{'title_id':'0004000000055D00','version':'1.5','profile':'XY_X_1.5'}, {},Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()),[])

    def test_wrong_identity_before_reads(self):
        class NoReads:
            def read(self,*args):raise AssertionError('Should not read RAM')
        with self.assertRaisesRegex(ValueError,'mismatch'):
            inspect_profile(NoReads(),{'title_id':'wrong','version':'1.5','profile':'XY_X_1.5'}, {},Path('/unused'))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_direct_rng_and_captured_transitions(self):
        p=load_profile('XY_X_1.5')
        for kind in ('mt','tiny'):
            expected=p['rng'][kind+'_state_address']
            first=(CAPTURE/'baseline'/('000_'+kind+'.bin')).read_bytes()
            class Direct:
                chunk_size=4096
                def read(self,a,n):
                    self.address=a
                    if a!=expected or n!=len(first):raise AssertionError('Wrong state address/size')
                    return first
            self.assertEqual(sample(Direct(),kind,p),(expected,first,True))
            for i in range(1,12):
                second=(CAPTURE/'baseline'/(f'{i:03d}_'+kind+'.bin')).read_bytes()
                self.assertEqual(compare(first,second,kind,1000)['status'],'exact_transition')
                first=second

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_party_revision_address_and_torn_guard(self):
        p=load_profile('XY_X_1.5');first=(CAPTURE/'baseline/000_party.bin').read_bytes()
        entries=stable_party_slots(first,first,{},p)
        self.assertEqual(entries[0]['address'],0x8ce1cf8)
        self.assertEqual([e['status'] for e in entries],['empty']*6)
        second=bytearray(first);second[0]^=1
        e=stable_party_slots(first,bytes(second),{},p)[0]
        self.assertEqual(e['status'],'unstable');self.assertNotIn('pokemon',e)

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_captured_turns_and_steps(self):
        def state(label):
            b=bytes.fromhex(json.loads((CAPTURE/label/'report.json').read_text())['samples'][-1]['player'])
            return b[2],struct.unpack_from('<fff',b,16)
        initial=state('menu_close');turn=state('up_turn')
        self.assertEqual(initial[1],turn[1]);self.assertEqual((initial[0],turn[0]),(2,0))
        self.assertEqual([state('up_move_'+str(i))[1][2] for i in (1,2,3)],[9873,9855,9837])
        self.assertEqual(state('left_turn'),(2,state('up_move_3')[1]))
        self.assertEqual(state('event_trigger')[1],(8235,147,9837))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_dialogue_flag_rejected_by_ground_truth(self):
        for label in ('menu_close','event_trigger'):
            r=json.loads((CAPTURE/label/'report.json').read_text())
            self.assertEqual(r['samples'][-1]['dialogue'],'0d000000')

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_real_froakie_and_rng_alignment(self):
        from pokemon3ds_support.research.analyze_froakie_capture import analyze
        result=analyze([CAPTURE/'generation_normalized'])
        p=result['froakie'][0]
        self.assertEqual((p['species'],p['ot_name'],p['tid'],p['sid']),(656,'Tests',12345,20255))
        self.assertEqual((p['sanity'],p['checksum'],p['calculated_checksum']),(0,9524,9524))
        self.assertEqual(p['shiny_xor'],54665);self.assertFalse(p['shiny'])
        hit=p['rng_matches'][0]
        self.assertEqual(hit['ec_output_index_zero_based'],351)
        self.assertTrue(hit['ivs_match']);self.assertTrue(hit['nature_match'])
        first=(CAPTURE/'froakie_received/00_party.bin').read_bytes()
        second=(CAPTURE/'froakie_received/01_party.bin').read_bytes()
        entries=stable_party_slots(first,second,{'tid':12345,'sid':20255},load_profile('XY_X_1.5'))
        self.assertTrue(entries[0]['core_stable'])
        self.assertEqual(entries[0]['pokemon']['ec'],1120733250)

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_menu_reversible_evidence(self):
        values=[]
        for label in ('nickname_menu','nickname_down','nickname_up'):
            row=json.loads((CAPTURE/label/'report.json').read_text())['samples'][-1]
            b=bytes.fromhex(row['menu'])
            self.assertEqual(struct.unpack_from('<I',b)[0],0x59bc48)
            self.assertEqual(struct.unpack_from('<I',b,0x44)[0],row['menu_pointer_candidate'])
            self.assertEqual(struct.unpack_from('<I',b,0xc4)[0],4)
            values.append(struct.unpack_from('<I',b,0xbc)[0])
        self.assertEqual(values,[0,1,0])
