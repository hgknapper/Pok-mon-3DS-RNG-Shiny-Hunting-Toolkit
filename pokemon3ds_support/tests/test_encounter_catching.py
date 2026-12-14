import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.encounter_catching import (
    AutoCatchController, CatchPolicy, TargetEvaluation, TargetHistory, WildTargetPolicy,
    XY_ITEMS_BASE, XY_ITEMS_LENGTH, XYItemsPocketReader, XY_LEGAL_BALLS,
    ORAS_ITEMS_LENGTH, ORASItemsPocketReader, parse_oras_items_pocket,
    evaluate_targets, parse_xy_items_pocket,
    validate_ball_priority, xy_ball_inventory,
)
from pokemon3ds_support.wild_horde_runner import apply_target_policy


def pokemon(*, shiny=False, ivs=(20,20,20,20,20,20), ec=1, pid=2):
    names=("HP","Attack","Defense","SpAttack","SpDefense","Speed")
    return {"species":316,"ec":ec,"pid":pid,"shiny":shiny,
            "checksum_valid":True,"ivs":dict(zip(names,ivs))}


def decision(kind='SINGLE', mons=None):
    mons=mons or [pokemon()]
    return {"classification":kind,"status":"NON_SHINY","current_opponents":[
        {"slot":i,"fingerprint":f'fp{i}',"pokemon":mon} for i,mon in enumerate(mons)]}


