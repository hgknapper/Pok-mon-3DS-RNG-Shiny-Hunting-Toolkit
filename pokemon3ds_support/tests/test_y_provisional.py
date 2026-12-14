from pokemon3ds_support.tests.synthetic_pk6 import tmd as synthetic_tmd
"""Offline identity and shared-controller checks for the provisional Y 1.5 port."""
import hashlib,json,struct,tempfile,unittest
from dataclasses import replace
from pathlib import Path

from pokemon3ds_support.auto_rng import AutomaticRNG,LearnedStore
from pokemon3ds_support.detection import detect,installed_revision,live_window_identity
from pokemon3ds_support.gui import calibration_control_ready
from pokemon3ds_support.hunt_runtime import TARGETS
from pokemon3ds_support.profiles import load_profile,is_xy_starter_profile
from pokemon3ds_support.starter_model import XYStarterGenerationPolicy
from pokemon3ds_support.tests.test_auto_rng import ToyAdapter,KEY
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.xy_rng_target import XYStarterEncounter,TRIGGER_REFERENCE

ROOT=Path(__file__).resolve().parents[1]
X_TMD=ROOT/'captures/x15_20260921T164202Z/update.tmd'
Y_BASE='0004000000055E00';Y_UPDATE='0004000E00055E00'

def y_update_fixture(folder,title_version=5216):
    folder=Path(folder);tmd=bytearray(synthetic_tmd())
    signature=struct.unpack_from('>I',tmd)[0]
    body={0x10000:0x240,0x10001:0x140,0x10002:0x80,0x10003:0x240,0x10004:0x140,0x10005:0x80}[signature]
    app=bytearray(0x300);app[0x100:0x104]=b'NCCH';struct.pack_into('<H',app,0x20e,5)
    table=body+0x9c4
    tmd[body+0x4c:body+0x54]=bytes.fromhex(Y_UPDATE)
    struct.pack_into('>H',tmd,body+0x9c,title_version)
    struct.pack_into('>H',tmd,body+0x9e,1)
    struct.pack_into('>IHHQ',tmd,table,4,0,0,len(app))
    tmd[table+16:table+48]=hashlib.sha256(app).digest()
    path=folder/'00000000.tmd';path.write_bytes(tmd);(folder/'00000004.app').write_bytes(app)
    return path

