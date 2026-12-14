"""Read-only revision-gated diagnostics. Candidate fields never drive input."""
import hashlib
import struct
import time
from .profiles import load_profile
from .verification import validate_executable, sample
from .encounter import stable_party_slots

def inspect_profile(g, identity, trainer, out):
    profile=load_profile(identity.get('profile'))
    if identity.get('title_id')!=profile['title_id'] or identity.get('version')!=profile['version']:
        raise ValueError('Game/revision/profile mismatch')
    validate_executable(g,profile)  # No data-field reads before live revision gate.
    reads=[]
    def keep(name,address,data):
        (out/(name+'.bin')).write_bytes(data)
        reads.append({'file':name+'.bin','address':address,'size':len(data),
                      'sha256':hashlib.sha256(data).hexdigest(),'monotonic':time.monotonic()})
        return data
    def read(name,address,size):
        return keep(name,address,g.read(address,size))
    spec=profile['trainer_ram'];base=spec['address']
    # Both revisions share verified MyStatus fields; no displacement inference.
    snapshots=[read('trainer_'+str(i),base,0x62) for i in range(2)]
    def trainer_fields(b):
        tid,sid=struct.unpack_from('<HH',b)
        name=b[0x48:0x62].decode('utf-16-le').split('\0')[0]
        return {'tid':tid,'sid':sid,'name':name,'tsv':(tid^sid)>>4}
    actual=trainer_fields(snapshots[0])
    if actual!=trainer_fields(snapshots[1]) or any(actual[k]!=trainer[k] for k in ('tid','sid','name')):
        raise ValueError('Live trainer unstable or differs from independent save')
    spec=profile['party'];base=spec['address'];size=spec['stride']*spec['slots']
    first=read('party_first',base,size);second=read('party_second',base,size)
    slots=stable_party_slots(first,second,trainer,profile)
    rng={}
    for kind in ('mt','tiny'):
        address,b,stable=sample(g,kind,profile)
        keep(kind,address,b)
        rng[kind]={'address':address,'location_stable':stable,'state_hex':b.hex()}
    result={'profile':profile['id'],'active_revision_verified':True,'trainer':actual,
            'party':slots,'party_evidence_status':spec['status'],'rng':rng,
            'automatic_input_enabled':False,'state':'UNKNOWN','reads':reads}
    if 'player' in profile:
        spec=profile['player']
        result['player_candidates']={
            'position':[struct.unpack('<f',read('position_'+str(i),a,4))[0]
                        for i,a in enumerate(spec['position_addresses'])],
            'direction':read('direction',spec['direction_address'],1)[0],
            'evidence_status':spec['position_status']}
        event=profile['event']
        result['event_candidates']={
            'pointer':struct.unpack('<I',read('event_pointer',event['pointer_address'],4))[0],
            'flag':struct.unpack('<I',read('event_flag',event['flag_address'],4))[0],
            'evidence_status':event['status']}
    return result
