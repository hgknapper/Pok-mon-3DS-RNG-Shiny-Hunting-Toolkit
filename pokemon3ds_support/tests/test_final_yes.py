"""One final input only; fabricated PK6 and boundary mutations."""
import struct,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from pokemon3ds_support.pokemon import decrypt,PERMS
from pokemon3ds_support.encounter import generated_starter_core,confirm_froakie_once
from pokemon3ds_support.x15_state import X15StateReader
from pokemon3ds_support.state_observer import Observation,ManualMode
from pokemon3ds_support.profiles import load_profile
ROOT=Path(__file__).resolve().parents[1]
PROFILE=load_profile('XY_X_1.5')
TRAINER=dict(name='Tests',tid=12345,sid=20255)
from pokemon3ds_support.tests.synthetic_pk6 import record
CORE=record()
def encrypt(raw):
    raw=bytearray(raw);struct.pack_into('<H',raw,6,sum(struct.unpack('<112H',raw[8:]))&65535)
    ec=int.from_bytes(raw[:4],'little');wire=bytearray(raw)
    for target,source in enumerate(PERMS[((ec>>13)&31)%24]):
        source=int(source);wire[8+source*56:8+(source+1)*56]=raw[8+target*56:8+(target+1)*56]
    seed=ec
    for o in range(8,232,2):
        seed=(seed*0x41c64e6d+0x6073)&0xffffffff
        struct.pack_into('<H',wire,o,struct.unpack_from('<H',wire,o)[0]^(seed>>16))
    return bytes(wire)
