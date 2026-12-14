"""Read-only targeted key-wait tracing. No input dependency or guest calls."""
import json,struct,sys,time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.detection import detect
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.verification import validate_executable
from pokemon3ds_support.x15_state import X15StateReader,FIELD

ROOT=Path(__file__).resolve().parents[1]/'captures/state_gui_20260921T174359Z'

def pane_sample(g):
    """Reproduce existing Pane::FindPaneByName; no lazy allocation or guest call."""
    def u(a):return struct.unpack('<I',g.read(a,4))[0]
    def valid(v):return v%4==0 and (0x8000000<=v<0x10000000 or 0x14000000<=v<0x20000000)
    def ptr(a):
        v=u(a)
        if not valid(v):raise ValueError(f'Invalid pointer {a:x} -> {v:x}')
        return v
    context=ptr(0x5eda08);field=ptr(context+0x48);manager=ptr(field+0x194)
    marker=ptr(manager+0x34);a=ptr(marker+4);container=ptr(a+4)
    index,lifecycle=struct.unpack('<Ih',g.read(marker+0x78,6))
    meta=ptr(container+0xbc);names=ptr(meta+8);count=u(names)
    if not 0<count<=4096 or index>=count:raise ValueError('Name bounds')
    name=g.read(names+4+index*32,16).split(b'\0')[0]
    resource=ptr(container+0x10);root=ptr(resource+0x10)
    seen=set();methods={};path=[]
    def find(node,route):
        if node in seen or len(seen)>=256:raise ValueError('Pane cycle/limit')
        seen.add(node)
        vt=u(node)
        if not 0x500000<=vt<0x800000:raise ValueError('Invalid pane vtable')
        if vt not in methods:methods[vt]=u(vt+0x2c)
        if methods[vt]!=0x30e228:raise ValueError('Unknown pane lookup method')
        identity=g.read(node+0xb7,17)
        if identity[1:].split(b'\0')[0]==name:return node,identity[0],route
        head=node+0x14;link=u(head);siblings=set();via=head
        while link!=head:
            if not valid(link) or link in siblings or len(siblings)>=256:raise ValueError('Invalid/cyclic pane link')
            siblings.add(link)
            hit=find(link-4,route+[(via,link)])
            if hit:return hit
            via=link;link=u(link)
        return None
    found=find(root,[])
    if found is None:raise ValueError('Named pane absent')
    child,flag,path=found
    return dict(context=context,field=field,manager=manager,marker=marker,
                marker_type=u(marker),marker_lifecycle=lifecycle,a=a,container=container,
                index=index,meta=meta,names=names,count=count,name=name.decode('ascii'),
                cache=u(container+0xc8),resource=resource,root=root,child=child,
                flag=flag,bit=flag&1,path=path,methods=methods)

def main():
    out=ROOT/sys.argv[1];out.mkdir()
    report={'time':time.time(),'reads':{}}
    try:
        info=detect()
        if info['profile']!='XY_X_1.5':raise ValueError('Wrong revision')
        profile=load_profile(info['profile'])
        with GDB() as g:
            g.select();validate_executable(g,profile)
            if '--observer-only' in sys.argv:
                from dataclasses import asdict
                reader=X15StateReader(g,{},'key-wait-integrated',profile)
                report['observations']=[asdict(reader()) for _ in range(3)]
                if any(o['state']!='DIALOGUE_READY' for o in report['observations']):
                    raise ValueError('Integrated observer no longer sees settled READY')
                return
            ob=X15StateReader(g,{},'key-wait-trace',profile)()
            report['process']=ob.evidence
            if ob.evidence.get('process_type')!=FIELD:raise ValueError('Not Fieldmap')
            def read(a,n):
                b=g.read(a,n);report['reads'][f'{a:08x}:{n}']=b.hex();return b
            def u(a):return struct.unpack('<I',read(a,4))[0]
            def ptr(a):
                v=u(a)
                if v%4 or not (0x8000000<=v<0x10000000 or 0x14000000<=v<0x20000000):raise ValueError(f'Invalid pointer at {a:x}: {v:x}')
                return v
            exports=Path('./local_research/Pokemon_X_15_analysis')
            for file,base,regions in [
                ('DllField_X15_loaded_006A9000_007C8000.bin',0x6a9000,[(0x70189c,0x78),(0x7076dc,0xc0),(0x70798c,0x30),(0x707a2c,0x30)]),
                ('Pokemon_X_15_update_ExeFS_code.bin',0x100000,[(0x3dbe1c,0x4c),(0x4d06fc,0x4c)])]:
                data=(exports/file).read_bytes()
                for a,n in regions:
                    if read(a,n)!=data[a-base:a-base+n]:raise ValueError(f'Code mismatch {a:x}')
            context=ptr(0x5eda08);script=ptr(context+0x54)
            singleton=ptr(0x5b1748)
            report.update(context=context,script=script,singleton=singleton)
            if singleton!=script:raise ValueError('Different script roots')
            read(script,0x60)
            task=ptr(script+0x34);read(task,0xb0)
            tasks=ptr(script+0x28);read(tasks,0x20)
            for i in range(5):
                child=ptr(tasks+i*4);read(child,0xb0)
            inp=ptr(0x5ef084);read(inp,0x40)
            for off in [0xc,0x18,0x24,0x30]:read(ptr(inp+off),0x50)
            field=ptr(context+0x48);manager=ptr(field+0x194);marker=ptr(manager+0x34)
            a=ptr(marker+4);container=ptr(a+4)
            resource=ptr(container+0x10);obj=ptr(resource+0x10)
            vt=u(obj);method=u(vt+0x2c)
            report['cache_miss_object']={'container':container,'resource':resource,'object':obj,'vtable':vt,'method':method}
            read(obj,0x40)
            if not 0x100000<=method<0x800000:raise ValueError('Invalid method')
            read(method,0x180)
            if method!=0x30e228:raise ValueError('Unexpected pane lookup implementation')
            index=u(marker+0x78);meta=ptr(container+0xbc);names=ptr(meta+8);count=u(names)
            if not 0<count<=4096 or index>=count:raise ValueError('Name index out of bounds')
            target=read(names+4+index*32,16).split(b'\0')[0]
            report['pane_lookup']={'index':index,'count':count,'name':target.decode('ascii'),'visited':[]}
            seen=set()
            def find(node,path):
                if node in seen or len(seen)>=256:raise ValueError('Pane cycle/excessive tree')
                seen.add(node)
                data=read(node,0xc8);v=struct.unpack_from('<I',data)[0]
                if not 0x500000<=v<0x800000 or u(v+0x2c)!=method:raise ValueError('Unknown pane method')
                name=data[0xb8:0xc8].split(b'\0')[0]
                report['pane_lookup']['visited'].append({'node':node,'name':name.decode('ascii',errors='replace')})
                if name==target:return {'child':node,'flag':data[0xb7],'bit':data[0xb7]&1,'path':path}
                head=node+0x14;link=u(head);siblings=set()
                while link!=head:
                    if link in siblings or len(siblings)>=256:raise ValueError('Pane sibling cycle')
                    if link%4 or not 0x8000000<=link<0x20000000:raise ValueError('Invalid pane link')
                    siblings.add(link)
                    found=find(link-4,path+[{'parent':node,'link':link}])
                    if found:return found
                    link=u(link)
                return None
            report['pane_lookup']['result']=find(obj,[])
    except BaseException as exc:
        report['error']=str(exc);raise
    finally:
        (out/'report.json').write_text(json.dumps(report,indent=2))
        print(out)

if __name__=='__main__':main()
