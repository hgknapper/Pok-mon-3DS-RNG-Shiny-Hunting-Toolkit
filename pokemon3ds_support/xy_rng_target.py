"""XY starter adapter for the generic self-learning controller.

Uses OneRoute's existing final-Yes handoff and strict PK6 settling. No alternate
navigation/dialogue route or input implementation lives here.
"""
from dataclasses import dataclass,replace
from collections import deque
import json,math,time
from pathlib import Path
from .auto_rng import CalibrationKey,Generated,InvalidAttempt,TargetSkipped,RNGStop,TriggerObservation
from .rng import MT19937
from .verification import sample
from .rng_prediction import capture_live_mt_snapshot
from .starter_model import (search_starter_targets,progressive_search_starter_targets,
                            PROGRESSIVE_SEARCH_HORIZONS,StarterFilter,XYStarterGenerationPolicy)
from .generation_policy import detect_available_modifiers,xy_starter_modifiers
from .rng_calibration import locate_generated_starter
from .bounded_xy import signature
from .profiles import is_xy_starter_profile

TRIGGER_REFERENCE='FOCUSED_GUARDED_PRE_KEYDOWN_MT_PAIR_SECOND_V2'
FAST_APPROACH_ENTER_DISTANCE=20_000
FAST_APPROACH_EXIT_DISTANCE=5_000
MAXIMUM_FAST_TARGET_REPLACEMENTS=3

# Calibration belongs to the generation mechanism, not the selected starter.
# Chespin, Fennekin and Froakie use the same verified XY starter confirmation
# path; species remains target/search metadata and is deliberately excluded
# from this identity.
XY_STARTER_ENCOUNTER_MODEL = 'XY_ORDINARY_STARTER_V1'
XY_STARTER_TRIGGER_CONTEXT = 'CONFIRM_MENU_YES'
XY_STARTER_ROUTE_CONTEXT = 'AQUACORDE_LEFT_V1'

@dataclass(frozen=True)
class TrackingHandoff:
    snapshot:object
    current_advance:int
    observed_poll_gap:int
    maximum_observed_poll_gap:int
    polling_resolution:int
    arm_lead:int

@dataclass(frozen=True)
class FastApproachHandoff:
    snapshot:object
    current_advance:int
    used:bool
    stale:bool
    diagnostics:dict

def trigger_crossing_decision(current,planned,window):
    """Classify one guarded pre-keydown reference without timing guesses."""
    if not all(type(value) is int for value in (current,planned,window)) or window<0:
        raise ValueError('Invalid trigger crossing values')
    if current<planned:return 'WAIT'
    return 'SEND_A' if current-planned<=window else 'MISSED_TRIGGER'


