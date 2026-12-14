"""Reference semantics and model-stability audit; no live emulator actions."""
from dataclasses import replace
import hashlib,inspect,json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from pokemon3ds_support.auto_rng import (Policy,distribution,TriggerObservation,AutomaticRNG,
    InvalidAttempt,TargetSkipped,LearnedStore)
from pokemon3ds_support.xy_rng_target import TRIGGER_REFERENCE,MainMTEngine,XYStarterEncounter
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.tests.test_auto_rng import ToyAdapter,ToySnapshot
from pokemon3ds_support.tests.test_rng_calibration import snapshot
from pokemon3ds_support.starter_model import MTSnapshot
from pokemon3ds_support.rng_calibration import locate_generated_starter
from pokemon3ds_support.rng import MT19937
from pokemon3ds_support.control import KeyboardController

class DistributionTests(unittest.TestCase):
    def test_live_style_distribution_selects_dynamic_mode(self):
        values=[323,323,323,323,321]
        s=distribution(values,Policy())
        self.assertEqual(s['selected_intrinsic_delay'],323)
        self.assertEqual(s['targetability'],'TARGETABLE_BEST_EFFORT')
        self.assertTrue(s['targetable'])
    def test_two_close_tied_samples_use_documented_provisional_rule(self):
        s=distribution([102,100],Policy())
        self.assertEqual(s['status'],'STABLE');self.assertTrue(s['mode_tied'])
        self.assertEqual(s['selected_intrinsic_delay'],100)
        self.assertEqual(s['mode_selection_policy'],'HIGHEST_FREQUENCY_THEN_NEAREST_MEDIAN_THEN_LOWER')
    def test_production_executor_contains_no_current_game_delay_literal(self):
        import pokemon3ds_support.auto_rng as auto_rng
        import pokemon3ds_support.xy_rng_target as xy_rng_target
        self.assertNotIn('323',inspect.getsource(auto_rng))
        self.assertNotIn('323',inspect.getsource(xy_rng_target))
    def test_exact_repeated_values_are_targetable(self):
        s=distribution([100,100,100],Policy())
        self.assertEqual(s['status'],'STABLE');self.assertTrue(s['exact_targetable'])
        self.assertEqual(s['targetability'],'TARGETABLE_EXACT');self.assertEqual(s['selected_intrinsic_delay'],100)
    def test_zero_spread_not_required_for_model_stability(self):
        s=distribution([100,101,99,100,100],Policy())
        self.assertEqual(s['status'],'STABLE');self.assertFalse(s['exact_targetable'])
        self.assertEqual(s['model_reconstruction'],'REPRODUCED')
        self.assertTrue(s['targetable']);self.assertEqual(s['targetability'],'TARGETABLE_BEST_EFFORT')
        self.assertEqual(s['selected_intrinsic_delay'],100)
    def test_two_separated_modes_not_averaged_to_fake_delay(self):
        s=distribution([100,104,100,104,100],Policy())
        self.assertEqual(s['status'],'UNSTABLE');self.assertFalse(s['exact_targetable'])
        self.assertEqual(s['values'],[100,104,100,104,100]);self.assertEqual(s['range'],4)
    def test_wide_distribution_unstable(self):
        s=distribution([100,140,180],Policy())
        self.assertEqual(s['status'],'UNSTABLE');self.assertFalse(s['exact_targetable']);self.assertFalse(s['targetable'])
    def test_reference_alignment_required_even_for_identical_values(self):
        s=distribution([47,47,47],Policy(),reference_verified=False)
        self.assertEqual(s['status'],'STABLE');self.assertFalse(s['exact_targetable'])
        self.assertEqual(s['targetability'],'REFERENCE_UNVERIFIED')
    def test_policy_dimensionless_tolerance_does_not_encode_game_value(self):
        for scale in (1,10,100):
            s=distribution([scale*x for x in (100,101,99,100,100)],Policy())
            self.assertEqual(s['status'],'STABLE');self.assertAlmostEqual(s['relative_range'],.02)

