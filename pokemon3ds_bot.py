#!/usr/bin/env python3
"""Universal Pokémon 3DS toolkit — evidence-first read-only diagnostics.
Run --help for commands. RAM/save reads only; explicit controlled input is optional.
"""
from pathlib import Path
import argparse
import datetime
import hashlib
import json
import sys
import time
from pokemon3ds_support.detection import detect_live, trainer_xy
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.profiles import is_xy_starter_profile

BASE = Path(__file__).resolve().parent/'pokemon3ds_support'
ROUTINES = {'mt_generate':0x119C4C, 'tinymt_seed':0x11E52C,
            'generate_seed':0x11E550,'mt_seed':0x11E5C8,'tinymt_prng':0x163CC4}

def status():
    result = detect_live()
    if result['game'] in ('X','Y') and len(result['save_candidates'])==1:
        try:
            result['trainer'] = trainer_xy(result['save_candidates'][0])
        except (OSError,ValueError) as exc:
            result['trainer_error'] = str(exc)
    return result

def disassemble(data,address):
    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_ARM
    except ImportError:
        raise RuntimeError('Run ./install.sh and use ./launch.sh for Capstone disassembly')
    return '\n'.join(f'{i.address:08X}  {i.bytes.hex():8s}  {i.mnemonic:8s} {i.op_str}'
                     for i in Cs(CS_ARCH_ARM,CS_MODE_ARM).disasm(data,address))+'\n'

def capture(args):
    info = status()
    if args.command in ('diagnose','encounter-capture') and info['profile']!='XY_X_1.0':
        raise RuntimeError('RNG routine diagnostics currently require XY_X_1.0')
    if args.command in ('rng-verify','profile-inspect') and info['profile']!='XY_X_1.0' and not is_xy_starter_profile(info['profile']):
        raise RuntimeError('No recognized revision; refusing RNG profile fallback')
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    out = BASE/'captures'/stamp
    out.mkdir(parents=True)
    report = {'started_utc':stamp,'identity':info,'read_only':True,
              'coherent_snapshot':False,'reads':[]}
    report['input_requested'] = bool(getattr(args,'left_once',False))
    report['read_only'] = not report['input_requested']
    report['guest_memory_read_only'] = True
    report['save_rom_read_only'] = True
    try:
        with GDB(port=args.port) as g:
            report['gdb'] = g.select()
            if args.command == 'profile-inspect':
                from pokemon3ds_support.profile_reader import inspect_profile
                if 'trainer' not in info:
                    raise RuntimeError('A uniquely identified trainer save is required')
                report['profile_inspection']=inspect_profile(g,info,info['trainer'],out)
                return report
            if args.command == 'encounter-capture':
                from pokemon3ds_support.encounter import capture_event
                if 'trainer' not in info:
                    raise RuntimeError('A uniquely identified trainer save is required')
                report['encounter'] = capture_event(g,out,info['trainer'],args.count,args.interval,args.left_once)
                return report
            if args.command == 'rng-verify':
                from pokemon3ds_support.verification import verify_live
                from pokemon3ds_support.profiles import load_profile
                report['rng'] = verify_live(g,out,args.count,args.interval,args.limit,load_profile(info['profile']))
                return report
            if args.command=='diagnose':
                regions = [(n,a,0x180) for n,a in ROUTINES.items()]
            else:
                regions = [('requested',args.address,args.size)]
            with (out/'samples.jsonl').open('w') as log:
                for sample in range(args.count):
                    for name,addr,size in regions:
                        start = time.monotonic()
                        data = g.read(addr,size)
                        filename = f'{sample:05d}_{name}_{addr:08X}.bin'
                        (out/filename).write_bytes(data)
                        entry = {'sample':sample,'address':addr,'size':size,'file':filename,
                                 'monotonic':start,'duration':time.monotonic()-start,
                                 'sha256':hashlib.sha256(data).hexdigest()}
                        report['reads'].append(entry)
                        log.write(json.dumps(entry)+'\n'); log.flush()
                        if args.command=='diagnose' and sample==0:
                            (out/(filename+'.arm.txt')).write_text(disassemble(data,addr))
                    if sample+1<args.count:
                        time.sleep(args.interval)
    except Exception as exc:
        report['error'] = str(exc)
        raise
    finally:
        (out/'manifest.json').write_text(json.dumps(report,indent=2)+'\n')
        print(f'Capture: {out}',flush=True)
    return report

