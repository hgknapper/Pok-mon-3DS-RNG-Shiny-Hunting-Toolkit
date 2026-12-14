"""Bounded runtime self-calibration and targeting, independent of game and RNG.

Only encounter adapters understand generation layouts, trigger states or inputs.
Intrinsic delay is learned from ordinary generations. Execution bias is a
separate median of valid target observations; neither has a supplied delay.
"""
from collections import Counter
from dataclasses import dataclass,asdict,field
import hashlib,json,statistics,time,uuid
from pathlib import Path


class RNGStop(RuntimeError):pass
class InvalidAttempt(RuntimeError):pass
class TargetSkipped(RuntimeError):pass

@dataclass(frozen=True)
class CalibrationKey:
    game:str
    revision:str
    profile:str
    encounter_model:str
    context:str
    speed:str
    rng_engine:str
    trigger_reference:str='UNSPECIFIED_LEGACY'
    schema:int=2

    def to_dict(self):return asdict(self)
    @property
    def digest(self):
        return hashlib.sha256(json.dumps(self.to_dict(),sort_keys=True).encode()).hexdigest()

@dataclass(frozen=True)
class Policy:
    minimum_samples:int=2
    maximum_calibration_attempts:int=2
    maximum_target_attempts:int=10
    maximum_intrinsic_spread:int=0
    maximum_model_relative_spread:float=0.02
    search_bound:int=100_000
    target_search_cap:int=100_000_000
    maximum_poll_gap:int=10_000
    minimum_trigger_lead:int=64
    trigger_arm_gap_multiplier:float=3.0
    trigger_crossing_gap_multiplier:float=1.0
    trigger_dispatch_timeout:float=5.0
    maximum_trigger_observations:int=128

    def __post_init__(self):
        if not 2<=self.minimum_samples<=self.maximum_calibration_attempts<=20:
            raise ValueError('Calibration requires 2..20 bounded samples/attempts')
        if not 1<=self.maximum_target_attempts<=20:raise ValueError('Invalid target attempt bound')
        if not 0<=self.maximum_intrinsic_spread<=100:raise ValueError('Invalid stability spread')
        if not 0<=self.maximum_model_relative_spread<=.1:raise ValueError('Invalid relative model spread')
        if not 1<=self.search_bound<=1_000_000:raise ValueError('Invalid search bound')
        if not self.search_bound<=self.target_search_cap<=100_000_000:raise ValueError('Invalid target search cap')
        if not 1<=self.maximum_poll_gap<=1_000_000:raise ValueError('Invalid tracking gap bound')
        if not 0<=self.minimum_trigger_lead<=self.search_bound:raise ValueError('Invalid trigger lead')
        if not 1<=self.trigger_arm_gap_multiplier<=10:raise ValueError('Invalid trigger arm multiplier')
        if not 0<self.trigger_crossing_gap_multiplier<=3:raise ValueError('Invalid trigger crossing multiplier')
        if not 0<self.trigger_dispatch_timeout<=30:raise ValueError('Invalid trigger dispatch timeout')
        if not 2<=self.maximum_trigger_observations<=1000:raise ValueError('Invalid trigger observation bound')

