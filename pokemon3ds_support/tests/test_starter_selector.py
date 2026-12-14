"""Real selector object captures; outer process RTTI scaffolding is synthetic.

Older checkpoints did not dump the upper camera; its settled zero flag is a
fixture assumption there, independently recorded in the integrated checkpoint.
Selection/model data and confirmation objects are actual preserved RAM bytes.
"""
import json,struct,unittest
from pathlib import Path
from unittest.mock import Mock
from pokemon3ds_support.x15_state import X15StateReader
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.state_observer import StateObserver,ManualMode

SUPPORT=Path(__file__).resolve().parents[1]
ROOT=SUPPORT/'captures/poke3_20260922'
PROFILE=load_profile('XY_X_1.5')

class Memory:
    def __init__(self,label='26_integrated_selector'):
        self.data={};folder=ROOT/label
        report=json.loads((folder/'report.json').read_text())
        self.row=report['samples'][-1];self.s=self.row['selector'];self.e=self.row['evidence']
        main=(SUPPORT/'captures/x15_20260921T164202Z/update_code.bin').read_bytes()
        for region in PROFILE['fingerprints']:
            a,n=region['address'],region['size'];self.put(a,main[a-0x100000:a-0x100000+n])
        self.put(0x6a9000,next((ROOT/'10_module').glob('Dll*.bin')).read_bytes())
        for f in folder.glob('*.bin'):
            if f.name.startswith('Dll'):continue
            address=int(f.stem.rsplit('_',1)[1],16);self.put(address,f.read_bytes())
        e=self.e;s=self.s
        for a,v in [(0x5eda08,e['context']),(e['context']+0x14,e['manager']),
                    (e['manager']+0x10,e['handle']),(e['handle']+0xc,e['process'])]:self.word(a,v)
        self.put(e['handle'],bytes([e['lifecycle']]))
        upper_camera=struct.unpack('<I',self.read(s['upper']+0xa0,4))[0]
        if upper_camera+0x20 not in self.data:self.put(upper_camera+0x20,b'\0')
    def put(self,a,b):self.data.update({a+i:v for i,v in enumerate(b)})
    def word(self,a,v):self.put(a,struct.pack('<I',v))
    def read(self,a,n):return bytes(self.data[a+i] for i in range(n))
    def reader(self):
        r=X15StateReader(self,{},'test',PROFILE);e=self.e
        r.type_name=lambda a:{e['manager']:'N10gamesystem15GameProcManagerE',
                             e['process']:'N3app11poke3select4ProcE'}.get(a)
        return r

