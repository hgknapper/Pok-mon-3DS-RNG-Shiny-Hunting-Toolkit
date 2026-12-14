"""Conditional ordinary XY starter prediction from the validated main MT stream.

The field layout is verified on two X 1.0 Froakies and is a strong candidate on
one X 1.5 Froakie.  This module predicts candidate properties; it deliberately
does not decide when to press the final confirmation.
"""
from collections import deque
from dataclasses import asdict,dataclass,field
import hashlib,time
from typing import Callable,Optional
from .rng import MT19937
from .pokemon import NATURES,shiny_xor
from .generation_policy import PIDRollPolicy,PredictionUnavailable,xy_starter_modifiers

IV_ORDER=('HP','Attack','Defense','SpAttack','SpDefense','Speed')
STARTERS={'Chespin':650,'Fennekin':653,'Froakie':656}
DEFAULT_SEARCH_ADVANCES=100_000
MAX_SEARCH_ADVANCES=100_000_000
PROGRESSIVE_SEARCH_HORIZONS=(50_000,250_000,500_000,1_000_000,2_000_000,
                             5_000_000,10_000_000,25_000_000,50_000_000,100_000_000)

@dataclass(frozen=True)
class MTSnapshot:
    game:str
    revision:str
    profile:str
    session_id:str
    trainer_name:str
    tid:int
    sid:int
    address:int
    state:bytes=field(repr=False)
    captured_utc:float=field(default_factory=time.time)

    def __post_init__(self):
        MT19937.from_bytes(self.state)
        if not self.session_id:raise ValueError('RNG snapshot requires a session id')
        if not 0<=self.tid<=0xFFFF or not 0<=self.sid<=0xFFFF:raise ValueError('Invalid trainer IDs')
        if self.address<0:raise ValueError('Invalid MT address')

    @property
    def state_sha256(self):return hashlib.sha256(self.state).hexdigest()
    def metadata(self):
        result=asdict(self);result.pop('state')
        result['state_sha256']=self.state_sha256
        result['mt_index']=MT19937.from_bytes(self.state).index
        return result

@dataclass(frozen=True)
class StarterCandidate:
    ec_advance:int
    ec:int
    pid:int
    ivs:dict
    nature_index:int
    nature_name:str
    shiny_xor:int
    shiny:bool
    raw_a8:int
    species:Optional[int]=None
    starter:Optional[str]=None
    profile:Optional[str]=None
    game:Optional[str]=None
    revision:Optional[str]=None
    session_id:Optional[str]=None
    tid:Optional[int]=None
    sid:Optional[int]=None

    @property
    def pid_hi(self):return self.pid>>16
    @property
    def pid_lo(self):return self.pid&0xFFFF
    @property
    def tsv(self):return ((self.tid^self.sid)>>4) if self.tid is not None and self.sid is not None else None
    @property
    def psv(self):return (self.pid_hi^self.pid_lo)>>4
    @property
    def perfect_iv_count(self):return sum(iv==31 for iv in self.ivs.values())
    def to_dict(self):
        result=asdict(self);result.update(pid_hi=self.pid_hi,pid_lo=self.pid_lo,tsv=self.tsv,psv=self.psv)
        # Compatibility with decoded PK6/result displays.
        result['nature']=self.nature_name
        result['perfect_iv_count']=self.perfect_iv_count
        return result

@dataclass(frozen=True)
class StarterFilter:
    shiny:Optional[bool]=True
    natures:Optional[frozenset]=None
    minimum_ivs:dict=field(default_factory=dict)
    minimum_perfect_ivs:int=0

    def __post_init__(self):
        if not isinstance(self.minimum_perfect_ivs,int) or not 0<=self.minimum_perfect_ivs<=6:
            raise ValueError('minimum_perfect_ivs must be 0..6')

    def matches(self,candidate):
        if self.shiny is not None and candidate.shiny!=self.shiny:return False
        if self.natures is not None and candidate.nature_name not in self.natures:return False
        if candidate.perfect_iv_count<self.minimum_perfect_ivs:return False
        return all(candidate.ivs.get(stat,-1)>=minimum for stat,minimum in self.minimum_ivs.items())

