"""One-shot XY starter RNG calibration.

This module measures main-MT outputs between a pre-confirmation snapshot and the
strict generated PK6.  It deliberately contains no target execution or retry
logic.
"""
from collections import deque
from dataclasses import dataclass
import json,statistics,time,uuid
from pathlib import Path

from .rng import MT19937
from .starter_model import MTSnapshot,starter_candidate_from_outputs
from .state_observer import ManualMode

DEFAULT_CALIBRATION_BOUND=100_000
ENCOUNTER_TYPE='XY_STARTER'

@dataclass(frozen=True)
class CalibrationMatch:
    status:str
    search_bound:int
    examined:int
    matches:tuple
    ec_only_matches:int

    @property
    def candidate(self):return self.matches[0] if len(self.matches)==1 else None

    def to_dict(self):
        return dict(status=self.status,search_bound=self.search_bound,examined=self.examined,
                    match_count=len(self.matches),ec_only_matches=self.ec_only_matches,
                    candidate=self.candidate.to_dict() if self.candidate else None)

def _actual_ivs(actual):
    return {name:int(actual['ivs'][name]) for name in
            ('HP','Attack','Defense','SpAttack','SpDefense','Speed')}

def locate_generated_starter(snapshot,actual,target,session_id,max_advance=DEFAULT_CALIBRATION_BOUND,stop=lambda:False):
    """Return a unique exact EC/PID/IV/nature reconstruction or a safe failure.

    The caller supplies the session identity independently so a snapshot from a
    previous reset cannot be used accidentally.
    """
    if not isinstance(snapshot,MTSnapshot):raise TypeError('Expected MTSnapshot')
    if snapshot.session_id!=session_id:raise ValueError('Calibration snapshot/session mismatch')
    if not isinstance(max_advance,int) or not 0<=max_advance<=1_000_000:
        raise ValueError('Invalid calibration search bound')
    expected_ivs=_actual_ivs(actual);expected_nature=actual['nature']
    rng=MT19937.from_bytes(snapshot.state);window=deque(rng.outputs(10),maxlen=10)
    matches=[];ec_only=0
    for advance in range(max_advance+1):
        if advance%128==0 and stop():raise InterruptedError('Stop during encounter reconstruction')
        if window[0]==actual['ec']:
            ec_only+=1
            candidate=starter_candidate_from_outputs(window,advance,snapshot.tid,snapshot.sid,target,
                profile=snapshot.profile,game=snapshot.game,revision=snapshot.revision,
                session_id=snapshot.session_id)
            if (candidate.pid==actual['pid'] and candidate.ivs==expected_ivs
                    and candidate.nature_name==expected_nature
                    and candidate.shiny_xor==actual['shiny_xor']):
                matches.append(candidate)
        if advance<max_advance:window.append(rng.next())
    status='EXACT' if len(matches)==1 else 'AMBIGUOUS' if len(matches)>1 else 'NO MATCH'
    return CalibrationMatch(status,max_advance,max_advance+1,tuple(matches),ec_only)

class CalibrationStore:
    """Append-only per-profile/encounter evidence and derived statistics."""
    def __init__(self,root=None):
        self.root=Path(root) if root else Path(__file__).resolve().parent/'calibration'

    def folder(self,profile,encounter=ENCOUNTER_TYPE):
        return self.root/profile/encounter

    def append(self,snapshot,record,encounter=ENCOUNTER_TYPE):
        if not record.get('exact_match'):raise ValueError('Only exact trusted calibration samples may be appended')
        if record.get('session_id')!=snapshot.session_id:raise ValueError('Calibration record/session mismatch')
        folder=self.folder(snapshot.profile,encounter);folder.mkdir(parents=True,exist_ok=True)
        sample_id=record.get('sample_id') or time.strftime('%Y%m%dT%H%M%S')+'_'+uuid.uuid4().hex
        state_name='sample_'+sample_id+'_mt.bin';json_name='sample_'+sample_id+'.json'
        state_path=folder/state_name;record_path=folder/json_name
        with state_path.open('xb') as handle:handle.write(snapshot.state)
        saved=dict(record,sample_id=sample_id,encounter_type=encounter,
                   pre_confirm_snapshot_file=state_name,
                   pre_confirm_snapshot_hash=snapshot.state_sha256)
        try:
            with record_path.open('x') as handle:handle.write(json.dumps(saved,indent=2)+'\n')
        except BaseException:
            state_path.unlink(missing_ok=True);raise
        return saved,record_path

    def samples(self,profile,encounter=ENCOUNTER_TYPE):
        folder=self.folder(profile,encounter)
        if not folder.exists():return []
        result=[]
        for path in sorted(folder.glob('sample_*.json')):
            try:row=json.loads(path.read_text())
            except (OSError,ValueError):continue
            if row.get('exact_match') and row.get('profile')==profile and row.get('encounter_type')==encounter:
                result.append(row)
        return result

    def statistics(self,profile,encounter=ENCOUNTER_TYPE):
        samples=self.samples(profile,encounter);values=[int(row['ec_advance']) for row in samples]
        count=len(values)
        status=('NOT CALIBRATED' if count==0 else 'INITIAL SAMPLE' if count==1
                else 'INSUFFICIENT' if count==2 else 'OBSERVED — TARGET EXECUTION DISABLED')
        return dict(status=status,sample_count=count,advances=values,
                    minimum=min(values) if values else None,maximum=max(values) if values else None,
                    mean=statistics.fmean(values) if values else None,
                    median=statistics.median(values) if values else None,
                    range=(max(values)-min(values)) if values else None,
                    standard_deviation=statistics.pstdev(values) if len(values)>1 else 0.0 if values else None,
                    all_exact=all(row.get('exact_match') is True for row in samples),
                    live_target_execution='DISABLED')