class ProvisionalYTests(unittest.TestCase):
    def test_live_captions_distinguish_x_and_y(self):
        x=live_window_identity(lambda **_: [{'caption':'Azahar | Pokémon X'}])
        y=live_window_identity(lambda **_: [{'caption':'Azahar | Pokémon Y'}])
        self.assertEqual(x['title_id'],'0004000000055D00')
        self.assertEqual(y['title_id'],Y_BASE)
        self.assertNotEqual(x['title_id'],y['title_id'])

    def test_y_installed_update_maps_exact_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            path=y_update_fixture(folder)
            version,profile,evidence=installed_revision([str(path)],Y_UPDATE)
        self.assertEqual((version,profile),('1.5','XY_Y_1.5'))
        self.assertEqual((evidence['title_id'],evidence['title_version'],evidence['remaster']),
                         (Y_UPDATE,5216,5))

    def test_unknown_y_revision_fails_without_x_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            path=y_update_fixture(folder,999)
            with self.assertRaisesRegex(ValueError,'Unrecognized update revision'):
                installed_revision([str(path)],Y_UPDATE)

    def test_detect_selects_y_profile_from_y_storage(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);sd=root/'sd';nand=root/'nand';nand.mkdir();content=sd/'Nintendo 3DS/a/b/title/0004000e/00055e00/content'
            content.mkdir(parents=True);fixture=y_update_fixture(content)
            config=root/'config';config.write_text(f'sdmc_directory={sd}\nnand_directory={nand}\n')
            result=detect(root/'empty',config,Y_BASE,'synthetic live Y caption')
        self.assertEqual((result['game'],result['version'],result['profile']),('Y','1.5','XY_Y_1.5'))
        self.assertEqual(result['update_id'],Y_UPDATE)

    def test_y_profile_retains_copy_provenance_and_live_chespin_scope(self):
        x=load_profile('XY_X_1.5');y=load_profile('XY_Y_1.5')
        self.assertEqual((y['game'],y['title_id'],y['version']),('Y',Y_BASE,'1.5'))
        self.assertTrue(is_xy_starter_profile(y))
        self.assertIn('LIVE VERIFIED — CHESPIN',y['provisional_port']['status'])
        self.assertIn('FENNEKIN/FROAKIE',y['provisional_port']['status'])
        self.assertEqual(y['provisional_port']['source_profile'],'XY_X_1.5')
        copied_paths=(
            ('rng','mt_state_address'),('rng','tiny_state_address'),
            ('trainer_ram','address'),('party','address'),('party','stride'),
            ('player','direction_address'),('player','position_addresses'),
            ('event','pointer_address'),('event','flag_address'),
            ('dialogue','address'),
            ('starter_selector','module_base'),('starter_selector','index_offset'),
        )
        for section,key in copied_paths:
            self.assertEqual(y[section][key],x[section][key],f'{section}.{key}')
        self.assertTrue(all(row['live_gate'] for row in y['fingerprints']))
        self.assertEqual([row['sha256'] for row in y['fingerprints']],
                         [row['sha256'] for row in x['fingerprints']])
        self.assertFalse(y['starter_selector']['enforce_module_sha256'])

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_y_identity_gate_uses_statically_matched_code_regions(self):
        image=(ROOT/'captures/x15_20260921T164202Z/update_code.bin').read_bytes()
        class ImageReader:
            def __init__(self):self.reads=[]
            def read(self,address,size):
                self.reads.append((address,size));offset=address-0x100000
                return image[offset:offset+size]
        reader=ImageReader();profile=load_profile('XY_Y_1.5')
        validate_executable(reader,profile)
        self.assertEqual(reader.reads,[(row['address'],row['size']) for row in profile['fingerprints']])

    def test_shared_starters_species_and_gui_readiness(self):
        self.assertEqual(TARGETS,{'Chespin':650,'Fennekin':653,'Froakie':656})
        self.assertEqual(load_profile('XY_Y_1.5')['starter_selector']['species'],[650,653,656])
        self.assertTrue(calibration_control_ready({'profile':'XY_Y_1.5'},'RNG Manipulation','Normal'))

    def test_y_uses_shared_encounter_model_and_dynamic_trainer(self):
        profile=load_profile('XY_Y_1.5');identity={'game':'Y','version':'1.5','profile':'XY_Y_1.5'}
        trainer={'name':'YTrainer','tid':1234,'sid':5678,'sha256':'different-save'}
        encounter=XYStarterEncounter(identity,profile,trainer,'Froakie',100,lambda *args:None)
        self.assertEqual(encounter.key.encounter_model,'XY_ORDINARY_STARTER_V1')
        self.assertEqual(encounter.key.trigger_reference,TRIGGER_REFERENCE)
        self.assertEqual((encounter.key.game,encounter.key.profile),('Y','XY_Y_1.5'))
        self.assertFalse(XYStarterGenerationPolicy.supports_unthrottled_approach)

    def test_x_calibration_does_not_seed_fresh_y_hunt(self):
        with tempfile.TemporaryDirectory() as folder:
            store=LearnedStore(folder)
            x=ToyAdapter(31)
            AutomaticRNG(x,store,test_one=True).run()
            ykey=replace(KEY,game='Y',profile='XY_Y_1.5',revision='1.5',trigger_reference=TRIGGER_REFERENCE)
            y=ToyAdapter(47,key=ykey)
            bot=AutomaticRNG(y,store,test_one=True,force_fresh=True);bot.run()
            stats=bot.stats()
        self.assertEqual(y.calls[:2],[('calibration',1),('calibration',2)])
        self.assertEqual(stats['values'],[47,47])
        self.assertNotIn(31,stats['values'])

if __name__=='__main__':unittest.main()