class TargetPolicyTests(unittest.TestCase):
    def test_oras_items_reader_uses_gen6_pairs_and_protects_master_ball(self):
        import struct
        raw = bytearray(ORAS_ITEMS_LENGTH)
        struct.pack_into('<HH', raw, 0, 15, 3)  # Quick Ball
        struct.pack_into('<HH', raw, 4, 1, 1)   # Master Ball
        reader = ORASItemsPocketReader(lambda address, size: bytes(raw))
        self.assertEqual(reader.inventory(), {'Quick Ball': 3})
        self.assertEqual(reader.inventory(allow_master_ball=True),
                         {'Quick Ball': 3, 'Master Ball': 1})
        self.assertEqual(parse_oras_items_pocket(bytes(raw))[0]['name'], 'Quick Ball')
    def test_plain_non_target_and_shiny_always_target(self):
        self.assertEqual(evaluate_targets(decision(),WildTargetPolicy()).status,'NON_TARGET')
        result=evaluate_targets(decision(mons=[pokemon(shiny=True)]),WildTargetPolicy())
        self.assertTrue(result.target);self.assertIn('SHINY',result.reasons)

    def test_catch_every_applies_to_single_not_horde(self):
        policy=WildTargetPolicy(catch_every_encounter=True)
        self.assertIn('CATCH_EVERY_ENCOUNTER',evaluate_targets(decision(),policy).reasons)
        horde=decision('HORDE',[pokemon(ec=i+1,pid=i+10) for i in range(5)])
        self.assertFalse(evaluate_targets(horde,policy).target)

    def test_minimum_stat_and_total_are_independent_or_rules(self):
        spread=(31,31,31,31,31,25)
        self.assertFalse(evaluate_targets(decision(mons=[pokemon(ivs=spread)]),
            WildTargetPolicy(minimum_iv_per_stat=30)).target)
        total=evaluate_targets(decision(mons=[pokemon(ivs=spread)]),
            WildTargetPolicy(minimum_iv_total=180))
        self.assertTrue(total.target);self.assertEqual(total.reasons,('IV_TOTAL',))
        both=evaluate_targets(decision(mons=[pokemon(ivs=(30,30,30,30,30,30))]),
            WildTargetPolicy(minimum_iv_per_stat=30,minimum_iv_total=180))
        self.assertEqual(both.reasons,('IV_MINIMUM_STAT_AND_TOTAL',))
        failed=evaluate_targets(decision(mons=[pokemon(ivs=(31,31,31,20,31,20))]),
            WildTargetPolicy(minimum_iv_per_stat=30,minimum_iv_total=180))
        self.assertFalse(failed.target)

    def test_horde_evaluates_each_active_pokemon(self):
        mons=[pokemon(ec=i+1,pid=i+10) for i in range(5)]
        mons[3]=pokemon(shiny=True,ec=9,pid=19)
        out=evaluate_targets(decision('HORDE',mons),WildTargetPolicy(minimum_iv_total=186))
        self.assertTrue(out.target);self.assertEqual(out.targets[0]['slot'],3)

    def test_missing_enabled_iv_evidence_is_unknown(self):
        mon=pokemon();mon.pop('ivs')
        self.assertEqual(evaluate_targets(decision(mons=[mon]),
            WildTargetPolicy(minimum_iv_total=100)).status,'UNKNOWN')

    def test_threshold_validation_and_duplicate_priority(self):
        for value in (-1,32):
            with self.assertRaises(ValueError):WildTargetPolicy(minimum_iv_per_stat=value)
        for value in (-1,187):
            with self.assertRaises(ValueError):WildTargetPolicy(minimum_iv_total=value)
        with self.assertRaisesRegex(ValueError,'duplicates'):
            validate_ball_priority(('Quick Ball','Quick Ball'))
        with self.assertRaisesRegex(ValueError,'unsupported'):
            validate_ball_priority(('Beast Ball',))

    def test_only_legitimate_xy_ball_ids_are_exposed(self):
        self.assertEqual(set(XY_LEGAL_BALLS), {1,2,3,4,6,7,8,9,10,11,12,13,14,15})
        for item_id in (5,16,492,493,494,495,496,497,498,499,500,576):
            self.assertNotIn(item_id, XY_LEGAL_BALLS)
        for name in ('Safari Ball','Cherish Ball','Fast Ball','Level Ball','Lure Ball',
                     'Heavy Ball','Love Ball','Friend Ball','Moon Ball','Sport Ball',
                     'Park Ball','Dream Ball','Beast Ball'):
            with self.assertRaises(ValueError): validate_ball_priority((name,))

    def test_xy_inventory_parser_filters_zero_and_unsupported_records(self):
        raw=bytearray(XY_ITEMS_LENGTH)
        import struct
        struct.pack_into('<HH',raw,4*3,15,7)      # Quick Ball
        struct.pack_into('<HH',raw,4*4,2,12)      # Ultra Ball
        struct.pack_into('<HH',raw,4*5,3,0)       # zero Great Ball
        struct.pack_into('<HH',raw,4*6,493,99)    # hacked Level Ball
        struct.pack_into('<HH',raw,4*7,1,1)       # Master Ball
        records=parse_xy_items_pocket(bytes(raw))
        self.assertEqual([(r['item_id'],r['slot_index'],r['quantity']) for r in records],
                         [(15,3,7),(2,4,12),(1,7,1)])
        self.assertEqual(xy_ball_inventory(bytes(raw)),{'Quick Ball':7,'Ultra Ball':12})
        self.assertEqual(xy_ball_inventory(bytes(raw),allow_master_ball=True),
                         {'Quick Ball':7,'Ultra Ball':12,'Master Ball':1})
        with self.assertRaises(ValueError): parse_xy_items_pocket(bytes(raw[:-1]))

    def test_target_time_inventory_reader_uses_one_contiguous_request(self):
        raw=bytearray(XY_ITEMS_LENGTH)
        import struct
        struct.pack_into('<HH',raw,12,15,4)
        calls=[]
        reader=XYItemsPocketReader(lambda address,size:(calls.append((address,size)) or bytes(raw)))
        self.assertEqual(reader.inventory(),{'Quick Ball':4})
        self.assertEqual(calls,[(XY_ITEMS_BASE,XY_ITEMS_LENGTH)])

    def test_live_policy_action_is_run_auto_catch_or_preserve(self):
        plain=decision();plain['escape_authorized']=True
        out=apply_target_policy(plain,WildTargetPolicy(),CatchPolicy())
        self.assertEqual(out['target_action'],'RUN');self.assertTrue(out['escape_authorized'])
        self.assertGreaterEqual(out['target_predicate_seconds'],0)
        out=apply_target_policy(plain,WildTargetPolicy(catch_every_encounter=True),
                                CatchPolicy(auto_catch=True))
        self.assertEqual(out['status'],'TARGET_FOUND');self.assertEqual(out['target_action'],'AUTO_CATCH')
        horde=decision('HORDE',[pokemon(shiny=(i==2),ec=i+1,pid=i+10) for i in range(5)])
        horde.update(status='SHINY_FOUND',escape_authorized=False)
        out=apply_target_policy(horde,WildTargetPolicy(),CatchPolicy(auto_catch=True))
        self.assertEqual(out['target_action'],'PRESERVE');self.assertEqual(out['status'],'SHINY_FOUND')

    def test_iv_target_stops_and_preserves_even_when_shiny_auto_catch_is_on(self):
        high=decision(mons=[pokemon(ivs=(31,31,31,31,31,31))])
        out=apply_target_policy(high,WildTargetPolicy(minimum_iv_per_stat=31),
                                CatchPolicy(auto_catch=True))
        self.assertEqual(out['status'],'TARGET_FOUND')
        self.assertEqual(out['target_action'],'PRESERVE')
        self.assertFalse(out['escape_authorized'])
        self.assertEqual(out['target_decision']['reasons'],['IV_MINIMUM_STAT'])

    def test_nonshiny_target_history_is_durable_and_deduplicated_per_encounter(self):
        with tempfile.TemporaryDirectory() as folder:
            history=TargetHistory(Path(folder)/'targets.json')
            target=evaluate_targets(decision(),WildTargetPolicy(catch_every_encounter=True)).targets[0]
            first=history.record(encounter_id='enc-1',capture_directory=folder,target=target)
            again=history.record(encounter_id='enc-1',capture_directory=folder,target=target)
            self.assertEqual(first,again);self.assertEqual(history.summary()['total_targets'],1)
            self.assertTrue(history.update(first,'CAUGHT — VERIFIED',{'ball_used':'Quick Ball'}))
            restored=TargetHistory(Path(folder)/'targets.json').summary()['events'][0]
            self.assertEqual(restored['catch_status'],'CAUGHT — VERIFIED')
            self.assertEqual(restored['catch_metadata']['ball_used'],'Quick Ball')


