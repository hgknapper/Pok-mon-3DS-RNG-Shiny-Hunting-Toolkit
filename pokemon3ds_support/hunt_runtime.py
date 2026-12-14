"""GUI-owned automation process. Reuses OneRoute; no Tk or alternate route here."""
import argparse,fcntl,hashlib,json,os,signal,sys,threading,time,uuid
from pathlib import Path
from .detection import detect_live as detect,trainer_xy
from .profiles import load_profile,is_xy_starter_profile
from .verification import validate_executable
from .research.dialogue_pane_probe import PromptAckGDB
from .bounded_xy import OneRoute,RouteReader,CodeCache
from .encounter import generated_starter_core
from .pokemon import decode,decrypt
from .control import KeyboardController
from .restart import send_f6_once
from .speed import SpeedControl,UnthrottledShortcutSession,UNTHROTTLED
from .rng_prediction import capture_live_mt_snapshot
from .rng_calibration import CalibrationStore,CalibrationTransaction
from .auto_rng import AutomaticRNG,LearnedStore,Policy,RNGStop
from .xy_rng_target import XYStarterEncounter,XYTriggerSession
from .starter_model import StarterFilter
BASE=Path(__file__).resolve().parent
TARGETS={'Chespin':650,'Fennekin':653,'Froakie':656}
STARTER_TERMINAL_SPEED=100

def cleanup_starter_speed(speed, release_all=None):
    """Release a tracked Ctrl+Z session without invoking the retired OCR path.

    The legacy ``SpeedControl`` branch remains for old offline diagnostics;
    active hunt workers pass ``UnthrottledShortcutSession``.
    """
    if speed is None:
        return dict(verified=None,cleanup_target=STARTER_TERMINAL_SPEED,
                    reason='Speed controller was not initialized')
    if (callable(getattr(speed,'restore',None)) and hasattr(speed,'active')
            and hasattr(speed,'entered') and hasattr(speed,'handoff_restored')):
        if getattr(speed,'entry_uncertain',False):
            raise RuntimeError('UNTHROTTLED RESTORE UNVERIFIED: entry shortcut outcome is uncertain')
        if not speed.active and not speed.entered:
            return dict(verified=None,cleanup_target=STARTER_TERMINAL_SPEED,
                        reason='Unthrottled was not activated for this run',
                        runtime_speed_readback='UNAVAILABLE_NO_SCREENSHOT_OCR')
        record=speed.restore(release_all=release_all)
        return dict(verified=record.get('shortcut_delivery_confirmed'),
                    cleanup_target=STARTER_TERMINAL_SPEED,
                    restored_limit=STARTER_TERMINAL_SPEED if speed.handoff_restored or speed.entered else None,
                    final_configured_limit='TRACKED_NORMAL' if not speed.active else None,
                    runtime_speed_readback=record.get('runtime_speed_readback'),
                    configured_speed_claim=record.get('configured_speed_claim'),
                    control=record.get('control'),transition=record)
    speed.restoring=True
    try:
        try:actual=speed.set_limit(STARTER_TERMINAL_SPEED,restoring=True)
        except BaseException as exc:
            raise RuntimeError('SPEED RESTORE UNVERIFIED: starter cleanup could not verify 100%: '+str(exc)) from exc
        if actual!=STARTER_TERMINAL_SPEED:
            raise RuntimeError(f'SPEED RESTORE UNVERIFIED: starter cleanup wanted 100%, read {actual!r}')
        verification=getattr(speed,'last_read',None);control=getattr(speed,'last_control',None)
        return dict(verified=True,cleanup_target=STARTER_TERMINAL_SPEED,
                    restored_limit=actual,final_configured_limit=actual,
                    measured_percent=getattr(speed,'measured_percent',None),
                    verification=verification if isinstance(verification,dict) else None,
                    control=control if isinstance(control,dict) else None)
    finally:speed.restoring=False