class StarterSelectorTests(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_reversible_three_species_from_real_captures(self):
        cases=[('13_left_chespin',0,650,'CHESPIN'),('14_right_fennekin',1,653,'FENNEKIN'),
               ('15_right_froakie',2,656,'FROAKIE'),('16_left_fennekin',1,653,'FENNEKIN'),
               ('17_left_chespin',0,650,'CHESPIN')]
        for label,index,species,name in cases:
            with self.subTest(label=label):
                result=Memory(label).reader()();s=result.evidence['starter_selector']
                self.assertEqual(result.state,'STARTER_SELECT_READY')
                self.assertEqual((s['index'],s['selected_species'],s['selected_starter']),(index,species,name))
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_initial_none_does_not_claim_chespin(self):
        result=Memory('11_selector_baseline').reader()()
        self.assertEqual(result.state,'STARTER_SELECT_READY')
        self.assertIsNone(result.evidence['starter_selector']['selected_species'])
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_confirmation_reversible_yes_no_yes(self):
        for label,state in [('21_confirmation_inspect','CONFIRM_MENU_YES'),('22_confirm_no','CONFIRM_MENU_NO'),('23_confirm_yes_return','CONFIRM_MENU_YES')]:
            self.assertEqual(Memory(label).reader()().state,state)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_no_cancel_returns_to_same_froakie(self):
        result=Memory('25_cancel_no').reader()()
        self.assertEqual(result.state,'STARTER_SELECT_READY')
        self.assertEqual(result.evidence['starter_selector']['selected_species'],656)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_invalid_pointer_or_wrong_type(self):
        for key in ['process','view','lower','upper','data']:
            g=Memory();g.word(g.s[key],0)
            self.assertEqual(g.reader()().state,'UNKNOWN')
        g=Memory();g.word(g.s['view']+0x80,0)
        self.assertEqual(g.reader()().state,'UNKNOWN')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_out_of_range_and_disagreeing_index(self):
        for value in [4,0xffffffff,0]:
            g=Memory();g.word(g.s['lower']+0xb4,value)
            self.assertEqual(g.reader()().state,'UNKNOWN')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_wrong_module_fingerprint(self):
        g=Memory();g.put(0x6ab774,bytes([g.data[0x6ab774]^1]))
        self.assertEqual(g.reader()().state,'UNKNOWN')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_missing_module_or_process(self):
        g=Memory();g.word(g.s['process']+0x10,0)
        self.assertEqual(g.reader()().state,'UNKNOWN')
        g=Memory();g.word(g.e['handle']+0xc,0)
        self.assertEqual(g.reader()().state,'UNKNOWN')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_torn_selection_never_ready(self):
        g=Memory();r=g.reader();snap=r.snapshot
        def torn():
            result=snap();g.word(g.s['lower']+0xb4,1);g.word(g.s['upper']+0xec,1);return result
        r.snapshot=torn
        self.assertEqual(r().state,'UNKNOWN')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_animation_is_busy_not_permission(self):
        g=Memory();g.put(g.s['models'][0]+0x7c,b'\x01')
        self.assertEqual(g.reader()().state,'STARTER_SELECT_BUSY')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_real_confirmation_opening_trace(self):
        d=json.loads((ROOT/'20_froakie_confirmation/report.json').read_text())
        states=[]
        for row in d['samples']:
            s=row.get('selector')
            if s is None:continue # torn reads remain UNKNOWN, not a stable fixture
            g=Memory('21_confirmation_inspect');c=s['confirmation']
            g.put(s['lower']+0xbc,bytes([s['phase']]));g.put(s['lower']+0x2d,bytes([s['input_enabled']]))
            g.put(s['camera']+0x20,bytes([s['lower_camera_active']]))
            g.put(c['wrapper']+8,bytes([c['active']]));g.put(c['menu']+0x11,bytes([c['menu_phase']]))
            state=g.reader()().state
            if not states or states[-1]!=state:states.append(state)
        self.assertEqual(states,['STARTER_SELECT_BUSY','CONFIRM_MENU_YES'])
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_confirmation_guards(self):
        for field,value in [('cursor',2),('count',3),('accepted',1),('type',0)]:
            g=Memory('21_confirmation_inspect');c=g.s['confirmation'];a=c['cursor_obj']
            if field=='cursor':g.word(a+0x2c,value)
            elif field=='count':g.word(a+0x24,value)
            elif field=='accepted':g.put(a+0x30,bytes([value]))
            else:g.word(c['menu'],value)
            self.assertNotEqual(g.reader()().state,'CONFIRM_MENU_YES')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_wrong_species_and_mode_fail_closed(self):
        g=Memory();g.put(g.s['models'][2]+0xc,struct.pack('<H',1))
        self.assertEqual(g.reader()().state,'UNKNOWN')
        g=Memory();g.put(g.s['data']+4,b'\x01')
        self.assertEqual(g.reader()().state,'UNKNOWN')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_unknown_releases_and_sends_nothing(self):
        g=Memory();g.word(g.s['lower']+0xb4,99);release=Mock();press=Mock()
        observer=StateObserver(g.reader(),release,'test','XY_X_1.5')
        with self.assertRaises(ManualMode):observer.guarded_press('STARTER_SELECT_READY',press,'A')
        release.assert_called();press.assert_not_called()
