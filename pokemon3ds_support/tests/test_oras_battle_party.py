import unittest
from unittest.mock import patch, Mock
from pokemon3ds_support.oras_battle_party import read_battle_party,read_replacement_ui,replace_fainted,replacement_step

class Memory:
    def __init__(self):self.data={}
    def put(self,a,v,n=4):
        raw=v if isinstance(v,bytes) else v.to_bytes(n,'little')
        self.data.update({a+i:b for i,b in enumerate(raw)})
    def read(self,a,n):return bytes(self.data.get(a+i,0) for i in range(n))

def setup():
    m=Memory();process=0x8c69214;owner=0x8100000;parent=0x8110000;root=parent+0xd4;actions=0x8120000;menu=0x8130000;selection=0x8140000
    m.put(process,0x7d85d0);m.put(process+0x28,owner);m.put(owner,0x5de4ac);m.put(owner+0x178,2)
    m.put(process+0x34,parent);m.put(parent,0x5de4ac);m.put(root,0x7d87e0);m.put(root+0x190,actions);m.put(actions+0x194,menu)
    m.put(menu,0x7d8f28);m.put(menu+0x124,selection);m.put(selection+0x10,7);m.put(selection+0x14,0,1)
    identities=[]
    for i,hp in enumerate((0,155)):
        row=0x8150000+i*0x1000;obj=row+0x100;core=row+0x200
        d=dict(species=264+i,pid=123+i,ec=456+i,egg=False);identities.append(d)
        m.put(owner+0x160+4*i,row);m.put(row,obj);m.put(obj,0x5de89c);m.put(obj+4,core);m.put(core,i,1)
        m.put(row+0xc,d['species'],2);m.put(row+0xe,155,2);m.put(row+0x10,hp,2);m.put(row+0x18,50,1);m.put(row+0x19,i,1)
        m.put(menu+0xe4+8*i,row)
    resident={'slots':[dict(slot=i,checksum_valid=True,decoded=d) for i,d in enumerate(identities)]}
    return m,resident,identities

class NativeReaderTests(unittest.TestCase):
    def read_fixture(self,m,resident,identities,fn=read_battle_party):
        with patch('pokemon3ds_support.oras_battle_party.read_oras_party_snapshot',return_value=resident),patch('pokemon3ds_support.oras_battle_party.decode',side_effect=lambda raw:identities[raw[0]]):
            return fn(m.read)
    def test_live_hp_not_stored_party_hp(self):
        m,r,d=setup();r['slots'][0]['current_hp']=53
        x=self.read_fixture(m,r,d)
        self.assertEqual(x['rows'][0]['current_hp'],0)
        self.assertFalse(x['rows'][0]['healthy']);self.assertTrue(x['rows'][1]['healthy'])
    def test_reordered_battle_party_retains_real_slot(self):
        m,r,d=setup();m.put(0x8100160,0x8151000);m.put(0x8100164,0x8150000)
        self.assertEqual(self.read_fixture(m,r,d)['active_slot'],1)
    def test_identity_mismatch_stops(self):
        m,r,d=setup();r['slots'][1]['decoded']={**d[1],'pid':999}
        self.assertEqual(self.read_fixture(m,r,d)['status'],'UNKNOWN')
    def test_invalid_hp_stops(self):
        m,r,d=setup();m.put(0x8151010,500,2)
        self.assertEqual(self.read_fixture(m,r,d)['status'],'UNKNOWN')
    def test_native_selected_row(self):
        m,r,d=setup();m.put(0x8140014,1,1)
        x=self.read_fixture(m,r,d,read_replacement_ui)
        self.assertEqual(x['status'],'AS_REPLACEMENT_LIST_VERIFIED');self.assertEqual(x['selected'],1)
    def test_retained_inactive_menu_not_authority(self):
        m,r,d=setup();m.put(0x8120194,0)
        self.assertEqual(self.read_fixture(m,r,d,read_replacement_ui)['status'],'UNKNOWN')
    def test_bad_cursor_stops(self):
        m,r,d=setup();m.put(0x8140014,255,1)
        self.assertEqual(self.read_fixture(m,r,d,read_replacement_ui)['status'],'UNKNOWN')

class ReplacementControllerTests(unittest.TestCase):
    def scenario(self,ignored=False,stale=False,stopped=False):
        identity=dict(species=720,pid=3,ec=4)
        healthy=dict(slot=1,decoded=identity,healthy=True,current_hp=155,menu_index=1)
        party={'status':'AS_BATTLE_PARTY_VERIFIED','rows':[{'current_hp':0,'healthy':False},healthy]}
        state={'phase':'list','cursor':3};inputs=[]
        def ui(_):
            if stale:return {'status':'UNKNOWN'}
            if state['phase']=='list':return dict(status='AS_REPLACEMENT_LIST_VERIFIED',menu=7,selected=state['cursor'],rows=[healthy])
            return dict(status='AS_REPLACEMENT_DETAIL_VERIFIED',menu=8,selected=0,rows=[healthy])
        def press(b,**kw):
            inputs.append(b)
            if b=='UP' and not ignored:state['cursor']=1
            elif b=='A':state['phase']='detail' if state['phase']=='list' else 'battle'
        def hp(_):return {'status':'AS_BATTLE_PARTY_VERIFIED','rows':[healthy]} if state['phase']=='battle' else party
        with patch('pokemon3ds_support.oras_battle_party.read_battle_party',side_effect=hp),patch('pokemon3ds_support.oras_battle_party.read_replacement_ui',side_effect=ui),patch('pokemon3ds_support.oras_wild.read_as_fainted_menu_candidate',return_value={'status':'UNKNOWN'}),patch('pokemon3ds_support.oras_wild.read_verified_as_battle_snapshot',return_value={'status':'AS_WILD_BATTLE_VERIFIED'}):
            try:result=replace_fainted(Mock(),press,lambda:stopped,sleep=lambda _:None)
            except RuntimeError as exc:result=str(exc)
        return inputs,result
    def test_success_reobserves_before_each_confirm(self):
        inputs,result=self.scenario();self.assertEqual(inputs,['UP','A','A']);self.assertEqual(result['status'],'AS_WILD_BATTLE_VERIFIED')
    def test_ignored_direction_never_confirms(self):
        inputs,result=self.scenario(ignored=True);self.assertEqual(inputs,['UP']);self.assertEqual(result,'FAINTED_CURSOR_MOVE_UNVERIFIED')
    def test_stale_owner_never_confirms(self):
        inputs,result=self.scenario(stale=True);self.assertEqual(inputs,[]);self.assertEqual(result,'FAINTED_MENU_UNVERIFIED')
    def test_stop_prevents_all_input(self):
        inputs,result=self.scenario(stopped=True);self.assertEqual(inputs,[]);self.assertEqual(result,'USER_STOPPED')
    def test_route_uses_observed_origin(self):
        self.assertEqual(replacement_step(5,1),'UP');self.assertEqual(replacement_step(2,3),'RIGHT')
        with self.assertRaises(ValueError):replacement_step(6,1)