class RunReport:
    def __init__(self,request,base=BASE):
        self.base=base;self.start=time.monotonic();self.folder=base/'captures'/('gui_'+request['run_id'])
        self.folder.mkdir(parents=True,exist_ok=False)
        self.log=(base/'latest_run.log').open('w');self.archive=(self.folder/'events.jsonl').open('w')
        self.data=dict(request,status='STARTING',attempt=0,completed_attempts=0,completed_generated_pokemon=0,
                       pokemon_per_hour=0,elapsed_seconds=0,average_attempt_seconds=0,
                       started_utc=time.time(),state_transitions=[],inputs=[],pokemon=None,failure=None,
                       last_successful_state=None,speed_restoration='pending',generation_history=[],
                       stop_requested=False,controls_released=False,last_coordinates=None,last_facing=None,
                       last_intended_input=None,dialogue_edge=None)
    def event(self,kind,data):
        row=dict(utc=time.time(),monotonic=time.monotonic(),attempt=self.data['attempt'],kind=kind,data=data)
        line=json.dumps(row)+'\n';self.log.write(line);self.log.flush();self.archive.write(line);self.archive.flush()
        if kind=='state':
            state=data['state'];stage=data['stage'];e=data.get('evidence') or {}
            self.data['last_state']=state
            if 'position' in e:self.data['last_coordinates']=e['position']
            if 'direction' in e:self.data['last_facing']=e['direction']
            self.data['state_transitions'].append(dict(time=row['utc'],state=state,stage=stage,attempt=self.data['attempt']))
            if state!='UNKNOWN':self.data['last_successful_state']=state
            self.data['status']={'TITLE':'WAITING FOR TITLE','CONTINUE':'TITLE READY','loaded overworld':'LOADING SAVE',
                'starter navigation':'APPROACHING EVENT','dialogue/nickname':'DIALOGUE'}.get(stage,stage.upper())
            if state.startswith('NICKNAME'):self.data['status']='NICKNAME MENU'
        elif kind=='input':self.data['inputs'].append(row)
        elif kind=='input_intent':
            self.data['last_intended_input']=data
            self.data['scaled_hold_seconds']=data.get('hold_seconds')
        elif kind=='dialogue_edges':self.data['dialogue_edge']=data
        elif kind=='verified_action':
            if not isinstance(self.data.get('verified_action_retries'),list):
                self.data['verified_action_retries']=[]
            self.data['verified_action_retries'].append(data)
        elif kind=='starter_navigation':self.data['starter_navigation']=data
        elif kind=='calibration_snapshot':self.data['calibration_snapshot']=data
        elif kind=='trigger_observation':self.data['trigger_observation']=data
        elif kind=='auto_rng':
            self.data['auto_rng']=data
            self.data['status']=data['status']
        elif kind=='rng_calibration':
            self.data['rng_calibration']=data
            self.data['status']='RNG CALIBRATION PASS' if data.get('exact_match') else 'RNG CALIBRATION FAILED'
        elif kind=='generated':
            self.data.update(pokemon=data['pokemon'],status='CHECKING POKEMON',last_successful_state='STARTER_GENERATED')
            self.data['generation_history'].append(data['pokemon'])
            self.data['completed_generated_pokemon']+=1
            for key in ('first','second'):
                (self.folder/f"attempt_{self.data['attempt']}_{key}.bin").write_bytes(bytes.fromhex(data[key]))
        self.save()
    def save(self):
        self.data['elapsed_seconds']=time.monotonic()-self.start
        completed=self.data.get('completed_generated_pokemon',0)
        self.data['pokemon_per_hour']=(completed*3600/self.data['elapsed_seconds']
                                       if completed and self.data['elapsed_seconds']>0 else 0)
        tmp=self.base/'latest_run.json.tmp';tmp.write_text(json.dumps(self.data,indent=2));tmp.replace(self.base/'latest_run.json')
        try:print(json.dumps({k:v for k,v in self.data.items() if k not in ('state_transitions','inputs','generation_history','dialogue_edge')}),flush=True)
        except (BrokenPipeError,OSError):pass  # Parent/GUI exit must not bypass cleanup.
    def finish(self):
        self.data['finished_utc']=time.time();self.save()
        (self.folder/'result.json').write_text(json.dumps(self.data,indent=2));self.log.close();self.archive.close()

def connect(profile,stop,timeout=15):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        if stop():raise RuntimeError('Stop while reconnecting')
        g=None
        try:
            g=PromptAckGDB();g.select();validate_executable(g,profile);return g
        except (OSError,ValueError):
            if g:g.__exit__(None,None,None)
            if time.monotonic()>=deadline:raise
            time.sleep(.1)
    raise RuntimeError('GDB connection timeout')

def preserve_check(g,profile,trainer):
    a=profile['party']['address'];x=g.read(a,232);y=g.read(a,232)
    if x!=y:raise RuntimeError('Current party is unstable; no restart')
    if decrypt(x)==bytes(232):return None
    p=decode(x,trainer=trainer)
    return generated_starter_core(x,y,trainer,p['species'])

