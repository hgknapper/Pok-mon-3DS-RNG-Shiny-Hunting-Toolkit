"""One scoped X1.5 route. No retries, recovery inputs, speed changes or RNG use."""
import time,struct
from .x15_state import X15StateReader,FIELD
from .state_observer import Observation,ManualMode
from .pokemon import decrypt
from .input_timing import gameplay_hold
from .verified_action import VerifiedActionExecutor,ActionResult,ActionDecision,SettlingResult

class CodeCache:
    """Cache only exact immutable code reads; recreated after restart.

    Caller clears module cache when active process changes. Data reads never cache.
    """
    def __init__(self,g,profile):
        self.g=g;self.cache={}
        self.main={(x['address'],x['size']) for x in profile['fingerprints'] if x.get('live_gate',True)}
        self.module={(x['address'],x['size']) for x in profile['dialogue']['wait_mark']['fingerprints'] if x.get('live_gate',True)}
        s=profile['starter_selector'];self.module.add((s['module_base'],s['module_size']))
    def read(self,a,n):
        key=(a,n)
        if key not in self.main|self.module:return self.g.read(a,n)
        if key not in self.cache:self.cache[key]=self.g.read(a,n)
        return self.cache[key]
    def new_process(self):
        for key in self.module:self.cache.pop(key,None)

class RouteReader(X15StateReader):
    """Existing observer plus scoped loaded position and known nickname menu.

    Full dialogue pane resolution once per anchor; subsequent samples validate
    live manager/container/root anchors, pane type/name and the known wait bit.
    """
    def __init__(self,*args):
        super().__init__(*args);self.cached_pane=None;self.process_key=None
    def dialogue_pane(self,context,field):
        p=self.cached_pane
        if p and (context,field)==(p['context'],p['field']):
            links=[(field+0x194,p['message_manager']),(p['message_manager']+0x34,p['marker']),
                   (p['marker']+4,p['a']),(p['a']+4,p['container']),
                   (p['container']+0xbc,p['meta']),(p['meta']+8,p['names']),
                   (p['container']+0x10,p['resource']),(p['resource']+0x10,p['root'])]
            if all(self.u32(a)==v for a,v in links):
                spec=self.profile['dialogue']['wait_mark']
                index,life=struct.unpack('<Ih',self.g.read(p['marker']+0x78,6))
                if (self.u32(p['marker'])==spec['marker_vtable'] and life==2 and index==p['index']
                        and self.u32(p['names'])==p['count'] and self.u32(p['child'])==spec['pane_vtable']):
                    identity=self.g.read(p['child']+0xb7,17)
                    if identity[1:].split(b'\0')[0]==spec['pane_name'].encode():
                        return {**p,'flag':identity[0],'bit':identity[0]&1}
            self.cached_pane=None
        p=super().dialogue_pane(context,field);self.cached_pane=p;return p
    def snapshot(self):
        # Invalidate code/pane caches before resolving any newly active process.
        ctx=self.u32(0x5eda08);key=None
        if self.pointer(ctx):
            mgr=self.u32(ctx+0x14)
            if self.pointer(mgr):
                handle=self.u32(mgr+0x10)
                if self.pointer(handle):
                    proc=self.u32(handle+0xc)
                    if self.pointer(proc):key=(ctx,handle,proc,self.u32(proc))
        if key!=self.process_key:
            self.g.new_process();self.cached_pane=None;self.process_key=key
        if key and self.g.read(key[1],1)==b'\x02' and self.type_name(key[2])==FIELD:
            mgr=self.u32(ctx+0x14)
            if self.type_name(mgr)=='N10gamesystem15GameProcManagerE':
                event_root=self.u32(ctx+0x18);spec=self.profile['event']['menu_chain']
                if event_root==self.profile['event']['pointer_address'] and self.u32(self.profile['event']['flag_address'])==1:
                    event=self.u32(event_root)
                    if self.pointer(event) and self.u32(event)==self.profile['event']['dialogue_type_candidate']:
                        menu=self.u32(event+spec['offset'])
                        if self.pointer(menu) and self.u32(menu)==spec['type_word']:
                            count=self.u32(menu+spec['count_offset']);cursor=self.u32(menu+spec['cursor_offset'])
                            if self.u32(menu+spec['self_reference_offset'])!=menu or count not in (2,4) or cursor>=count:
                                raise ValueError('Contradictory nickname menu')
                            return dict(state='NICKNAME_MENU' if count==4 else 'NICKNAME_YES_NO',
                                process_type=FIELD,process=key[2],event=event,
                                generic_menu=dict(pointer=menu,count=count,cursor=cursor))
        out=super().snapshot()
        if out.get('process_type')!=FIELD:return out
        event=out.get('event',0)
        if self.pointer(event) and self.u32(event)==self.profile['event']['dialogue_type_candidate']:
            spec=self.profile['event']['menu_chain'];menu=self.u32(event+spec['offset'])
            if self.pointer(menu) and self.u32(menu)==spec['type_word']:
                cursor=self.u32(menu+spec['cursor_offset']);count=self.u32(menu+spec['count_offset'])
                if self.u32(menu+spec['self_reference_offset'])!=menu or count not in (2,4) or cursor>=count:
                    raise ValueError('Contradictory nickname menu')
                out.update(state='NICKNAME_MENU' if count==4 else 'NICKNAME_YES_NO',
                           generic_menu=dict(pointer=menu,count=count,cursor=cursor))
        if out.get('candidate_state')=='OVERWORLD':
            p=self.profile['player'];xyz=tuple(struct.unpack('<f',self.g.read(a,4))[0] for a in p['position_addresses'])
            direction=self.g.read(p['direction_address'],1)[0]
            out.update(state='OVERWORLD',position=xyz,direction=direction)
        return out

