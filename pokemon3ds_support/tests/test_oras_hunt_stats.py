import tempfile
import unittest
from pathlib import Path
from pokemon3ds_support.oras_hunt_stats import HuntStats

class StatsTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.path=Path(self.tmp.name)/'history.json';self.now=0
  self.s=HuntStats(self.path,clock=lambda:self.now);self.s.start()
  self.p=dict(species=72,pid=123,ec=456,ivs=dict(HP=31),shiny_xor=4,ability_id=29,nature='Timid')
 def test_seen_rate_includes_rejected_encounters(self):
  self.s.encounter(self.p,False,'IV');self.now=60
  self.assertEqual(self.s.snapshot()['seen'],1);self.assertEqual(self.s.snapshot()['rate'],60)
  self.assertEqual(self.s.snapshot()['events'],[])
 def test_rate_updates_and_freezes_after_stop(self):
  self.s.encounter(self.p,True,'SHINY');self.now=60;self.s.finish();self.now=120
  self.assertEqual(self.s.snapshot()['rate'],60)
 def test_history_persists_with_exact_capture_status(self):
  self.s.encounter(self.p,True,'SHINY');self.s.caught({**self.p,'pid':999})
  self.assertEqual(self.s.snapshot()['events'][0]['status'],'SEEN')
  self.s.caught(self.p);new=HuntStats(self.path)
  self.assertEqual(new.snapshot()['events'][0]['status'],'CAUGHT — VERIFIED')
  self.assertEqual(new.snapshot()['events'][0]['pokemon']['ability_id'],29)
 def test_new_run_resets_rate_not_history(self):
  self.s.encounter(self.p,True,'IV');self.s.start()
  self.assertEqual(self.s.snapshot()['seen'],0);self.assertEqual(len(self.s.snapshot()['events']),1)
 def test_distinct_encounters_with_same_identity_are_counted(self):
  self.s.encounter(self.p,True,'SHINY');self.s.encounter(self.p,True,'SHINY')
  self.assertEqual(self.s.snapshot()['seen'],2)
  self.assertNotEqual(*[x['id'] for x in self.s.snapshot()['events']])
 def test_retries_do_not_increment_seen_or_duplicate_history(self):
  self.s.encounter(self.p,True,'SHINY');self.s.caught(self.p);self.s.caught(self.p)
  self.assertEqual(self.s.snapshot()['seen'],1);self.assertEqual(len(self.s.snapshot()['events']),1)

class WalkingObservationTests(unittest.TestCase):
 def observer(self,field):
  import ast,inspect,textwrap
  from unittest.mock import Mock
  from pokemon3ds_support.gui import Dashboard
  tree=ast.parse(textwrap.dedent(inspect.getsource(Dashboard._oras_wild_worker)))
  fn=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name=='observe')
  events=[]
  g=Mock();g.read.return_value=(0x7fa2dc if field else 0x7d85d0).to_bytes(4,'little')
  def battle(_):events.append('battle');return {'status':'AS_WILD_BATTLE_VERIFIED'}
  env=dict(gdb=g,read_position=Mock(return_value={'position_valid':True}),read_verified_as_battle_snapshot=battle)
  exec(compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),'observer','exec'),env)
  return env['observe'],events
 def test_field_avoids_full_battle_read(self):
  observe,events=self.observer(True)
  self.assertEqual(observe(lambda:events.append('release'))['state'],'OVERWORLD')
  self.assertEqual(events,[])
 def test_sprint_released_before_full_battle_probe(self):
  observe,events=self.observer(False)
  self.assertEqual(observe(lambda:events.append('release'))['state'],'BATTLE')
  self.assertEqual(events,['release','battle'])

class ShinyRateTests(unittest.TestCase):
 setUp = StatsTests.setUp
 def test_shiny_rate_excludes_iv_matches_and_capture_retries(self):
  self.s.encounter(self.p,True,'SHINY')
  self.s.caught(self.p);self.s.caught(self.p)
  self.s.encounter(self.p,True,'IV')
  self.s.encounter(self.p,False,'IV')
  self.now=1800
  result=self.s.snapshot()
  self.assertEqual(result['shinies'],1)
  self.assertEqual(result['shiny_rate'],1/3)
  self.assertEqual(result['rate'],6)
  self.s.finish();self.now=3600
  self.assertEqual(self.s.snapshot()['shiny_rate'],1/3)
 def test_session_reset_and_reload_do_not_count_old_shinies(self):
  self.s.encounter(self.p,True,'SHINY')
  self.assertEqual(self.s.snapshot()['shiny_rate'],1)
  self.s.start();self.now=60
  self.assertEqual(self.s.snapshot()['shiny_rate'],None)
  self.assertEqual(HuntStats(self.path).snapshot()['shinies'],0)
  self.assertEqual(len(self.s.snapshot()['events']),1)

class HistoryDateTests(unittest.TestCase):
 def test_iso_and_numeric_dates(self):
  from datetime import datetime
  from pokemon3ds_support.oras_hunt_stats import history_date
  iso='2026-12-12T15:23:42+00:00'
  stamp=datetime.fromisoformat(iso)
  expected=stamp.astimezone().strftime('%d/%m/%y')
  for value in (iso,iso.replace('+00:00','Z'),stamp.timestamp(),str(stamp.timestamp())):
   with self.subTest(value=value):self.assertEqual(history_date(value),expected)
 def test_invalid_date_is_explicit(self):
  from pokemon3ds_support.oras_hunt_stats import history_date
  for value in (None,'not a date',{},float('inf')):
   with self.subTest(value=value):self.assertEqual(history_date(value),'Unknown date')
 def test_gui_uses_iso_formatter_and_shiny_rate(self):
  from unittest.mock import Mock
  from pokemon3ds_support.gui import Dashboard
  from pokemon3ds_support.oras_hunt_stats import history_date
  ui=Mock()
  ui._oras_history_rendered=None
  ui.oras_found_tree.get_children.return_value=[]
  iso='2026-12-12T15:23:42+00:00'
  ui.oras_stats.snapshot.return_value=dict(seen=10,rate=20,shinies=1,shiny_rate=0.1,
   events=[dict(found_at=iso,pokemon=dict(species=72),reason='SHINY',status='SEEN')])
  Dashboard._refresh_oras_discoveries(ui)
  self.assertIn('Shiny rate: 1/10 encounters (10.00%)',ui.oras_rate.set.call_args.args[0])
  self.assertEqual(ui.oras_found_tree.insert.call_args.kwargs['values'][0],history_date(iso))