@dataclass(frozen=True)
class SearchResult:
    status:str
    max_advance:int
    examined:int
    candidate:Optional[StarterCandidate]=None
    elapsed_seconds:float=0.0
    shiny_candidates_seen:int=0
    iv_evaluations:int=0
    iv_qualified_shiny_candidates:int=0
    stages_completed:int=0
    next_cursor:int=0

    def to_dict(self):
        return dict(status=self.status,max_advance=self.max_advance,examined=self.examined,
                    elapsed_seconds=self.elapsed_seconds,shiny_candidates_seen=self.shiny_candidates_seen,
                    iv_evaluations=self.iv_evaluations,
                    iv_qualified_shiny_candidates=self.iv_qualified_shiny_candidates,
                    stages_completed=self.stages_completed,
                    next_cursor=self.next_cursor,
                    candidates_per_second=(self.examined/self.elapsed_seconds if self.elapsed_seconds else None),
                    candidate=self.candidate.to_dict() if self.candidate else None)

def _target(target):
    if target is None:return None,None
    if isinstance(target,str):
        if target not in STARTERS:raise ValueError('Unsupported XY starter target')
        return target,STARTERS[target]
    if target not in STARTERS.values():raise ValueError('Unsupported XY starter species')
    return next(name for name,species in STARTERS.items() if species==target),target

def starter_candidate_from_outputs(outputs,ec_advance,tid,sid,target=None,final_pid=None,**metadata):
    values=list(outputs)
    if len(values)<10:raise ValueError('Starter candidate requires ten MT outputs')
    if not isinstance(ec_advance,int) or ec_advance<0:raise ValueError('EC advance must be nonnegative')
    name,species=_target(target)
    nature_index=(values[9]*25)>>32
    pid=values[1] if final_pid is None else final_pid
    xor=shiny_xor(pid,tid,sid)
    return StarterCandidate(ec_advance,values[0],pid,
        dict(zip(IV_ORDER,(value>>27 for value in values[2:8]))),
        nature_index,NATURES[nature_index],xor,xor<16,values[8],
        species=species,starter=name,tid=tid,sid=sid,**metadata)


class XYStarterGenerationPolicy(PIDRollPolicy):
    """Scoped verified/strong-candidate ordinary XY starter generation policy."""
    name='XY_ORDINARY_STARTER_SINGLE_PID_V1'
    required_modifiers=('shiny_locked','shiny_roll_count','guaranteed_perfect_ivs')
    supports_unthrottled_approach=False

    def __init__(self,modifiers=None,*,supports_unthrottled_approach=False):
        super().__init__((1,),'first',modifiers or xy_starter_modifiers())
        # The ordinary XY route remains Normal for both fresh calibration
        # generations.  This per-session capability only authorizes the
        # separately tracked distant-target approach after calibration.
        self.supports_unthrottled_approach=bool(supports_unthrottled_approach)

    def build_candidate(self,outputs,advance,snapshot,target,probe):
        return starter_candidate_from_outputs(outputs,advance,snapshot.tid,snapshot.sid,target,
            final_pid=probe.final_pid,profile=snapshot.profile,game=snapshot.game,
            revision=snapshot.revision,session_id=snapshot.session_id)

def generation_from_outputs(snapshot,ec_advance,target=None):
    if not isinstance(snapshot,MTSnapshot):raise TypeError('Expected MTSnapshot')
    if not isinstance(ec_advance,int) or not 0<=ec_advance<=MAX_SEARCH_ADVANCES:
        raise ValueError(f'EC advance must be 0..{MAX_SEARCH_ADVANCES}')
    rng=MT19937.from_bytes(snapshot.state)
    for _ in range(ec_advance):rng.next()
    return starter_candidate_from_outputs(rng.outputs(10),ec_advance,snapshot.tid,snapshot.sid,target,
        profile=snapshot.profile,game=snapshot.game,revision=snapshot.revision,session_id=snapshot.session_id)