def signature(o):
    e=o.evidence or {};s=e.get('starter_selector',{});m=e.get('generic_menu',{})
    return (o.state,e.get('position'),e.get('direction'),m.get('pointer'),m.get('cursor'),
            s.get('index'),s.get('phase'),s.get('confirmation',{}).get('cursor'))

class DialoguePaneBinding:
    """One fast byte watcher binding; re-resolve only after a validated fall.

    A retiring Field pane can disappear before the next process is ready. The
    existing full observer, never a changed byte/type alone, decides a handoff.
    Ordinary replacement panes require the same session/field and two complete
    matching observations from the verified root. No input occurs here.
    """
    HANDOFFS=('NICKNAME_MENU','NICKNAME_YES_NO','STARTER_SELECT_READY')
    def __init__(self,reader,current,stop,clock=time.monotonic,sleep=time.sleep):
        self.reader=reader;self.session=current.session;self.profile=reader.profile['id']
        self.original=current;self.p=dict(current.evidence['dialogue_pane'])
        self.stop=stop;self.clock=clock;self.sleep=sleep;self.diagnostics=[]
    def check_identity(self):
        if self.stop():raise ManualMode('Stop during dialogue anchor resolution')
        if self.reader.session!=self.session or self.reader.profile['id']!=self.profile:
            raise ManualMode('Dialogue session/profile changed; UNKNOWN')
    def validate(self):
        from .dialogue_edge import DialogueAnchorChanged
        self.check_identity();p=self.p;r=self.reader;spec=r.profile['dialogue']['wait_mark']
        checks=[('manager.marker',p['message_manager']+0x34,p['marker']),
                ('marker.type',p['marker'],spec['marker_vtable']),
                ('pane.type',p['child'],spec['pane_vtable'])]
        for field,address,expected in checks:
            actual=r.u32(address)
            if actual!=expected:
                raise DialogueAnchorChanged(dict(field=field,address=address,expected=expected,actual=actual))
        name=r.g.read(p['child']+0xb8,16).split(b'\0')[0]
        if name!=spec['pane_name'].encode():
            raise DialogueAnchorChanged(dict(field='pane.name',address=p['child']+0xb8,
                                             expected=spec['pane_name'],actual=name.hex()))
    def bit(self):
        raw=self.reader.g.read(self.p['child']+0xb7,1)
        if len(raw)!=1:raise ManualMode('Short wait-mark read')
        return raw[0]&1
    def recover(self,error,timeout=4.0,max_reads=160):
        """One bounded recovery per A; no other transport/type error is swallowed."""
        self.check_identity();start=self.clock();old=dict(self.p)
        diag=dict(start=start,change=error.detail,old=old,observations=[],result='UNKNOWN')
        self.diagnostics.append(diag);previous=None
        # Force the existing resolver to follow roots/tree, not its fast cache.
        self.reader.cached_pane=None
        try:
            for _ in range(max_reads):
                self.check_identity()
                if self.clock()-start>=timeout:break
                observation=self.reader()
                self.check_identity()
                if observation.session!=self.session:raise ManualMode('Stale dialogue resolution session')
                evidence=observation.evidence or {}
                diag['observations'].append(dict(time=self.clock(),state=observation.state,
                    process_type=evidence.get('process_type'),process=evidence.get('process'),
                    reason=evidence.get('reason'),pane=evidence.get('dialogue_pane')))
                if self.clock()-start>=timeout:break
                if observation.state in ('UNKNOWN','STARTER_SELECT_BUSY'):
                    previous=None;self.reader.cached_pane=None
                elif observation.state not in self.HANDOFFS+('DIALOGUE_READY','DIALOGUE_BUSY'):
                    raise ManualMode(f'Unexpected dialogue successor {observation.state}; UNKNOWN')
                elif previous==observation:
                    # Root identity is checked again after the stable observation;
                    # a new process is allowed only for a verified menu handoff.
                    if self.reader.u32(0x005eda08)!=old['context']:
                        raise ManualMode('Dialogue application root changed; UNKNOWN')
                    if observation.state in self.HANDOFFS:
                        diag.update(result='HANDOFF',state=observation.state)
                        return dict(kind='HANDOFF',state=observation.state)
                    pane=evidence.get('dialogue_pane',{})
                    if (evidence.get('process_type')!=FIELD or evidence.get('process')!=self.original.evidence.get('process')
                            or evidence.get('event_type')!='N5field15EventScriptCallE' or evidence.get('event_flag')!=1
                            or pane.get('context')!=old['context'] or pane.get('field')!=old['field']):
                        raise ManualMode('Replacement pane has unexpected field/event ownership; UNKNOWN')
                    self.p=dict(pane);self.validate()
                    first=self.bit();second=self.bit()
                    if first==second==pane.get('bit'):
                        diag.update(result='REBOUND',new=dict(pane),baseline_bit=first)
                        return dict(kind='REBOUND',bit=first,child=pane['child'])
                    self.p=old;previous=None
                else:previous=observation
                self.sleep(.025)
            raise ManualMode('Dialogue anchor re-resolution timeout; UNKNOWN; no further input')
        except BaseException as exc:
            diag['error']=str(exc);raise
        finally:diag['end']=self.clock()