class MainMTEngine:
    """Full-state distance using the existing MT transition, with cancellation.

    Index is only an inexpensive candidate filter. Every accepted distance must
    compare all 624 words, including wrap/twist; no frame/time extrapolation.
    """
    name='MAIN_MT19937_ROLLING_V1'

    @staticmethod
    def distance_between(before,after,limit,stop=lambda:False):
        if (before.session_id,before.profile,before.game,before.revision,before.tid,before.sid,before.address)!=(
                after.session_id,after.profile,after.game,after.revision,after.tid,after.sid,after.address):
            raise InvalidAttempt('Incompatible RNG snapshot/session')
        rng=MT19937.from_bytes(before.state);goal=MT19937.from_bytes(after.state)
        for distance in range(limit+1):
            if distance%128==0 and stop():raise RNGStop('Stop during full-state tracking')
            if rng.index==goal.index and rng.words==goal.words:return distance
            if distance<limit:rng.next()
        return None

    @staticmethod
    def snapshot(g,profile,origin):
        address,state,stable=sample(g,'mt',profile)
        if not stable or address!=origin.address:raise InvalidAttempt('RNG pointer changed')
        return replace(origin,state=state,captured_utc=time.time())

    def track(self,snapshot,read,planned,policy,stop,log,target=None,preparation_lead=0,
              base_advance=0,
              clock=time.monotonic,sleep=time.sleep):
        # Long-distance RNG approaches are intentionally wall-clock unbounded.
        # Each individual read and full-state distance calculation remains
        # bounded by the existing transport/poll-gap limits; safety conditions
        # below still stop stale, invalid, skipped, or cancelled tracking.
        previous=snapshot;advance=base_advance;largest_gap=0;last_report=-float('inf')
        recent=deque(maxlen=16)
        while True:
            if stop():raise RNGStop('Stop while tracking RNG')
            current=read();gap=self.distance_between(previous,current,policy.maximum_poll_gap,stop)
            if gap is None:raise InvalidAttempt('RNG tracking lost: no exact full-state transition')
            advance+=gap;largest_gap=max(largest_gap,gap)
            if gap:recent.append(gap)
            resolution=max(recent) if recent else 1
            # Early handoff is enabled only when compatible calibration records
            # measured the V2 observation/preparation path.  Generic trackers
            # without that evidence retain their former exact-point behavior.
            arm_lead=max(int(preparation_lead),resolution) if preparation_lead else 0
            now=clock()
            remaining=planned-advance
            target_remaining=(target-advance) if target is not None else None
            decision='ARM' if remaining>=0 and remaining<=arm_lead else 'WAIT'
            if remaining<=20 or decision=='ARM' or now-last_report>=.1:
                log(dict(current_advance=advance,remaining_advances=remaining,
                         trigger_remaining=remaining,target_remaining=target_remaining,
                         planned_trigger=planned,target_advance=target,
                         observed_poll_gap=gap,maximum_observed_poll_gap=largest_gap,
                         polling_resolution=resolution,trigger_state='ARMED' if decision=='ARM' else 'TRACKING',
                         armed=decision=='ARM',tracking_valid=True,reference_valid=True,
                         input_guard_valid=None,decision=decision,
                         snapshot_index=MT19937.from_bytes(current.state).index))
                last_report=now
            if stop():raise RNGStop('Stop before RNG trigger')
            if advance>planned:raise TargetSkipped(f'TARGET SKIPPED: current +{advance}, planned +{planned}')
            if decision=='ARM':
                return TrackingHandoff(current,advance,gap,largest_gap,resolution,arm_lead)
            previous=current
            if not gap:sleep(.002)  # Idle backoff only; every decision remains full-state based.


