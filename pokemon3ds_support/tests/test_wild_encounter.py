import unittest
from pokemon3ds_support.wild_startup import WildEncounterStartup
from pokemon3ds_support.wild_encounter import METHODS,WildEncounterConfig,dispatch_validated_slots,validate_config,WildEncounterHunt
from pokemon3ds_support.wild_movement import DIRECTIONS,MovementSettings,MovementController,pattern
from pokemon3ds_support.wild_route import SupervisedWildRoute

class WildEncounterTests(unittest.TestCase):
    def test_startup_valid_overworld_requires_grass_position(self):
        r=WildEncounterStartup(lambda:{'state':'OVERWORLD','location_valid':True,'position_valid':True},lambda _: {}).run()
        self.assertEqual(r.status,'OVERWORLD')
        r=WildEncounterStartup(lambda:{'state':'OVERWORLD','location_valid':False,'position_valid':True},lambda _: {}).run()
        self.assertEqual(r.status,'UNKNOWN')

    def test_startup_refuses_menu_dialogue_and_stop(self):
        for state in ('MENU','DIALOGUE','TRANSITION','UNKNOWN'):
            r=WildEncounterStartup(lambda s=state:{'state':s},lambda _: {}).run()
            self.assertEqual(r.status,'UNKNOWN')
        r=WildEncounterStartup(lambda:{'state':'OVERWORLD','location_valid':True,'position_valid':True},lambda _: {},stop=lambda:True).run()
        self.assertEqual(r.status,'UNKNOWN')

    def test_starting_in_shiny_battle_preserves_without_movement(self):
        calls=[]
        shiny={'status':'SHINY','slot':2,'evidence':{'battle':{'verified':True},'enemy':{'verified':True,'all_slots':True}}}
        r=WildEncounterStartup(lambda:{'state':'ACTIVE_WILD_BATTLE','verified':True},lambda s:(calls.append(s),shiny)[1],movement=lambda:calls.append('movement')).run()
        self.assertEqual(r.status,'SHINY FOUND'); self.assertNotIn('movement',calls)

    def test_non_shiny_battle_uses_same_handler_and_requires_all_gates(self):
        calls=[]
        decision={'status':'NON-SHINY','evidence':{
            'battle':{'verified':True},'enemy':{'verified':True,'all_slots':True},
            'menu':{'verified':True},'escape':{'verified':True},
            'overworld':{'verified':True},'grass':{'verified':True}}}
        def battle(s): calls.append(s); return decision
        resumed={'state':'OVERWORLD','location_valid':True,'position_valid':True}
        r=WildEncounterStartup(lambda:{'state':'ACTIVE_WILD_BATTLE','verified':True},battle,
                               movement=lambda:{'state':'OVERWORLD','verified':True,'observation':resumed}).run()
        self.assertEqual(r.status,'HUNTING'); self.assertEqual(len(calls),1)
        decision['evidence']['escape']['verified']=False
        self.assertEqual(WildEncounterStartup(lambda:{'state':'ACTIVE_WILD_BATTLE','verified':True},battle,
                                               movement=lambda:{'state':'OVERWORLD','verified':True,'observation':resumed}).run().status,'UNKNOWN')

    def test_overworld_movement_battle_reuses_battle_handler(self):
        calls=[]; samples=iter(({'state':'OVERWORLD','location_valid':True,'position_valid':True},{'state':'ACTIVE_WILD_BATTLE','verified':True}))
        decision={'status':'SHINY','evidence':{'battle':{'verified':True},'enemy':{'verified':True,'all_slots':True}}}
        def battle(s): calls.append(s); return decision
        r=WildEncounterStartup(lambda:next(samples),battle,movement=lambda:{'state':'BATTLE'}).run()
        self.assertEqual(r.status,'SHINY FOUND'); self.assertEqual(len(calls),1)
    def test_config_and_horde_dispatch(self):
        c=validate_config(WildEncounterConfig(method=METHODS[1]))
        self.assertEqual(c.method,METHODS[1])
        ctx={'verified':True,'lifecycle':'ACTIVE_WILD_BATTLE','ownership':'WILD'}
        r=dispatch_validated_slots(({'occupied':True,'verified':True,'species':1,'pid':1,'shiny':False},{'occupied':True,'verified':True,'species':2,'pid':2,'shiny':True}),ctx)
        self.assertEqual(r['observation'].encounter_type,'HORDE'); self.assertEqual(r['status'],'HANDOFF'); self.assertFalse(r['auto_catch'])

    def test_single_shiny_forces_handoff_and_auto_catch_is_single_only(self):
        r=dispatch_validated_slots(({'occupied':True,'verified':True,'species':1,'pid':1,'shiny':True},),{'verified':True,'lifecycle':'ACTIVE_WILD_BATTLE','ownership':'WILD'})
        self.assertEqual(r['status'],'HANDOFF'); self.assertTrue(r['auto_catch'])

    def test_unverified_slots_are_ambiguous(self):
        r=dispatch_validated_slots(())
        self.assertEqual(r['status'],'AMBIGUOUS')
        self.assertEqual(dispatch_validated_slots(({'occupied':True,'verified':True,'species':1,'pid':1,'shiny':None},))['status'],'AMBIGUOUS')
        self.assertEqual(dispatch_validated_slots(({'occupied':True,'verified':True,'species':1,'pid':1,'shiny':False},))['status'],'AMBIGUOUS')

    def test_movement_patterns_and_interruptions(self):
        self.assertEqual(pattern(DIRECTIONS[0]),('LEFT','RIGHT'))
        self.assertEqual(pattern(DIRECTIONS[1]),('UP','DOWN'))
        self.assertEqual(pattern(DIRECTIONS[2]),('LEFT',)*4+('RIGHT',)*4)
        self.assertEqual(pattern(DIRECTIONS[3]),('UP',)*4+('DOWN',)*4)
        self.assertEqual(pattern(DIRECTIONS[4]),('LEFT',)*8+('RIGHT',)*8)
        self.assertEqual(pattern(DIRECTIONS[5]),('UP',)*8+('DOWN',)*8)
        states=[{'state':'OVERWORLD','position':(0,0)}]; sent=[]; sprint=[]
        def observe():
            if len(sent)==3: return {'state':'BATTLE'}
            return states[-1]
        c=MovementController(MovementSettings(),observe,send=lambda d:(sent.append(d)),sprint_control=lambda x:sprint.append(x))
        self.assertEqual(c.run_pattern(),'BATTLE'); self.assertEqual(len(sent),3); self.assertEqual(sprint,[True,False])

    def test_each_route_has_an_independent_exact_pulse_order(self):
        expected={
            'Horizontal — 1 Left → 1 Right': ('LEFT','RIGHT'),
            'Vertical — 1 Up → 1 Down': ('UP','DOWN'),
            'Horizontal — 4 Left → 4 Right': ('LEFT',)*4+('RIGHT',)*4,
            'Vertical — 4 Up → 4 Down': ('UP',)*4+('DOWN',)*4,
            'Horizontal — 8 Left → 8 Right': ('LEFT',)*8+('RIGHT',)*8,
            'Vertical — 8 Up → 8 Down': ('UP',)*8+('DOWN',)*8,
        }
        self.assertEqual(set(DIRECTIONS),set(expected))
        for route, pulses in expected.items():
            self.assertEqual(pattern(route),pulses)

    def test_one_step_pattern_repeats_until_battle_or_stop(self):
        sent=[]
        def observe():
            return {'state':'BATTLE'} if len(sent) == 6 else {'state':'OVERWORLD','position':(1,1),'facing':0}
        controller=MovementController(MovementSettings(sprint=False,direction='Horizontal — 1 Left → 1 Right'),
                                      observe,send=sent.append,max_cycles=None,max_no_effects=100)
        self.assertEqual(controller.run_pattern(),'BATTLE')
        self.assertEqual(sent,['LEFT','RIGHT','LEFT','RIGHT','LEFT','RIGHT'])

    def test_four_pulse_default_remains_explicit_after_route_reorder(self):
        self.assertEqual(MovementSettings().direction,'Horizontal — 4 Left → 4 Right')

    def test_movement_result_contract_requires_startup_resample(self):
        sent=[]; samples=[{'state':'OVERWORLD','position':(0,0)},{'state':'BATTLE'}]
        c=MovementController(MovementSettings(sprint=False),lambda:samples[min(len(sent),1)],send=lambda d:sent.append(d))
        result=c.run_result()
        self.assertEqual(result['state'],'BATTLE'); self.assertFalse(result['verified'])

    def test_stop_unexpected_position_and_no_sprint_release(self):
        c=MovementController(MovementSettings(sprint=False),lambda:{'state':'OVERWORLD','position':(0,0)},send=lambda d:None,stop=lambda:True)
        self.assertEqual(c.run_pattern(),'STOPPED')
        c=MovementController(MovementSettings(),lambda:{'state':'MENU'},send=lambda d:None,sprint_control=lambda x:None)
        self.assertEqual(c.run_pattern(),'UNEXPECTED_STATE'); self.assertFalse(c.sprint_held)

    def test_continuous_cycles_and_bounded_area(self):
        sent=[]; samples=[{'state':'OVERWORLD','position':(1,1),'facing':0}]
        def observe():
            if len(sent)>=16: return {'state':'OVERWORLD','position':(1,1),'facing':0}
            return samples[-1]
        c=MovementController(MovementSettings(sprint=False),observe,send=lambda d:sent.append(d),
                              hunting_area=((0,2),(0,2)),max_cycles=2,max_no_effects=100)
        self.assertEqual(c.run_pattern(),'PATTERN_COMPLETE'); self.assertEqual(len(sent),16)

    def test_turning_is_not_movement_and_area_exit_releases(self):
        sent=[]
        reads=iter(({'state':'OVERWORLD','position':(1,1),'facing':0},{'state':'OVERWORLD','position':(1,1),'facing':1}))
        c=MovementController(MovementSettings(),lambda:next(reads),
                              send=lambda d:sent.append(d),sprint_control=lambda held:sent.append(('B',held)),
                              hunting_area=((0,2),(0,2)),max_cycles=1)
        self.assertEqual(c.step('LEFT'),'TURNED'); self.assertFalse(c.sprint_held)
        c=MovementController(MovementSettings(),lambda:{'state':'OVERWORLD','position':(9,9),'facing':0},
                              send=lambda d:None,sprint_control=lambda held:sent.append(('B2',held)),
                              hunting_area=((0,2),(0,2)))
        self.assertEqual(c.run_pattern(),'UNEXPECTED_STATE'); self.assertFalse(c.sprint_held)

    def test_exception_releases_sprint(self):
        released=[]
        def send(_): raise RuntimeError('simulated input failure')
        c=MovementController(MovementSettings(),lambda:{'state':'OVERWORLD','position':(1,1),'facing':0},send=send,
                              sprint_control=lambda held:released.append(held))
        with self.assertRaises(RuntimeError): c.run_pattern()
        self.assertEqual(released,[True,False]); self.assertFalse(c.sprint_held)

    def test_direct_step_releases_and_stall_is_bounded(self):
        released=[]
        c=MovementController(MovementSettings(),lambda:{'state':'OVERWORLD','position':(1,1),'facing':0},send=lambda d:None,
                              sprint_control=lambda held:released.append(held),max_no_effects=2)
        self.assertEqual(c.step('LEFT'),'NO_EFFECT'); self.assertEqual(released,[True,False]); self.assertFalse(c.sprint_held)
        self.assertEqual(c.run_pattern(),'STALL'); self.assertFalse(c.sprint_held)

    def test_continuous_session_keeps_sprint_until_end(self):
        events=[]
        c=MovementController(MovementSettings(),
                              lambda:{'state':'OVERWORLD','position':(1,1),'facing':0},
                              send=lambda d: events.append(d),
                              sprint_control=lambda held: events.append(('B',held)))
        c.begin_session()
        self.assertEqual(c.step('LEFT'),'NO_EFFECT')
        self.assertTrue(c.sprint_held)
        self.assertEqual(events[0], ('B', True))
        c.end_session()
        self.assertEqual(events[-1], ('B', False))
        self.assertFalse(c.sprint_held)

    def test_unsupported_profile_fails_closed(self):
        with self.assertRaises(ValueError): validate_config(WildEncounterConfig(),{'id':'XY_Y_1.5','wild_encounter':{'status':'UNVERIFIED'}})

    def test_stop_before_inputs(self):
        profile={'id':'XY_Y_1.5','wild_encounter':{'status':'VERIFIED'}}
        h=WildEncounterHunt(WildEncounterConfig(),profile,stop=lambda:True)
        self.assertEqual(h.run_once()['status'],'STOPPED')

    def test_lifecycle_requires_independent_context(self):
        from pokemon3ds_support.battle_observer import validate_lifecycle
        self.assertEqual(validate_lifecycle({'verified':True,'lifecycle':'ACTIVE_WILD_BATTLE'},({'x':1},)),'UNKNOWN')
        self.assertEqual(validate_lifecycle({'verified':True,'lifecycle':'ACTIVE_WILD_BATTLE','ownership':'WILD'},({'x':1},)),'ACTIVE_WILD_BATTLE')

    def test_supervised_escape_and_safety_handoffs(self):
        base={'identity':'Y15','state':'ACTIVE_WILD_BATTLE','encounter_type':'SINGLE','ownership':'WILD','menu':'RUN_READY','pokemon':{'stable':True,'valid':True,'shiny':False}}
        reads=iter((base,dict(base,state='RUN_CONFIRM'),dict(base,state='OVERWORLD'))); sent=[]
        r=SupervisedWildRoute(lambda:next(reads),lambda k:sent.append(k),'Y15').run_once()
        self.assertEqual(r.status,'ESCAPED'); self.assertEqual(sent,['RUN','A'])
        for p in ({'shiny':True,'stable':True,'valid':True},{'shiny':None,'stable':True,'valid':True},{'shiny':False,'stable':False,'valid':True}):
            q=dict(base,pokemon=p); self.assertEqual(SupervisedWildRoute(lambda:q,lambda k:sent.append(k),'Y15').run_once().status,'HANDOFF')

    def test_supervised_escape_failures_and_stop(self):
        base={'identity':'Y15','state':'ACTIVE_WILD_BATTLE','encounter_type':'SINGLE','ownership':'WILD','menu':'RUN_READY','pokemon':{'stable':True,'valid':True,'shiny':False}}
        sent=[]; self.assertEqual(SupervisedWildRoute(lambda:None,lambda k:sent.append(k),'Y15').run_once().status,'HANDOFF'); self.assertEqual(sent,[])
        self.assertEqual(SupervisedWildRoute(lambda:base,lambda k:sent.append(k),'Y15').run_once().status,'HANDOFF'); self.assertEqual(sent,['RUN'])
        reads=iter((base,dict(base,state='RUN_CONFIRM'),dict(base,state='ACTIVE_WILD_BATTLE')))
        self.assertEqual(SupervisedWildRoute(lambda:next(reads),lambda k:sent.append(k),'Y15').run_once().status,'HANDOFF')
        stop=lambda:True; self.assertEqual(SupervisedWildRoute(lambda:base,lambda k:sent.append(k),'Y15',stop).run_once().status,'HANDOFF')

    def test_route_exceptions_release_controls(self):
        base={'identity':'Y15','state':'ACTIVE_WILD_BATTLE','encounter_type':'SINGLE','ownership':'WILD','menu':'RUN_READY','pokemon':{'stable':True,'valid':True,'shiny':False}}
        released=[]
        r=SupervisedWildRoute(lambda:base,lambda k: (_ for _ in ()).throw(RuntimeError()),'Y15',release=lambda:released.append(True)).run_once()
        self.assertEqual(r.status,'HANDOFF'); self.assertEqual(released,[True])

if __name__=='__main__': unittest.main()