class OneRoute:
    def __init__(self,reader,controls,log=lambda *a:None,stop=lambda:False,clock=time.monotonic,sleep=time.sleep,target=656,speed_percent=100,verified_actions=False):
        if target not in (650,653,656):raise ValueError('Unsupported target')
        self.speed_percent=speed_percent;self.hold=gameplay_hold(speed_percent)
        self.target=target;self.target_index=(650,653,656).index(target)
        self.target_name={650:'Chespin',653:'Fennekin',656:'Froakie'}[target]
        self.reader=reader;self.controls=controls;self.log=log;self.stop=stop;self.clock=clock;self.sleep=sleep
        self.inputs=0;self.dialogue_inputs=0;self.dialogue_edges=[];self.stage='initial';self.last=None
        self.verified_actions=verified_actions;self.retry_history=[]
        self.action_executor=VerifiedActionExecutor(stop=stop,release=self.controls.release_all,
                                                     record=self._record_verified_action)
    def set_gameplay_speed(self,speed_percent):
        """Change only shared gameplay timing after verified reset readiness."""
        self.speed_percent=speed_percent;self.hold=gameplay_hold(speed_percent)
        self.log('timing_policy',dict(speed_percent=self.speed_percent,
                                      hold_seconds=self.hold,
                                      dialogue_poll_interval=max(.0005,.002*100/self.speed_percent)))
    def _record_verified_action(self,record):
        settling=dict(record.settling or {})
        if 'samples' in settling:
            settling['samples']=[signature(sample) if hasattr(sample,'state') else sample
                                 for sample in settling['samples']]
        post=signature(record.post_state) if hasattr(record.post_state,'state') else record.post_state
        data=dict(action=record.action,attempt=record.attempt,maximum_attempts=record.maximum_attempts,
                  pre=signature(record.pre_state) if record.pre_state is not None else None,
                  result=record.result.value,post=post,reason=record.reason,context=record.context,
                  settling=settling)
        self.retry_history.append(data);self.log('verified_action',data)
    def _verified_state_action(self,action,o,button,success_state,settling_timeout=5.0):
        """Retry only when two reads prove the exact pre-state remained unchanged."""
        if not self.verified_actions:
            self.press(o,button);return self.reader()
        pre_signature=signature(o)
        def precondition():
            current=self.reader()
            if current.state=='UNKNOWN' or signature(current)!=pre_signature:return None
            return current
        def send(pre):self.press(pre,button)
        def observe(pre):
            first=self.reader()
            if first.state==success_state:return first
            if first.state=='UNKNOWN':return first
            second=self.reader()
            return (first,second)
        def classify(pre,post):
            if getattr(post,'state',None)==success_state:
                return ActionDecision(ActionResult.SUCCESS,post_state=post)
            if getattr(post,'state',None)=='UNKNOWN':
                return ActionDecision(ActionResult.AMBIGUOUS,'post-action observation UNKNOWN')
            if isinstance(post,tuple) and len(post)==2:
                first,second=post
                if (first.state==second.state==pre.state and
                    signature(first)==signature(second)==pre_signature):
                    return ActionDecision(ActionResult.NO_EFFECT_RETRYABLE,
                                          'two stable reads prove exact pre-state remained',second)
                return ActionDecision(ActionResult.UNEXPECTED_STATE,'stable unexpected post-state',second)
            return ActionDecision(ActionResult.UNEXPECTED_STATE,'unexpected post-action state',post)
        def settle(pre,initial):return self._settle_action(pre,initial,success_state,timeout=settling_timeout)
        result=self.action_executor.execute(action,precondition,send,observe,classify,
                                             context=dict(stage=self.stage,button=button),settle=settle,
                                             settle_on=lambda post:getattr(post,'state',None)=='UNKNOWN')
        if result.result is not ActionResult.SUCCESS:
            raise ManualMode(f'{action} failed: {result.result.value}; {result.reason}')
        return result.post_state
    def _settle_action(self,pre,initial,success_state,timeout=5.0,max_reads=240):
        started=self.clock();samples=[initial];previous=initial
        while len(samples)<max_reads and self.clock()-started<timeout:
            if self.stop():
                return SettlingResult(initial,samples,self.clock()-started,stopped=True)
            current=self.reader();samples.append(current)
            if current.state==success_state:
                return SettlingResult(current,samples,self.clock()-started)
            if (current.state!='UNKNOWN' and previous.state!='UNKNOWN' and
                    signature(current)==signature(previous)):
                return SettlingResult((previous,current),samples,self.clock()-started)
            previous=current;self.sleep(.025)
        return SettlingResult(previous,samples,self.clock()-started)
    def _verified_effect_action(self,action,o,button,success_predicate):
        """Route adapter for movement/menu effects with explicit no-effect proof."""
        if not self.verified_actions:
            self.press(o,button);return self.reader()
        baseline=signature(o)
        def precondition():
            current=self.reader()
            return current if current.state!='UNKNOWN' and signature(current)==baseline else None
        def send(pre):self.press(pre,button)
        def observe(pre):
            first=self.reader()
            if success_predicate(first):return first
            if first.state=='UNKNOWN':return first
            return (first,self.reader())
        def classify(pre,post):
            if isinstance(post,tuple) and len(post)==2:
                first,second=post
                if success_predicate(second):
                    return ActionDecision(ActionResult.SUCCESS,'observable expected effect',second)
                if signature(first)==signature(second)==baseline:
                    return ActionDecision(ActionResult.NO_EFFECT_RETRYABLE,'stable pre-state; no observed effect',second)
                return ActionDecision(ActionResult.UNEXPECTED_STATE,'stable unexpected action outcome',second)
            if getattr(post,'state',None)=='UNKNOWN':
                return ActionDecision(ActionResult.AMBIGUOUS,'post-action observation UNKNOWN')
            if success_predicate(post):return ActionDecision(ActionResult.SUCCESS,post_state=post)
            return ActionDecision(ActionResult.UNEXPECTED_STATE,'unexpected action outcome',post)
        result=self.action_executor.execute(action,precondition,send,observe,classify,
                                             context=dict(stage=self.stage,button=button),
                                             settle=lambda pre,initial:self._settle_predicate(pre,initial,success_predicate),
                                             settle_on=lambda post:getattr(post,'state',None)=='UNKNOWN')
        if result.result is not ActionResult.SUCCESS:
            raise ManualMode(f'{action} failed: {result.result.value}; {result.reason}')
        return result.post_state
    def _settle_predicate(self,pre,initial,success_predicate,timeout=5.0,max_reads=240):
        started=self.clock();samples=[initial];previous=initial
        while len(samples)<max_reads and self.clock()-started<timeout:
            if self.stop():return SettlingResult(initial,samples,self.clock()-started,stopped=True)
            current=self.reader();samples.append(current)
            if success_predicate(current):return SettlingResult(current,samples,self.clock()-started)
            if (current.state!='UNKNOWN' and previous.state!='UNKNOWN' and
                    signature(current)==signature(previous)):
                return SettlingResult((previous,current),samples,self.clock()-started)
            previous=current;self.sleep(.025)
        return SettlingResult(previous,samples,self.clock()-started)
    def wait(self,predicate,timeout=15,guard=None):
        deadline=self.clock()+timeout;lastkey=None
        while self.clock()<deadline:
            if self.stop():raise ManualMode('Stop requested')
            o=self.reader();self.last=o;key=signature(o)
            if key!=lastkey:self.log('state',dict(stage=self.stage,state=o.state,signature=key,evidence=o.evidence));lastkey=key
            if o.state!='UNKNOWN':
                if guard:guard(o)
                if predicate(o):return o
            self.sleep(.025)
        raise ManualMode(f'{self.stage} timeout; last={self.last}')
    def press(self,o,button,before_keydown=None):
        if self.stop():raise ManualMode('Stop requested')
        current=self.reader()
        if current.state=='UNKNOWN' or signature(current)!=signature(o):
            raise ManualMode('Pre-input state changed; no input')
        if self.inputs>=60:raise ManualMode('Input bound reached')
        self.inputs+=1;self.log('input_intent',dict(number=self.inputs,button=button,stage=self.stage,hold_seconds=self.hold,speed_percent=self.speed_percent))
        try:
            if before_keydown is None:record=self.controls.press(button,hold=self.hold)
            else:record=self.controls.press(button,hold=self.hold,before_keydown=before_keydown)
            self.log('input',record)
            return record
        finally:self.controls.release_all()
    def empty_party(self):
        a=self.reader.profile['party']['address'];x=self.reader.g.read(a,232);y=self.reader.g.read(a,232)
        if x!=y or decrypt(x)!=bytes(232):raise ManualMode('Party not stably empty')
    @staticmethod
    def starter_event(o):
        return o.state in ('DIALOGUE_READY','DIALOGUE_BUSY')
    def stable_navigation_observation(self):
        if self.stop():raise ManualMode('Stop during starter navigation')
        first=self.reader()
        if self.stop():raise ManualMode('Stop during starter navigation')
        second=self.reader()
        if first.state=='UNKNOWN' or second.state=='UNKNOWN':
            raise ManualMode('UNKNOWN starter position/event state; no movement')
        if signature(first)!=signature(second):
            raise ManualMode('Unstable starter position/facing/event state; no movement')
        if self.starter_event(first):return first
        if first.state!='OVERWORLD':raise ManualMode('Unexpected starter navigation state: '+first.state)
        evidence=first.evidence or {}
        if evidence.get('event')!=0 or evidence.get('event_flag')!=0:
            raise ManualMode('Contradictory overworld event state; no movement')
        position=evidence.get('position');facing=evidence.get('direction')
        if not (isinstance(position,(tuple,list)) and len(position)==3 and facing in (0,2)):
            raise ManualMode('Missing/unverified starter position or facing; no movement')
        return first
    def supported_starter_area(self,o):
        spec=self.reader.profile.get('player',{}).get('starter_approach')
        if not spec or o.state!='OVERWORLD':return False
        x,height,z=o.evidence['position'];tolerance=.01
        return (any(abs(x-value)<=tolerance for value in spec['x_values'])
                and abs(height-spec['height'])<=tolerance
                and any(abs(z-value)<=tolerance for value in spec['z_values'])
                and o.evidence['direction'] in (0,spec['left_direction'])
                and o.evidence.get('event')==0 and o.evidence.get('event_flag')==0)
    def navigate_starter_event(self):
        """Scoped Aquacorde navigator: stable RAM state, LEFT only, event-authoritative."""
        self.stage='starter navigation'
        spec=self.reader.profile.get('player',{}).get('starter_approach')
        if not spec:raise ManualMode('No verified starter approach profile for this revision')
        start=self.stable_navigation_observation()
        if self.starter_event(start):return start
        start_position=tuple(start.evidence['position']);start_facing=start.evidence['direction']
        diagnostic=dict(start_position=start_position,start_facing=start_facing,
                        supported_area=self.supported_starter_area(start),left_inputs=0,
                        steps=[],final_position=start_position,final_facing=start_facing,
                        event_triggered=False,final_event=dict(event=start.evidence.get('event'),
                                                               flag=start.evidence.get('event_flag')))
        self.log('starter_navigation',diagnostic.copy())
        if not diagnostic['supported_area']:
            raise ManualMode('Move the player into the Aquacorde starter approach area and retry. '
                             f'position={start_position} facing={start_facing}')
        current=start
        for number in range(1,spec['max_left_inputs']+1):
            current=self.stable_navigation_observation()
            if self.starter_event(current):
                diagnostic['event_triggered']=True;self.log('starter_navigation',diagnostic.copy());return current
            if not self.supported_starter_area(current):
                raise ManualMode('Left starter approach left the supported area; no further movement')
            before=tuple(current.evidence['position']);before_facing=current.evidence['direction']
            # A first LEFT from UP is a valid RAM-observed in-place turn.  The
            # generic effect executor accepts only the final event state and
            # would label that intentional intermediate state UNEXPECTED before
            # this navigator can classify it.  Preserve the same pre-keydown
            # read, semantic pulse, release, and postcondition wait here; the
            # bounded navigator below owns the three allowed outcomes.
            self.press(current,'LEFT')
            diagnostic['left_inputs']=number
            try:
                observed=self.wait(lambda n:self.starter_event(n) or
                    (n.state=='OVERWORLD' and (tuple(n.evidence['position'])!=before or
                                               n.evidence['direction']!=before_facing)),5)
            except ManualMode:
                diagnostic['steps'].append(dict(number=number,result='UNKNOWN',before=before,
                                                 before_facing=before_facing))
                self.log('starter_navigation',diagnostic.copy());raise
            if self.starter_event(observed):
                step=dict(number=number,result='EVENT_TRIGGERED',before=before,
                          before_facing=before_facing,event=observed.evidence.get('event'),
                          event_flag=observed.evidence.get('event_flag'))
                diagnostic['steps'].append(step);diagnostic['event_triggered']=True
                diagnostic['final_event']=dict(state=observed.state,event=observed.evidence.get('event'),
                                               flag=observed.evidence.get('event_flag'))
                self.log('starter_navigation',diagnostic.copy());return observed
            after=self.stable_navigation_observation();position=tuple(after.evidence['position'])
            facing=after.evidence['direction'];dx=position[0]-before[0]
            dy=position[1]-before[1];dz=position[2]-before[2]
            if position==before and before_facing!=spec['left_direction'] and facing==spec['left_direction']:
                result='TURN_ONLY'
            elif (abs(dx+spec['tile_units'])<=.01 and abs(dy)<=.01 and abs(dz)<=.01
                  and facing==spec['left_direction']):
                result='MOVED_ONE_TILE'
            else:
                result='UNEXPECTED'
            step=dict(number=number,result=result,before=before,after=position,
                      before_facing=before_facing,after_facing=facing,
                      delta=(dx,dy,dz),event=after.evidence.get('event'),
                      event_flag=after.evidence.get('event_flag'))
            diagnostic['steps'].append(step);diagnostic['final_position']=position
            diagnostic['final_facing']=facing;diagnostic['final_event']=dict(
                event=after.evidence.get('event'),flag=after.evidence.get('event_flag'))
            self.log('starter_navigation',diagnostic.copy())
            if result=='UNEXPECTED':
                raise ManualMode(f'Unexpected LEFT movement: delta={(dx,dy,dz)} facing={facing}')
            if result=='MOVED_ONE_TILE' and not self.supported_starter_area(after):
                raise ManualMode('LEFT moved one tile without triggering the starter event; stopped')
            current=after
        self.log('starter_navigation',diagnostic.copy())
        raise ManualMode(f'Starter event did not begin within {spec["max_left_inputs"]} LEFT inputs')
    def run_after_restart(self,final_confirm=None,post_reset_ready=None):
        try:
            self.stage='TITLE';o=self.wait(lambda o:o.state=='TITLE',45)
            if post_reset_ready is not None:post_reset_ready(self,o)
            o=self._verified_state_action('START',o,'START','CONTINUE')
            self.stage='CONTINUE';o=self.wait(lambda o:o.state=='CONTINUE',20)
            o=self._verified_state_action('CONTINUE',o,'A','OVERWORLD')
            self.stage='loaded overworld';o=self.wait(lambda o:o.state=='OVERWORLD',30)
            self.empty_party()
            address=self.reader.profile['trainer_ram']['address']
            a=self.reader.g.read(address,0x62);b=self.reader.g.read(address,0x62)
            if (a!=b or struct.unpack_from('<HH',a)!=(self.reader.trainer['tid'],self.reader.trainer['sid'])
                    or a[0x48:0x62].decode('utf-16-le').split('\0')[0]!=self.reader.trainer['name']):
                raise ManualMode('Loaded trainer mismatch')
            o=self.navigate_starter_event()
            return self.run_event() if final_confirm is None else self.run_event(final_confirm=final_confirm)
        finally:self.controls.release_all()

    def wait_generated(self):
        deadline=self.clock()+30
        while self.clock()<deadline:
            if self.stop():raise ManualMode('Stop requested')
            a=self.reader.profile['party']['address'];x=self.reader.g.read(a,232);y=self.reader.g.read(a,232)
            if x!=y or decrypt(x)==bytes(232):self.sleep(.025);continue
            result=self.reader.generated_starter((x,y)) if self.target==656 else self.reader.generated_starter((x,y),species=self.target)
            if result.state!='STARTER_GENERATED':raise ManualMode('Stable invalid PK6: '+str(result.evidence))
            self.log('generated',dict(pokemon=result.evidence['pokemon'],first=x.hex(),second=y.hex()))
            return result
        raise ManualMode('Generation settling timeout')

    def run_event(self,final_confirm=None):
        try:
            self.stage='dialogue/nickname';nickname=False;nickyes=False
            for _ in range(40):
                o=self.wait(lambda n:n.state in ('DIALOGUE_READY','NICKNAME_MENU','NICKNAME_YES_NO','STARTER_SELECT_READY'))
                if o.state=='STARTER_SELECT_READY':
                    if not nickname or not nickyes:raise ManualMode('Nickname path incomplete')
                    break
                if o.state=='NICKNAME_MENU':
                    if nickname or o.evidence['generic_menu']['cursor']!=0:raise ManualMode('Wrong nickname menu')
                    nickname=True
                if o.state=='NICKNAME_YES_NO':
                    if not nickname or nickyes or o.evidence['generic_menu']['cursor']!=0:raise ManualMode('Wrong nickname Yes')
                    nickyes=True
                if o.state=='DIALOGUE_READY':
                    self.dialogue_a(o)
                else:
                    old=signature(o);self._verified_effect_action('MENU_A',o,'A',lambda n:signature(n)!=old)
                    self.wait(lambda n:signature(n)!=old,10)
            else:raise ManualMode('Dialogue input bound')
            self.stage=self.target_name+' selection'
            for _ in range(3):
                o=self.wait(lambda n:n.state=='STARTER_SELECT_READY')
                s=o.evidence['starter_selector'];index=s['index']
                if index==self.target_index:
                    if s['selected_species']!=self.target:raise ManualMode('Wrong displayed species')
                    break
                button='RIGHT' if index==3 or index<self.target_index else 'LEFT'
                self._verified_effect_action('SELECT_'+button,o,button,
                    lambda n:n.state=='STARTER_SELECT_READY' and n.evidence['starter_selector']['index']!=index)
                self.wait(lambda n:n.state=='STARTER_SELECT_READY' and n.evidence['starter_selector']['index']!=index)
            else:raise ManualMode('Selection input bound')
            self.press(o,'A');self.stage=self.target_name+' confirmation'
            o=self.wait(lambda n:n.state=='CONFIRM_MENU_YES')
            if o.evidence['starter_selector']['selected_species']!=self.target:raise ManualMode('Wrong confirmed species')
            self.empty_party()
            if final_confirm is not None:return final_confirm(self,o)
            self.press(o,'A');self.stage='generation settling'
            return self.wait_generated()
        finally:self.controls.release_all()

    def dialogue_a(self,o):
        from .dialogue_edge import DialogueEdge
        if self.stop():raise ManualMode('Stop before dialogue A')
        current=self.reader()
        if current.state!='DIALOGUE_READY':raise ManualMode('Dialogue pre-state not READY')
        binding=DialoguePaneBinding(self.reader,current,self.stop,self.clock,self.sleep)
        input_result=[]
        self.log('input_intent',dict(number=self.inputs+1,button='A',stage=self.stage,fast_dialogue=True,
                                     hold_seconds=self.hold,speed_percent=self.speed_percent))
        def press():
            if self.stop() or self.inputs>=60:raise ManualMode('Stop/input bound')
            self.inputs+=1;self.dialogue_inputs+=1
            input_result.append(self.controls.press('A',hold=self.hold,abort=lambda:watcher.error is not None or watcher.cancel.is_set()))
        def transition_hint():
            event=self.reader.u32(self.reader.profile['event']['pointer_address'])
            if not self.reader.pointer(event):return False
            event_type=self.reader.u32(event)
            changed=event_type!=self.reader.profile['event']['dialogue_type_candidate']
            m=self.reader.profile['event']['menu_chain'];menu=self.reader.u32(event+m['offset'])
            hint=changed or (self.reader.pointer(menu) and self.reader.u32(menu)==m['type_word']
                    and self.reader.u32(menu+m['self_reference_offset'])==menu
                    and self.reader.u32(menu+m['count_offset']) in (2,4))
            # A changed event type alone was a false handoff in the user's 2x log.
            # Only the existing stable full observer can authorize ending polling.
            return hint and self.reader().state in ('NICKNAME_MENU','NICKNAME_YES_NO','STARTER_SELECT_READY')
        watcher=DialogueEdge(binding.bit,binding.validate,self.stop,transition_hint=transition_hint,
                             poll_interval=max(.0005,.002*100/self.speed_percent),recover_anchor=binding.recover)
        try:
            result=watcher.transact(press,self.controls.release_all)
        except BaseException as exc:
            if watcher.error is None:watcher.error=exc
            raise
        finally:
            evidence=dict(edges=watcher.edges,samples=watcher.samples,fell=watcher.fell,rose=watcher.rose,
                          child=binding.p['child'],error=str(watcher.error) if watcher.error else None,
                          anchor_resolution=binding.diagnostics,recoveries=watcher.recoveries,
                          handoff_state=watcher.handoff_state,
                          direct_samples=list(watcher.direct_samples),poll_interval=watcher.poll_interval,
                          hold_seconds=self.hold,stop_requested=self.stop())
            for record in input_result:self.log('input',record)
            self.dialogue_edges.append(evidence);self.log('dialogue_edges',evidence)
        if result['rose']:
            return self.wait(lambda n:n.state in ('DIALOGUE_READY','NICKNAME_MENU','NICKNAME_YES_NO','STARTER_SELECT_READY'),10)
        # An ending dialogue may leave the wait mark hidden and enter a menu.
        # Never accept ordinary READY here without a captured rising edge.
        return self.wait(lambda n:n.state in ('NICKNAME_MENU','NICKNAME_YES_NO','STARTER_SELECT_READY'),10)
