"""Bounded X 1.0 party research capture; no autonomous dialogue or reset loop."""
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import time
from .pokemon import decode, decrypt
from .verification import sample, compare, validate_executable
from .profiles import load_profile
from .profiles import is_xy_starter_profile

_PROFILE = load_profile('XY_X_1.0')
PARTY_CANDIDATE = _PROFILE['party']['address']
STRIDE = _PROFILE['party']['stride']

def generated_starter_core(first, second, trainer, species=656):
    """Strict owned selected starter evidence; empty/torn/invalid data is never success."""
    if species not in (650,653,656):raise ValueError('Unsupported starter species')
    if len(first)!=232 or len(second)!=232 or first!=second:
        raise ValueError('Unstable or incomplete PK6 core')
    pokemon=decode(second,trainer=trainer)
    raw=decrypt(second)
    ot=raw[0xb0:0xca].decode('utf-16-le').split('\0')[0]
    if (pokemon['species']!=species or pokemon['egg'] or not pokemon['player_ids_match']
            or not trainer.get('name') or ot!=trainer['name']):
        raise ValueError('Wrong starter species/ownership/egg')
    pokemon.update(ot=ot,core_stable=True,sanity=struct.unpack_from('<H',raw,4)[0],
                   stored_checksum=struct.unpack_from('<H',raw,6)[0],
                   calculated_checksum=sum(struct.unpack('<112H',raw[8:]))&65535,
                   verification='stable valid owned Froakie PK6' if species==656 else 'stable valid owned starter PK6',
                   core_sha256=hashlib.sha256(second).hexdigest())
    return pokemon

def confirm_froakie_once(reader, controls, record=lambda *args:None,
                        timeout=30, stop=lambda:False, clock=time.monotonic, sleep=time.sleep):
    """ONE final Yes input, then read-only bounded generation wait. Never retries.

    Requires an empty stable pre-slot, four valid production confirmation reads,
    and a fresh baseline immediately before input. UNKNOWN never permits input.
    Empty post-slot is only a pending read; any nonempty invalid data stops.
    """
    from .state_observer import ManualMode
    def pair():
        address=reader.profile['party']['address']
        return reader.g.read(address,232),reader.g.read(address,232)
    def check_stop():
        if stop():raise ManualMode('Stop requested')
    def yes():
        check_stop();o=reader();record('confirmation',o)
        s=(o.evidence or {}).get('starter_selector',{});c=s.get('confirmation',{})
        if (o.state!='CONFIRM_MENU_YES' or s.get('selected_starter')!='FROAKIE'
                or s.get('selected_species')!=656 or s.get('index')!=2
                or c.get('cursor')!=0 or c.get('menu_phase')!=1 or c.get('accepted')!=0):
            raise ManualMode('Final Yes precondition failed; no input')
    try:
        if not is_xy_starter_profile(reader.profile['id']) or not 0<timeout<=60:
            raise ManualMode('Wrong profile or timeout')
        controls.release_all()
        for _ in range(3):yes()
        a,b=pair();record('baseline',(a,b))
        if a!=b or decrypt(a)!=bytes(232):raise ManualMode('Pre-generation party not stably empty')
        yes();check_stop()
        record('input_intent',{'button':'A','hold':.1})
        try:record('input',controls.press('A',hold=.1))
        finally:controls.release_all()
        deadline=clock()+timeout
        while clock()<deadline:
            check_stop();a,b=pair();record('party',(a,b))
            if a!=b:raise ManualMode('Torn PK6; UNKNOWN; preserved')
            if decrypt(a)==bytes(232):
                sleep(.025);continue
            result=reader.generated_starter((a,b));record('result',result)
            if result.state!='STARTER_GENERATED':raise ManualMode('Invalid generated PK6; UNKNOWN; preserved')
            check_stop()
            return result
        raise ManualMode('Generation timeout; preserved without further input')
    finally:controls.release_all()

