import unittest
from pokemon3ds_support.oras_ball_position import exact_ball_consumption

def snapshot(quantity, stable=True):
    return dict(status='ORAS_BALL_INVENTORY_STABLE' if stable else 'ORAS_BALL_INVENTORY_UNSTABLE',
                stable=stable, records=[dict(item_id=2,quantity=quantity)] if quantity else [])

class ConsumptionGuardTests(unittest.TestCase):
    def test_exact_one_ball(self):
        self.assertTrue(exact_ball_consumption(snapshot(5),snapshot(4),2))
        self.assertTrue(exact_ball_consumption(snapshot(1),snapshot(0),2))
    def test_unchanged_or_extra_decrement(self):
        for qty in (5,3,0,6):
            self.assertFalse(exact_ball_consumption(snapshot(5),snapshot(qty),2))
    def test_unstable_read_cannot_prove_use(self):
        self.assertFalse(exact_ball_consumption(snapshot(5),snapshot(4,False),2))
        self.assertFalse(exact_ball_consumption(snapshot(5,False),snapshot(4),2))
        self.assertFalse(exact_ball_consumption(snapshot(1),{},2))
    def test_medicine_cannot_count_as_ball(self):
        self.assertFalse(exact_ball_consumption(snapshot(5),snapshot(4),23))

class PostcaptureRecoveryTests(unittest.TestCase):
    def test_b_returns_to_field_without_waiting_for_stale_cursor(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import Mock,patch
        from pokemon3ds_support.gui import Dashboard
        bot=SimpleNamespace(oras_capture_stop=threading.Event())
        controls=Mock();gdb=Mock()
        with patch('pokemon3ds_support.oras_wild.read_as_postcapture_candidate',return_value={'status':'AS_NICKNAME_PROMPT_CANDIDATE'}), patch('pokemon3ds_support.oras_wild.read_as_nickname_cursor_candidate',return_value={'status':'AS_NICKNAME_CURSOR_CANDIDATE','selected':'YES'}), patch('pokemon3ds_support.oras_wild.read_as_runtime_state',return_value={'status':'AS_FIELD_VERIFIED'}), patch('pokemon3ds_support.oras_wild.read_oras_party_snapshot',return_value={}), patch('pokemon3ds_support.oras_wild.verify_oras_capture',return_value={'status':'ORAS_CAPTURE_VERIFIED','target':{'pid':123}}):
            result=Dashboard._oras_finish_postcapture(bot,gdb,controls,{}, {'tid':1,'sid':2}, {})
        self.assertEqual(result['status'],'CAUGHT_PK6_VERIFIED')
        self.assertEqual([c.args[0] for c in controls.press.call_args_list],['B'])

    def test_field_without_capture_delta_does_not_count(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import Mock,patch
        from pokemon3ds_support.gui import Dashboard
        bot=SimpleNamespace(oras_capture_stop=threading.Event())
        with patch('pokemon3ds_support.oras_wild.read_as_postcapture_candidate',return_value={'status':'AS_NICKNAME_PROMPT_CANDIDATE'}), patch('pokemon3ds_support.oras_wild.read_as_nickname_cursor_candidate',return_value={'status':'AS_NICKNAME_CURSOR_CANDIDATE','selected':'YES'}), patch('pokemon3ds_support.oras_wild.read_as_runtime_state',return_value={'status':'AS_FIELD_VERIFIED'}), patch('pokemon3ds_support.oras_wild.read_oras_party_snapshot',return_value={}), patch('pokemon3ds_support.oras_wild.verify_oras_capture',return_value={'status':'ORAS_CAPTURE_UNKNOWN'}):
            with self.assertRaisesRegex(RuntimeError,'ORAS_CAPTURE_DELTA_UNVERIFIED'):
                Dashboard._oras_finish_postcapture(bot,Mock(),Mock(),{}, {'tid':1,'sid':2}, {})

class VerifiedCountTests(unittest.TestCase):
    def test_field_alone_cannot_count_capture(self):
        from unittest.mock import Mock,patch
        from pokemon3ds_support.gui import Dashboard
        with patch('pokemon3ds_support.oras_wild.read_as_runtime_state',return_value={'status':'AS_FIELD_VERIFIED'}), patch('pokemon3ds_support.oras_wild.read_oras_party_snapshot',return_value={'slots':[]}), patch('pokemon3ds_support.oras_wild.read_oras_pc_snapshot') as pc:
            with self.assertRaisesRegex(RuntimeError,'ORAS_CAPTURE_DELTA_UNVERIFIED'):
                Dashboard._oras_verify_capture_delta(Mock(),{'tid':1,'sid':2},{'species':72,'pid':4,'ec':5},{'slots':[]})
            pc.assert_not_called()

    def test_full_party_requires_new_exact_pc_identity(self):
        from unittest.mock import Mock,patch
        from pokemon3ds_support.gui import Dashboard
        target={'species':72,'pid':4,'ec':5}
        new={'slots':[{'checksum_valid':True,'decoded':target,'slot':9,'box':0}]}
        with patch('pokemon3ds_support.oras_wild.read_as_runtime_state',return_value={'status':'AS_FIELD_VERIFIED'}), patch('pokemon3ds_support.oras_wild.read_oras_party_snapshot',return_value={'slots':[]}), patch('pokemon3ds_support.oras_wild.read_oras_pc_snapshot',return_value=new):
            proof=Dashboard._oras_verify_capture_delta(Mock(),{'tid':1,'sid':2},target,{'slots':[]},{'slots':[]})
            self.assertEqual(proof['storage'],'pc')
            with self.assertRaisesRegex(RuntimeError,'ORAS_CAPTURE_DELTA_UNVERIFIED'):
                Dashboard._oras_verify_capture_delta(Mock(),{'tid':1,'sid':2},target,{'slots':[]},new)