class XYTriggerSession:
    maximum_fast_target_replacements=MAXIMUM_FAST_TARGET_REPLACEMENTS

    def __init__(self,route,observation,g,identity,trainer,profile,session_id,evidence_dir,
                 configured_speed,filters=None,speed_control=None):
        self.route=route;self.observation=observation;self.g=g;self.identity=identity
        self.trainer=trainer;self.profile=profile;self.session_id=session_id
        self.evidence_dir=Path(evidence_dir);self.speed=configured_speed
        # Either the legacy diagnostic controller or the screenshot-free,
        # tracked Ctrl+Z session used by active Starter/RNG workers.
        self.speed_control=speed_control
        self.engine=MainMTEngine();self.filters=filters or StarterFilter()
        self.generation_policy=XYStarterGenerationPolicy()
        self.last_search_result=None
        self.search_progress=lambda info:self.route.log('rng_search_progress',info)
        self.triggered=False;self.trigger_diagnostics={};self.origin=None
        self.trigger_observation=None;self.planned_trigger=None;self.last_tracked=None
        self.origin_reads=[];self.tracking_handoff=None;self.tracking_log=lambda info:None
        self.target_advance=None;self.trigger_trace=[];self.tracking_policy=None
        self.fast_approach_diagnostics={}

    def _guard(self):
        if self.route.stop():raise RNGStop('Stop before final confirmation')
        first=self.route.reader();second=self.route.reader()
        if (first.state!='CONFIRM_MENU_YES' or second.state!='CONFIRM_MENU_YES'
                or signature(first)!=signature(second)):raise InvalidAttempt('Final Yes is not stably ready')
        selector=second.evidence.get('starter_selector') or {}
        if selector.get('selected_species')!=self.route.target:raise InvalidAttempt('Wrong confirmed starter')
        if second.session!=self.session_id:raise InvalidAttempt('Observer/session mismatch')
        self.observation=second

    def snapshot_origin(self):
        if self.speed!=100:raise InvalidAttempt('Automatic RNG currently requires Normal speed')
        if self.triggered or self.origin is not None:raise InvalidAttempt('Origin already captured')
        self._guard()
        started=time.monotonic();first=capture_live_mt_snapshot(self.g,self.identity,self.trainer,self.profile,self.session_id)
        first_done=time.monotonic();second=self.engine.snapshot(self.g,self.profile,first);second_done=time.monotonic()
        distance=self.engine.distance_between(first,second,10000,self.route.stop)
        if distance is None:raise InvalidAttempt('Incoherent pre-confirm RNG snapshot; no A')
        self.origin=second;self._guard()
        self.evidence_dir.mkdir(parents=True,exist_ok=True)
        with (self.evidence_dir/'origin_mt.bin').open('xb') as f:f.write(second.state)
        with (self.evidence_dir/'origin_first_mt.bin').open('xb') as f:f.write(first.state)
        meta=dict(second.metadata(),configured_speed=self.speed,target_species=self.route.target,
                  coherent_full_state_pair=True,validation_pair_distance=distance,
                  first_snapshot=first.metadata(),selected_reference='SECOND_COMPLETE_MT_READ',
                  read_monotonic=dict(first_started=started,first_completed=first_done,
                                      second_started=first_done,second_completed=second_done),
                  semantic_state='CONFIRM_MENU_YES')
        with (self.evidence_dir/'origin_mt.json').open('x') as f:json.dump(meta,f,indent=2)
        self.route.log('calibration_snapshot',meta)
        return second

    def _observe_trigger(self):
        """Same hook for calibration and targeting, after focus setup and before A.

        No file writes/logging inside this boundary. Evidence flushes after key
        release. A later final focus check remains in the existing input backend.
        """
        self._guard()
        policy=self.tracking_policy
        if self.planned_trigger is None or policy is None or self.tracking_handoff is None:
            # Calibration keeps the original one-pair V2 observation semantics.
            deadline=time.monotonic()+5;maximum=1;base=self.origin;base_advance=0;window=0
        else:
            deadline=time.monotonic()+policy.trigger_dispatch_timeout
            maximum=policy.maximum_trigger_observations
            base=self.tracking_handoff.snapshot;base_advance=self.tracking_handoff.current_advance
            window=max(1,math.ceil(self.tracking_handoff.polling_resolution*
                                   policy.trigger_crossing_gap_multiplier))
        for number in range(1,maximum+1):
            if self.route.stop():raise RNGStop('Stop during armed RNG trigger')
            if time.monotonic()>=deadline:raise TargetSkipped('MISSED_TRIGGER: bounded armed observation timeout; no A')
            start=time.monotonic();first=self.engine.snapshot(self.g,self.profile,self.origin)
            middle=time.monotonic();second=self.engine.snapshot(self.g,self.profile,self.origin);end=time.monotonic()
            pair=self.engine.distance_between(first,second,policy.maximum_poll_gap if policy else 10000,self.route.stop)
            delta=self.engine.distance_between(base,second,policy.maximum_poll_gap if policy else 100000,self.route.stop)
            if pair is None or delta is None:raise InvalidAttempt('Pre-keydown RNG reference could not be aligned')
            advance=base_advance+delta;remaining=(self.planned_trigger-advance) if self.planned_trigger is not None else None
            target_remaining=(self.target_advance-advance) if self.target_advance is not None else None
            observation=TriggerObservation(second,TRIGGER_REFERENCE,advance,first,pair,
                dict(first_started_monotonic=start,first_completed_monotonic=middle,
                     second_started_monotonic=middle,second_completed_monotonic=end,
                     observation_completed_monotonic=time.monotonic()),'CONFIRM_MENU_YES',
                dict(signature=signature(self.observation),starter_selector=self.observation.evidence.get('starter_selector')))
            decision=('SEND_A' if self.planned_trigger is None else
                      trigger_crossing_decision(advance,self.planned_trigger,window))
            overshoot=max(0,advance-self.planned_trigger) if self.planned_trigger is not None else 0
            row=dict(observation=number,current_advance=advance,planned_trigger=self.planned_trigger,
                     target_advance=self.target_advance,trigger_remaining=remaining,target_remaining=target_remaining,
                     armed=True,tracking_valid=True,reference_valid=True,input_guard_valid=True,
                     polling_resolution=self.tracking_handoff.polling_resolution if self.tracking_handoff else None,
                     permitted_overshoot=window,overshoot=overshoot,decision=decision,
                     reason=('planned trigger reached/crossed within observed polling window' if decision=='SEND_A' else
                             'planned trigger crossed beyond observed polling window' if decision=='MISSED_TRIGGER' else
                             'guarded V2 reference remains before planned trigger'))
            if remaining is None or remaining<=20:self.trigger_trace.append(row)
            self.tracking_log(dict(row,near_trigger_trace=list(self.trigger_trace)))
            if decision=='MISSED_TRIGGER':
                self.trigger_observation=observation
                raise TargetSkipped(f'MISSED_TRIGGER: shared reference +{advance}, planned +{self.planned_trigger}, '
                                    f'overshoot {overshoot} exceeds window {window}; no A')
            if decision=='SEND_A':
                self.trigger_observation=observation
                return
        raise TargetSkipped('MISSED_TRIGGER: armed observation bound exhausted; no A')

    def _persist_trigger(self,record=None):
        observation=self.trigger_observation
        if observation is None:return
        for name,snapshot in [('trigger_first_mt.bin',observation.first_snapshot),('trigger_mt.bin',observation.snapshot)]:
            with (self.evidence_dir/name).open('xb') as f:f.write(snapshot.state)
        data=observation.to_dict();data['input']=record;data['near_trigger_trace']=self.trigger_trace
        if record and isinstance(record.get('pressed_monotonic'),(int,float)):
            data['reference_to_keydown_seconds']=record['pressed_monotonic']-observation.read_timings['second_completed_monotonic']
        data['key_down_sent']=True if record is not None else None
        if record is None:data['input_outcome']='UNKNOWN/ABORTED: input transaction returned no completion record'
        with (self.evidence_dir/'trigger_observation.json').open('x') as f:json.dump(data,f,indent=2)
        self.route.log('trigger_observation',data)

    def trigger(self):
        if self.triggered or self.origin is None:raise InvalidAttempt('Exactly one final A requires origin')
        self._guard();self.route.empty_party()
        if self.route.stop():raise RNGStop('Stop before final A')
        # Set before dispatch; even an input exception cannot authorize a second A.
        self.triggered=True
        record=None
        try:record=self.route.press(self.observation,'A',before_keydown=self._observe_trigger)
        finally:self._persist_trigger(record)
        self.tracking_log(dict(trigger_state='TRIGGER_SENT',decision='SEND_A',armed=True,
                               semantic_a_keydown=record.get('pressed_monotonic') if record else None,
                               semantic_a_keyup=record.get('released_monotonic') if record else None,
                               current_advance=self.trigger_observation.origin_advance if self.trigger_observation else None,
                               planned_trigger=self.planned_trigger,target_advance=self.target_advance,
                               trigger_remaining=(self.planned_trigger-self.trigger_observation.origin_advance)
                                  if self.planned_trigger is not None and self.trigger_observation else None,
                               target_remaining=(self.target_advance-self.trigger_observation.origin_advance)
                                  if self.target_advance is not None and self.trigger_observation else None,
                               near_trigger_trace=list(self.trigger_trace)))
        self.trigger_diagnostics=dict(record or {},semantic_state='CONFIRM_MENU_YES',
                                      snapshot_completed_utc=self.origin.captured_utc,
                                      trigger_reference=self.trigger_observation.to_dict())
        self.tracking_log(dict(trigger_state='READING_RESULT',decision='READ_RESULT',armed=True,
                               near_trigger_trace=list(self.trigger_trace)))
        self.route.stage='generation settling';result=self.route.wait_generated()
        if result.state!='STARTER_GENERATED' or result.session!=self.session_id:
            raise InvalidAttempt('Generated result is not from the current session')
        pokemon=result.evidence['pokemon']
        return Generated(result,pokemon,bool(pokemon['shiny']))

    @staticmethod
    def reference_advance(candidate):return candidate.ec_advance
    @staticmethod
    def describe(candidate):return candidate.to_dict()

    def search(self,snapshot,minimum,maximum,stop):
        horizons=tuple(value for value in PROGRESSIVE_SEARCH_HORIZONS if value<=maximum)
        if not horizons or horizons[-1]!=maximum:horizons+= (maximum,)
        self.last_search_result=progressive_search_starter_targets(snapshot,minimum,self.filters,
            self.route.target,self.generation_policy,stop=stop,horizons=horizons,
            progress=self.search_progress)
        return self.last_search_result.candidate

    def set_search_progress(self,callback):
        self.search_progress=lambda info:(self.route.log('rng_search_progress',info),callback(info))

    def locate(self,snapshot,generated,maximum,stop):
        result=locate_generated_starter(snapshot,generated.fields,self.route.target,
                                       self.session_id,maximum,stop=stop)
        self.route.log('rng_reconstruction',result.to_dict())
        if result.status!='EXACT':return None
        return result.candidate

    def fast_approach(self,snapshot,target,planned,policy,stop,log,base_advance=0,
                      sleep=time.sleep):
        """Approach a distant target with verified Unthrottled, then resync at 100%.

        All distances are main-MT outputs established by exact full-state
        reconciliation.  Time and measured emulator percentage never estimate
        RNG position.
        """
        from .speed import UNTHROTTLED
        remaining=target-base_advance
        diagnostics=dict(fast_approach_used=False,
            fast_enter_threshold=FAST_APPROACH_ENTER_DISTANCE,
            fast_exit_threshold=FAST_APPROACH_EXIT_DISTANCE,
            distance_at_fast_entry=remaining,speed_before_fast=100,
            unthrottled_verified=False,fast_observation_count=0,
            largest_fast_observed_gap=0,distance_when_exit_requested=None,
            normal_restore_verified=False,post_restore_resync_distance=None,
            target_passed_during_fast_approach=False,
            target_passed_during_handoff=False,replacement_target_selected=False,
            fast_approach_result='NOT_REQUIRED')
        if remaining<=FAST_APPROACH_ENTER_DISTANCE:
            self.fast_approach_diagnostics=diagnostics
            return FastApproachHandoff(snapshot,base_advance,False,False,diagnostics)
        if self.speed_control is None:
            raise InvalidAttempt('Distant RNG target requires verified Unthrottled speed control')

        current=snapshot;advance=base_advance;entered=False;restored=False
        try:
            if stop():raise RNGStop('Stop before fast approach')
            shortcut_session=callable(getattr(self.speed_control,'enter',None))
            if shortcut_session:
                entry=self.speed_control.enter()
                if not entry.get('shortcut_delivery_confirmed'):
                    raise InvalidAttempt('Unthrottled shortcut delivery is uncertain')
                diagnostics['unthrottled_runtime_readback']=entry.get('runtime_speed_readback')
                diagnostics['fast_enter_control']=entry
            else:
                # Compatibility for historical offline fixtures only. Active
                # workers provide UnthrottledShortcutSession and never OCR.
                actual=self.speed_control.set_unthrottled()
                if actual!=UNTHROTTLED:
                    raise InvalidAttempt('Unthrottled entry was not verified')
                diagnostics['fast_enter_control']=getattr(self.speed_control,'last_control',None)
            entered=True;diagnostics.update(fast_approach_used=True,
                unthrottled_verified=(not shortcut_session),
                unthrottled_shortcut_delivered=True,
                fast_approach_result='TRACKING_UNTHROTTLED',
                unthrottled_speed_verification=(None if shortcut_session
                                                else getattr(self.speed_control,'last_read',None)))
            log(dict(diagnostics,status='FAST APPROACH — UNTHROTTLED',
                     target_remaining=remaining,return_to_normal_at=FAST_APPROACH_EXIT_DISTANCE,
                     current_advance=advance))
            previous=current
            while True:
                if stop():raise RNGStop('Stop during Unthrottled fast approach')
                current=self.engine.snapshot(self.g,self.profile,snapshot)
                gap=self.engine.distance_between(previous,current,policy.maximum_poll_gap,stop)
                if gap is None:
                    raise InvalidAttempt('RNG tracking lost during fast approach: no exact full-state transition')
                advance+=gap;remaining=target-advance
                diagnostics['fast_observation_count']+=1
                diagnostics['largest_fast_observed_gap']=max(
                    diagnostics['largest_fast_observed_gap'],gap)
                diagnostics['target_passed_during_fast_approach']=advance>target
                log(dict(diagnostics,status='FAST APPROACH — UNTHROTTLED',
                         current_advance=advance,target_advance=target,
                         target_remaining=remaining,observed_poll_gap=gap,
                         return_to_normal_at=FAST_APPROACH_EXIT_DISTANCE))
                # A stale planned trigger can never authorize A, even if the EC
                # itself is still ahead. Restore first, then select afresh.
                if remaining<=FAST_APPROACH_EXIT_DISTANCE or advance>planned:
                    diagnostics['distance_when_exit_requested']=remaining
                    break
                previous=current
                if not gap:sleep(.002)

            log(dict(diagnostics,status='FAST HANDOFF — restoring 100%',
                     current_advance=advance,target_remaining=remaining))
            if callable(getattr(self.speed_control,'restore',None)):
                restored_record=self.speed_control.restore(release_all=self.route.controls.release_all)
                if not restored_record.get('shortcut_delivery_confirmed'):
                    raise InvalidAttempt('SPEED RESTORE UNVERIFIED')
                diagnostics['normal_speed_verification']=restored_record
                diagnostics['fast_restore_control']=restored_record.get('control')
                diagnostics['normal_restore_shortcut_delivered']=True
            else:
                actual=self.speed_control.set_limit(100,restoring=True)
                if actual!=100:raise InvalidAttempt('SPEED RESTORE UNVERIFIED')
                diagnostics['normal_speed_verification']=getattr(self.speed_control,'last_read',None)
                diagnostics['fast_restore_control']=getattr(self.speed_control,'last_control',None)
            entered=False;restored=True
            # Shortcut delivery is a necessary host safeguard, but without a
            # stock-AppImage runtime reader it is not authoritative proof of
            # the configured 100% limit.
            diagnostics['normal_restore_verified']=not shortcut_session
            if stop():raise RNGStop('Stop after fast-approach speed restoration')

            # Read after the verified speed transition and reconcile the gap
            # caused by the host-side toggle before precision tracking resumes.
            fresh=self.engine.snapshot(self.g,self.profile,snapshot)
            handoff_gap=self.engine.distance_between(current,fresh,policy.maximum_poll_gap,stop)
            if handoff_gap is None:
                raise InvalidAttempt('Post-Unthrottled MT resynchronization failed')
            advance+=handoff_gap;remaining=target-advance
            diagnostics['post_restore_resync_distance']=remaining
            diagnostics['largest_fast_observed_gap']=max(
                diagnostics['largest_fast_observed_gap'],handoff_gap)
            diagnostics['target_passed_during_handoff']=advance>target
            stale=advance>planned
            diagnostics['fast_approach_result']=(
                'TARGET_PASSED' if advance>target else
                'PLANNED_TRIGGER_PASSED' if stale else 'RESYNCHRONIZED_100')
            self.fast_approach_diagnostics=diagnostics
            log(dict(diagnostics,status=('FAST APPROACH TARGET PASSED' if stale else 'TRACKING — 100%'),
                     current_advance=advance,target_advance=target,
                     target_remaining=remaining,observed_poll_gap=handoff_gap))
            return FastApproachHandoff(fresh,advance,True,stale,diagnostics)
        except BaseException as exc:
            if entered:
                try:
                    if callable(getattr(self.speed_control,'restore',None)):
                        restored_record=self.speed_control.restore(release_all=self.route.controls.release_all)
                        restored=bool(restored_record.get('shortcut_delivery_confirmed'))
                        diagnostics['normal_speed_verification']=restored_record
                        diagnostics['fast_restore_control']=restored_record.get('control')
                        diagnostics['normal_restore_shortcut_delivered']=restored
                    else:
                        actual=self.speed_control.set_limit(100,restoring=True)
                        restored=actual==100
                        diagnostics['normal_speed_verification']=getattr(self.speed_control,'last_read',None)
                        diagnostics['fast_restore_control']=getattr(self.speed_control,'last_control',None)
                    diagnostics['normal_restore_verified']=(restored and not callable(getattr(self.speed_control,'restore',None)))
                except BaseException as restore_exc:
                    self.fast_approach_diagnostics=diagnostics
                    raise InvalidAttempt(f'{exc}; SPEED RESTORE UNVERIFIED: {restore_exc}') from exc
                if not restored:
                    self.fast_approach_diagnostics=diagnostics
                    raise InvalidAttempt(f'{exc}; SPEED RESTORE UNVERIFIED') from exc
            self.fast_approach_diagnostics=diagnostics
            raise

    def track_to(self,snapshot,planned,policy,stop,log,target=None,preparation_lead=0,
                 base_advance=0):
        self.planned_trigger=planned;self.target_advance=target;self.tracking_policy=policy;self.tracking_log=log
        self.tracking_handoff=self.engine.track(snapshot,lambda:self.engine.snapshot(self.g,self.profile,snapshot),
                                           planned,policy,stop,log,target=target,
                                           preparation_lead=preparation_lead,
                                           base_advance=base_advance)
        self.last_tracked=self.tracking_handoff.snapshot
        return self.last_tracked