def party_slots(data, trainer, profile=None):
    party=(_PROFILE if profile is None else profile)['party']
    stride=party['stride']; base=party['address']
    if party['slots']!=6 or stride<232 or len(data)!=stride*6:
        raise ValueError('Six complete party slots required')
    result=[]
    for i in range(6):
        block=data[i*stride:i*stride+232]
        entry={'slot':i+1,'address':base+i*stride}
        try:
            raw=decrypt(block)
            if raw==bytes(232):
                entry['status']='empty'
            else:
                entry.update(status='decoded_candidate',pokemon=decode(block,trainer=trainer))
        except ValueError as exc:
            entry.update(status='invalid',error=str(exc))
        result.append(entry)
    return result

def stable_party_slots(first, second, trainer, profile=None):
    """Only accept identical stored cores; party tails may change independently."""
    stride=(_PROFILE if profile is None else profile)['party']['stride']
    if len(first) != stride*6 or len(second) != stride*6:
        raise ValueError('Two complete six-slot reads required')
    result=party_slots(second,trainer,profile)
    for i,entry in enumerate(result):
        stable=first[i*stride:i*stride+232] == second[i*stride:i*stride+232]
        entry['core_stable']=stable
        if not stable:
            entry.pop('pokemon',None)
            entry.update(status='unstable',error='Stored PK6 core changed between reads')
    return result


def capture_event(g,out,trainer,count,interval,left_once=False):
    validate_executable(g)
    previous={}
    baseline=None
    action_sent=False
    found=[]
    def persist(data,filename):
        (out/filename).write_bytes(data)
        return {'file':filename,'size':len(data),'sha256':hashlib.sha256(data).hexdigest()}
    with (out/'encounter_samples.jsonl').open('w') as log:
        for index in range(count):
            entry={'sample':index,'monotonic':time.monotonic(),'rng':{}}
            for kind in ('mt','tiny'):
                address,data,stable=sample(g,kind)
                state=entry['rng'][kind]=dict(persist(data,f'{index:05d}_{kind}.bin'),address=address,pointer_stable=stable)
                if stable and kind in previous and previous[kind][0]==address:
                    state['comparison']=compare(previous[kind][1],data,kind,10000)
                if stable:previous[kind]=(address,data)
                else:previous.pop(kind,None)
            data=g.read(PARTY_CANDIDATE,STRIDE*6)
            entry['party_capture']=persist(data,f'{index:05d}_party.bin')
            entry['party']=party_slots(data,trainer)
            if baseline is None:
                baseline=[x['status'] for x in entry['party']]
                if left_once and baseline!=['empty']*6:
                    raise ValueError('LEFT experiment requires six validated empty party slots')
            if any(x['status']=='decoded_candidate' for x in entry['party']):
                second=g.read(PARTY_CANDIDATE,STRIDE*6)
                entry['party_confirmation']=persist(second,f'{index:05d}_party_confirm.bin')
                entry['party']=stable_party_slots(data,second,trainer)
            found=[x for x in entry['party'] if x['status']=='decoded_candidate']
            if found:
                entry['post_generation_rng']={}
                for kind in ('mt','tiny'):
                    observed=time.monotonic()
                    address,state,stable=sample(g,kind)
                    entry['post_generation_rng'][kind]=dict(
                        persist(state,f'{index:05d}_{kind}_post.bin'),address=address,
                        pointer_stable=stable,monotonic=observed)
            log.write(json.dumps(entry)+'\n');log.flush()
            if found:
                # Stop this diagnostic on the first stable Pokémon, including non-shiny.
                # No automatic selection/reset follows. Game itself remains running.
                break
            if left_once and index==2:
                helper=Path(__file__).parent/'control.py'
                action=subprocess.run(['/usr/bin/python3',str(helper),'left'],capture_output=True,text=True,timeout=12)
                (out/'input_result.json').write_text(json.dumps({'returncode':action.returncode,'stdout':action.stdout,'stderr':action.stderr},indent=2))
                if action.returncode:
                    raise RuntimeError('LEFT input aborted: '+action.stderr.strip())
                action_sent=True
            if index+1<count:time.sleep(interval)
    return {'samples_file':'encounter_samples.jsonl','left_sent':action_sent,'pokemon_candidates':found,
            'party_address_status':_PROFILE['party']['status'],
            'game_paused':False,'automatic_dialogue_or_reset':False}
