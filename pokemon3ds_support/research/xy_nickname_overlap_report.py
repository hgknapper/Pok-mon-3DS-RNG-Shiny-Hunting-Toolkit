"""Offline validation of duplicate-address reads in recursive captures."""
from __future__ import annotations
import argparse, hashlib, json, re
from pathlib import Path

ADDRESS_RE = re.compile(r'_([0-9A-Fa-f]{8})_[0-9A-Fa-f]+\.bin$')

def analyze(session: str | Path) -> dict:
    root=Path(session); stages={}; result={'session':str(root),'stages':{},'actual_depth':{},'overlaps':[]}
    for d in sorted(root.iterdir()):
        if not d.is_dir(): continue
        c=json.loads((d/'capture.json').read_text()); stage=c.get('stage',d.name); stages[stage]=d
        depths={}
        for n in c.get('recursive_nodes',[]): depths[str(n.get('depth'))]=depths.get(str(n.get('depth')),0)+1
        result['actual_depth'][stage]={'counts':depths,'node_limit_reached':len(c.get('recursive_nodes',[]))>=c.get('limits',{}).get('max_nodes',0)}
    result['stages']={k:v.name for k,v in stages.items()}
    for stage,d in stages.items():
        by={}
        for f in d.glob('*.bin'):
            m=ADDRESS_RE.search(f.name)
            if m: by.setdefault(int(m.group(1),16),[]).append(f)
        for address,files in by.items():
            if len(files)<2: continue
            raws=[f.read_bytes() for f in files]
            common=min(map(len,raws))
            changed=[i for i in range(common) if any(r[i]!=raws[0][i] for r in raws[1:])]
            row={'stage':stage,'address':hex(address),'reads':[{'file':f.name,'size':len(r),'sha256':hashlib.sha256(r).hexdigest()} for f,r in zip(files,raws)],'common_prefix_size':common,'changed_offsets':[hex(i) for i in changed[:256]],'unstable':bool(changed)}
            if changed or len({len(r) for r in raws})>1:
                result['overlaps'].append(row)
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('session');p.add_argument('--output');a=p.parse_args(); r=analyze(a.session); text=json.dumps(r,indent=2)+'\n'; print(text); Path(a.output).write_text(text) if a.output else None