class CalibrationTransaction:
    """Final-confirm handoff used by the existing OneRoute only once."""
    def __init__(self,capture_snapshot,store,evidence_dir,session_id,configured_speed=100,
                 max_advance=DEFAULT_CALIBRATION_BOUND,clock=time.monotonic,utc=time.time):
        self.capture_snapshot=capture_snapshot;self.store=store;self.evidence_dir=Path(evidence_dir)
        self.session_id=session_id;self.configured_speed=configured_speed;self.max_advance=max_advance
        self.clock=clock;self.utc=utc;self.completed=False;self.record=None

    def __call__(self,route,observation):
        if self.completed:raise ManualMode('Calibration transaction already used')
        if self.configured_speed!=100:raise ManualMode('RNG calibration currently requires Normal speed.')
        if route.stop():raise ManualMode('Stop before calibration snapshot')
        if observation.state!='CONFIRM_MENU_YES':raise ManualMode('Calibration requires CONFIRM_MENU_YES')
        selector=observation.evidence.get('starter_selector') or {}
        if selector.get('selected_species')!=route.target:raise ManualMode('Calibration starter selection mismatch')
        snapshot=self.capture_snapshot(self.session_id)
        if snapshot.session_id!=self.session_id:raise ManualMode('Calibration snapshot/session mismatch')
        self.evidence_dir.mkdir(parents=True,exist_ok=True)
        (self.evidence_dir/'pre_confirm_mt.bin').write_bytes(snapshot.state)
        meta=snapshot.metadata();meta.update(snapshot_completed_utc=snapshot.captured_utc,
                                             evidence_saved_utc=self.utc(),configured_speed=self.configured_speed,
                                             target_species=route.target,target_starter=route.target_name,
                                             full_mt_state_bytes=len(snapshot.state),single_rsp_state_read=True,
                                             rng_source='main_mt19937')
        (self.evidence_dir/'pre_confirm_mt.json').write_text(json.dumps(meta,indent=2)+'\n')
        route.log('calibration_snapshot',meta)
        if route.stop():raise ManualMode('Stop after calibration snapshot; final A not sent')
        keydown_before=self.clock();input_record=route.press(observation,'A');keyup_after=self.clock()
        self.completed=True
        route.stage='generation settling';generated=route.wait_generated();actual=generated.evidence['pokemon']
        match=locate_generated_starter(snapshot,actual,route.target_name,self.session_id,self.max_advance)
        diagnostic=dict(status=match.status,search=match.to_dict(),actual=actual,
                        trigger_keydown_time=(input_record or {}).get('pressed_monotonic',keydown_before),
                        trigger_keyup_time=(input_record or {}).get('released_monotonic',keyup_after),
                        hold_duration=(input_record or {}).get('hold_seconds',route.hold),
                        semantic_state_before_input=observation.state,
                        snapshot_completion_timestamp=meta['snapshot_completed_utc'])
        if match.status!='EXACT':
            route.log('rng_calibration',dict(diagnostic,exact_match=False))
            raise ManualMode('Calibration '+match.status.lower()+' within bounded MT search')
        candidate=match.candidate;predicted=candidate.to_dict()
        record=dict(game=snapshot.game,revision=snapshot.revision,profile=snapshot.profile,
                    encounter_type=ENCOUNTER_TYPE,target_species=route.target,target_starter=route.target_name,
                    session_id=self.session_id,pre_confirm_snapshot_hash=snapshot.state_sha256,
                    pre_confirm_mt_index=meta['mt_index'],pre_confirm_mt_address=snapshot.address,
                    pre_confirm_captured_utc=snapshot.captured_utc,configured_speed=self.configured_speed,
                    trigger_keydown_time=diagnostic['trigger_keydown_time'],
                    trigger_keyup_time=diagnostic['trigger_keyup_time'],hold_duration=diagnostic['hold_duration'],
                    ec_advance=candidate.ec_advance,actual_ec=actual['ec'],actual_pid=actual['pid'],
                    actual_ivs=_actual_ivs(actual),actual_nature=actual['nature'],
                    actual_shiny_xor=actual['shiny_xor'],predicted_ec=candidate.ec,predicted_pid=candidate.pid,
                    predicted_ivs=candidate.ivs,predicted_nature=candidate.nature_name,
                    predicted_shiny_xor=candidate.shiny_xor,predicted_shiny=candidate.shiny,exact_match=True,
                    natural_shiny=bool(actual['shiny']),created_utc=self.utc(),search_bound=self.max_advance)
        saved,path=self.store.append(snapshot,record)
        stats=self.store.statistics(snapshot.profile)
        self.record=dict(saved,history_file=str(path),statistics=stats,status='PASS')
        route.log('rng_calibration',self.record);return generated
