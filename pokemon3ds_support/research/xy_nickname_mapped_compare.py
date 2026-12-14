"""Operator-labelled, chunked read-only mutable-memory comparison.

Ranges are explicit rather than guessed. A range is considered covered only
when every requested chunk reads successfully; failures are retained in the
stage manifest. The same range list must be reused for YES_A/NO_B/YES_C.
"""
from __future__ import annotations
import argparse, hashlib, json, time
from pathlib import Path
from pokemon3ds_support.detection import detect_live
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.wild_gdb_lock import WildGDBReadLock

CHUNK=0x1000
DEFAULT_MAX_ADDRESS=0x0A000000
DEFAULT_MAX_TOTAL=0x02000000
def parse_ranges(values, max_address=DEFAULT_MAX_ADDRESS, max_total=DEFAULT_MAX_TOTAL):
    out=[]
    for value in values:
        try:
            base,size=(int(x,0) for x in value.split(':',1))
        except Exception as exc: raise ValueError(f'invalid range {value!r}') from exc
        if base%CHUNK or size<=0 or size>max_total or base<0x08000000 or base+size>max_address:
            raise ValueError(f'unsafe or unaligned range {value!r}')
        out.append((base,size))
    if not out: raise ValueError('at least one explicit range is required')
    if sum(size for _,size in out)>max_total: raise ValueError('requested ranges exceed per-stage memory budget')
    return out

def estimate_ranges(ranges, chunk=CHUNK, read_latency=0.05, stages=3):
    chunks=sum((size+chunk-1)//chunk for _,size in ranges); total=sum(size for _,size in ranges)
    return {'ranges':len(ranges),'bytes_per_stage':total,'chunks_per_stage':chunks,
            'bytes_all_stages':total*stages,'chunks_all_stages':chunks*stages,
            'estimated_seconds_all_stages':round(chunks*stages*read_latency,2),'chunk_size':chunk}

def capture(session, stage, ranges):
    if stage not in {'YES_A','NO_B','YES_C'}: raise ValueError('invalid stage')
    ident=detect_live()
    if ident.get('profile')!='XY_Y_1.5': raise RuntimeError('Y 1.5 required')
    profile=load_profile(ident['profile']); root=Path(session); root.mkdir(parents=True,exist_ok=True)
    manifest_path=root/'session_manifest.json'; requested=[{'base':hex(a),'size':s} for a,s in ranges]
    if manifest_path.exists() and json.loads(manifest_path.read_text()).get('requested_ranges') not in (None,requested):
        raise RuntimeError('range list differs from existing session; use a new session')
    folder=root/f"{time.strftime('%Y%m%dT%H%M%S')}_{stage}"; folder.mkdir()
    files=[]; failures=[]; covered=[]
    with WildGDBReadLock(timeout=5),GDB(timeout=3) as g:
        selection=g.select(); validate_executable(g,profile)
        for base,size in ranges:
            ok=True
            for off in range(0,size,CHUNK):
                n=min(CHUNK,size-off); addr=base+off
                try:
                    raw=g.read(addr,n); fn=f'chunk_{addr:08X}_{n:X}.bin'; (folder/fn).write_bytes(raw)
                    files.append({'address':hex(addr),'size':n,'file':fn,'sha256':hashlib.sha256(raw).hexdigest()})
                except Exception as exc:
                    ok=False; failures.append({'address':hex(addr),'size':n,'error':str(exc)})
            if ok: covered.append({'base':hex(base),'size':size})
    report={'stage':stage,'captured_at':time.time(),'identity':{k:ident.get(k) for k in ('game','version','profile','title_id')},'gdb':selection,'requested_ranges':requested,'coverage_ceiling':hex(DEFAULT_MAX_ADDRESS),'budget_bytes':DEFAULT_MAX_TOTAL,'covered_ranges':covered,'files':files,'read_failures':failures,'chunk_size':CHUNK,'read_only':True,'gameplay_input_sent':False}
    manifest_path.write_text(json.dumps({'version':1,'requested_ranges':requested},indent=2)+'\n')
    (folder/'capture.json').write_text(json.dumps(report,indent=2)+'\n'); return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--session');p.add_argument('--stage',choices=('YES_A','NO_B','YES_C'));p.add_argument('--range',dest='ranges',action='append',required=True);p.add_argument('--dry-run',action='store_true');a=p.parse_args(); ranges=parse_ranges(a.ranges)
    if a.dry_run: print(json.dumps(estimate_ranges(ranges),indent=2))
    else:
        if not a.session or not a.stage: p.error('--session and --stage are required unless --dry-run is used')
        report = capture(a.session,a.stage,ranges)
        # Keep the CLI output compact; the complete manifest is written to
        # capture.json.  Printing thousands of failure records can exhaust a
        # pipe before the caller sees the result.
        print(json.dumps({k: report.get(k) for k in (
            'stage', 'captured_at', 'requested_ranges', 'chunk_size',
            'files', 'read_failures', 'covered_ranges')
            if k not in {'files', 'read_failures'}}, indent=2))
        print(json.dumps({'successful_chunks': len(report['files']),
                          'failed_chunks': len(report['read_failures']),
                          'successful_bytes': sum(x['size'] for x in report['files'])}))