class ReferenceObjectTests(unittest.TestCase):
    def test_relative_to_absolute_conversion_uses_rng_advance_only(self):
        s=ToySnapshot('s');r=TriggerObservation(s,'reference',73,s,1,{'time':999},'READY')
        self.assertEqual(r.absolute_reference(19),92)
        with self.assertRaises(InvalidAttempt):r.absolute_reference(-1)
    def test_reference_session_mismatch_refused(self):
        with self.assertRaises(InvalidAttempt):
            TriggerObservation(ToySnapshot('s'),'ref',0,ToySnapshot('different'),0,{},'READY')
    def test_calibration_only_never_transitions_even_with_perfect_distribution(self):
        with tempfile.TemporaryDirectory() as root:
            adapter=ToyAdapter(31);bot=AutomaticRNG(adapter,LearnedStore(root),
                policy=Policy(maximum_calibration_attempts=5),calibration_only=True)
            result=bot.run()
            self.assertEqual(adapter.calls,[('calibration',i) for i in range(1,6)])
            self.assertIn('NO TARGET ATTEMPT',result['status']);self.assertEqual(bot.biases()['sample_count'],0)
    def test_no_target_when_reference_audit_pending(self):
        with tempfile.TemporaryDirectory() as root:
            adapter=ToyAdapter(31);adapter.targeting_ready=False
            bot=AutomaticRNG(adapter,LearnedStore(root),test_one=True)
            result=bot.run()
            self.assertEqual(adapter.calls,[('calibration',i) for i in range(1,3)])
            self.assertIn('TARGETABILITY UNRESOLVED',result['status'])
    def test_narrow_model_authorizes_best_effort_targeting(self):
        with tempfile.TemporaryDirectory() as root:
            adapter=ToyAdapter([100,101,99,100,100]);bot=AutomaticRNG(adapter,LearnedStore(root))
            result=bot.run()
            self.assertEqual(result['intrinsic']['status'],'STABLE')
            self.assertFalse(result['intrinsic']['exact_targetable'])
            self.assertTrue(result['intrinsic']['targetable'])
            self.assertEqual(result['intrinsic']['targetability'],'TARGETABLE_BEST_EFFORT')
            self.assertEqual(adapter.calls[:2],[('calibration',1),('calibration',2)])
            self.assertEqual(adapter.calls[2:],[('target',i) for i in range(1,11)])

class RealReferenceAuditTests(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_persisted_v2_epoch_is_compatible_and_selects_modal_delay(self):
        root=Path(__file__).resolve().parents[1]
        profile=load_profile('XY_X_1.5')
        trainer=dict(sha256='bef0e9ec1774ede7bc89d0cfb0b2e912c2c8c77547c2d77f1ad2e465454331c3',
                     tid=12345,sid=20255)
        adapter=XYStarterEncounter({'game':'X','version':'1.5'},profile,trainer,656,100,None)
        store=LearnedStore(root/'calibration/automatic')
        policy=Policy(**{name:profile['automatic_rng'][name] for name in (
            'minimum_samples','maximum_calibration_attempts','maximum_target_attempts',
            'maximum_intrinsic_spread','maximum_model_relative_spread','search_bound','minimum_trigger_lead')})
        # Audit the explicitly preserved five-sample V2 epoch.  Do not use
        # open_epoch(): active hunts intentionally create newer two-sample
        # epochs, so "latest" is mutable user state rather than a fixture.
        epoch=root/'calibration/automatic/0057136a5ded4c8eded6429e8554189663f904f0f2507c4568fe65579cd35c4c/bed995d92a6747e6b85763454d7f8a2c'
        meta=json.loads((epoch/'epoch.json').read_text())
        self.assertTrue(store._compatible_key(meta['key'],adapter.key))
        rows=[json.loads(path.read_text()) for path in (epoch/'intrinsic').glob('*.json')]
        rows.sort(key=lambda row:row['created_utc'])
        values=[row['reference_advance'] for row in rows if row['valid'] and row['exact_match']]
        stats=distribution(values,policy,reference_verified=True)
        self.assertEqual(stats['values'],[323,323,323,323,321])
        self.assertEqual(stats['selected_intrinsic_delay'],323)
        self.assertEqual(stats['targetability'],'TARGETABLE_BEST_EFFORT')
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_five_original_samples_are_untouched_exact_reconstructions(self):
        root=Path(__file__).resolve().parents[1]
        audit=json.loads((root/'captures/rng_reference_audit_20260922.json').read_text())
        self.assertEqual(len(audit['rows']),5)
        for row in audit['rows']:
            path=Path(row['record']);raw=path.read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(),row['record_sha256'])
            r=json.loads(raw);meta=r['snapshot'];state=(path.parent/r['snapshot_file']).read_bytes()
            self.assertEqual(hashlib.sha256(state).hexdigest(),row['snapshot_sha256'])
            s=MTSnapshot(meta['game'],meta['revision'],meta['profile'],meta['session_id'],meta['trainer_name'],
                         meta['tid'],meta['sid'],meta['address'],state,meta['captured_utc'])
            match=locate_generated_starter(s,r['actual'],656,s.session_id,100000)
            self.assertEqual(match.status,'EXACT');self.assertEqual(match.candidate.ec_advance,r['reference_advance'])
            self.assertNotIn('trigger_observation',r)
        verdict=distribution([r['reference_advance'] for r in audit['rows']],Policy(),reference_verified=False)
        self.assertFalse(verdict['exact_targetable']);self.assertEqual(verdict['targetability'],'REFERENCE_UNVERIFIED')