def predict_future_outputs(snapshot,count,start_advance=0):
    if not isinstance(snapshot,MTSnapshot):raise TypeError('Expected MTSnapshot')
    if not isinstance(start_advance,int) or start_advance<0:raise ValueError('start_advance must be nonnegative')
    rng=MT19937.from_bytes(snapshot.state)
    for _ in range(start_advance):rng.next()
    return rng.outputs(count)

class _StarterSearchStream:
    """One monotonic, memory-bounded output window shared by all search stages."""
    def __init__(self,snapshot,start,filters,target,policy,predicate,stop):
        self.snapshot=snapshot;self.cursor=start;self.filters=filters;self.target=target
        self.policy=policy;self.predicate=predicate;self.stop=stop
        self.examined=0;self.shiny_candidates_seen=0;self.iv_evaluations=0
        self.iv_qualified_shiny_candidates=0
        self.rng=MT19937.from_bytes(snapshot.state)
        for _ in range(start):self.rng.next()
        self.window_size=max(10,getattr(policy,'required_output_count',10))
        self.window=deque(self.rng.outputs(self.window_size),maxlen=self.window_size)

    def scan_to(self,end_exclusive):
        while self.cursor<end_exclusive:
            if self.examined%128==0 and self.stop():raise InterruptedError('Stop during RNG target search')
            probe=self.policy.probe_shiny(self.window,self.snapshot.tid,self.snapshot.sid)
            self.examined+=1
            wanted=(self.filters.shiny is None or probe.shiny==self.filters.shiny)
            if probe.shiny:self.shiny_candidates_seen+=1
            if wanted:
                # Full candidate construction performs IV/nature work.  For the
                # normal shiny search no non-shiny position reaches this line.
                self.iv_evaluations+=1
                candidate=self.policy.build_candidate(self.window,self.cursor,self.snapshot,self.target,probe)
                if (candidate.perfect_iv_count>=self.filters.minimum_perfect_ivs and
                        all(candidate.ivs.get(stat,-1)>=minimum for stat,minimum in self.filters.minimum_ivs.items())):
                    self.iv_qualified_shiny_candidates+=1
                if self.filters.matches(candidate) and (self.predicate is None or self.predicate(candidate)):
                    return candidate
            self.cursor+=1
            # Advance once even at a stage boundary so the next stage resumes at
            # the next unseen EC position instead of reusing the old window.
            self.window.append(self.rng.next())
        return None


