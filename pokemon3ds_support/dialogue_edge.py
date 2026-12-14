"""Watch the verified wait-mark byte concurrently with one semantic A pulse."""
import threading,time
from collections import deque
from .state_observer import ManualMode

class DialogueAnchorChanged(ManualMode):
    """A sampled byte no longer belongs to the previously validated pane."""
    def __init__(self,detail):
        self.detail=detail
        super().__init__(f'Wait-mark anchor/type changed; UNKNOWN: {detail}')

class DialogueEdge:
    def __init__(self,read_bit,validate,stop=lambda:False,clock=time.monotonic,transition_hint=lambda:False,poll_interval=.002,recover_anchor=None):
        self.read_bit=read_bit;self.validate=validate;self.stop=stop;self.clock=clock;self.transition_hint=transition_hint
        self.poll_interval=poll_interval;self.direct_samples=deque(maxlen=4096)
        self.recover_anchor=recover_anchor;self.recoveries=[];self.handoff_state=None
        self.edges=[];self.error=None;self.fell=False;self.rose=False;self.samples=0
        self.armed=threading.Event();self.cancel=threading.Event();self.done=threading.Event()
    def sample(self):
        started=self.clock();bit=self.read_bit();self.samples+=1
        self.direct_samples.append(dict(start=started,end=self.clock(),bit=bit,anchor_epoch=len(self.recoveries)))
        if bit not in (0,1):raise ManualMode('Invalid wait-mark bit')
        return bit
    def watch(self,timeout):
        try:
            self.validate()
            if self.sample()!=1 or self.sample()!=1:raise ManualMode('Wait mark not stably READY before input')
            self.edges.append((self.clock(),1));self.armed.set()
            deadline=self.clock()+timeout;previous=1;hint_at=self.clock()+.15
            while not self.cancel.is_set() and self.clock()<deadline:
                if self.stop():raise ManualMode('Stop during dialogue transaction')
                bit=self.sample()
                if bit!=previous:
                    observed=self.clock()
                    try:self.validate()
                    except DialogueAnchorChanged as exc:
                        # A freed/replaced pane byte is never an edge. Only a
                        # real previous fall permits bounded read-only recovery.
                        if not self.fell or self.recover_anchor is None or self.recoveries:raise
                        result=self.recover_anchor(exc)
                        self.recoveries.append(dict(time=self.clock(),rejected_bit=bit,**result))
                        if self.stop() or self.cancel.is_set():raise ManualMode('Stop during dialogue anchor resolution')
                        if result.get('kind')=='HANDOFF':
                            self.handoff_state=result['state'];return
                        if result.get('kind')!='REBOUND' or result.get('bit') not in (0,1):
                            raise ManualMode('Unknown dialogue anchor resolution')
                        # Replacement is a baseline, not a fabricated edge.
                        previous=result['bit'];continue
                    self.edges.append((observed,bit));previous=bit
                    if bit==0:self.fell=True
                    elif self.fell:self.rose=True;return
                if self.fell and self.clock()>=hint_at:
                    if self.transition_hint():return
                    hint_at=self.clock()+.15
                self.cancel.wait(self.poll_interval)
        except BaseException as exc:self.error=exc
        finally:self.armed.set();self.done.set()
    def transact(self,press,release,timeout=10):
        worker=threading.Thread(target=self.watch,args=(timeout,),daemon=True);worker.start()
        try:
            if not self.armed.wait(4):raise ManualMode('Fast watcher failed to arm')
            if self.error:raise self.error
            if self.stop() or self.done.is_set():raise ManualMode('Watcher ended before input')
            press()  # Watcher exclusively owns GDB while this blocks for key-up.
            if not self.done.wait(timeout+4):raise ManualMode('Fast watcher timeout')
            if self.error:raise self.error
            if not self.fell:raise ManualMode('No observed dialogue 1->0 edge; no second A')
            return dict(edges=self.edges,samples=self.samples,fell=self.fell,rose=self.rose)
        finally:
            self.cancel.set()
            try:release()
            finally:worker.join(4)
            if worker.is_alive():raise ManualMode('Watcher did not stop; no further RAM/input')