def distribution(values,policy,reference_verified=True):
    values=list(values);n=len(values);spread=max(values)-min(values) if values else None
    median=statistics.median(values) if n else None
    counts=Counter(values);highest=max(counts.values()) if counts else 0
    modes=sorted(value for value,count in counts.items() if count==highest)
    # A two-sample provisional calibration may be tied. Choose the modal value
    # nearest the median, then the smaller value, so the generic rule is stable
    # across process/order changes. More evidence naturally replaces the tie.
    mode=min(modes,key=lambda value:(abs(value-median),value)) if modes else None
    relative=spread/max(1,abs(median)) if n else None
    narrow=n and (spread<=policy.maximum_intrinsic_spread or relative<=policy.maximum_model_relative_spread)
    status=('NO_DATA' if not n else 'INSUFFICIENT' if n<policy.minimum_samples else
            'STABLE' if narrow else 'UNSTABLE')
    exact=bool(n>=policy.minimum_samples and spread==0 and reference_verified)
    best_effort=bool(n>=policy.minimum_samples and narrow and reference_verified and mode is not None)
    return dict(status=status,sample_count=n,values=values,minimum=min(values) if n else None,
                maximum=max(values) if n else None,median=median,mode=mode,modes=modes,
                mode_tied=len(modes)>1,
                mode_selection_policy='HIGHEST_FREQUENCY_THEN_NEAREST_MEDIAN_THEN_LOWER',
                selected_intrinsic_delay=mode if best_effort else None,
                mean=statistics.fmean(values) if n else None,range=spread,
                standard_deviation=statistics.pstdev(values) if n else None,
                relative_range=relative,model_reconstruction='REPRODUCED' if n>=policy.minimum_samples else 'INSUFFICIENT',
                distribution_shape='NO_DATA' if not n else 'SINGLE_VALUE' if spread==0 else 'VARIABLE',
                reference_verified=bool(reference_verified),exact_targetable=exact,targetable=best_effort,
                targetability=('REFERENCE_UNVERIFIED' if not reference_verified else
                    'INSUFFICIENT' if n<policy.minimum_samples else
                    'UNSTABLE' if not narrow else
                    'TARGETABLE_EXACT' if exact else 'TARGETABLE_BEST_EFFORT'))

@dataclass(frozen=True)
class TriggerObservation:
    """The same captured reference boundary is consumed by calibration and target execution.

    Origin conversion uses full-state RNG distance only. Times are diagnostics.
    No generic engine/model constants are carried by this object.
    """
    snapshot:object
    reference_point:str
    origin_advance:int
    first_snapshot:object
    pair_advance:int
    read_timings:dict
    semantic_state:str
    semantic_context:dict=field(default_factory=dict)

    def __post_init__(self):
        if (self.snapshot.session_id!=self.first_snapshot.session_id or
                not self.reference_point or type(self.origin_advance) is not int or type(self.pair_advance) is not int
                or self.origin_advance<0 or self.pair_advance<0):
            raise InvalidAttempt('Invalid trigger observation/reference')

    def to_dict(self):
        return dict(reference_point=self.reference_point,origin_advance=self.origin_advance,
            selected_reference='SECOND_COMPLETE_MT_READ',pair_advance=self.pair_advance,
            first_snapshot=self.first_snapshot.metadata(),selected_snapshot=self.snapshot.metadata(),
            read_timings=self.read_timings,semantic_state=self.semantic_state,semantic_context=self.semantic_context)

    def absolute_reference(self,relative):
        if not isinstance(relative,int) or relative<0:raise InvalidAttempt('Invalid relative reference advance')
        return self.origin_advance+relative

