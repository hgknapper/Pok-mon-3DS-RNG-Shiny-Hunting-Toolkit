"""RNG prediction regressions. Real fixtures are preserved live captures."""
import json,time,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from pokemon3ds_support.rng import MT19937
from pokemon3ds_support.starter_model import (
    MTSnapshot,StarterFilter,generation_from_outputs,predict_future_outputs,
    search_starter_targets,starter_candidate_from_outputs)

ROOT=Path(__file__).resolve().parents[1]
CAPTURES=ROOT/'captures'

def snapshot(state,session='session-a',tid=12345,sid=20255,revision='1.5',profile='XY_X_1.5'):
    return MTSnapshot('X',revision,profile,session,'Tests',tid,sid,0x08C52848,state,1.0)

class StarterModelTests(unittest.TestCase):
    REAL=(
      ('20260921T073404.878995Z','00000_mt.bin',3415,'1.0','XY_X_1.0'),
      ('20260921T111500.373109Z','00000_mt.bin',55451,'1.0','XY_X_1.0'),
      ('x15_20260921T164202Z/generation_normalized','froakie_generate_00_mt.bin',351,'1.5','XY_X_1.5'))

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_three_real_froakie_captures(self):
        analyses=(CAPTURES/'20260921T073404.878995Z/froakie_analysis.json',
                  CAPTURES/'20260921T111500.373109Z/froakie_analysis.json',
                  CAPTURES/'x15_20260921T164202Z/froakie_analysis.json')
        for fixture,analysis in zip(self.REAL,analyses):
            folder,name,advance,revision,profile=fixture
            expected=json.loads(analysis.read_text())['froakie'][0]
            candidate=generation_from_outputs(snapshot((CAPTURES/folder/name).read_bytes(),revision=revision,profile=profile),advance,'Froakie')
            actual=candidate.to_dict()
            for field in ('ec','pid','nature','shiny_xor','shiny'):self.assertEqual(actual[field],expected[field])
            self.assertEqual(actual['ivs'],{key:expected['ivs'][key] for key in actual['ivs']})

    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_x10_has_two_independent_real_generations(self):
        values=[]
        for folder,name,advance,revision,profile in self.REAL[:2]:
            c=generation_from_outputs(snapshot((CAPTURES/folder/name).read_bytes(),revision=revision,profile=profile),advance)
            values.append((c.ec,c.pid))
        self.assertNotEqual(values[0],values[1])

    def test_shiny_boundaries(self):
        tid,sid=0x1111,0x2222
        for xor,expected in ((0,True),(15,True),(16,False)):
            pid=(tid^sid^xor)<<16
            c=starter_candidate_from_outputs([0,pid]+[0]*8,0,tid,sid)
            self.assertEqual((c.shiny_xor,c.shiny),(xor,expected))

    def test_perfect_iv_filter_uses_at_least_semantics(self):
        c=starter_candidate_from_outputs([0,0]+[(31<<27)]*6+[0,0],0,0,0)
        self.assertEqual(c.perfect_iv_count,6)
        for required in range(7):
            self.assertEqual(StarterFilter(shiny=None,minimum_perfect_ivs=required).matches(c),True)
        partial=starter_candidate_from_outputs([0,0,(31<<27),(31<<27),0,0,0,0,0,0],0,0,0)
        self.assertEqual(partial.perfect_iv_count,2)
        self.assertTrue(StarterFilter(minimum_perfect_ivs=0).matches(partial))
        self.assertTrue(StarterFilter(shiny=None,minimum_perfect_ivs=2).matches(partial))
        self.assertFalse(StarterFilter(shiny=None,minimum_perfect_ivs=3).matches(partial))
        self.assertFalse(StarterFilter(shiny=True,minimum_perfect_ivs=0).matches(
            starter_candidate_from_outputs([0,0x00100000]+[0]*8,0,0,0)))

    def test_search_requires_shiny_and_perfect_iv_requirement(self):
        s=snapshot(MT19937.seeded(12345).to_bytes())
        plain=search_starter_targets(s,20000,target='Froakie')
        self.assertIsNotNone(plain.candidate)
        self.assertEqual(plain.candidate.ec_advance,1197)
        self.assertEqual(plain.candidate.perfect_iv_count,0)
        filtered=search_starter_targets(s,50000,StarterFilter(minimum_perfect_ivs=1),target='Froakie')
        self.assertIsNotNone(filtered.candidate)
        self.assertGreater(filtered.candidate.ec_advance,plain.candidate.ec_advance)
        self.assertTrue(filtered.candidate.shiny)
        self.assertGreaterEqual(filtered.candidate.perfect_iv_count,1)
        self.assertEqual(filtered.candidate.ec_advance,41359)

    def test_iv_upper_bits_nature_multiply_high_and_a8_unused(self):
        sources=[(n<<27)|0x12345 for n in (1,2,3,4,5,31)]
        outputs=[0x12345678,0x89ABCDEF,*sources,0xFFFFFFFF,0x80000000]
        c=starter_candidate_from_outputs(outputs,0,1,2)
        self.assertEqual(list(c.ivs.values()),[1,2,3,4,5,31])
        self.assertEqual(c.nature_index,(0x80000000*25)>>32)
        self.assertNotEqual(c.nature_index,0x80000000%25)
        changed=starter_candidate_from_outputs(outputs[:8]+[0]+outputs[9:],0,1,2)
        self.assertEqual((c.nature_index,c.nature_name),(changed.nature_index,changed.nature_name))
        self.assertNotEqual(c.raw_a8,changed.raw_a8)

    def test_snapshot_future_is_deterministic_and_does_not_mutate(self):
        state=MT19937.seeded(5489).to_bytes();s=snapshot(state)
        before=s.state
        self.assertEqual(predict_future_outputs(s,700),predict_future_outputs(s,700))
        self.assertEqual(s.state,before)
        # Exercises index wrap/twist from the copied snapshot.
        rng=MT19937.from_bytes(state);self.assertEqual(predict_future_outputs(s,630),[rng.next() for _ in range(630)])

    def test_nearest_shiny_and_bound(self):
        s=snapshot(MT19937.seeded(12345).to_bytes())
        found=search_starter_targets(s,20000,target='Froakie')
        self.assertEqual(found.status,'FOUND');self.assertTrue(found.candidate.shiny)
        self.assertEqual(found.candidate.ec_advance,found.examined-1)
        if found.candidate.ec_advance:
            absent=search_starter_targets(s,found.candidate.ec_advance-1,target='Froakie')
            self.assertEqual(absent.status,'NO TARGET WITHIN SEARCH WINDOW')

    def test_clean_no_target_and_determinism(self):
        s=snapshot(MT19937.seeded(2).to_bytes())
        a=search_starter_targets(s,100,StarterFilter(shiny=None),predicate=lambda c:False)
        b=search_starter_targets(s,100,StarterFilter(shiny=None),predicate=lambda c:False)
        self.assertEqual((a.status,a.examined),(b.status,b.examined))
        self.assertEqual(a.status,'NO TARGET WITHIN SEARCH WINDOW');self.assertEqual(a.examined,101)

    def test_ids_change_shiny_not_random_fields(self):
        state=MT19937.seeded(7).to_bytes()
        a=generation_from_outputs(snapshot(state,tid=1,sid=2),20,'Chespin')
        b=generation_from_outputs(snapshot(state,tid=3,sid=4),20,'Froakie')
        self.assertEqual((a.ec,a.pid,a.ivs,a.nature_index),(b.ec,b.pid,b.ivs,b.nature_index))
        self.assertNotEqual(a.shiny_xor,b.shiny_xor)

    def test_species_is_separate_report_metadata(self):
        s=snapshot(MT19937.seeded(9).to_bytes())
        candidates=[generation_from_outputs(s,12,target) for target in ('Chespin','Fennekin','Froakie')]
        self.assertEqual([c.species for c in candidates],[650,653,656])
        self.assertEqual(len({(c.ec,c.pid,tuple(c.ivs.values()),c.nature_index) for c in candidates}),1)

    def test_sessions_are_explicit_and_not_concatenated(self):
        state=MT19937.seeded(11).to_bytes();a=snapshot(state,'reset-a');b=snapshot(state,'reset-b')
        ca=generation_from_outputs(a,0);cb=generation_from_outputs(b,0)
        self.assertEqual((ca.ec,ca.pid),(cb.ec,cb.pid));self.assertNotEqual(ca.session_id,cb.session_id)
        other=snapshot(MT19937.seeded(12).to_bytes(),'reset-c')
        self.assertNotEqual(predict_future_outputs(a,2),predict_future_outputs(other,2))

