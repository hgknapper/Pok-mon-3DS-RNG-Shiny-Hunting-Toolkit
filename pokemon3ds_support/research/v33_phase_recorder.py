"""Bounded operator-phased read-only Wild Encounter recorder.

Usage: v33_phase_recorder.py PHASE_A_ACTIVE_BATTLE_BASELINE|PHASE_B_POST_BATTLE_OVERWORLD|PHASE_C_NEW_WILD_ENCOUNTER
Each invocation creates a new phase directory and never overwrites an earlier phase.
"""
import argparse, hashlib, json, struct, sys, time, subprocess
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from pokemon3ds_bot import status
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.action_cursor import ActionSelectReader, UNKNOWN as ACTION_UNKNOWN
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.pokemon import decode
from pokemon3ds_support.control import window

ROOT=Path(__file__).resolve().parents[1]; BASE=ROOT/'captures'/'v33'; BASE.mkdir(parents=True,exist_ok=True)
PHASES={'PHASE_A_ACTIVE_BATTLE_BASELINE','PHASE_B_POST_BATTLE_OVERWORLD','PHASE_C_NEW_WILD_ENCOUNTER'}
SIGS={0x00736d44:bytes.fromhex('70402de908d04de2b010d1e10040a0e1'),0x00737784:bytes.fromhex('f8402de90040a0e1d45084e20d0091e8')}
def u32(b,o=0): return struct.unpack_from('<I',b,o)[0]
def save_read(out, rows, name, address, data, started):
    path=out/f'{name}_{address:08x}.bin'; path.write_bytes(data)
    rows.append({'name':name,'address':hex(address),'length':len(data),'file':path.name,
                 'started':started,'ended':time.time(),'sha256':hashlib.sha256(data).hexdigest()})
def sample(g, info, out, index):
    rows=[]; started=time.time(); profile=load_profile(info['profile'])
    fingerprints={}
    for address,expected in SIGS.items():
        got=g.read(address,len(expected)); fingerprints[hex(address)]={'expected':expected.hex(),'actual':got.hex(),'match':got==expected}
        if got!=expected: raise RuntimeError(f'fingerprint mismatch at {address:#x}')
    root_raw=g.read(0x08156410,0x20); root=u32(root_raw); save_read(out,rows,'root_global',0x08156410,root_raw,started)
    app=u32(g.read(root+0x14,4)); app_raw=g.read(app,0x400); save_read(out,rows,'battle_application',app,app_raw,started)
    ui=u32(app_raw,0x190); ui_raw=g.read(ui,0x1000); save_read(out,rows,'ui_owner',ui,ui_raw,started)
    action=u32(ui_raw,0x7c); action88=u32(ui_raw,0x88); action_raw=g.read(action,0x120); save_read(out,rows,'action_select',action,action_raw,started)
    child=u32(action_raw,0x11c); child_raw=g.read(child,0x38); save_read(out,rows,'action_navigation',child,child_raw,started)
    wild_addr=int(profile['optional']['wild']['address']); wild_size=484*5; wild_raw=g.read(wild_addr,wild_size); save_read(out,rows,'wild_resident_five_slots',wild_addr,wild_raw,started)
    slots=[]
    for slot in range(5):
        raw=wild_raw[slot*484:slot*484+232]; decoded=None
        try: decoded=decode(raw,encrypted=True)
        except Exception as exc: decoded={'error':str(exc)}
        slots.append({'slot':slot,'address':hex(wild_addr+slot*484),'raw_sha256':hashlib.sha256(raw).hexdigest(),'decoded':decoded})
    def fp(a): return g.read(a,16)
    cursor=ActionSelectReader(g.read,fp).sample()
    try: active_window=window(all_azahar=True)
    except Exception as exc: active_window={'error':str(exc)}
    screenshot=out/f'{index:03d}_screen.png'
    try: subprocess.run(['spectacle','-b','-n','-o',str(screenshot)],check=True,timeout=10,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    except Exception as exc: screenshot_error=str(exc)
    return {'sample':index,'started':started,'ended':time.time(),'identity':info,'fingerprints':fingerprints,
            'session_root':hex(root),'application':hex(app),'ui_owner':hex(ui),'action_select':hex(action),
            'owner_action_7c':hex(action),'owner_action_88':hex(action88),'navigation_child':hex(child),
            'navigation_index':None if cursor is ACTION_UNKNOWN else cursor.index,
            'navigation_previous':None if cursor is ACTION_UNKNOWN else cursor.previous,
            'cursor_valid':cursor is not ACTION_UNKNOWN,'active_windows':active_window,
            'screenshot':str(screenshot) if screenshot.exists() else None,
            'screenshot_error':locals().get('screenshot_error'),'slots':slots,'reads':rows,
            'lifecycle_candidates':{'battle_state':'UNKNOWN','menu_active':'UNKNOWN','enemy_owner':'UNKNOWN','opposing_count':'UNKNOWN','freshness':'UNKNOWN'},
            'coherent_snapshot':False}
def main():
    p=argparse.ArgumentParser(); p.add_argument('phase',choices=sorted(PHASES)); p.add_argument('--count',type=int,default=3); p.add_argument('--interval',type=float,default=.5); args=p.parse_args()
    phase_dir=BASE/args.phase; phase_dir.mkdir(exist_ok=False)
    info=status();
    with GDB(timeout=3) as g:
        session=g.select(); samples=[]
        for i in range(args.count):
            samples.append(sample(g,info,phase_dir,i))
            if i+1<args.count: time.sleep(args.interval)
    manifest={'phase':args.phase,'created':time.time(),'read_only':True,'gameplay_input_sent':False,'gdb_session':session,'samples':samples,
              'notes':['Reads are bounded per sample and not globally atomic.','Resident five-slot PK6 records are candidates until independent ownership/freshness is established.']}
    (phase_dir/'manifest.json').write_text(json.dumps(manifest,indent=2)); print(json.dumps({'phase':args.phase,'directory':str(phase_dir),'samples':len(samples),'message':'Battle baseline recorded. Awaiting your approval to leave the current encounter manually.' if args.phase.startswith('PHASE_A') else 'Phase recorded.'},indent=2))
if __name__=='__main__': main()