class InputHookTests(unittest.TestCase):
    def controller(self):
        c=KeyboardController.__new__(KeyboardController);c.config='synthetic';c.mapping={'buttons':{'A':'X'},'name':'test'}
        c.keys={'A':44};c.ecodes=SimpleNamespace(EV_KEY=1);c.held=set();c.closed=False;c.stop=lambda:False
        c.device=Mock();return c
    def test_hook_runs_after_focus_before_keydown_and_preserves_release(self):
        c=self.controller();order=[];c.device.write.side_effect=lambda *a:order.append(('key',a))
        with patch('pokemon3ds_support.control.active_keyboard_mapping',return_value=c.mapping),\
             patch('pokemon3ds_support.control.window',return_value=[{'id':'game','active':True}]),\
             patch('pokemon3ds_support.control.time.sleep'):
            c.press('A',hold=.02,before_keydown=lambda:order.append(('observation',)))
        self.assertEqual(order[0],('observation',));self.assertIn(('key',(1,44,1)),order)
        self.assertEqual(order[-1],('key',(1,44,0)))
    def test_hook_error_sends_no_keydown(self):
        c=self.controller()
        with patch('pokemon3ds_support.control.active_keyboard_mapping',return_value=c.mapping),\
             patch('pokemon3ds_support.control.window',return_value=[{'id':'game','active':True}]),\
             patch('pokemon3ds_support.control.time.sleep'):
            with self.assertRaises(InvalidAttempt):
                c.press('A',before_keydown=lambda:(_ for _ in ()).throw(InvalidAttempt('bad ref')))
        self.assertNotIn(((1,44,1),),[x.args for x in c.device.write.call_args_list])
        self.assertTrue(all(call.args[-1]==0 for call in c.device.write.call_args_list))
    def test_focus_lost_during_hook_sends_no_keydown(self):
        c=self.controller()
        with patch('pokemon3ds_support.control.active_keyboard_mapping',return_value=c.mapping),\
             patch('pokemon3ds_support.control.window',side_effect=[[{'id':'game','active':True}]]*2+[[{'id':'gui','active':True}]]),\
             patch('pokemon3ds_support.control.time.sleep'):
            with self.assertRaisesRegex(RuntimeError,'focus changed'):c.press('A',before_keydown=lambda:None)
        self.assertTrue(all(call.args[-1]==0 for call in c.device.write.call_args_list))

if __name__=='__main__':unittest.main()