def progressive_search_starter_targets(snapshot,minimum_advance=0,filters=None,target=None,
        policy=None,predicate:Optional[Callable[[StarterCandidate],bool]]=None,stop=lambda:False,
        progress=lambda info:None,horizons=PROGRESSIVE_SEARCH_HORIZONS,stream_factory=_StarterSearchStream):
    """Search cumulative exclusive horizons with one non-rescanning cursor."""
    if not isinstance(snapshot,MTSnapshot):raise TypeError('Expected MTSnapshot')
    if type(minimum_advance) is not int or minimum_advance<0:raise ValueError('Invalid minimum advance')
    horizons=tuple(horizons)
    if not horizons or any(type(x) is not int or x<=0 for x in horizons) or any(a>=b for a,b in zip(horizons,horizons[1:])):
        raise ValueError('Search horizons must be strictly increasing positive integers')
    if horizons[-1]>MAX_SEARCH_ADVANCES:raise ValueError('Search horizon exceeds session cap')
    filters=StarterFilter() if filters is None else filters
    if not isinstance(filters,StarterFilter):raise TypeError('filters must be StarterFilter')
    policy=policy or XYStarterGenerationPolicy();policy.validate(shiny_required=filters.shiny is True)
    started=time.perf_counter();stream=stream_factory(snapshot,minimum_advance,filters,target,policy,predicate,stop)
    completed=0
    for index,horizon in enumerate(horizons,1):
        if horizon<=stream.cursor:continue
        stage_start=stream.cursor
        progress(dict(stage=index,stage_count=len(horizons),range_start=stage_start,range_end=horizon,
                      checked=stream.examined,current_horizon=horizon,
                      shiny_candidates_seen=stream.shiny_candidates_seen,iv_evaluations=stream.iv_evaluations,
                      iv_qualified_shiny_candidates=stream.iv_qualified_shiny_candidates))
        candidate=stream.scan_to(horizon);completed=index
        elapsed=time.perf_counter()-started
        progress(dict(stage=index,stage_count=len(horizons),range_start=stage_start,range_end=horizon,
                      checked=stream.examined,current_horizon=horizon,
                      shiny_candidates_seen=stream.shiny_candidates_seen,iv_evaluations=stream.iv_evaluations,
                      iv_qualified_shiny_candidates=stream.iv_qualified_shiny_candidates,
                      candidates_per_second=(stream.examined/elapsed if elapsed else None),
                      status='FOUND' if candidate else 'CONTINUE'))
        if candidate:
            return SearchResult('FOUND',horizon,stream.examined,candidate,elapsed,
                stream.shiny_candidates_seen,stream.iv_evaluations,
                stream.iv_qualified_shiny_candidates,completed,stream.cursor)
    elapsed=time.perf_counter()-started
    return SearchResult('NO_TARGET_IN_SESSION_RANGE',horizons[-1],stream.examined,None,elapsed,
        stream.shiny_candidates_seen,stream.iv_evaluations,
        stream.iv_qualified_shiny_candidates,completed,stream.cursor)


def search_starter_targets(snapshot,max_advance=DEFAULT_SEARCH_ADVANCES,filters=None,target=None,
                           predicate:Optional[Callable[[StarterCandidate],bool]]=None,stop=lambda:False,
                           policy=None):
    """Find the nearest matching EC position, bounded and relative to snapshot.

    ``max_advance`` is inclusive: advance zero through max_advance are examined.
    Species is report metadata selected by the menu; it never changes RNG math.
    """
    if not isinstance(snapshot,MTSnapshot):raise TypeError('Expected MTSnapshot')
    if not isinstance(max_advance,int) or not 0<=max_advance<=MAX_SEARCH_ADVANCES:
        raise ValueError(f'max_advance must be 0..{MAX_SEARCH_ADVANCES}')
    # Preserve the historical inclusive API for capture/calibration callers,
    # while using the same shiny-first streaming implementation.
    result=progressive_search_starter_targets(snapshot,0,filters,target,policy,predicate,stop,
                                               horizons=(max_advance+1,))
    if result.status!='FOUND':
        return SearchResult('NO TARGET WITHIN SEARCH WINDOW',max_advance,result.examined,None,
            result.elapsed_seconds,result.shiny_candidates_seen,result.iv_evaluations,
            result.iv_qualified_shiny_candidates,1,result.next_cursor)
    return SearchResult('FOUND',max_advance,result.examined,result.candidate,result.elapsed_seconds,
        result.shiny_candidates_seen,result.iv_evaluations,
        result.iv_qualified_shiny_candidates,1,result.next_cursor)

def predict_froakie_fields(mt_state,ec_advance,tid,sid):
    """Compatibility wrapper for the original capture regressions."""
    snapshot=MTSnapshot('X','unknown','capture','capture', '',tid,sid,0,bytes(mt_state),0)
    result=generation_from_outputs(snapshot,ec_advance,'Froakie').to_dict()
    result['assumption']='specified advance is EC output; input timing unverified'
    return result