def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command')
    sub.add_parser('state-inspect',help='Read-only verified PK6 state and explicitly provisional navigation evidence')
    sub.add_parser('status',help='Detect last logged game, installed update, and trainer save')
    gui=sub.add_parser('gui',help='Starter Shiny controls and revision-aware live RAM dashboard')
    gui.add_argument('--smoke-test',action='store_true',help='Open, read live data for six seconds, report, then close')
    gui.add_argument('--start-oras',action='store_true',help='Invoke the existing Alpha Sapphire Wild Hunt START callback after launch')
    replay = sub.add_parser('rng-replay', help='Verify transitions in an existing state capture')
    replay.add_argument('folder',type=Path)
    replay.add_argument('--kind',choices=('mt','tiny'),default='mt')
    replay.add_argument('--limit',type=int,default=10000)
    prediction=sub.add_parser('rng-predict',help='Read-only X 1.5 MT snapshot and bounded nearest-shiny search')
    prediction.add_argument('--max-advance',type=int,default=100000)
    prediction.add_argument('--starter',choices=('Chespin','Fennekin','Froakie'),default='Froakie')
    for cmd in ('diagnose','capture','rng-verify','encounter-capture','profile-inspect'):
        q = sub.add_parser(cmd,help='Read-only executable capture' if cmd=='diagnose' else 'Bounded timed memory capture')
        q.add_argument('--port',type=int,default=24689)
        q.add_argument('--count',type=int,default=1)
        q.add_argument('--interval',type=float,default=.25)
        if cmd=='rng-verify':
            q.add_argument('--limit',type=int,default=10000)
        if cmd=='encounter-capture':
            q.add_argument('--left-once',action='store_true',help='After 3 baseline samples, focus X and pulse LEFT once')
        if cmd=='capture':
            q.add_argument('--address',type=lambda x:int(x,0),required=True)
            q.add_argument('--size',type=lambda x:int(x,0),default=256)
    args = p.parse_args()
    if hasattr(args,'limit') and not 1<=args.limit<=1000000:
        p.error('limit must be 1..1000000')
    try:
        if args.command in (None,'status'):
            print(json.dumps(status(),indent=2))
        elif args.command=='state-inspect':
            from pokemon3ds_support.state_observer import XYRamReader,inspect_xy_candidates
            from pokemon3ds_support.verification import validate_executable
            from dataclasses import asdict
            import uuid
            info=status()
            if (info['profile']!='XY_X_1.0' and not is_xy_starter_profile(info['profile'])) or 'trainer' not in info:
                raise RuntimeError('Expected a verified X revision with one trainer save')
            from pokemon3ds_support.profiles import load_profile
            profile=load_profile(info['profile'])
            with GDB() as g:
                g.select();validate_executable(g,profile)
                if is_xy_starter_profile(profile['id']):
                    from pokemon3ds_support.x15_state import X15StateReader
                    result=X15StateReader(g,info['trainer'],str(uuid.uuid4()),profile)()
                    candidates=result.evidence
                else:
                    result=XYRamReader(g,info['trainer'],str(uuid.uuid4()))()
                    candidates=inspect_xy_candidates(g)
                print(json.dumps({'observation':asdict(result),'candidates':candidates,
                                  'automatic_input_enabled':False},indent=2))
        elif args.command=='gui':
            from pokemon3ds_support.gui import launch
            launch(status,args.smoke_test,auto_start_oras=getattr(args,'start_oras',False))
        elif args.command=='rng-replay':
            from pokemon3ds_support.verification import replay
            print(json.dumps(replay(args.folder,args.kind,args.limit),indent=2))
        elif args.command=='rng-predict':
            from pokemon3ds_support.rng_prediction import read_only_prediction
            print(json.dumps(read_only_prediction(args.max_advance,args.starter),indent=2))
        else:
            if not 1<=args.count<=10000 or not 0<=args.interval<=60:
                p.error('count must be 1..10000; interval 0..60 seconds')
            if getattr(args,'left_once',False) and args.count<4:
                p.error('--left-once requires at least 4 samples')
            print(json.dumps(capture(args),indent=2))
    except (OSError,ValueError,RuntimeError) as exc:
        print(f'Error: {exc}',file=sys.stderr)
        return 1
    return 0

if __name__=='__main__':
    raise SystemExit(main())