EMPTY=encrypt(bytes(232))
YES=Observation('CONFIRM_MENU_YES','test',{'starter_selector':dict(selected_starter='FROAKIE',selected_species=656,index=2,confirmation=dict(cursor=0,menu_phase=1,accepted=0))})
class FinalYesTests(unittest.TestCase):
    def reader(self):return X15StateReader(Mock(),TRAINER,'test',PROFILE)
    def decode(self,a,b):
        with patch('pokemon3ds_support.x15_state.validate_executable'):
            return self.reader().generated_starter((a,b))
    def run_once(self,post=CORE):
        real=self.reader();r=Mock(profile=PROFILE,return_value=YES)
        r.g.read.side_effect=[EMPTY,EMPTY,post,post]
        r.generated_starter=real.generated_starter;c=Mock()
        with patch('pokemon3ds_support.x15_state.validate_executable'):
            result=confirm_froakie_once(r,c)
        return result,c
    def test_real_owned_core(self):
        p=generated_starter_core(CORE,CORE,TRAINER)
        self.assertEqual((p['species'],p['ot'],p['tid'],p['sid']),(656,'Tests',12345,20255))
        self.assertEqual(p['stored_checksum'],p['calculated_checksum'])
    def test_stable_duplicates_required(self):
        self.assertEqual(self.decode(CORE,CORE).state,'STARTER_GENERATED')
        self.assertEqual(self.decode(CORE,CORE[:-1]).state,'UNKNOWN')
    def test_torn_unknown(self):self.assertEqual(self.decode(EMPTY,CORE).state,'UNKNOWN')
    def test_checksum_and_sanity_unknown(self):
        for offset in (4,6,90):
            b=bytearray(CORE);b[offset]^=1
            self.assertEqual(self.decode(b,b).state,'UNKNOWN')
    def test_wrong_species_name_owner_nature_egg(self):
        for offset,fmt,value in [(8,'H',650),(0xc,'H',1),(0xb0,'H',ord('B')),(0x1c,'B',25),(0x74,'I',1<<30)]:
            raw=bytearray(decrypt(CORE));struct.pack_into('<'+fmt,raw,offset,value);b=encrypt(raw)
            self.assertEqual(self.decode(b,b).state,'UNKNOWN')
    def test_one_yes_then_generated_no_more_input(self):
        result,c=self.run_once();self.assertEqual(result.state,'STARTER_GENERATED')
        c.press.assert_called_once_with('A',hold=.1);self.assertTrue(c.release_all.called)
        self.assertEqual(set(x[0] for x in c.method_calls),{'press','release_all'})
    def test_shiny_boundary_and_preservation(self):
        for xor in (0,15,16):
            raw=bytearray(decrypt(CORE));struct.pack_into('<I',raw,0x18,TRAINER['tid']^TRAINER['sid']^xor)
            result,c=self.run_once(encrypt(raw))
            self.assertEqual(result.evidence['pokemon']['shiny'],xor<16)
            c.press.assert_called_once_with('A',hold=.1)
            self.assertEqual(set(x[0] for x in c.method_calls),{'press','release_all'})
    def test_unknown_never_inputs(self):
        r=Mock(profile=PROFILE,return_value=Observation('UNKNOWN','test'));c=Mock()
        with self.assertRaises(ManualMode):confirm_froakie_once(r,c)
        c.press.assert_not_called();c.release_all.assert_called()
    def test_torn_post_stops_without_retry(self):
        r=Mock(profile=PROFILE,return_value=YES);r.g.read.side_effect=[EMPTY,EMPTY,EMPTY,CORE];c=Mock()
        with self.assertRaisesRegex(ManualMode,'Torn'):confirm_froakie_once(r,c)
        c.press.assert_called_once_with('A',hold=.1);c.release_all.assert_called()
    def test_input_exception_releases(self):
        r=Mock(profile=PROFILE,return_value=YES);r.g.read.side_effect=[EMPTY,EMPTY];c=Mock();c.press.side_effect=OSError('input')
        with self.assertRaises(OSError):confirm_froakie_once(r,c)
        c.press.assert_called_once();c.release_all.assert_called()
    def test_stop_and_timeout(self):
        r=Mock(profile=PROFILE,return_value=YES);c=Mock()
        with self.assertRaises(ManualMode):confirm_froakie_once(r,c,stop=lambda:True)
        c.press.assert_not_called();r.g.read.side_effect=[EMPTY,EMPTY]
        with self.assertRaisesRegex(ManualMode,'timeout'):confirm_froakie_once(r,c,clock=Mock(side_effect=[0,31]))
        c.press.assert_called_once_with('A',hold=.1)
    def test_existing_party_prevents_input(self):
        r=Mock(profile=PROFILE,return_value=YES);r.g.read.side_effect=[CORE,CORE];c=Mock()
        with self.assertRaises(ManualMode):confirm_froakie_once(r,c)
        c.press.assert_not_called()
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_current_live_result_and_generation_edge(self):
        import json
        root=ROOT/'captures/final_yes_20260922'
        manifest=json.loads((root/'verified_result.json').read_text())
        rows=[json.loads(x) for x in (root/manifest['result_folder']/'events.jsonl').read_text().splitlines()]
        pair=next(x['data'] for x in rows if x['kind']=='party')
        a,b=[(root/manifest['result_folder']/x['file']).read_bytes() for x in pair]
        observed=self.decode(a,b)
        self.assertEqual(observed.state,'STARTER_GENERATED')
        self.assertEqual(observed.evidence['pokemon'],manifest['pokemon'])
        self.assertEqual((manifest['pokemon']['ec'],manifest['pokemon']['pid']),(0x3c4f42ab,0x2657ee05))
        trace=[json.loads(x) for x in (root/'confirmation/events.jsonl').read_text().splitlines()]
        self.assertEqual([x['data']['button'] for x in trace if x['kind']=='input'],['A'])
        last=[x for x in trace if x['kind']=='party'][-1]
        torn=[(root/'confirmation'/x['file']).read_bytes() for x in last['data']]
        self.assertEqual(self.decode(*torn).state,'UNKNOWN')
        self.assertEqual(torn[1],b)
    def test_gdb_failure_after_input_releases_no_retry(self):
        r=Mock(profile=PROFILE,return_value=YES);r.g.read.side_effect=[EMPTY,EMPTY,ConnectionError('lost')];c=Mock()
        with self.assertRaises(ConnectionError):confirm_froakie_once(r,c)
        c.press.assert_called_once_with('A',hold=.1);c.release_all.assert_called()
    def test_last_observation_unknown_blocks_input(self):
        r=Mock(profile=PROFILE,side_effect=[YES,YES,YES,Observation('UNKNOWN','test')])
        r.g.read.side_effect=[EMPTY,EMPTY];c=Mock()
        with self.assertRaises(ManualMode):confirm_froakie_once(r,c)
        c.press.assert_not_called();c.release_all.assert_called()
    def test_wrong_generated_species_stops(self):
        r=Mock(profile=PROFILE,return_value=YES);r.g.read.side_effect=[EMPTY,EMPTY,CORE,CORE]
        r.generated_starter.return_value=Observation('UNKNOWN','test');c=Mock()
        with self.assertRaises(ManualMode):confirm_froakie_once(r,c)
        c.press.assert_called_once_with('A',hold=.1);c.release_all.assert_called()
