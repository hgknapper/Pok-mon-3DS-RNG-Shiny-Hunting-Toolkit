"""Replay the real named-pane capture and both observed flag traces.

Process RTTI scaffolding is synthetic; pane pointers/names and transition flags
come from preserved live captures. Corruptions exercise fail-closed behavior.
"""
import json
import struct
import unittest
from pathlib import Path
from unittest.mock import Mock
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.x15_state import X15StateReader, FIELD
from pokemon3ds_support.state_observer import StateObserver, ManualMode

SUPPORT=Path(__file__).resolve().parents[1]
ROOT=SUPPORT/'captures/state_gui_20260921T174359Z'
PROFILE=load_profile('XY_X_1.5')

class Memory:
    def __init__(self):
        self.data={};self.calls=[]
        report=json.loads((ROOT/'keywait_01_pane_lookup/report.json').read_text())
        old=json.loads((ROOT/'wait_01_null_cache_record/report.json').read_text())
        for reads in [old['last_targeted_reads'],report['reads']]:
            for key,value in reads.items():
                self.put(int(key.split(':')[0],16),bytes.fromhex(value))
        sample=json.loads((ROOT/'keywait_03_idle_fast/report.json').read_text())['samples'][0]
        self.word(sample['marker'],sample['marker_type'])
        for file,base,regions in [
            (SUPPORT/'captures/x15_20260921T164202Z/update_code.bin',0x100000,
             PROFILE['fingerprints']+[r for r in PROFILE['dialogue']['wait_mark']['fingerprints'] if r['address']<0x600000]),
            (ROOT/'36_hmeister/field_code.bin',0x6ab000,
             [r for r in PROFILE['dialogue']['wait_mark']['fingerprints'] if r['address']>=0x600000])]:
            data=file.read_bytes()
            for r in regions:
                a,n=r['address'],r['size'];self.put(a,data[a-base:a-base+n])
        p=report['process'];self.process=p
        for a,value in [(p['context']+0x14,p['manager']),(p['manager']+0x10,p['handle']),
                        (p['handle']+0xc,p['process']),(p['context']+0x18,PROFILE['event']['pointer_address']),
                        (PROFILE['event']['pointer_address'],p['event']),
                        (PROFILE['event']['flag_address'],p['event_flag'])]:self.word(a,value)
        self.put(p['handle'],b'\x02')
    def put(self,a,b):self.data.update({a+i:v for i,v in enumerate(b)})
    def word(self,a,v):self.put(a,struct.pack('<I',v))
    def read(self,a,n):
        self.calls.append((a,n))
        return bytes(self.data[a+i] for i in range(n))
    def reader(self):
        reader=X15StateReader(self,{},'test',PROFILE)
        p=self.process
        reader.type_name=lambda a:{p['manager']:'N10gamesystem15GameProcManagerE',
                                  p['process']:FIELD,p['event']:'N5field15EventScriptCallE'}.get(a)
        return reader

class DialoguePaneTests(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_captured_null_cache_ready_and_busy(self):
        g=Memory();r=g.reader()
        self.assertEqual(r().state,'DIALOGUE_READY')
        g.put(0x0850fd03,b'\0')
        self.assertEqual(r().state,'DIALOGUE_BUSY')
        self.assertNotIn((0x0823a894,4),g.calls) # optional cache is not required

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_both_real_transition_traces(self):
        g=Memory();reader=g.reader()
        for label in ['keywait_05_transition1_100ms','keywait_06_transition2']:
            rows=json.loads((ROOT/label/'report.json').read_text())['samples']
            states=[]
            for row in rows:
                g.put(row['child']+0xb7,bytes([row['flag']]))
                state=reader().state
                self.assertEqual(state,'DIALOGUE_READY' if row['bit'] else 'DIALOGUE_BUSY')
                if not states or state!=states[-1]:states.append(state)
            self.assertEqual(states,['DIALOGUE_READY','DIALOGUE_BUSY','DIALOGUE_READY'])

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_unknown_on_invalid_pointer_type_bounds_or_name(self):
        changes=[(0x0847f4f0,struct.pack('<I',0)), # manager->marker
                 (0x0847fcec,struct.pack('<I',0x599a54)),
                 (0x0847fd68,struct.pack('<h',1)), # lifecycle
                 (0x0847fd64,struct.pack('<I',136)), # index == count
                 (0x1402a3c4,struct.pack('<I',0xffffffff)),
                 (0x1402b468,b'xx'),
                 (0x0850fc4c,struct.pack('<I',0x5993b0)),
                 (0x005993d8,struct.pack('<I',0x30e22c))]
        for address,data in changes:
            with self.subTest(address=hex(address)):
                g=Memory();g.put(address,data)
                self.assertEqual(g.reader()().state,'UNKNOWN')

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_missing_child_and_cycle_fail_closed(self):
        for link in [0x0850fb5c,0x0850fb4c]:
            g=Memory();g.word(0x0850fb5c,link)
            self.assertEqual(g.reader()().state,'UNKNOWN')

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_torn_flag_is_unknown(self):
        g=Memory();original=g.read
        def torn(a,n):
            result=original(a,n)
            if a==0x0850fd03:g.put(a,b'\0')
            return result
        g.read=torn
        self.assertEqual(g.reader()().state,'UNKNOWN')

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_changed_chain_is_unknown(self):
        g=Memory();r=g.reader();original=r.snapshot
        def changed():
            result=original();g.word(0x0847f4f0,0);return result
        r.snapshot=changed
        self.assertEqual(r().state,'UNKNOWN')

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_live_code_mismatch_is_unknown(self):
        for address in [0x100000,0x73a840,0x30e228]:
            g=Memory();g.put(address,bytes([g.data[address]^1]))
            self.assertEqual(g.reader()().state,'UNKNOWN')

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_unexpected_event_is_not_ready(self):
        g=Memory();g.word(PROFILE['event']['flag_address'],0)
        self.assertEqual(g.reader()().state,'UNKNOWN')

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_wrong_revision_rejected(self):
        with self.assertRaises(ValueError):X15StateReader(Memory(),{},'test',load_profile('XY_X_1.0'))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_unknown_releases_and_never_sends_input(self):
        g=Memory();g.word(0x0847f4f0,0);release=Mock();press=Mock()
        observer=StateObserver(g.reader(),release,'test','XY_X_1.5')
        with self.assertRaises(ManualMode):observer.guarded_press('DIALOGUE_READY',press,'A')
        release.assert_called();press.assert_not_called()

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_disconnect_releases_and_never_sends_input(self):
        g=Memory();g.read=Mock(side_effect=OSError('GDB disconnected'));release=Mock();press=Mock()
        observer=StateObserver(g.reader(),release,'test','XY_X_1.5')
        with self.assertRaises(ManualMode):observer.guarded_press('DIALOGUE_READY',press,'A')
        release.assert_called();press.assert_not_called()

    def test_stop_before_read_releases_without_input(self):
        read=Mock();release=Mock();press=Mock()
        observer=StateObserver(read,release,'test','XY_X_1.5',stop=lambda:True)
        with self.assertRaises(ManualMode):observer.guarded_press('DIALOGUE_READY',press,'A')
        read.assert_not_called();press.assert_not_called();release.assert_called()
