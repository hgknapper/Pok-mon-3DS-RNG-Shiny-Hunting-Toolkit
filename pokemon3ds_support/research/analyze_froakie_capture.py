"""Offline Froakie evidence analysis. No emulator or save writes.
Usage: python analyze_froakie_capture.py CAPTURE [CAPTURE ...]
Outputs JSON; only searches outputs between fully matched observed MT states.
"""
import hashlib
import json
from pathlib import Path
import struct
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from pokemon3ds_support.rng import MT19937,distance
from pokemon3ds_support.pokemon import decode,decrypt,NATURES


def analyze(folders):
    snapshots=[];pokemon=[]
    for folder in map(Path,folders):
        manifest=json.loads((folder/'manifest.json').read_text())
        trainer=manifest['identity']['trainer']
        for line in (folder/'encounter_samples.jsonl').read_text().splitlines():
            row=json.loads(line);state=row['rng']['mt'];data=(folder/state['file']).read_bytes()
            if hashlib.sha256(data).hexdigest()!=state['sha256']:raise ValueError('MT capture hash mismatch')
            if not state['pointer_stable']:raise ValueError('Unstable pointer; cannot assert a continuous stream')
            snapshots.append((row['monotonic'],data,str(folder/state['file'])))
            for kind,state in row.get('post_generation_rng',{}).items():
                if kind!='mt':continue
                post=(folder/state['file']).read_bytes()
                if hashlib.sha256(post).hexdigest()!=state['sha256'] or not state['pointer_stable']:
                    raise ValueError('Invalid post-generation MT capture')
                snapshots.append((state['monotonic'],post,str(folder/state['file'])))
            party=(folder/row['party_capture']['file']).read_bytes()
            if hashlib.sha256(party).hexdigest()!=row['party_capture']['sha256']:raise ValueError('Party hash mismatch')
            confirmation=None
            if 'party_confirmation' in row:
                meta=row['party_confirmation'];confirmation=(folder/meta['file']).read_bytes()
                if len(confirmation)!=6*484 or hashlib.sha256(confirmation).hexdigest()!=meta['sha256']:
                    raise ValueError('Invalid confirmation capture')
            for slot in range(6):
                block=party[slot*484:slot*484+232]
                if confirmation is not None and block!=confirmation[slot*484:slot*484+232]:continue
                try:p=decode(block,trainer=trainer)
                except ValueError:continue
                if p['species']!=656 or not p['player_ids_match']:continue
                raw=decrypt(block)
                p.update(sanity=struct.unpack_from('<H',raw,4)[0],checksum=struct.unpack_from('<H',raw,6)[0],
                         calculated_checksum=sum(struct.unpack('<112H',raw[8:]))&65535,
                         slot=slot+1,source=str(folder/row['party_capture']['file']),
                         ot_name=raw[0xb0:0xca].decode('utf-16le').split('\0')[0])
                if not any((old['ec'],old['pid'])==(p['ec'],p['pid']) for old in pokemon):pokemon.append(p)
    snapshots.sort()
    if not snapshots:raise ValueError('No MT snapshots')
    total=0
    for (_,a,_),(_,b,_) in zip(snapshots,snapshots[1:]):
        n=distance(a,b,MT19937,100000)
        if n is None:raise ValueError('MT stream is discontinuous; no alignment claim possible')
        total+=n
    rng=MT19937.from_bytes(snapshots[0][1]);outputs=[rng.next() for _ in range(total)]
    for p in pokemon:
        hits=[]
        for i in range(max(0,len(outputs)-1)):
            if outputs[i:i+2]!=[p['ec'],p['pid']]:continue
            hit={'ec_output_index_zero_based':i,'pid_output_index_zero_based':i+1,'adjacent_ec_pid_match':True}
            if i+11<=len(outputs):
                ivs=[n>>27 for n in outputs[i+2:i+8]]
                nature=NATURES[(outputs[i+9]*25)>>32]
                hit.update(predicted_ivs=ivs,iv_output_order=['HP','Attack','Defense','SpAttack','SpDefense','Speed'],
                           ivs_match=ivs==[p['ivs'][name] for name in ('HP','Attack','Defense','SpAttack','SpDefense','Speed')],predicted_nature=nature,
                           nature_match=nature==p['nature'],assumption='Stationary6 random ability consumes output EC+8; nature EC+9')
            hits.append(hit)
        p['rng_matches']=hits
    return {'observed_mt_advances':total,'initial_state':snapshots[0][2],
            'final_state':snapshots[-1][2],'froakie':pokemon,
            'status':'no generated Froakie in captures' if not pokemon else 'inspect matches; repeat independently before asserting reproducibility'}

if __name__=='__main__':print(json.dumps(analyze(sys.argv[1:]),indent=2))
