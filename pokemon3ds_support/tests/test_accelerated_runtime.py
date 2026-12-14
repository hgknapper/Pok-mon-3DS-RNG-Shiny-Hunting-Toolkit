import sys,threading,time,types,unittest
from unittest.mock import Mock,patch
from pokemon3ds_support.input_timing import gameplay_hold
from pokemon3ds_support.bounded_xy import OneRoute
from pokemon3ds_support.dialogue_edge import DialogueEdge
from pokemon3ds_support.state_observer import Observation,ManualMode
from pokemon3ds_support.speed import SpeedControl
from pokemon3ds_support.control import KeyboardController
from pokemon3ds_support.tests.test_final_yes import PROFILE,TRAINER

class AcceleratedTests(unittest.TestCase):
    def test_fixed_pulses_and_normal_route_default(self):
        for speed,expected in ((100,.1),(200,.05),(300,.1/3),(400,.025)):
            self.assertAlmostEqual(gameplay_hold(speed),expected)
            o=Observation('OVERWORLD','s',{'position':(1,2,3),'direction':0})
            c=Mock();r=OneRoute(Mock(return_value=o),c,speed_percent=speed)
            r.press(o,'UP');c.press.assert_called_once_with('UP',hold=expected)
        self.assertEqual(OneRoute(Mock(),Mock()).hold,.1)
    def test_post_reset_acceleration_uses_existing_400_percent_policy(self):
        route=OneRoute(Mock(),Mock())
        route.set_gameplay_speed(400)
        self.assertEqual(route.speed_percent,400)
        self.assertEqual(route.hold,.025)
    def test_max_requires_measurement_and_floor(self):
        self.assertEqual(gameplay_hold(0,effective_percent=2000),.02)
        self.assertEqual(gameplay_hold(0,effective_percent=400),.025)
        for measured in (None,0,-1,float('nan'),float('inf')):
            with self.assertRaises(ValueError):gameplay_hold(0,effective_percent=measured)
    def test_stop_during_held_key_releases(self):
        stopped=threading.Event();c=KeyboardController.__new__(KeyboardController)
        c.stop=stopped.is_set;c.config='test';c.mapping={'buttons':{'A':'Z'},'name':'test'}
        c.keys={'A':44};c.ecodes=types.SimpleNamespace(EV_KEY=1);c.closed=False;c.held=set();c.device=Mock()
        def write(event,key,value):
            if value==1:stopped.set()
        c.device.write.side_effect=write;w={'id':'game','active':True}
        with patch('pokemon3ds_support.control.active_keyboard_mapping',return_value=c.mapping),patch('pokemon3ds_support.control.window',return_value=[w]),patch('pokemon3ds_support.control.time.sleep'):
            out=c.press('A',hold=.025)
        self.assertTrue(out['stop_requested']);self.assertFalse(c.held)
        self.assertIn((1,44,0),[x.args for x in c.device.write.call_args_list])
        before=c.device.write.call_count
        with self.assertRaises(RuntimeError):c.press('A')
        self.assertEqual(c.device.write.call_count,before)
    def test_watcher_armed_and_polling_during_short_hold(self):
        flag=[1];release=Mock();w=DialogueEdge(lambda:flag[0],lambda:None,poll_interval=.0005)
        def press():
            self.assertTrue(w.armed.is_set());self.assertGreaterEqual(w.samples,2);flag[0]=0
            deadline=time.monotonic()+.2
            while not w.fell and time.monotonic()<deadline:time.sleep(.001)
            self.assertTrue(w.fell);flag[0]=1
        result=w.transact(press,release,timeout=.3)
        self.assertEqual([b for _,b in result['edges']],[1,0,1]);self.assertTrue(w.direct_samples);release.assert_called_once()
    def test_stop_cancels_watcher_and_releases(self):
        stop=threading.Event();release=Mock();w=DialogueEdge(lambda:1,lambda:None,stop.is_set,poll_interval=.0005)
        with self.assertRaises(ManualMode):w.transact(stop.set,release,timeout=.3)
        self.assertTrue(w.done.is_set());release.assert_called_once()
    def test_transient_event_type_does_not_end_dialogue_watcher(self):
        # User's 2x failure: event changes type while full observer stays dialogue.
        p=dict(message_manager=0x8100000,marker=0x8101000,child=0x8102000)
        spec=PROFILE['dialogue']['wait_mark'];flag=[1];reads=[0]
        ready=Observation('DIALOGUE_READY','s',{'dialogue_pane':p})
        def observe():
            reads[0]+=1
            if reads[0]>1:flag[0]=1
            return ready
        r=Mock(side_effect=observe);r.profile=PROFILE;r.session='s';r.pointer=lambda x:0x8000000<=x<0x20000000
        event=0x8103000
        words={p['message_manager']+0x34:p['marker'],p['marker']:spec['marker_vtable'],p['child']:spec['pane_vtable'],PROFILE['event']['pointer_address']:event,event:0}
        r.u32=lambda a:words.get(a,0)
        r.g.read=lambda a,n:bytes([flag[0]]) if a==p['child']+0xb7 else b'3p\0'.ljust(n,b'\0')
        c=Mock();c.press.side_effect=lambda *a,**k:flag.__setitem__(0,0) or {'button':'A'}
        route=OneRoute(r,c,speed_percent=200);result=route.dialogue_a(ready)
        self.assertEqual(result.state,'DIALOGUE_READY');self.assertTrue(route.dialogue_edges[-1]['rose'])
        self.assertEqual(c.press.call_count,1);self.assertEqual(c.press.call_args.kwargs['hold'],.05)
        self.assertEqual([v for _,v in route.dialogue_edges[-1]['edges']],[1,0,1])
    def test_restore_reacquires_host_after_gui_focus_ignores_stop(self):
        s=SpeedControl(stop=lambda:True);s.original=100;game={'id':'game','active':True};inactive={'id':'game','active':False}
        def set_limit(target,restoring=False):
            self.assertTrue(restoring);self.assertTrue(s.restoring)
            self.assertEqual(s.focus_host()[0]['id'],'game');return target
        s.set_limit=set_limit
        with patch('pokemon3ds_support.speed.window',side_effect=[[game],[inactive],[game],[game]]) as win,patch('pokemon3ds_support.speed.time.sleep'):
            self.assertTrue(s.restore()['verified'])
            self.assertEqual(sum(c.kwargs.get('focus',False) for c in win.call_args_list),2)
    def test_restore_retries_from_actual_state_reports_failure(self):
        s=SpeedControl();s.original=100;s.set_limit=Mock(side_effect=[RuntimeError('GUI focus changed'),100])
        self.assertEqual(s.restore()['attempts'],2)
        s.set_limit=Mock(side_effect=RuntimeError('emulator unavailable'))
        with self.assertRaisesRegex(RuntimeError,'restoration failed'):s.restore()
        self.assertEqual(s.set_limit.call_count,3);self.assertFalse(s.restoring)

    def test_per_application_toggle_releases_ctrl_z_on_success_and_failure(self):
        for fail in (False,True):
            with self.subTest(fail=fail):
                device=Mock();device.__enter__=Mock(return_value=device);device.__exit__=Mock(return_value=False)
                if fail:device.syn.side_effect=[RuntimeError('dispatch failed'),None]
                codes=types.SimpleNamespace(EV_KEY=1,KEY_LEFTCTRL=29,KEY_Z=44)
                fake=types.SimpleNamespace(UInput=Mock(return_value=device),ecodes=codes)
                s=SpeedControl(title_id='0004000000055D00');s._verify_unthrottled_setup=Mock(return_value={})
                s.focus_host=Mock(return_value=[{'id':'game'}])
                with patch.dict(sys.modules,{'evdev':fake}),patch('pokemon3ds_support.speed.time.sleep'):
                    if fail:
                        with self.assertRaisesRegex(RuntimeError,'dispatch failed'):
                            s._toggle_per_application_speed()
                    else:s._toggle_per_application_speed()
                calls=[call.args for call in device.write.call_args_list]
                self.assertIn((1,29,0),calls);self.assertIn((1,44,0),calls)
    def test_normal_navigation_uses_left_only_and_unexpected_move_stops(self):
        import struct
        for unexpected in (False,True):
            with self.subTest(unexpected=unexpected):
                current=[Observation('TITLE','s')];sent=[]
                reader=Mock(side_effect=lambda:current[0]);reader.profile=PROFILE;reader.trainer=TRAINER
                trainer=bytearray(0x62);struct.pack_into('<HH',trainer,0,TRAINER['tid'],TRAINER['sid'])
                name=TRAINER['name'].encode('utf-16-le');trainer[0x48:0x48+len(name)]=name;reader.g.read.return_value=bytes(trainer)
                def overworld(x=8253.,z=9891.,d=2,height=147.):
                    return Observation('OVERWORLD','s',{'position':(x,height,z),'direction':d,'event':0,'event_flag':0})
                def press(button,hold):
                    sent.append((button,hold));o=current[0]
                    if o.state=='TITLE':current[0]=Observation('CONTINUE','s')
                    elif o.state=='CONTINUE':current[0]=overworld()
                    elif button=='LEFT':
                        current[0]=(overworld(8217.,9891.,2) if unexpected else
                                    Observation('DIALOGUE_READY','s',{'event':0x8800000,'event_flag':1}))
                    return {'button':button}
                c=Mock();c.press.side_effect=press;route=OneRoute(reader,c);route.empty_party=Mock();route.run_event=Mock(return_value='event')
                if unexpected:
                    with self.assertRaisesRegex(ManualMode,'Unexpected LEFT movement'):route.run_after_restart()
                    self.assertEqual([b for b,h in sent],['START','A','LEFT']);route.run_event.assert_not_called()
                else:
                    self.assertEqual(route.run_after_restart(),'event')
                    self.assertEqual([b for b,h in sent],['START','A','LEFT'])
                    self.assertTrue(all(h==.1 for b,h in sent))