class LearnedStore:
    """Append-only epochs, with separate intrinsic and execution evidence.

    Legacy manual samples have no complete calibration key and are not imported.
    Fresh epochs never read intrinsic values or execution bias from older epochs.
    """
    def __init__(self,root):self.root=Path(root);self._force_epochs=set()

    @staticmethod
    def _compatible_key(saved,current):
        """Accept pre-trainer-scoping evidence without making identity part of a key."""
        if not isinstance(saved,dict):return False
        fields=('game','revision','profile','encounter_model','speed','rng_engine','trigger_reference','schema')
        if any(saved.get(field)!=getattr(current,field) for field in fields):return False
        try:
            old=json.loads(saved.get('context','{}')); new=json.loads(current.context)
        except (TypeError,ValueError):return False
        if not isinstance(old,dict) or not isinstance(new,dict):return False
        for context in (old,new):
            # Save/trainer identity is never intrinsic timing compatibility.
            for name in ('save_sha256','trainer_name','tid','sid','tsv'):
                context.pop(name,None)
        # Species was embedded in the original Froakie starter context.  Only
        # migrate that field for the exact shared XY starter mechanism; future
        # gifts/statics may legitimately use species as part of their context.
        starter_context = (
            current.encounter_model == 'XY_ORDINARY_STARTER_V1' and
            old.get('trigger') == 'CONFIRM_MENU_YES' and
            new.get('trigger') == 'CONFIRM_MENU_YES')
        if starter_context:
            for context in (old,new):
                for name in ('species','target_species','starter'):
                    context.pop(name,None)
        return old==new

    def folder(self,key,epoch):
        if not epoch or any(c not in '0123456789abcdef' for c in epoch):raise ValueError('Invalid epoch')
        return self.root/key.digest/epoch

    def open_epoch(self,key,force=False):
        root=self.root/key.digest;epochs=[]
        if not force and root.exists():
            for path in root.glob('*/epoch.json'):
                try:
                    meta=json.loads(path.read_text())
                    if meta.get('key')==key.to_dict():epochs.append(meta)
                except (OSError,ValueError):continue
        if epochs:
            return max(epochs,key=lambda x:x['created_utc'])['epoch']
        if force:
            self._force_epochs.add((key.digest, 'pending'))
        # Existing evidence created before trainer identity was removed from
        # calibration keys remains usable through records() compatibility lookup.
        epoch=uuid.uuid4().hex;folder=self.folder(key,epoch);folder.mkdir(parents=True)
        with (folder/'epoch.json').open('x') as f:
            json.dump(dict(key=key.to_dict(),epoch=epoch,created_utc=time.time(),force_fresh=bool(force)),f,indent=2)
        return epoch

    def append(self,key,epoch,kind,row,snapshot=None):
        if kind not in ('intrinsic','execution','diagnostic'):raise ValueError('Unknown evidence kind')
        if kind!='diagnostic' and not (row.get('valid') and row.get('exact_match')):
            raise ValueError('Untrusted evidence cannot train calibration')
        if snapshot is not None and snapshot.session_id!=row.get('session_id'):
            raise ValueError('Evidence session mismatch')
        if kind!='diagnostic' and snapshot is None:raise ValueError('Trusted evidence requires full origin')
        folder=self.folder(key,epoch)/kind;folder.mkdir(parents=True,exist_ok=True)
        token=uuid.uuid4().hex;record=dict(row,key=key.to_dict(),epoch=epoch,created_utc=time.time())
        if snapshot is not None:
            data=snapshot.state;statefile=token+'.bin'
            with (folder/statefile).open('xb') as f:f.write(data)
            record.update(snapshot_file=statefile,snapshot_sha256=hashlib.sha256(data).hexdigest(),
                          snapshot=snapshot.metadata())
        path=folder/(token+'.json')
        with path.open('x') as f:json.dump(record,f,indent=2)
        return record

    def records(self,key,epoch,kind):
        result=[];folder=self.folder(key,epoch)/kind
        for path in sorted(folder.glob('*.json')):
            try:
                row=json.loads(path.read_text())
                if (row.get('key')!=key.to_dict() or row.get('epoch')!=epoch
                        or not row.get('valid') or not row.get('exact_match')):continue
                state=folder/row['snapshot_file']
                if state.parent!=folder or hashlib.sha256(state.read_bytes()).hexdigest()!=row['snapshot_sha256']:continue
                if row['snapshot']['session_id']!=row['session_id']:continue
                if kind=='intrinsic' and (type(row.get('reference_advance')) is not int or row['reference_advance']<0):continue
                if kind=='execution' and (row.get('status') not in ('HIT','MISS') or not isinstance(row.get('bias_sample'),(int,float))):continue
                result.append(row)
            except (OSError,ValueError,KeyError,TypeError):continue
        if result or (key.digest, 'pending') in self._force_epochs:
            return sorted(result,key=lambda x:x['created_utc'])
        # Read-only compatibility path for trusted pre-dynamic-trainer epochs.
        # Fresh/forced epochs intentionally never consult historical evidence.
        for epoch_file in self.root.glob('*/*/epoch.json'):
            try:
                meta=json.loads(epoch_file.read_text())
                if not self._compatible_key(meta.get('key'),key):continue
                legacy_folder=epoch_file.parent/kind
                for path in sorted(legacy_folder.glob('*.json')):
                    row=json.loads(path.read_text())
                    if row.get('key')!=meta.get('key') or not row.get('valid') or not row.get('exact_match'):continue
                    state=legacy_folder/row['snapshot_file']
                    if hashlib.sha256(state.read_bytes()).hexdigest()!=row['snapshot_sha256']:continue
                    if kind=='intrinsic' and type(row.get('reference_advance')) is not int:continue
                    result.append(row)
            except (OSError,ValueError,KeyError,TypeError):continue
        return sorted(result,key=lambda x:x['created_utc'])

@dataclass
class Generated:
    payload:object
    fields:dict
    shiny:bool

