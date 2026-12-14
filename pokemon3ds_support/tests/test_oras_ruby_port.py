import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from pokemon3ds_support.oras_wild_profile import load_oras_profile,verify_as_wild_identity

RAW=('f05f2de90040a0e10160a0e102a0b0e1','d46572009c657200086472001c627200',
     '58009fe5001090e5600051e30700002a','10402de90040b0e1010054130a00000a')

class RubyIdentityTests(unittest.TestCase):
 def fixture(self,game):
  p=load_oras_profile(game)
  blocks={i['address']:bytes.fromhex(v) for i,v in zip(p['battle_fingerprints'],RAW)}
  blocks[p['trainer']['tid_sid_address']]=bytes.fromhex('7b00c801')
  blocks[p['battle_process']['main_process_pointer']]=p['battle_process']['main_process_vtable'].to_bytes(4,'little')
  identity=dict(game=game,title_id=p['title_id'],update_evidence=dict(contents=[dict(sha256=p['identity']['app_sha256'])]))
  return p,identity,blocks
 def test_both_titles_dispatch_to_their_own_profile(self):
  for game in ('Omega Ruby','Alpha Sapphire'):
   p,i,b=self.fixture(game)
   result=verify_as_wild_identity(lambda a,s:b[a][:s],i)
   self.assertEqual(result['status'],'ORAS_WILD_IDENTITY_VERIFIED')
   self.assertEqual(result['profile_id'],p['id'])
   self.assertEqual(result['trainer']['tid'],123)
   self.assertEqual(result['trainer']['sid'],456)
   self.assertFalse(result['input_authorized'])
 def test_sapphire_hash_cannot_authorize_ruby(self):
  p,i,b=self.fixture('Omega Ruby')
  i['update_evidence']['contents'][0]['sha256']=load_oras_profile('Alpha Sapphire')['identity']['app_sha256']
  read=Mock()
  self.assertEqual(verify_as_wild_identity(read,i)['status'],'GAME_IDENTITY_INVALID')
  read.assert_not_called()
 def test_title_mismatch_and_unsupported_game_fail_closed(self):
  p,i,b=self.fixture('Omega Ruby');i['title_id']='000400000011C500'
  self.assertEqual(verify_as_wild_identity(Mock(),i)['status'],'GAME_IDENTITY_INVALID')
  self.assertEqual(verify_as_wild_identity(Mock(),dict(game='Y'))['status'],'GAME_IDENTITY_INVALID')
 def test_changed_battle_code_is_rejected(self):
  p,i,b=self.fixture('Omega Ruby');b[p['battle_fingerprints'][1]['address']]=bytes(16)
  self.assertEqual(verify_as_wild_identity(lambda a,s:b[a][:s],i)['status'],'GAME_IDENTITY_INVALID')
 def test_field_gate_does_not_need_unloaded_battle_module(self):
  p,i,b=self.fixture('Omega Ruby')
  for point in p['battle_fingerprints'][1:]:del b[point['address']]
  result=verify_as_wild_identity(lambda a,s:b[a][:s],i,include_battle=False)
  self.assertEqual(result['status'],'ORAS_WILD_IDENTITY_VERIFIED')
  self.assertEqual(result['validation_scope'],'main executable')
  self.assertFalse(result['input_authorized'])

class SharedOrasPanelTests(unittest.TestCase):
 def test_shared_panel_remains_visible_for_either_game_only(self):
  from pokemon3ds_support.gui import Dashboard
  for game in ('Omega Ruby','Alpha Sapphire',None):
   tab=Mock();states={}
   tab.tab.side_effect=lambda key,**kw:states.setdefault(key,{}).update(kw)
   ui=SimpleNamespace(main_tabs=tab,_xy_tab_ids=('xystarter','xywild','xybreed'),
    _game_tab_ids={'Omega Ruby':('orstart','shared','orbreed'),'Alpha Sapphire':('asstart','shared','asbreed')},
    oras_page_title=Mock(),oras_profile_description=Mock())
   Dashboard.update_game_tabs(ui,game)
   self.assertEqual(states['shared']['state'],'normal' if game else 'hidden')
   self.assertEqual(states['xywild']['state'],'hidden')
   if game:self.assertEqual(states['shared']['text'],game+' Wild Hunt')
 def test_only_one_set_of_oras_controls_is_built(self):
  import inspect
  from pokemon3ds_support.gui import Dashboard
  s=inspect.getsource(Dashboard.__init__)
  self.assertIn("if family == 'Alpha Sapphire' and feature == 'Wild Hunt':",s)
  self.assertIn('frames.append(shared_oras_wild)\n                    continue',s)