class FakeBackend:
    def __init__(self,outcomes=('CAUGHT',),inventory=None,ready=True):
        self.outcomes=list(outcomes);self.items=dict(inventory or {'Quick Ball':1,'Ultra Ball':5})
        self.ready=ready;self.calls=[];self.target_valid=True;self.caught=True
        self.save_ok=True;self.reload_ok=True;self.first=True
    def capabilities(self):return {'ready':self.ready,'missing':['catch_result_state'],'reason':'unavailable'}
    def verify_target(self,target):self.calls.append('verify_target');return self.target_valid
    def create_save_state(self,target):self.calls.append('create_save_state');return 'checkpoint' if self.save_ok else None
    def verify_save_state(self,c):self.calls.append('verify_save_state');return self.save_ok
    def inventory(self):self.calls.append('inventory');return dict(self.items)
    def first_turn(self):return self.first
    def wait_command_menu(self,target):self.calls.append('wait_menu');return True
    def enter_ball_pocket(self):self.calls.append('bag');return True
    def select_ball(self,ball):self.calls.append(('select',ball));return True
    def throw_ball(self,ball):self.calls.append(('throw',ball));self.items[ball]-=1;return True
    def await_result(self,target):self.calls.append('result');return self.outcomes.pop(0)
    def verify_caught(self,target):self.calls.append('verify_caught');return self.caught
    def reload_save_state(self,c):self.calls.append('reload');return self.reload_ok
    def reestablish_target(self,target):self.calls.append('reestablish');return self.reload_ok
    def save_in_game(self):self.calls.append('save_game');return True
    def release_all(self):self.calls.append('release_all')


