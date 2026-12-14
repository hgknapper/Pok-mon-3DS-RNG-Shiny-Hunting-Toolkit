"""Read-only live MT snapshot and bounded XY starter target prediction."""
import struct,time,uuid
from .detection import detect_live as detect,trainer_xy
from .profiles import load_profile,is_xy_starter_profile
from .rsp import GDB
from .verification import sample,validate_executable
from .starter_model import MTSnapshot,search_starter_targets,DEFAULT_SEARCH_ADVANCES

def _live_trainer(g,profile,trainer):
    base=profile['trainer_ram']['address']
    first=g.read(base,0x62);second=g.read(base,0x62)
    if first!=second:raise RuntimeError('Live trainer structure was unstable')
    tid,sid=struct.unpack_from('<HH',first)
    name=first[0x48:0x62].decode('utf-16-le').split('\0')[0]
    if (name,tid,sid)!=(trainer['name'],trainer['tid'],trainer['sid']):
        raise RuntimeError('Live trainer does not match independently parsed save')
    return name,tid,sid

def capture_live_mt_snapshot(g,identity,trainer,profile,session_id=None):
    if (not is_xy_starter_profile(identity.get('profile')) or
            identity.get('profile')!=profile.get('id')):
        raise RuntimeError('Read-only starter prediction requires a supported matching XY starter profile')
    if identity.get('title_id')!=profile['title_id'] or identity.get('version')!=profile['version']:
        raise RuntimeError('Game/revision/profile mismatch')
    validate_executable(g,profile)
    name,tid,sid=_live_trainer(g,profile,trainer)
    address,state,stable=sample(g,'mt',profile)
    if not stable:raise RuntimeError('MT location changed while capturing snapshot')
    return MTSnapshot(identity['game'],identity['version'],profile['id'],session_id or str(uuid.uuid4()),
                      name,tid,sid,address,state,time.time())

def read_only_prediction(max_advance=DEFAULT_SEARCH_ADVANCES,target='Froakie',identity=None,g_factory=GDB):
    """Fingerprint, read trainer/MT and search. No inputs, resets or memory writes."""
    identity=detect() if identity is None else identity
    if not is_xy_starter_profile(identity.get('profile')) or len(identity.get('save_candidates') or [])!=1:
        raise RuntimeError('Read-only starter prediction requires a supported Pokémon X/Y 1.5 profile and one save')
    trainer=identity.get('trainer') or trainer_xy(identity['save_candidates'][0])
    profile=load_profile(identity['profile'])
    with g_factory() as g:
        selection=g.select()
        snapshot=capture_live_mt_snapshot(g,identity,trainer,profile)
    result=search_starter_targets(snapshot,max_advance=max_advance,target=target)
    return {'read_only':True,'gameplay_inputs':0,'f6_inputs':0,'guest_writes':0,'save_writes':0,
            'snapshot':snapshot.metadata(),'target_starter':target,'search':result.to_dict(),
            'calibration':'NOT YET CALIBRATED','live_target_execution':'DISABLED',
            'gdb_selection':selection}
