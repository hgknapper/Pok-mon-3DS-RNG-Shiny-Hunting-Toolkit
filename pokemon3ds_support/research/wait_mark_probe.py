"""Targeted, supervised X 1.5 wait-mark experiment. At most ONE optional A."""
import argparse
import json
import struct
import sys
import time
import subprocess
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.detection import detect
from pokemon3ds_support.x15_state import X15StateReader, FIELD
from pokemon3ds_support.control import KeyboardController, window

ROOT = Path(__file__).resolve().parents[1]/'captures/state_gui_20260921T174359Z'

def sample(g, reads=None):
    def read(a, n):
        b=g.read(a,n)
        if reads is not None:reads[f'{a:08X}:{n}']=b.hex()
        return b
    def ptr(a):
        v = struct.unpack('<I', read(a, 4))[0]
        if v % 4 or not (0x08000000 <= v < 0x10000000 or 0x14000000 <= v < 0x20000000):
            raise ValueError(f'UNKNOWN pointer at {a:#x}: {v:#x}')
        return v
    ctx = ptr(0x5eda08)
    field = ptr(ctx+0x48)
    manager = ptr(field+0x194)
    marker = ptr(manager+0x34)
    a = ptr(marker+4)
    container = ptr(a+4)
    index, lifecycle = struct.unpack('<Ih',read(marker+0x78,6))
    meta = ptr(container+0xbc)
    cache = struct.unpack('<I',read(container+0xc8,4))[0]
    count_ptr = ptr(meta+8)
    count = struct.unpack('<I',read(count_ptr,4))[0]
    if not 0 < count <= 4096 or index >= count:raise ValueError('UNKNOWN child bounds')
    if not cache or cache%4 or not (0x08000000<=cache<0x10000000 or 0x14000000<=cache<0x20000000):
        raise ValueError(f'UNKNOWN cache at {container+0xc8:#x}: {cache:#x}')
    child = ptr(cache+index*4)
    flag = read(child+0xb7,1)[0]
    return dict(context=ctx,field=field,manager=manager,marker=marker,a=a,
                container=container,index=index,marker_lifecycle=lifecycle,meta=meta,
                cache=cache,count_ptr=count_ptr,count=count,child=child,
                flag=flag,bit=flag&1)

def stable(g, reads=None):
    a,b=sample(g,reads),sample(g,reads)
    if a!=b:raise ValueError('UNKNOWN unstable wait-mark sample')
    return b

def main():
    p=argparse.ArgumentParser()
    p.add_argument('label');p.add_argument('--press-a',action='store_true')
    p.add_argument('--seconds',type=float,default=5)
    args=p.parse_args()
    if not 1<=args.seconds<=10:raise ValueError('Bounded 1-10 second capture required')
    out=ROOT/args.label;out.mkdir()
    report={'label':args.label,'wall_time_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'samples':[]}
    controls=None
    try:
        info=detect();report['identity']=info
        if info['profile']!='XY_X_1.5':raise ValueError('Expected X 1.5')
        profile=load_profile(info['profile'])
        with GDB() as g:
            g.select();validate_executable(g,profile)
            observation=X15StateReader(g,{},'wait-mark-research',profile)()
            report['process']=observation.evidence
            if observation.evidence.get('process_type')!=FIELD or observation.evidence.get('event_type')!='N5field15EventScriptCallE':
                raise ValueError('UNKNOWN active field/dialogue event')
            for label,base,file,addr in [
                ('SetKeyWaitMark',0x6a9000,'DllField_X15_loaded_006A9000_007C8000.bin',0x73a840),
                ('VanishKeyWaitMark',0x6a9000,'DllField_X15_loaded_006A9000_007C8000.bin',0x73ce70),
                ('marker_bit_setter',0x100000,'Pokemon_X_15_update_ExeFS_code.bin',0x3403fc)]:
                b=(Path('./local_research/Pokemon_X_15_analysis')/file).read_bytes()[addr-base:addr-base+64]
                if g.read(addr,64)!=b:raise ValueError('Code mismatch '+label)
            def poll(seconds,phase):
                end=time.monotonic()+seconds
                while time.monotonic()<end:
                    start=time.monotonic();value=stable(g,report.setdefault('last_targeted_reads',{}))
                    report['samples'].append(dict(time=start,read_seconds=time.monotonic()-start,phase=phase,**value))
                    time.sleep(max(0,.03-(time.monotonic()-start)))
            poll(2,'before')
            if args.press_a:
                if any(x['bit']!=1 for x in report['samples']):raise ValueError('Wait mark not stably enabled; no input')
                controls=KeyboardController()
                if stable(g)['bit']!=1:raise ValueError('Wait mark changed before input')
                report['input']=controls.press('A',hold=.02)
                poll(args.seconds,'after')
            final=X15StateReader(g,{},'wait-mark-research',profile)()
            report['final_process']=final.evidence
        window(focus=True)
        subprocess.run(['spectacle','-b','-n','-o',str(out/'screen.png')],check=True,timeout=10)
    except BaseException as exc:
        report['error']=str(exc)
        raise
    finally:
        if controls:controls.close()
        (out/'report.json').write_text(json.dumps(report,indent=2))
        print(out,flush=True)
        transitions=[]
        for x in report['samples']:
            if not transitions or transitions[-1][1]!=x['bit']:transitions.append((x['time'],x['bit']))
        print('Transitions:',transitions,flush=True)
        if report['samples']:print('Last:',report['samples'][-1],flush=True)

if __name__=='__main__':main()