def evaluation(kind='SINGLE',reasons=('CATCH_EVERY_ENCOUNTER',)):
    return TargetEvaluation('TARGET',True,kind,reasons,
        ({'slot':0,'fingerprint':'fp','pokemon':pokemon(),'reasons':list(reasons)},),'target')


class CatchControllerTests(unittest.TestCase):
    def execute(self,backend,policy=None,evaluation_value=None,stop=lambda:False,history=None):
        updates=[]
        controller=AutoCatchController(backend,stop=stop,
            history_updater=lambda event,status:updates.append((event,status)))
        result=controller.run(evaluation=evaluation_value or evaluation(),
            catch_policy=policy or CatchPolicy(auto_catch=True),encounter={},
            history_event_ids=history or ())
        return result,updates

    def test_single_auto_catch_creates_one_checkpoint_and_verifies_catch(self):
        backend=FakeBackend();result,updates=self.execute(backend,history=('event',))
        self.assertEqual(result['status'],'CAUGHT_VERIFIED')
        self.assertEqual(backend.calls.count('create_save_state'),1)
        self.assertEqual(updates,[('event','CATCH PENDING'),('event','CAUGHT — VERIFIED')])
        self.assertEqual(backend.calls[-1],'release_all')

    def test_horde_and_auto_off_preserve_without_backend_input(self):
        backend=FakeBackend()
        out,_=self.execute(backend,evaluation_value=evaluation('HORDE'))
        self.assertEqual(out['status'],'PRESERVED_HORDE_TARGET');self.assertEqual(backend.calls,['release_all'])
        backend=FakeBackend();out,_=self.execute(backend,policy=CatchPolicy(auto_catch=False))
        self.assertEqual(out['status'],'PRESERVED_TARGET');self.assertEqual(backend.calls,['release_all'])

    def test_unavailable_capability_stops_before_input(self):
        backend=FakeBackend(ready=False);out,_=self.execute(backend)
        self.assertEqual(out['status'],'AUTO_CATCH_UNAVAILABLE')
        self.assertEqual(backend.calls,['release_all'])

    def test_quick_first_then_priority_and_skip_zero(self):
        backend=FakeBackend(outcomes=('BROKE_FREE','CAUGHT'),
                            inventory={'Quick Ball':1,'Ultra Ball':2,'Great Ball':0})
        policy=CatchPolicy(auto_catch=True,ball_priority=('Ultra Ball','Quick Ball','Great Ball'),
                           prefer_quick_ball_first_turn=True)
        out,_=self.execute(backend,policy=policy)
        self.assertEqual(out['balls_used'],['Quick Ball','Ultra Ball'])

    def test_master_ball_requires_opt_in(self):
        backend=FakeBackend(inventory={'Master Ball':1,'Poké Ball':1})
        out,_=self.execute(backend,policy=CatchPolicy(auto_catch=True,
            ball_priority=('Master Ball','Poké Ball'),allow_master_ball=False))
        self.assertEqual(out['ball_used'],'Poké Ball')
        backend=FakeBackend(inventory={'Master Ball':1})
        out,_=self.execute(backend,policy=CatchPolicy(auto_catch=True,
            ball_priority=('Master Ball',),allow_master_ball=True))
        self.assertEqual(out['ball_used'],'Master Ball')

    def test_breakout_revalidates_and_uses_next_available_ball(self):
        backend=FakeBackend(outcomes=('BROKE_FREE','CAUGHT'),inventory={'Quick Ball':1,'Ultra Ball':1})
        out,_=self.execute(backend)
        self.assertEqual(out['status'],'CAUGHT_VERIFIED');self.assertEqual(out['attempts'],2)
        self.assertGreaterEqual(backend.calls.count('verify_target'),4)

    def test_faint_and_wipe_reload_are_bounded(self):
        for outcome in ('TARGET_FAINTED','PLAYER_WIPED','PLAYER_PARTY_WIPED'):
            backend=FakeBackend(outcomes=(outcome,'CAUGHT'),inventory={'Quick Ball':2,'Ultra Ball':1})
            out,_=self.execute(backend)
            self.assertEqual(out['status'],'CAUGHT_VERIFIED');self.assertIn('reload',backend.calls)
        backend=FakeBackend(outcomes=('TARGET_FAINTED','TARGET_FAINTED'),inventory={'Quick Ball':3})
        out,_=self.execute(backend,policy=CatchPolicy(auto_catch=True,max_reload_recoveries=1))
        self.assertEqual(out['status'],'RECOVERY_LIMIT_REACHED')

    def test_fled_and_unclassified_loss_use_checkpoint_recovery(self):
        for outcome in ('TARGET_FLED','TARGET_LOST_UNCLASSIFIED'):
            with self.subTest(outcome=outcome):
                backend=FakeBackend(outcomes=(outcome,'CAUGHT'),inventory={'Quick Ball':2})
                out,_=self.execute(backend)
                self.assertEqual(out['status'],'CAUGHT_VERIFIED')
                self.assertEqual(backend.calls.count('reload'),1)

    def test_no_balls_unknown_stop_and_identity_change_fail_closed(self):
        backend=FakeBackend(inventory={'Quick Ball':0});out,_=self.execute(backend)
        self.assertEqual(out['status'],'NO_BALLS')
        backend=FakeBackend(outcomes=('UNKNOWN',));out,_=self.execute(backend)
        self.assertEqual(out['status'],'UNKNOWN')
        backend=FakeBackend();backend.target_valid=False;out,_=self.execute(backend)
        self.assertEqual(out['status'],'TARGET_IDENTITY_UNCERTAIN')

    def test_save_state_and_menu_failures_stop_before_throw(self):
        backend=FakeBackend();backend.save_ok=False;out,_=self.execute(backend)
        self.assertEqual(out['status'],'SAVE_STATE_UNVERIFIED')
        self.assertFalse(any(isinstance(x,tuple) and x[0]=='throw' for x in backend.calls))
        backend=FakeBackend();backend.wait_command_menu=lambda target:False
        out,_=self.execute(backend);self.assertEqual(out['status'],'MENU_ERROR')
        self.assertFalse(any(isinstance(x,tuple) and x[0]=='throw' for x in backend.calls))

    def test_reload_failure_stops_without_unbounded_retry(self):
        backend=FakeBackend(outcomes=('TARGET_FAINTED',),inventory={'Quick Ball':2})
        backend.reload_ok=False
        out,_=self.execute(backend)
        self.assertEqual(out['status'],'RELOAD_RECOVERY_UNVERIFIED')
        self.assertEqual(backend.calls.count('reload'),1)

    def test_stop_and_optional_save(self):
        backend=FakeBackend();out,_=self.execute(backend,stop=lambda:True)
        self.assertEqual(out['status'],'USER_STOPPED')
        backend=FakeBackend();out,_=self.execute(backend,
            policy=CatchPolicy(auto_catch=True,save_after_catch=True))
        self.assertEqual(out['status'],'CAUGHT_VERIFIED');self.assertIn('save_game',backend.calls)
        backend=FakeBackend();out,_=self.execute(backend,
            policy=CatchPolicy(auto_catch=True,save_after_catch=False))
        self.assertNotIn('save_game',backend.calls)

    def test_autocatch_policy_no_longer_requires_a_pre_catch_save_state(self):
        policy=CatchPolicy(auto_catch=True,create_pre_catch_state=False)
        self.assertTrue(policy.auto_catch)
        self.assertFalse(policy.create_pre_catch_state)

    def test_non_target_performs_no_capability_or_ram_work(self):
        backend=FakeBackend();not_target=TargetEvaluation('NON_TARGET',False,'SINGLE')
        out,_=self.execute(backend,evaluation_value=not_target)
        self.assertEqual(out['status'],'NOT_TARGET');self.assertEqual(backend.calls,['release_all'])


if __name__=='__main__':unittest.main()
