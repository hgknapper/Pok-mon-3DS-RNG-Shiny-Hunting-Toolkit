import unittest
from pokemon3ds_support.state_observer import StateObserver,Observation,ManualMode
class ObserverTests(unittest.TestCase):
    def make(self,values,**kw):
        self.released=0;self.now=0;it=iter(values)
        def read():
            v=next(it)
            if isinstance(v,Exception):raise v
            return Observation(v,'new')
        def release():self.released+=1
        def sleep(t):self.now+=t
        return StateObserver(read,release,'new','XY_X_1.0',clock=lambda:self.now,sleep=sleep,**kw)
    def test_transition(self):
        o=self.make(['BUSY','READY']);self.assertEqual(o.wait_for_state('READY',1).state,'READY')
    def test_unknown(self):
        o=self.make(['UNKNOWN'])
        with self.assertRaises(ManualMode):o.observe_state()
        self.assertGreater(self.released,0)
    def test_read_failure(self):
        o=self.make([OSError('disconnect')])
        with self.assertRaises(ManualMode):o.observe_state()
        self.assertGreater(self.released,0)
    def test_timeout(self):
        o=self.make(['BUSY']*100)
        with self.assertRaises(ManualMode):o.wait_for_state('READY',.05)
        self.assertGreater(self.released,0)
    def test_stop(self):
        o=self.make([],stop=lambda:True)
        with self.assertRaises(ManualMode):o.observe_state()
    def test_wrong_profile(self):
        o=self.make([]);o.profile='ORAS'
        with self.assertRaises(ManualMode):o.observe_state()
    def test_no_input_after_bad_state(self):
        o=self.make(['UNKNOWN']);keys=[]
        with self.assertRaises(ManualMode):o.guarded_press('READY',keys.append,'A')
        self.assertEqual(keys,[])
    def test_stale_session(self):
        o=self.make([]);o.read=lambda:Observation('READY','old')
        with self.assertRaises(ManualMode):o.observe_state()
    def test_input_failure_releases(self):
        o=self.make(['READY'])
        def bad(_):raise OSError('input failed')
        with self.assertRaises(ManualMode):o.guarded_press('READY',bad,'A')
        self.assertGreater(self.released,0)
    def test_stop_during_wait(self):
        o=self.make(['BUSY']*10,stop=lambda:self.now>0)
        with self.assertRaises(ManualMode):o.wait_for_state('READY',1)
        self.assertGreater(self.released,0)
    def test_stop_during_input(self):
        stopped=[False];o=self.make(['READY'],stop=lambda:stopped[0])
        with self.assertRaises(ManualMode):o.guarded_press('READY',lambda _:stopped.__setitem__(0,True),'A')
        self.assertGreater(self.released,0)
    def test_state_change(self):
        o=self.make(['BUSY','READY'])
        self.assertEqual(o.wait_for_state_change(Observation('BUSY','new'),1).state,'READY')
    def test_interrupt_releases(self):
        o=self.make([])
        def interrupt():raise KeyboardInterrupt()
        o.read=interrupt
        with self.assertRaises(KeyboardInterrupt):o.observe_state()
        self.assertGreater(self.released,0)