class XYStarterEncounter:
    """Adapter uses the runtime's existing one-attempt runner for each fresh reset."""
    def __init__(self,identity,profile,trainer,target,speed,runner,minimum_perfect_ivs=0,
                 allow_unthrottled_approach=False):
        if (not is_xy_starter_profile(profile['id']) or identity['version']!='1.5'
                or identity.get('game')!=profile.get('game')):
            raise InvalidAttempt('Unsupported XY starter profile')
        spec=profile.get('automatic_rng') or {}
        if not spec.get('enabled') or spec.get('requires_stable_runtime_calibration') is not True:
            raise InvalidAttempt('Profile does not permit automatic calibrated targeting')
        if speed!=100:raise InvalidAttempt('Automatic RNG calibration/precision route requires Normal speed')
        self.targeting_ready=spec.get('trigger_reference_live_verified') is True
        if not isinstance(minimum_perfect_ivs,int) or not 0<=minimum_perfect_ivs<=6:
            raise InvalidAttempt('Perfect IV requirement must be 0..6')
        self.minimum_perfect_ivs=minimum_perfect_ivs
        self.detected_modifiers=detect_available_modifiers()
        self.modifiers=xy_starter_modifiers(self.detected_modifiers)
        self.generation_policy=XYStarterGenerationPolicy(
            self.modifiers,supports_unthrottled_approach=allow_unthrottled_approach)
        # Calibration compatibility describes the encounter route and executable
        # semantics.  Trainer identity belongs to the live snapshot and shiny
        # calculation, so a different save must not create a different route key.
        context=json.dumps(dict(trigger=XY_STARTER_TRIGGER_CONTEXT,
            route=XY_STARTER_ROUTE_CONTEXT,input_policy='SEMANTIC_PULSE_V1',
                trigger_reference=TRIGGER_REFERENCE,
                fingerprints=profile['fingerprints']),sort_keys=True,separators=(',',':'))
        self.key=CalibrationKey(identity['game'],identity['version'],profile['id'],
            XY_STARTER_ENCOUNTER_MODEL,context,'NORMAL_100',MainMTEngine.name,TRIGGER_REFERENCE)
        self.runner=runner

    def run_at_trigger(self,callback,phase,number):return self.runner(callback,phase,number)
