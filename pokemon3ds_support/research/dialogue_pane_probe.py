"""Bounded supervised wait-mark test using the existing pane tree. ONE optional A."""
import argparse,json,sys,time,subprocess,socket
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from pokemon3ds_support.research.key_wait_trace import pane_sample,ROOT
from pokemon3ds_support.detection import detect
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.x15_state import X15StateReader,FIELD
from pokemon3ds_support.control import KeyboardController,window

class PromptAckGDB(GDB):
    """Avoid Linux delayed TCP ACK between Azahar's RSP ACK and reply packet."""
    def _byte(self,deadline):
        value=super()._byte(deadline)
        if value==b'+' and hasattr(socket,'TCP_QUICKACK'):
            self.s.setsockopt(socket.IPPROTO_TCP,socket.TCP_QUICKACK,1)
        return value

def main():
    p=argparse.ArgumentParser();p.add_argument('label');p.add_argument('--press-a',action='store_true')
    args=p.parse_args();out=ROOT/args.label;out.mkdir()
    report={'utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'samples':[]};controls=None
    try:
        info=detect()
        if info['profile']!='XY_X_1.5':raise ValueError('Wrong profile')
        profile=load_profile(info['profile'])
        with PromptAckGDB() as g:
            g.select();validate_executable(g,profile)
            observer=X15StateReader(g,{},'pane-research',profile)
            def guard():
                r=observer()
                if r.evidence.get('process_type')!=FIELD or r.evidence.get('event_type')!='N5field15EventScriptCallE':
                    raise ValueError('Unexpected active process/event')
                return r.evidence
            report['process']=guard()
            exports=Path('./local_research/Pokemon_X_15_analysis')
            for file,base,regions in [
                ('DllField_X15_loaded_006A9000_007C8000.bin',0x6a9000,[(0x73a840,0x30),(0x73ce70,0x20),(0x6f0360,0x24),(0x6f0a0c,0xe0)]),
                ('Pokemon_X_15_update_ExeFS_code.bin',0x100000,[(0x30e228,0x74),(0x173b74,0x1c),(0x3403fc,0x38),(0x4996e4,0x80)])]:
                b=(exports/file).read_bytes()
                for a,n in regions:
                    if g.read(a,n)!=b[a-base:a-base+n]:raise ValueError('Code mismatch')
            def one(phase):
                t=time.monotonic();a,b=pane_sample(g),pane_sample(g)
                state='UNKNOWN' if a!=b else ('READY_CANDIDATE' if b['bit'] else 'BUSY_CANDIDATE')
                report['samples'].append(dict(time=t,read_seconds=time.monotonic()-t,phase=phase,state=state,**b))
                return state
            def poll(seconds,phase):
                end=time.monotonic()+seconds
                while time.monotonic()<end:
                    t=time.monotonic();one(phase);time.sleep(max(0,.03-(time.monotonic()-t)))
            poll(2,'before')
            if args.press_a:
                if any(s['state']!='READY_CANDIDATE' for s in report['samples']):raise ValueError('Not stably ready; no input')
                controls=KeyboardController();guard();validate_executable(g,profile)
                if one('pre_input')!='READY_CANDIDATE':raise ValueError('Changed before input')
                report['input']=controls.press('A',hold=.1)
                poll(5,'after')
            report['final_process']=guard()
        window(focus=True)
        subprocess.run(['spectacle','-b','-n','-o',str(out/'screen.png')],check=True,timeout=10)
    except BaseException as exc:report['error']=str(exc);raise
    finally:
        if controls:controls.close()
        (out/'report.json').write_text(json.dumps(report,indent=2))
        runs=[]
        for s in report['samples']:
            if not runs or runs[-1]['state']!=s['state']:runs.append({'time':s['time'],'state':s['state'],'flag':s['flag']})
        print(out);print(json.dumps(runs));print('Samples:',len(report['samples']))

if __name__=='__main__':main()
