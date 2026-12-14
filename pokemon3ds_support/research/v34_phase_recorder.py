"""Immutable, operator-controlled, read-only encounter recorder (V34.1).
Each run has a unique directory and each sample has immutable files. Continuous
Phase B/C windows sample RAM before, during and after operator-controlled input.
"""
import argparse, hashlib, json, struct, sys, time, subprocess, threading, queue
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pokemon3ds_bot import status
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.action_cursor import ActionSelectReader, UNKNOWN as ACTION_UNKNOWN
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.pokemon import decode, decode_ability_id
from pokemon3ds_support.control import window, capture_azahar_window
from pokemon3ds_support.wild_module_state import (
    BATTLE_MODULE_VERIFIED,
    verify_game_identity,
    observe_battle_module,
)

ROOT=Path(__file__).resolve().parents[1]; BASE=ROOT/'captures'/'v34'; BASE.mkdir(parents=True,exist_ok=True)
LOG=Path.home()/'.local/share/azahar-emu/log/azahar_log.txt'

def u32(b,o=0): return struct.unpack_from('<I',b,o)[0]

def verify_manifest_files(manifest, root):
    failures=[]
    for sample in manifest.get('samples',[]):
        for row in sample.get('reads',[]):
            path=Path(root)/row['file']
            if not path.exists(): failures.append((str(path),'missing')); continue
            data=path.read_bytes()
            if len(data)!=row['length'] or hashlib.sha256(data).hexdigest()!=row['sha256']:
                failures.append((str(path),'length_or_hash_mismatch'))
    return failures

def verify_sample_files(sample, root):
    """Verify only the newest immutable sample during live capture."""
    failures=[]
    for row in sample.get('reads',[]):
        path=Path(root)/row['file']
        if not path.exists(): failures.append((str(path),'missing')); continue
        data=path.read_bytes()
        if len(data)!=row['length'] or hashlib.sha256(data).hexdigest()!=row['sha256']:
            failures.append((str(path),'length_or_hash_mismatch'))
    return failures

def verify_archive_manifest(zf, manifest, prefix=''):
    failures=[]; names=set(zf.namelist())
    for sample in manifest.get('samples',[]):
        for row in sample.get('reads',[]):
            name=f'{prefix}{row["file"]}'
            if name not in names: failures.append((name,'missing')); continue
            data=zf.read(name)
            if len(data)!=row['length'] or hashlib.sha256(data).hexdigest()!=row['sha256']:
                failures.append((name,'length_or_hash_mismatch'))
    return failures

def save_read(sample_dir, rows, name, address, data, started, storage_base=BASE, metrics=None):
    persisted_started=time.monotonic()
    path=sample_dir/f'{name}_{address:08x}.bin'; path.write_bytes(data)
    saved=path.read_bytes(); digest=hashlib.sha256(saved).hexdigest()
    if len(saved)!=len(data) or digest!=hashlib.sha256(data).hexdigest():
        raise IOError(f'persisted read verification failed: {path}')
    if isinstance(metrics,dict):
        metrics['persistence_seconds']=metrics.get('persistence_seconds',0.0)+(time.monotonic()-persisted_started)
        metrics['persisted_read_count']=metrics.get('persisted_read_count',0)+1
    rows.append({'name':name,'address':hex(address),'length':len(saved),
                 'file':str(path.relative_to(storage_base)),'started':started,'ended':time.time(),
                 'sha256':digest,'persisted_verified':True})

