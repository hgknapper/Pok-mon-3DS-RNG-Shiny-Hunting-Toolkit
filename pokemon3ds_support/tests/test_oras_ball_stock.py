import unittest
from unittest.mock import Mock
from pokemon3ds_support.oras_ball_stock import display_quantities
from pokemon3ds_support.encounter_catching import ORAS_BALLS


def stock(**inventory):
 return dict(status='ORAS_BALL_INVENTORY_STABLE',stable=True,inventory=inventory)

class StockTests(unittest.TestCase):
 def test_all_balls_including_absent_and_disabled(self):
  result=display_quantities(stock(**{'Poké Ball':12,'Master Ball':1}))
  self.assertEqual(set(result),set(ORAS_BALLS))
  self.assertEqual(result['Poké Ball'],12)
  self.assertEqual(result['Master Ball'],1)
  self.assertEqual(result['Ultra Ball'],0)
 def test_unknown_is_not_zero(self):
  for value in ({},dict(status='ORAS_BALL_INVENTORY_UNSTABLE',stable=False,inventory={}),stock(**{'Poké Ball':True}),stock(**{'Poké Ball':-1})):
   self.assertEqual(display_quantities(value),{})
 def test_gui_publication_is_queued_and_counts_only_verified_throws(self):
  from pokemon3ds_support.gui import Dashboard
  ui=Mock();ui.oras_ball_used={};ui.oras_ball_quantities={}
  def publish(snapshot, consumed=None):
   Dashboard._oras_publish_ball_inventory(ui,snapshot,consumed)
   ui.root.after.call_args.args[1]()
  Dashboard._oras_publish_ball_inventory(ui,stock(**{'Poké Ball':3}))
  self.assertEqual(ui.oras_ball_quantities,{})
  ui.root.after.call_args.args[1]()
  self.assertEqual(ui.oras_ball_quantities['Poké Ball'],3)
  publish(stock(**{'Poké Ball':2}),'Poké Ball')
  publish(stock(**{'Poké Ball':2}))
  self.assertEqual(ui.oras_ball_used,{'Poké Ball':1})
  publish({},'Poké Ball')
  self.assertEqual(ui.oras_ball_quantities,{})
  self.assertEqual(ui.oras_ball_used,{'Poké Ball':1})
  publish(stock(**{'Poké Ball':1}),'Poké Ball')
  publish(stock(),'Poké Ball')
  self.assertEqual(ui.oras_ball_quantities['Poké Ball'],0)
  self.assertEqual(ui.oras_ball_used['Poké Ball'],3)
 def test_hunt_publishes_after_exact_consumption_gate(self):
  import ast,inspect,textwrap
  from pokemon3ds_support.gui import Dashboard
  # Find the actual capture handler rather than a duplicate test implementation.
  source=inspect.getsource(Dashboard)
  tree=ast.parse(textwrap.dedent(source))
  gate=next(node for node in ast.walk(tree) if isinstance(node,ast.If)
       and isinstance(node.test,ast.Call) and isinstance(node.test.func,ast.Name)
       and node.test.func.id=='exact_ball_consumption')
  self.assertTrue(any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute)
       and n.func.attr=='_oras_publish_ball_inventory' for n in ast.walk(gate)))
 def test_idle_refresh_does_not_open_another_owner_during_hunt(self):
  from pokemon3ds_support.gui import Dashboard
  ui=Mock();ui._oras_trainer_refresh_active=False
  ui.oras_capture_worker.is_alive.return_value=True
  Dashboard._refresh_oras_trainer(ui)
  self.assertFalse(ui._oras_trainer_refresh_active)
  ui.root.after.assert_not_called()