def run(request):
    lock=(BASE/'runtime.lock').open('w')
    try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:raise RuntimeError('Another bot controller is already active')
    report=RunReport(request);stopped=threading.Event();controls=None;speed=None;trainer=None
    stop_path=Path(request['stop_file']);parent=request.get('parent_pid',os.getppid())
    stop=lambda:stopped.is_set() or stop_path.exists() or os.getppid()!=parent
    def signal_stop(*args):
        stopped.set()
        if controls:
            try:controls.release_all()
            except Exception:pass  # Cleanup records release failure and still restores speed.
    for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP):signal.signal(sig,signal_stop)
    try:
        calibration=request.get('mode')=='calibration'
        automatic=request.get('mode') in ('rng_test','rng_start','rng_audit')
        selected_speed=request.get('speed','Normal')
        if selected_speed not in ('Normal','Unthrottled (Experimental)'):
            raise RuntimeError('Active Starter/RNG runs support only Normal or tracked Unthrottled; numeric OCR speeds are disabled')
        if calibration or automatic:
            if request.get('method')!='RNG Manipulation':raise RuntimeError('Calibration requires RNG Manipulation mode')
            if calibration or request.get('mode')=='rng_audit':
                if selected_speed!='Normal':raise RuntimeError('Fresh RNG calibration passes require Normal speed.')
        elif request['method']!='Soft Reset':raise RuntimeError('RNG target execution is DISABLED pending calibration')
        report.data.update(effective_speed_percent=100,
                           scaled_hold_seconds=None,
                           effective_speed_source='RAM-only route timing; no screenshot/OCR speed readback',
                           speed_runtime_readback='UNAVAILABLE_NO_SCREENSHOT_OCR',
                           known_normal_precondition=True)
        species=TARGETS[request['starter']]
        identity=detect();report.data.update(game=identity['game'],revision=identity['version'],profile=identity['profile'])
        if not is_xy_starter_profile(identity['profile']) or len(identity['save_candidates'])!=1:
            raise RuntimeError('Starter automation requires a supported Pokémon X/Y 1.5 starter profile and one save')
        profile=load_profile(identity['profile']);trainer=trainer_xy(identity['save_candidates'][0]);report.event('trainer',trainer)
        # Active workers deliberately use only the host Ctrl+Z shortcut path.
        # It validates the saved binding and host focus/key release but does not
        # take a screenshot or assert a live configured-speed readback.
        speed=UnthrottledShortcutSession(stop=stop,title_id=identity.get('title_id') or profile.get('title_id'))
        if automatic and request['mode']!='rng_audit' and not profile.get('automatic_rng',{}).get('trigger_reference_live_verified'):
            raise RuntimeError('Target execution disabled: shared trigger reference needs a calibration-only audit. Use TEST RNG REFERENCE AUDIT.')
        calibration_store=CalibrationStore()
        if not automatic:report.data['calibration_summary']=calibration_store.statistics(profile['id'])
        if stop():raise RuntimeError('Stop before input setup')
        controls=KeyboardController(stop=stop)
        with connect(profile,stop) as g:
            current=preserve_check(g,profile,trainer);report.event('preserved_before_restart',current)
            if current and current['shiny']:
                report.data.update(status='SHINY FOUND — PRESERVED UNSAVED',pokemon=current);return
        report.data.update(original_speed={'known_normal_precondition':True,
                                           'runtime_speed_readback':'UNAVAILABLE_NO_SCREENSHOT_OCR'},
                           current_speed=100,measured_speed_percent=None,
                           speed_verification=None,speed_verification_source='not requested: active paths are RAM-only')
        route_speed=100
        report.save()
        durations=[]
        def run_attempt(handoff_factory=None):
            # Revalidate identity/save and currently held Pokémon before EVERY F6.
            attempt_identity=detect()
            if attempt_identity['profile']!=profile['id']:raise RuntimeError('Game/revision changed before restart')
            if hashlib.sha256(Path(trainer['source']).read_bytes()).hexdigest()!=trainer['sha256']:raise RuntimeError('Save changed; stopped before restart')
            with connect(profile,stop) as g:
                current=preserve_check(g,profile,trainer)
                if current and current['shiny']:
                    report.data.update(status='SHINY FOUND — PRESERVED UNSAVED',pokemon=current)
                    raise RuntimeError('Actual shiny present; preserved before restart')
            if stop():raise RNGStop('Stop before restart')
            session_id=str(uuid.uuid4())
            report.data['attempt']+=1;report.data['status']='RESTARTING';report.event('restart_intent',{'session':session_id})
            t=time.monotonic();send_f6_once(controls,stop)
            if stop():raise RNGStop('Stop after restart')
            # F6 has an explicitly user-tested Normal postcondition.  It is
            # not a live speed readback, but it invalidates the preceding
            # attempt's bot-owned Ctrl+Z state.  Never send an inverse toggle
            # between attempts; a failed F6 deliberately leaves active true
            # for outer cleanup.
            reset_speed=None
            if not automatic and selected_speed=='Unthrottled (Experimental)':
                reset_speed=speed.invalidate_after_reset()
                report.event('speed_reset_normal_precondition',reset_speed)
            with connect(profile,stop) as g:
                reader=RouteReader(CodeCache(g,profile),trainer,session_id,profile)
                # Verified action retries are deliberately scoped to ordinary
                # Shiny Hunt. RNG Manipulation keeps its existing transactions.
                route=OneRoute(reader,controls,report.event,stop=stop,target=species,speed_percent=route_speed,
                               verified_actions=bool(request.get('enable_verified_action_retries',False)))
                def post_reset_ready(active_route,title_observation):
                    if automatic or selected_speed!='Unthrottled (Experimental)':return
                    if stop():raise RNGStop('Stop after reset readiness, before Unthrottled activation')
                    # The existing RAM-verified TITLE observation is the only
                    # point at which an attempt may enter Unthrottled.  All
                    # later gameplay uses the established 400% timing policy.
                    transition=speed.enter()
                    active_route.set_gameplay_speed(400)
                    report.data.update(current_speed=UNTHROTTLED,speed_entry=transition,
                                       speed_normalization=transition,
                                       scaled_hold_seconds=active_route.hold,
                                       post_reset_normal_precondition=reset_speed)
                    report.event('speed_attempt_entered',dict(attempt=report.data['attempt'],
                                 title_state=title_observation.state,transition=transition,
                                 timing_profile='400_PERCENT',hold_seconds=active_route.hold,
                                 dialogue_poll_interval=.0005))
                route_timing_kwargs=(dict(post_reset_ready=post_reset_ready)
                                     if not automatic and selected_speed=='Unthrottled (Experimental)' else {})
                if handoff_factory is not None:
                    result=route.run_after_restart(final_confirm=handoff_factory(g,attempt_identity,session_id),
                                                   **route_timing_kwargs)
                elif calibration:
                    transaction=CalibrationTransaction(
                        lambda expected: capture_live_mt_snapshot(g,attempt_identity,trainer,profile,expected),
                        calibration_store,report.folder/'rng_calibration',session_id,
                        configured_speed=report.data['current_speed'])
                    result=route.run_after_restart(final_confirm=transaction,**route_timing_kwargs)
                    report.data['rng_calibration']=transaction.record
                    report.data['calibration_summary']=transaction.record['statistics']
                else:result=route.run_after_restart(**route_timing_kwargs)
                if isinstance(getattr(route,'retry_history',None),list) and route.retry_history:
                    report.data.setdefault('verified_action_retries',[]).extend(route.retry_history)
                p=result.evidence['pokemon']
            durations.append(time.monotonic()-t)
            report.data.update(pokemon=p,completed_attempts=len(durations),completed_generated_pokemon=len(durations),
                               average_attempt_seconds=sum(durations)/len(durations),
                               last_attempt_seconds=durations[-1],
                               status=('SHINY FOUND — PRESERVED UNSAVED' if p['shiny'] else
                                       'RNG CALIBRATION PASS' if calibration else 'NON-SHINY'))
            report.save()
            return result
        if automatic:
            def run_at_trigger(callback,phase,number):
                def factory(g,attempt_identity,session_id):
                    def handoff(route,observation):
                        session=XYTriggerSession(route,observation,g,attempt_identity,trainer,profile,session_id,
                            report.folder/f'rng_{phase}_{number}_{session_id}',report.data['current_speed'])
                        # Calibration sessions remain normal.  The target
                        # session receives the tracked Ctrl+Z session only
                        # when the operator selected the optional fast
                        # approach; it enters after the >20,000 MT gate.
                        session.speed_control=(speed if selected_speed=='Unthrottled (Experimental)' else None)
                        # Keep the existing session-factory contract; only the
                        # RNG target search receives the optional IV filter.
                        session.filters=StarterFilter(minimum_perfect_ivs=adapter.minimum_perfect_ivs)
                        session.generation_policy=adapter.generation_policy
                        return callback(session).payload
                    return handoff
                return run_attempt(factory)
            adapter=XYStarterEncounter(identity,profile,trainer,species,100,run_at_trigger,
                                       minimum_perfect_ivs=int(request.get('perfect_iv_requirement',0)),
                                       allow_unthrottled_approach=(selected_speed=='Unthrottled (Experimental)'))
            spec=profile.get('automatic_rng') or {}
            parameters={name:spec[name] for name in ('minimum_samples','maximum_calibration_attempts',
                'maximum_target_attempts','maximum_intrinsic_spread','maximum_model_relative_spread','search_bound',
                'minimum_trigger_lead') if name in spec}
            if request['mode']=='rng_audit':
                parameters['maximum_calibration_attempts']=spec.get('maximum_reference_audit_attempts',5)
            parameters.update(request.get('rng_policy',{}));policy=Policy(**parameters)
            # A normal RNG HUNT is its own calibration epoch.  Historical
            # intrinsic and execution evidence remains on disk for diagnostics,
            # but can never become active state for a new hunt invocation.
            fresh_hunt = request['mode'] in ('rng_start','rng_test')
            controller=AutomaticRNG(adapter,LearnedStore(BASE/'calibration'/'automatic'),policy,stop,report.event,
                force_fresh=bool(request.get('force_fresh_calibration')) or request['mode']=='rng_audit' or fresh_hunt,
                test_one=request['mode']=='rng_test',calibration_only=request['mode']=='rng_audit')
            outcome=controller.run();report.data['auto_rng']=outcome;report.data['status']=outcome['status'];report.save()
        else:
            while not stop():
                result=run_attempt()
                if result.evidence['pokemon']['shiny'] or request['mode'] in ('test','calibration'):break
                # Same verified route; each retry has a fresh RNG session.
        if stop() and not (report.data.get('pokemon') or {}).get('shiny'):report.data['status']='STOPPED'
    except BaseException as exc:
        report.data.update(status=('SHINY FOUND — PRESERVED UNSAVED' if (report.data.get('pokemon') or {}).get('shiny')
                                  else 'STOPPED' if stop() else 'ERROR'),failure=str(exc))
        report.event('failure',str(exc))
    finally:
        report.data['stop_requested']=stop()
        try:
            if controls:controls.close()
            report.data['controls_released']=True
        except Exception as exc:
            report.data['failure']=(report.data.get('failure') or '')+' Input release failed: '+str(exc)
            if not (report.data.get('pokemon') or {}).get('shiny'):report.data['status']='ERROR'
        report.data['speed_cleanup_target']=STARTER_TERMINAL_SPEED
        try:
            report.data['speed_restoration']=cleanup_starter_speed(
                speed,release_all=(controls.release_all if controls else None))
            report.data['speed_cleanup_verified']=report.data['speed_restoration'].get('verified')
            if report.data['speed_restoration'].get('restored_limit') is not None:
                report.data['current_speed']=report.data['speed_restoration']['restored_limit']
        except Exception as exc:
            report.data['speed_restoration']={'verified':False,'cleanup_target':STARTER_TERMINAL_SPEED,'error':str(exc)}
            report.data['speed_cleanup_verified']=False
            report.data['failure']=(report.data.get('failure') or '')+' Speed cleanup failed: '+str(exc)
            if not (report.data.get('pokemon') or {}).get('shiny'):report.data['status']='ERROR'
        report.data['speed_cleanup']=report.data['speed_restoration']
        report.data['speed_after_cleanup']=report.data['speed_restoration'].get('restored_limit')
        report.data['stop_requested']=stop()
        try:
            if trainer:report.data['save_unchanged']=hashlib.sha256(Path(trainer['source']).read_bytes()).hexdigest()==trainer['sha256']
        except OSError as exc:report.data['save_check_error']=str(exc)
        try:
            report.event('cleanup',dict(stop_requested=report.data['stop_requested'],
                         controls_released=report.data['controls_released'],speed_cleanup=report.data['speed_cleanup']))
            report.finish()
        finally:fcntl.flock(lock,fcntl.LOCK_UN);lock.close()

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--request',required=True);args=parser.parse_args()
    run(json.loads(Path(args.request).read_text()))