class AutomaticRNG:
    """An adapter runs the existing route and supplies a guarded trigger session.

    Required session API: snapshot_origin, search, reference_advance, describe,
    track_to, trigger, locate. Adapter API: key, run_at_trigger(callback,phase,n).
    Engines and encounter models remain outside this controller.
    """
    def __init__(self,adapter,store,policy=None,stop=lambda:False,log=lambda *a:None,
                 force_fresh=False,test_one=False,calibration_only=False):
        self.adapter=adapter;self.key=adapter.key;self.store=store;self.policy=policy or Policy()
        self.stop=stop;self.log=log;self.force_fresh=force_fresh;self.test_one=test_one
        self.calibration_only=calibration_only
        self.epoch=None;self.sessions=set();self.state={};self.generated=None

    def check_stop(self):
        if self.stop():raise RNGStop('Stop requested; no next RNG action')

    def emit(self,status,**data):
        self.state.update(status=status,**data);self.log('auto_rng',dict(self.state))

    def stats(self):
        records=self.store.records(self.key,self.epoch,'intrinsic')
        # One ordinary generation per fresh RNG session; duplicate records cannot inflate confidence.
        unique={r['session_id']:r for r in records}
        verified=(self.key.trigger_reference!='UNSPECIFIED_LEGACY' and
                  all(r.get('trigger_observation',{}).get('reference_point')==self.key.trigger_reference for r in unique.values()))
        return distribution([r['reference_advance'] for r in unique.values()],self.policy,verified)

    def trigger_reference(self,session):
        observation=session.trigger_observation
        if (not isinstance(observation,TriggerObservation) or observation.snapshot.session_id!=session.session_id
                or observation.reference_point!=self.key.trigger_reference):
            raise InvalidAttempt('Calibration/target trigger reference mismatch')
        return observation

    def biases(self):
        values=[r['bias_sample'] for r in self.store.records(self.key,self.epoch,'execution')]
        return dict(sample_count=len(values),values=values,estimate=statistics.median(values) if values else 0)

    def dispatch_evidence(self):
        """Derive pre-keydown preparation lead from compatible trusted samples.

        This is scheduling evidence only.  It neither changes intrinsic delay nor
        contributes an execution-bias sample.
        """
        values=[]
        for row in self.store.records(self.key,self.epoch,'intrinsic'):
            observation=row.get('trigger_observation') or {}
            value=observation.get('origin_advance')
            if type(value) is int and value>=0:values.append(value)
        return dict(values=values,maximum=max(values) if values else 0,
                    median=statistics.median(values) if values else 0)

    def origin(self,session):
        self.check_stop();snapshot=session.snapshot_origin();self.check_stop()
        if snapshot.session_id!=session.session_id:raise InvalidAttempt('Snapshot/session mismatch')
        if snapshot.session_id in self.sessions:raise InvalidAttempt('Fresh session required; raw stream cannot be reused')
        self.sessions.add(snapshot.session_id);return snapshot

    def preserve(self,generated,phase):
        self.generated=generated
        if generated.shiny:
            self.emit('SHINY FOUND — PRESERVED UNSAVED',natural_shiny=phase=='calibration',actual=generated.fields)
            return True
        return False

    def calibrate(self,session):
        snapshot=self.origin(session);self.check_stop()
        generated=session.trigger();self.generated=generated
        if self.preserve(generated,'calibration'):return generated
        self.check_stop();reference=self.trigger_reference(session)
        candidate=session.locate(reference.snapshot,generated,self.policy.search_bound,self.stop)
        if candidate is None:raise InvalidAttempt('Calibration not uniquely reconstructed')
        self.check_stop()
        self.store.append(self.key,self.epoch,'intrinsic',dict(valid=True,exact_match=True,
            session_id=session.session_id,reference_advance=session.reference_advance(candidate),
            origin_reference_advance=reference.absolute_reference(session.reference_advance(candidate)),
            trigger_observation=reference.to_dict(),trigger=session.trigger_diagnostics,
            actual=generated.fields,predicted=session.describe(candidate)),reference.snapshot)
        self.emit('CALIBRATING',intrinsic=self.stats(),execution=self.biases())
        return generated

    def target(self,session):
        snapshot=self.origin(session);stats=self.stats();bias=self.biases();dispatch=self.dispatch_evidence()
        if not stats['targetable']:raise InvalidAttempt('Calibration model is not targetable')
        if not getattr(self.adapter,'targeting_ready',False):raise InvalidAttempt('Trigger reference audit still required')
        delay=stats['selected_intrinsic_delay'];estimate=bias['estimate']
        self.emit('SEARCHING TARGET',intrinsic=stats,execution=bias)
        # D/B may be fractional medians. Ceil chooses the first integer output at/after the estimate.
        import math
        offset=math.ceil(delay+estimate)
        # Exclude shiny candidates whose planned trigger is already too close to
        # intercept safely. Search continues forward for the next suitable shiny.
        # The guarded V2 observation itself has a measured preparation cost. Arm
        # before it, using only compatible trusted observations, and retain the
        # existing generic minimum when no history exists.
        preparation_lead=dispatch['maximum']
        safe_lead=max(self.policy.minimum_trigger_lead,preparation_lead)
        if hasattr(session,'set_search_progress'):
            session.set_search_progress(lambda info:self.emit('SEARCHING TARGET',search_progress=info))
        tracking_snapshot=snapshot;base_advance=0;replacement_count=0
        while True:
            candidate=session.search(tracking_snapshot,max(0,offset+safe_lead),
                                     self.policy.target_search_cap,self.stop)
            self.check_stop()
            if candidate is None:
                result=getattr(session,'last_search_result',None)
                raise InvalidAttempt(result.status if result is not None else 'NO_TARGET_IN_SESSION_RANGE')
            relative_target=session.reference_advance(candidate)
            target=base_advance+relative_target;planned=target-offset
            if planned<base_advance:raise TargetSkipped('Target requires a negative trigger advance')
            self.emit('TARGET FOUND',target_advance=target,planned_trigger=planned,
                      trigger_remaining=planned-base_advance,target_remaining=relative_target,
                      predicted=session.describe(candidate),bias_used=estimate,
                      dispatch_preparation=dispatch,replacement_target_selected=bool(replacement_count),
                      fast_approach_allowed=bool(getattr(
                          getattr(session,'generation_policy',None),
                          'supports_unthrottled_approach',False)))

            def tracking_event(info):
                row=dict(info);status=row.pop('status','TRACKING RNG')
                self.emit(status,**row)

            fast_allowed=bool(getattr(getattr(session,'generation_policy',None),
                                      'supports_unthrottled_approach',False))
            if fast_allowed and hasattr(session,'fast_approach'):
                fast=session.fast_approach(tracking_snapshot,target,planned,self.policy,
                                           self.stop,tracking_event,base_advance=base_advance)
                tracking_snapshot=fast.snapshot;base_advance=fast.current_advance
                if fast.stale:
                    replacement_count+=1
                    maximum=getattr(session,'maximum_fast_target_replacements',1)
                    if replacement_count>maximum:
                        raise TargetSkipped('FAST_APPROACH_TARGET_PASSED: replacement bound exhausted; no A')
                    self.emit('SEARCHING REPLACEMENT TARGET',
                              replacement_target_selected=True,
                              fast_replacement_count=replacement_count,
                              current_advance=base_advance,
                              fast_approach=fast.diagnostics)
                    continue
                session.track_to(tracking_snapshot,planned,self.policy,self.stop,tracking_event,
                                 target=target,preparation_lead=preparation_lead,
                                 base_advance=base_advance)
            else:
                # Acceleration is an encounter-policy opt-in. A callable fast
                # implementation alone never authorizes a host speed change.
                self.emit('TRACKING RNG',fast_approach_allowed=fast_allowed,
                          fast_approach_used=False,
                          fast_approach_reason=('fast approach capability unavailable' if fast_allowed else
                                                'disabled by encounter policy'))
                session.track_to(tracking_snapshot,planned,self.policy,self.stop,tracking_event,
                                 target=target,preparation_lead=preparation_lead)
            break
        self.check_stop();self.emit('ARMED',replacement_target_selected=bool(replacement_count))
        generated=session.trigger();self.generated=generated
        preserved=self.preserve(generated,'target')
        if preserved and self.stop():return generated
        try:
            self.check_stop();reference=self.trigger_reference(session)
            actual=session.locate(reference.snapshot,generated,self.policy.search_bound,self.stop)
        except Exception as exc:
            if not preserved:raise
            self.emit('SHINY FOUND — PRESERVED UNSAVED',reconstruction_error=str(exc));return generated
        if preserved and actual is None:
            self.emit('SHINY FOUND — PRESERVED UNSAVED',reconstruction_error='No unique reconstruction; bias unchanged')
            return generated
        if actual is None:raise InvalidAttempt('Target result not uniquely reconstructed; bias unchanged')
        if preserved and self.stop():return generated
        self.check_stop();position=reference.absolute_reference(session.reference_advance(actual));error=position-target
        row=dict(valid=True,exact_match=True,session_id=session.session_id,
                 status='HIT' if error==0 else 'MISS',target_advance=target,planned_trigger=planned,
                 actual_advance=position,advance_error=error,intrinsic_delay_used=delay,
                 trigger_observation=reference.to_dict(),observed_trigger_advance=reference.origin_advance,
                 bias_used=estimate,bias_sample=estimate+error,trigger=session.trigger_diagnostics,
                 actual=generated.fields,predicted=session.describe(candidate),reconstructed=session.describe(actual))
        self.store.append(self.key,self.epoch,'execution',row,reference.snapshot)
        status=('SHINY TARGET HIT — PRESERVED UNSAVED' if error==0 else 'SHINY FOUND — PRESERVED UNSAVED') if preserved else row['status']
        self.emit(status,target_outcome=row['status'],actual_advance=position,advance_error=error,
                  actual=generated.fields,bias_update=estimate+error,execution=self.biases())
        return generated

    def run(self):
        self.check_stop();self.epoch=self.store.open_epoch(self.key,self.force_fresh)
        self.emit('CALIBRATION CHECK',calibration_key=self.key.to_dict(),epoch=self.epoch,
                  force_fresh=self.force_fresh,intrinsic=self.stats(),execution=self.biases(),
                  calibration_only=self.calibration_only,
                  reference_live_verified=bool(getattr(self.adapter,'targeting_ready',False)),
                  perfect_iv_requirement=getattr(self.adapter,'minimum_perfect_ivs',0),
                  maximum_target_attempts=1 if self.test_one else self.policy.maximum_target_attempts)
        try:
            for n in range(1,self.policy.maximum_calibration_attempts+1):
                self.check_stop()
                if not self.calibration_only and self.stats()['targetable']:break
                self.emit('CALIBRATING',calibration_attempt=n,
                          maximum_calibration_attempts=self.policy.maximum_calibration_attempts)
                self.adapter.run_at_trigger(self.calibrate,'calibration',n)
                if self.generated and self.generated.shiny:return dict(self.state)
            self.check_stop();stats=self.stats()
            if self.calibration_only:
                self.emit('CALIBRATION AUDIT COMPLETE — NO TARGET ATTEMPT',intrinsic=stats);return dict(self.state)
            if stats['status']!='STABLE':
                self.emit('CALIBRATION UNSTABLE',intrinsic=stats);return dict(self.state)
            if not stats['targetable'] or not getattr(self.adapter,'targeting_ready',False):
                self.emit('CALIBRATION MODEL STABLE — TARGETABILITY UNRESOLVED',intrinsic=stats);return dict(self.state)
            self.emit('CALIBRATION STABLE',intrinsic=stats)
            count=1 if self.test_one else self.policy.maximum_target_attempts
            for n in range(1,count+1):
                self.check_stop();self.generated=None
                self.emit('SEARCHING TARGET',target_attempt=n,advance_error=None,actual_advance=None,
                          failure=None,actual=None,bias_update=None)
                try:self.adapter.run_at_trigger(self.target,'target',n)
                except TargetSkipped as exc:
                    self.store.append(self.key,self.epoch,'diagnostic',dict(status='SKIPPED',reason=str(exc),target_attempt=n))
                    self.emit('TARGET SKIPPED',failure=str(exc))
                if self.generated and self.generated.shiny:return dict(self.state)
                self.check_stop()
            return dict(self.state)
        except BaseException as exc:
            status='STOPPED' if self.stop() or isinstance(exc,(RNGStop,InterruptedError)) else 'INVALID'
            self.store.append(self.key,self.epoch,'diagnostic',dict(status=status,reason=str(exc)))
            self.emit(status,failure=str(exc));raise