class LivePredictionTests(unittest.TestCase):
    def test_read_only_live_operation_has_no_write_or_input_path(self):
        from pokemon3ds_support import rng_prediction as live
        profile=json.loads((ROOT/'profiles/XY_X_1.5.json').read_text())
        state=MT19937.seeded(44).to_bytes();trainer=dict(name='Tests',tid=12345,sid=20255)
        identity=dict(game='X',version='1.5',title_id=profile['title_id'],profile='XY_X_1.5',
                      save_candidates=['unused'],trainer=trainer)
        raw=bytearray(0x62);raw[0:4]=(12345).to_bytes(2,'little')+(20255).to_bytes(2,'little');raw[0x48:0x52]='Tests'.encode('utf-16-le')
        g=Mock();g.select.return_value={'selected':True};g.__enter__=Mock(return_value=g);g.__exit__=Mock(return_value=False)
        g.read.side_effect=[bytes(raw),bytes(raw)]
        with patch.object(live,'validate_executable'),patch.object(live,'sample',return_value=(profile['rng']['mt_state_address'],state,True)):
            result=live.read_only_prediction(20000,'Froakie',identity,g_factory=lambda:g)
        self.assertTrue(result['read_only']);self.assertEqual((result['gameplay_inputs'],result['f6_inputs'],result['guest_writes'],result['save_writes']),(0,0,0,0))
        self.assertEqual(result['live_target_execution'],'DISABLED');self.assertEqual(result['search']['status'],'FOUND')
        self.assertFalse(hasattr(g,'write') and g.write.called)

    def test_wrong_revision_fails_before_gdb(self):
        from pokemon3ds_support.rng_prediction import read_only_prediction
        factory=Mock()
        with self.assertRaises(RuntimeError):read_only_prediction(identity={'profile':'XY_X_1.0','save_candidates':['x']},g_factory=factory)
        factory.assert_not_called()

if __name__=='__main__':unittest.main()