def safe_read(g, address, length, errors, name, metrics=None):
    if not address: errors.append({'name':name,'address':hex(address),'error':'null_pointer'}); return None
    transport_started=time.monotonic()
    try:
        result=g.read(address,length)
        if isinstance(metrics,dict):
            elapsed=time.monotonic()-transport_started
            metrics['gdb_read_seconds']=metrics.get('gdb_read_seconds',0.0)+elapsed
            metrics['gdb_read_count']=metrics.get('gdb_read_count',0)+1
            chunk=max(1,int(getattr(g,'chunk_size',length)))
            metrics['rsp_memory_requests']=metrics.get('rsp_memory_requests',0)+((length+chunk-1)//chunk)
            metrics.setdefault('gdb_reads',[]).append({'name':name,'length':length,'seconds':elapsed})
        return result
    except Exception as exc:
        if isinstance(metrics,dict):
            metrics['gdb_read_seconds']=metrics.get('gdb_read_seconds',0.0)+(time.monotonic()-transport_started)
            metrics['gdb_read_count']=metrics.get('gdb_read_count',0)+1
            chunk=max(1,int(getattr(g,'chunk_size',length)))
            metrics['rsp_memory_requests']=metrics.get('rsp_memory_requests',0)+((length+chunk-1)//chunk)
        errors.append({'name':name,'address':hex(address),'error':str(exc)}); return None

def phase_status(samples, errors, timed_out=False):
    if errors:
        return 'INVALID_INTERRUPTED_ERROR'
    if timed_out:
        return 'INVALID_TIMEOUT'
    return 'COMPLETE' if samples else 'INVALID_NO_SAMPLES'

def sampler_ready(samples, errors):
    """A prompt is actionable only after a persisted sample completed without error."""
    return bool(samples) and not errors

def _verified_identity_for_owner(info, profile, *, fast: bool, retained_reason: str):
    """Reuse only an owner-bound, originally verified identity result."""
    cache = info.get('_wild_verified_identity') if isinstance(info, dict) else None
    if (fast and isinstance(cache, dict) and cache.get('profile') == info.get('profile')
            and isinstance(cache.get('result'), dict)
            and cache['result'].get('status') == 'GAME_IDENTITY_VERIFIED'):
        result = dict(cache['result'])
        result['retained_for_owner'] = True
        result['reason'] = retained_reason
        return result
    return verify_game_identity

def sample(g, info, run_dir, phase, index, screenshot=True, focus=False, storage_base=BASE,
           fast_battle=False):
    sample_dir=run_dir/phase/f'{index:03d}'; sample_dir.mkdir(parents=True,exist_ok=False)
    rows=[]; errors=[]; started=time.time(); profile=load_profile(info['profile']); metrics={}
    identity = _verified_identity_for_owner(
        info, profile, fast=fast_battle,
        retained_reason='owner-bound initial executable verification retained for fast battle inspection')
    game_identity = identity if isinstance(identity, dict) else identity(g.read, info, profile)
    if game_identity['status'] != 'GAME_IDENTITY_VERIFIED':
        raise RuntimeError(f"game identity invalid: {game_identity['reason']}")
    module_state=observe_battle_module(g.read,LOG.read_text(errors='replace') if LOG.exists() else '')
    root_raw=safe_read(g,0x08156410,0x20,errors,'root_global',metrics)
    if root_raw is None: raise RuntimeError('root global unreadable')
    root=u32(root_raw); save_read(sample_dir,rows,'root_global',0x08156410,root_raw,started,storage_base,metrics)
    # A successfully read zero root is observed in the real overworld and is
    # therefore a valid possible Field state.  Never dereference root+0x14 in
    # that case; failed/short root_global reads still fail before this point.
    if not root:
        app_ptr=None
    else:
        app_ptr=safe_read(g,root+0x14,4,errors,'application_pointer',metrics)
    app=u32(app_ptr) if app_ptr else 0
    # Only vptr/root/UI and the ActionSelect ownership fields below are used.
    # The earlier 0x400/0x1000 captures added transport without adding a gate.
    app_raw=safe_read(g,app,0x194,errors,'battle_application',metrics)
    if app_raw is not None: save_read(sample_dir,rows,'battle_application',app,app_raw,started,storage_base,metrics)
    ui=u32(app_raw,0x190) if app_raw else 0; ui_raw=safe_read(g,ui,0x90,errors,'ui_owner',metrics)
    if ui_raw is not None: save_read(sample_dir,rows,'ui_owner',ui,ui_raw,started,storage_base,metrics)
    action=u32(ui_raw,0x7c) if ui_raw else 0; action88=u32(ui_raw,0x88) if ui_raw else 0
    action_raw=safe_read(g,action,0x120,errors,'action_select',metrics)
    if action_raw is not None: save_read(sample_dir,rows,'action_select',action,action_raw,started,storage_base,metrics)
    child=u32(action_raw,0x11c) if action_raw else 0; child_raw=safe_read(g,child,0x18,errors,'action_navigation',metrics)
    if child_raw is not None: save_read(sample_dir,rows,'action_navigation',child,child_raw,started,storage_base,metrics)
    wild_addr=int(profile['optional']['wild']['address']); wild_raw=safe_read(g,wild_addr,484*5,errors,'wild_resident_five_slots',metrics)
    slots=[]
    if wild_raw is not None:
        save_read(sample_dir,rows,'wild_resident_five_slots',wild_addr,wild_raw,started,storage_base,metrics)
        for slot in range(5):
            raw=wild_raw[slot*484:slot*484+232]; decoded=None
            decode_started=time.monotonic()
            try: decoded=decode(raw,encrypted=True)
            except Exception as exc: decoded={'error':str(exc)}
            metrics['decode_seconds']=metrics.get('decode_seconds',0.0)+(time.monotonic()-decode_started)
            slots.append({'slot':slot,'address':hex(wild_addr+slot*484),'raw_sha256':hashlib.sha256(raw).hexdigest(),'decoded':decoded})
    else: slots=[{'slot':i,'address':hex(wild_addr+i*484),'decoded':None} for i in range(5)]
    try:
        active_window=window(focus=focus,all_azahar=True)
    except Exception as exc: active_window={'error':str(exc)}
    cursor=ACTION_UNKNOWN
    if child_raw is not None and module_state['status'] == BATTLE_MODULE_VERIFIED:
        # This sample already read the complete ownership chain. Re-walking it
        # twice through ActionSelectReader duplicated transport; retain its
        # structural checks and re-read only the volatile two cursor bytes.
        try:
            index,previous=child_raw[0x14],child_raw[0x15]
            repeated=safe_read(g,child+0x14,2,errors,'action_navigation_index',metrics)
            if repeated is not None:
                save_read(sample_dir,rows,'action_navigation_index',child+0x14,repeated,started,storage_base,metrics)
            if (u32(app_raw)==ActionSelectReader.APP_VPTR and u32(app_raw,0x0c)==root
                    and u32(ui_raw)==app and action==action88
                    and u32(action_raw)==ActionSelectReader.ACTION_VPTR
                    and index <= 3 and previous <= 3 and repeated == bytes((index,previous))):
                cursor=type('CompactCursor',(),{'index':index,'previous':previous,
                    'root':root,'application':app,'ui_owner':ui,
                    'action_select':action,'navigation_child':child})()
            else:
                errors.append({'name':'action_cursor','error':'compact_cursor_validation_failed'})
        except Exception as exc: errors.append({'name':'action_cursor','error':str(exc)})
    screenshot_path=None; screenshot_error=None; screenshot_sha256=None; screenshot_started=None; screenshot_ended=None
    if screenshot:
        screenshot_started=time.time()
        screenshot_path=sample_dir/'screen.png'
        try:
            if focus:
                capture_azahar_window(screenshot_path)
            else:
                subprocess.run(['spectacle','-b','-n','-o',str(screenshot_path)],check=True,timeout=10,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            screenshot_sha256=hashlib.sha256(screenshot_path.read_bytes()).hexdigest()
        except Exception as exc: screenshot_error=str(exc); screenshot_path=None
        screenshot_ended=time.time()
    return {'sample':index,'started':started,'ended':time.time(),'observation_mode':'full_battle',
      'observation_seconds':time.time()-started,'identity':info,'game_identity':game_identity,'battle_module':module_state,
      'session_root':hex(root),'application':hex(app),'application_readable':app_raw is not None,
      'ui_owner':hex(ui),'action_select':hex(action),
      'owner_action_7c':hex(action),'owner_action_88':hex(action88),'navigation_child':hex(child),
      'action_select_secondary':hex(action88),
      'navigation_index':None if cursor is ACTION_UNKNOWN else cursor.index,'navigation_previous':None if cursor is ACTION_UNKNOWN else cursor.previous,
      'cursor_valid':cursor is not ACTION_UNKNOWN,'active_windows':active_window,'screenshot':str(screenshot_path.relative_to(storage_base)) if screenshot_path else None,
      'screenshot_error':screenshot_error,'screenshot_sha256':screenshot_sha256,
      'screenshot_started':screenshot_started,'screenshot_ended':screenshot_ended,
      'slots':slots,'reads':rows,'read_errors':errors,
      'lifecycle_candidates':{'battle_state':'UNKNOWN','menu_active':'UNKNOWN','enemy_owner':'UNKNOWN','opposing_count':'UNKNOWN','freshness':'UNKNOWN'},
      'coherent_snapshot':False,'timing':metrics}


def sample_lightweight(g, info, run_dir, phase, index, screenshot=False, focus=False, storage_base=BASE,
                       menu_probe=False, screenshot_provider=None, fast_walk=False,
                       provenance=False):
    """Capture only walking/encounter-transition indicators.

    This deliberately omits the resident PK6 read, decryption, five-slot
    decode and screenshots.  The full reader is selected only after the
    dynamic battle module and battle application become visible.
    """
    sample_dir=run_dir/phase/f'{index:03d}'; sample_dir.mkdir(parents=True,exist_ok=False)
    rows=[]; errors=[]; started=time.time(); profile=load_profile(info['profile']); metrics={}
    # The starting Field observation performs the full executable identity
    # check.  Fast walking subsequently reads only the dynamic module and
    # root/application transition indicators; any unreadable result stops
    # movement before another pulse.
    identity = _verified_identity_for_owner(
        info, profile, fast=fast_walk,
        retained_reason='owner-bound initial executable verification retained for fast walking')
    game_identity = identity if isinstance(identity, dict) else identity(g.read, info, profile)
    if game_identity['status'] != 'GAME_IDENTITY_VERIFIED':
        raise RuntimeError(f"game identity invalid: {game_identity['reason']}")
    module_state=observe_battle_module(g.read,LOG.read_text(errors='replace') if LOG.exists() else '')
    root_raw=safe_read(g,0x08156410,0x20,errors,'root_global',metrics)
    if root_raw is None: raise RuntimeError('root global unreadable')
    root=u32(root_raw); save_read(sample_dir,rows,'root_global',0x08156410,root_raw,started,storage_base,metrics)
    if not root:
        app_ptr=None
    else:
        app_ptr=safe_read(g,root+0x14,4,errors,'application_pointer',metrics)
    app=u32(app_ptr) if app_ptr else 0
    app_header=safe_read(g,app,0x194,errors,'battle_application_header',metrics) if app else None
    if app_header is not None: save_read(sample_dir,rows,'battle_application_header',app,app_header,started,storage_base,metrics)
    ui=u32(app_header,0x190) if app_header else 0
    battle_visible=(module_state['status']==BATTLE_MODULE_VERIFIED and bool(app) and bool(ui))
    action=action88=child=0; action_raw=child_raw=None; cursor=ACTION_UNKNOWN
    cursor_chain={}
    action_secondary=0
    if menu_probe and app_header is not None and ui:
        # UI +0x7C/+0x88 are pointers to the ActionSelect object.  They are
        # not the object bytes themselves; persist the UI owner at its actual
        # address, then follow the resolved pointer.
        owner_probe=safe_read(g,ui,0x90,errors,'ui_owner',metrics)
        if owner_probe is not None:
            action=u32(owner_probe,0x7c); action_secondary=u32(owner_probe,0x88)
            action88=action_secondary
            save_read(sample_dir,rows,'ui_owner',ui,owner_probe,started,storage_base,metrics)
            if not action or action != action_secondary:
                errors.append({'name':'action_pointer_contract','error':'null_or_mismatched_UI_ActionSelect_pointers',
                               'action_7c':hex(action),'action_88':hex(action_secondary)})
            else:
                action_raw=safe_read(g,action,0x120,errors,'action_select',metrics)
                if action_raw is not None:
                    save_read(sample_dir,rows,'action_select',action,action_raw,started,storage_base,metrics)
                    child=u32(action_raw,0x11c)
                    child_raw=safe_read(g,child,0x18,errors,'action_navigation',metrics)
                    if child_raw is not None:
                        save_read(sample_dir,rows,'action_navigation',child,child_raw,started,storage_base,metrics)
                        # The surrounding root/app/UI/action reads already
                        # establish the same current pointer chain. Repeating
                        # ActionSelectReader's complete double walk here made
                        # each menu poll needlessly slow. Keep its structural
                        # checks locally and re-read only the two live cursor
                        # bytes; the outer menu-ready rolling pair supplies
                        # the second independent stability observation.
                        try:
                            expected_chain={'root':root,'application':app,'ui_owner':ui,
                                            'action_select':action,'navigation_child':child}
                            app_ok=(u32(app_header)==ActionSelectReader.APP_VPTR and
                                    u32(app_header,0x0c)==root)
                            owner_ok=(u32(owner_probe)==app)
                            action_ok=(u32(action_raw)==ActionSelectReader.ACTION_VPTR)
                            index,previous=child_raw[0x14],child_raw[0x15]
                            repeated=safe_read(g,child+0x14,2,errors,'action_navigation_index',metrics)
                            if repeated is not None:
                                save_read(sample_dir,rows,'action_navigation_index',child+0x14,repeated,started,storage_base,metrics)
                            if (app_ok and owner_ok and action_ok and index <= 3 and previous <= 3
                                    and repeated == bytes((index,previous))):
                                cursor=type('CompactCursor',(),{'index':index,'previous':previous,
                                    'root':root,'application':app,'ui_owner':ui,
                                    'action_select':action,'navigation_child':child})()
                                cursor_chain=expected_chain
                            else:
                                errors.append({'name':'action_cursor','error':'compact_cursor_validation_failed'})
                        except Exception as exc: errors.append({'name':'action_cursor','error':str(exc)})
    screenshot_path=None; screenshot_error=None; screenshot_sha256=None; screenshot_started=None; screenshot_ended=None
    if screenshot and menu_probe:
        screenshot_started=time.time(); screenshot_path=sample_dir/'screen.png'
        try:
            if screenshot_provider is not None:
                screenshot_provider(screenshot_path)
            else:
                subprocess.run(['spectacle','-b','-n','-o',str(screenshot_path)],check=True,timeout=10,
                               stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            data=screenshot_path.read_bytes()
            screenshot_sha256=hashlib.sha256(data).hexdigest()
        except Exception as exc:
            screenshot_error=str(exc); screenshot_path=None
        screenshot_ended=time.time()
    return {'sample':index,'started':started,'ended':time.time(),'observation_mode':'battle_menu_probe' if menu_probe else 'lightweight_overworld',
      'observation_seconds':time.time()-started,'identity':info,'game_identity':game_identity,'battle_module':module_state,
      'session_root':hex(root),'application':hex(app),'application_readable':app_header is not None if app else True,
      'ui_owner':hex(ui),'action_select':hex(action),
      'owner_action_7c':hex(action),'owner_action_88':hex(action88),'navigation_child':hex(child),
      'action_select_secondary':hex(action_secondary),
      'navigation_index':None if cursor is ACTION_UNKNOWN else cursor.index,'navigation_previous':None if cursor is ACTION_UNKNOWN else cursor.previous,
      'cursor_valid':cursor is not ACTION_UNKNOWN,
      'active_windows':window(focus=focus,all_azahar=True) if (focus or provenance) else [],
      'screenshot':str(screenshot_path.relative_to(storage_base)) if screenshot_path else None,
      'screenshot_error':screenshot_error,'screenshot_sha256':screenshot_sha256,
      'screenshot_started':screenshot_started,'screenshot_ended':screenshot_ended,
      'cursor_chain':cursor_chain,'slots':[],'read_errors':errors,
      'lifecycle_candidates':{'battle_state':'BATTLE_LOADING' if battle_visible else 'OVERWORLD_OR_TRANSITION',
                              'menu_active':'UNKNOWN','enemy_owner':'UNKNOWN','opposing_count':'UNKNOWN','freshness':'UNKNOWN'},
      'battle_transition_credible':battle_visible,'coherent_snapshot':False,'reads':rows,'timing':metrics}

def sample_menu_probe(g, info, run_dir, phase, index, screenshot=True, focus=False, storage_base=BASE,
                      screenshot_provider=None, fast=False, provenance=False):
    """Read battle menu pointers/cursor without reading or decoding PK6 data."""
    return sample_lightweight(g, info, run_dir, phase, index, screenshot=screenshot,
                              focus=focus, storage_base=storage_base, menu_probe=True, fast_walk=fast,
                              screenshot_provider=screenshot_provider, provenance=provenance)

def capture_phase(g,info,session,run_dir,phase,count,interval,first_screenshot=True,focus=False):
    samples=[]
    for i in range(count):
        samples.append(sample(g,info,run_dir,phase,i,screenshot=(first_screenshot and (i==0 or i==count-1)),focus=focus))
        if i+1<count: time.sleep(interval)
    return samples

def write_phase(run_dir,phase,samples,status='COMPLETE'):
    payload={'phase':phase,'created':time.time(),'status':status,'read_only':True,'gameplay_input_sent':False,'samples':samples,
      'notes':['Each sample has immutable sample-specific files.','Reads are bounded per sample and not globally atomic.','ActionSelect may disappear during teardown; this is recorded as UNKNOWN.','Resident five-slot PK6 records remain candidates until independent ownership/freshness is established.']}
    (run_dir/phase/'manifest.json').write_text(json.dumps(payload,indent=2)+'\n'); return payload

def continuous_window(g,info,session,run_dir,phase,count,interval,timeout,approval_prompt=None):
    stop=threading.Event(); samples=[]; errors=[]; first_saved=threading.Event(); timed_out=False
    started_monotonic=time.monotonic()
    def worker():
        i=0; deadline=time.monotonic()+timeout
        while not stop.is_set() and time.monotonic()<deadline:
            try:
                samples.append(sample(g,info,run_dir,phase,i,screenshot=(i%5==0),focus=False)); i+=1
                first_saved.set()
            except Exception as exc:
                errors.append({'time':time.time(),'error':str(exc)}); first_saved.set(); stop.set(); break
            stop.wait(interval)
    t=threading.Thread(target=worker,daemon=True); t.start()
    if not first_saved.wait(timeout=min(timeout,15)) or not sampler_ready(samples, errors):
        stop.set(); t.join(timeout=5)
        write_phase(run_dir,phase,samples,phase_status(samples,errors,not samples))
        return samples,errors,not samples,False
    print(f'READ_ONLY_SAMPLING_STARTED phase={phase} timeout={timeout}s first_sample={samples[0]["sample"]}',flush=True)
    if approval_prompt:
        approvals=queue.Queue()
        threading.Thread(target=lambda: approvals.put(sys.stdin.readline()),daemon=True).start()
        print(approval_prompt, end='', flush=True)
        try:
            approval=approvals.get(timeout=max(0, timeout-(time.monotonic()-started_monotonic))).strip().lower()
        except queue.Empty:
            stop.set(); t.join(timeout=5)
            write_phase(run_dir,phase,samples,phase_status(samples,errors,True))
            return samples,errors,True,False
        if approval not in {'new','approved','yes','arm'}:
            stop.set(); t.join(timeout=5)
            write_phase(run_dir,phase,samples,'WAITING_CANCELLED')
            return samples,errors,False,False
        print('Manual encounter approved. Sampling remains active; trigger one encounter, then type complete when the battle is settled.',flush=True)
    completion=queue.Queue()
    threading.Thread(target=lambda: completion.put(sys.stdin.readline()),daemon=True).start()
    print('TYPE_COMPLETE_WHEN_SETTLED> ', end='', flush=True)
    try:
        completion.get(timeout=max(0, timeout-(time.monotonic()-started_monotonic)))
    except queue.Empty:
        timed_out=True
    stop.set(); t.join(timeout=5)
    write_phase(run_dir,phase,samples,phase_status(samples,errors,timed_out))
    return samples,errors,timed_out,True

def main():
    p=argparse.ArgumentParser(); p.add_argument('--continuous',action='store_true'); p.add_argument('--phase-c',action='store_true',help='capture an overworld baseline then arm only Phase C'); p.add_argument('--count',type=int,default=3); p.add_argument('--interval',type=float,default=.5); p.add_argument('--timeout',type=float,default=120)
    args=p.parse_args(); run_id=time.strftime('%Y%m%dT%H%M%S')+'_'+f'{time.time_ns()%1000000:06d}'; run_dir=BASE/run_id; run_dir.mkdir(parents=True,exist_ok=False); info=status()
    with GDB(timeout=3) as g:
        session=g.select(); baseline_phase='PHASE_C_OVERWORLD_BASELINE' if args.phase_c else 'PHASE_A_ACTIVE_BATTLE_BASELINE'; samples=capture_phase(g,info,session,run_dir,baseline_phase,args.count,args.interval,True,True); baseline_manifest=write_phase(run_dir,baseline_phase,samples)
        failures=verify_manifest_files(baseline_manifest,BASE)
        if failures or not samples:
            raise RuntimeError(f'baseline persistence verification failed: {failures}')
        manifest={'run_id':run_id,'created':time.time(),'read_only':True,'gameplay_input_sent':False,'gdb_session':session,'identity':info,'phases':[baseline_phase],'status':'PHASE_C_BASELINE_COMPLETE' if args.phase_c else 'PHASE_A_COMPLETE','continuous':args.continuous,'baseline_file_failures':failures}
        (run_dir/'run_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
        if args.phase_c:
            print(json.dumps({'run_id':run_id,'directory':str(run_dir),'phase':'PHASE_C_OVERWORLD_BASELINE_COMPLETE','first_sample_saved':True,'message':'Phase C overworld baseline is persisted and hash-verified. READY FOR MANUAL ENCOUNTER approval; no gameplay input has been sent.'},indent=2),flush=True)
            if not args.continuous: return
            print('Phase C recorder is arming now; it will announce readiness only after an immutable current-phase sample is saved.',flush=True)
            c,errs,c_timeout,c_approved=continuous_window(g,info,session,run_dir,'PHASE_C_NEW_WILD_ENCOUNTER',args.count,args.interval,args.timeout,'APPROVAL_REQUIRED arm_phase_c_before_manual_encounter> '); manifest['phases'].append('PHASE_C_NEW_WILD_ENCOUNTER'); manifest['phase_c_errors']=errs; manifest['phase_c_timeout']=c_timeout; manifest['status']='PHASE_C_INVALID_INTERRUPTED' if errs else ('PHASE_C_INVALID_TIMEOUT' if c_timeout else ('PHASE_C_COMPLETE' if c_approved else 'PHASE_C_WAITING_CANCELLED')); (run_dir/'run_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n'); return
        print(json.dumps({'run_id':run_id,'directory':str(run_dir),'phase':'PHASE_A_COMPLETE','message':'Phase A is complete. READY FOR MANUAL RUN approval; no gameplay input has been sent.'},indent=2),flush=True)
        if not args.continuous: return
        approval=input('APPROVAL_REQUIRED arm_phase_b_before_manual_run> ').strip().lower()
        if approval not in {'leave','approved','yes','arm'}: manifest['status']='WAITING_CANCELLED'; (run_dir/'run_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n'); return
        print('Phase B armed: sampling will begin before manual Run. Perform the approved manual Run, then type complete when the overworld is settled.',flush=True)
        b,errs,b_timeout,_=continuous_window(g,info,session,run_dir,'PHASE_B_POST_BATTLE_OVERWORLD',args.count,args.interval,args.timeout); manifest['phases'].append('PHASE_B_POST_BATTLE_OVERWORLD'); manifest['phase_b_errors']=errs; manifest['phase_b_timeout']=b_timeout; manifest['status']='PHASE_B_INVALID_INTERRUPTED' if errs else ('PHASE_B_INVALID_TIMEOUT' if b_timeout else 'PHASE_B_COMPLETE_WAITING_NEW'); (run_dir/'run_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
        if errs or b_timeout:
            print('Phase B invalidated by a fatal read/identity error; Phase C will not be offered.',flush=True); return
        approval=input('APPROVAL_REQUIRED arm_phase_c_before_new_encounter> ').strip().lower()
        if approval not in {'new','approved','yes','arm'}: manifest['status']='WAITING_NEW_CANCELLED'
        else:
            print('Phase C armed: sampling will begin before the manual encounter. Trigger one approved encounter, then type complete when settled.',flush=True)
            c,errs,c_timeout,_=continuous_window(g,info,session,run_dir,'PHASE_C_NEW_WILD_ENCOUNTER',args.count,args.interval,args.timeout); manifest['phases'].append('PHASE_C_NEW_WILD_ENCOUNTER'); manifest['phase_c_errors']=errs; manifest['phase_c_timeout']=c_timeout; manifest['status']='PHASE_C_INVALID_INTERRUPTED' if errs else ('PHASE_C_INVALID_TIMEOUT' if c_timeout else 'PHASE_C_COMPLETE')
        (run_dir/'run_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
if __name__=='__main__': main()


def sample_horde_resident_slots(g, info, run_dir, phase, index, screenshot=False, focus=False,
                                storage_base=BASE, fast_battle=False):
    """Lab-only Field baseline: one persisted contiguous resident-slot request.

    This does not dereference battle UI pointers and therefore remains valid
    while the verified overworld root is zero.  Identity/Field admission is
    provided separately by the copied Wild session before this mode is used.
    """
    sample_dir = run_dir / phase / f'{index:03d}'
    sample_dir.mkdir(parents=True, exist_ok=False)
    rows, errors, metrics = [], [], {}
    started = time.time()
    profile = load_profile(info['profile'])
    identity = _verified_identity_for_owner(info, profile, fast=fast_battle,
                                             retained_reason='owner-bound identity retained for Horde resident baseline')
    game_identity = identity if isinstance(identity, dict) else identity(g.read, info, profile)
    if game_identity.get('status') != 'GAME_IDENTITY_VERIFIED':
        raise RuntimeError('game identity invalid for Horde baseline')
    wild_addr = int(profile['optional']['wild']['address'])
    raw = safe_read(g, wild_addr, 484 * 5, errors, 'wild_resident_five_slots', metrics)
    slots = []
    if raw is not None:
        save_read(sample_dir, rows, 'wild_resident_five_slots', wild_addr, raw, started, storage_base, metrics)
        for slot in range(5):
            record = raw[slot * 484:slot * 484 + 232]
            decoded = None
            decode_started = time.monotonic()
            try:
                decoded = decode(record, encrypted=True)
                # Only the Wild discovery path persists this optional display
                # attribute; core decoder output remains evidence-compatible.
                decoded['ability_id'] = decode_ability_id(record, encrypted=True)
            except Exception as exc:
                decoded = {'error': str(exc)}
            metrics['decode_seconds'] = metrics.get('decode_seconds', 0.0) + (time.monotonic() - decode_started)
            slots.append({'slot': slot, 'address': hex(wild_addr + slot * 484),
                          'raw_sha256': hashlib.sha256(record).hexdigest(), 'decoded': decoded})
    else:
        slots = [{'slot': slot, 'address': hex(wild_addr + slot * 484), 'decoded': None} for slot in range(5)]
    return {'sample': index, 'started': started, 'ended': time.time(),
            'observation_mode': 'horde_resident_baseline', 'identity': info,
            'game_identity': game_identity, 'slots': slots, 'reads': rows,
            'read_errors': errors, 'persisted_verified': not errors,
            'observation_seconds': time.time() - started, 'timing': metrics}
