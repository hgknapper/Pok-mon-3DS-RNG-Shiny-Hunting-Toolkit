"""Scoped X 1.5 state observation; no input or retry policy.

Pointer/type predicates were researched in state_gui_20260921T174359Z.
Unclassified processes and transitions remain UNKNOWN. Callers must validate
live executable fingerprints before constructing the reader.
"""
import struct
import hashlib
from .state_observer import Observation
from .verification import validate_executable
from .profiles import is_xy_starter_profile

TITLE='N5title9TitleProcE'
CONTINUE='N3app10title_menu4ProcE'
FIELD='N5field12FieldmapProcE'

class X15StateReader:
    def __init__(self,g,trainer,session,profile):
        if not is_xy_starter_profile(profile['id']):raise ValueError('Expected supported XY 1.5 starter profile')
        self.g,self.trainer,self.session,self.profile=g,trainer,session,profile
    def u32(self,a):return struct.unpack('<I',self.g.read(a,4))[0]
    def generated_starter(self, cores=None, species=656):
        """Explicit read-only post-confirmation observation, not an input permission.

        Does not override dialogue/process observation or infer when an existing
        party member was generated. The one-shot controller requires empty baseline.
        """
        from .encounter import generated_starter_core
        try:
            validate_executable(self.g,self.profile)
            address=self.profile['party']['address']
            first,second=cores if cores is not None else (self.g.read(address,232),self.g.read(address,232))
            pokemon=generated_starter_core(first,second,self.trainer,species)
            return Observation('STARTER_GENERATED',self.session,{'address':address,'pokemon':pokemon})
        except (ValueError,struct.error,UnicodeError) as exc:
            return Observation('UNKNOWN',self.session,{'reason':str(exc)})
    @staticmethod
    def pointer(a):return 0x08000000<=a<0x0a000000 and a%4==0
    def type_name(self,a):
        vt=self.u32(a)
        if not 0x500000<=vt<0x800000:return None
        ti=self.u32(vt-4)
        if not 0x500000<=ti<0x800000:return None
        name=self.u32(ti+4)
        if not 0x500000<=name<0x800000:return None
        raw=self.g.read(name,96)
        if b'\0' not in raw:return None
        try:return raw.split(b'\0')[0].decode('ascii')
        except UnicodeDecodeError:return None
    def dialogue_pane(self,context,field):
        """Read existing MsgCursor pane through FindPaneByName's cache-miss path.

        No guest calls, cache creation, or dependency on container+0xC8.
        Validated on two ordinary Aquacorde dialogue transitions, not menus.
        The complete result participates in snapshot double-read equality.
        """
        spec=self.profile['dialogue']['wait_mark']
        validate_executable(self.g,self.profile)
        validate_executable(self.g,spec)
        def valid(v):
            return v%4==0 and (0x08000000<=v<0x10000000 or 0x14000000<=v<0x20000000)
        def ptr(address):
            value=self.u32(address)
            if not valid(value):raise ValueError(f'Invalid dialogue pointer at {address:#x}')
            return value
        manager=ptr(field+0x194);marker=ptr(manager+0x34)
        marker_type=self.u32(marker)
        index,lifecycle=struct.unpack('<Ih',self.g.read(marker+0x78,6))
        if marker_type!=spec['marker_vtable'] or lifecycle!=2:
            raise ValueError('Unexpected MsgCursor type/lifecycle')
        a=ptr(marker+4);container=ptr(a+4);meta=ptr(container+0xbc)
        names=ptr(meta+8);count=self.u32(names)
        if not 0<count<=4096 or index>=count:raise ValueError('Invalid dialogue name bounds')
        name=self.g.read(names+4+index*32,16).split(b'\0')[0]
        if name!=spec['pane_name'].encode('ascii'):raise ValueError('Unvalidated dialogue pane name')
        resource=ptr(container+0x10);root=ptr(resource+0x10)
        seen=set();visited=[]
        def find(node,depth=0):
            if not valid(node) or node in seen or len(seen)>=256 or depth>=32:
                raise ValueError('Invalid/cyclic/excessive dialogue pane tree')
            seen.add(node)
            vt=self.u32(node)
            if vt!=spec['pane_vtable'] or self.u32(vt+0x2c)!=spec['find_method']:
                raise ValueError('Unexpected concrete pane lookup method/type')
            identity=self.g.read(node+0xb7,17)
            visited.append((node,vt,identity[1:].hex()))
            if identity[1:].split(b'\0')[0]==name:return node,identity[0]
            head=node+0x14;link=self.u32(head);siblings=set()
            while link!=head:
                if not valid(link) or link in siblings or len(siblings)>=256:
                    raise ValueError('Invalid/cyclic dialogue child list')
                siblings.add(link)
                found=find(link-4,depth+1)
                if found:return found
                link=self.u32(link)
            return None
        found=find(root)
        if found is None:raise ValueError('Dialogue pane absent')
        child,flag=found
        return dict(context=context,field=field,message_manager=manager,marker=marker,
                    marker_type=marker_type,marker_lifecycle=lifecycle,a=a,container=container,
                    index=index,meta=meta,names=names,count=count,name=name.decode('ascii'),
                    resource=resource,root=root,child=child,flag=flag,bit=flag&1,visited=visited)
    def starter_selector(self,process):
        """Scoped Poke3Select observation; never sends inputs or generates Pokémon.

        Module-local types/offsets are verified for the recorded X 1.5 image.
        Heap objects are always reached through the active process. A different
        relocated image is UNKNOWN until independently validated.
        """
        spec=self.profile['starter_selector']
        validate_executable(self.g,self.profile)
        module=self.u32(process+0x10)
        if module!=spec['module_base']:raise ValueError('Unknown starter module load base')
        if (spec.get('enforce_module_sha256',True) and
                hashlib.sha256(self.g.read(module,spec['module_size'])).hexdigest()!=spec['module_sha256']):
            raise ValueError('Starter module fingerprint mismatch')
        def ptr(address):
            value=self.u32(address)
            if not self.pointer(value):raise ValueError('Invalid starter object pointer')
            return value
        def byte(address):return self.g.read(address,1)[0]
        view=ptr(process+0x3c);lower=ptr(view+0x80);upper=ptr(view+0x7c);data=ptr(process+0x40)
        for obj,key in [(process,'process'),(view,'view'),(lower,'lower'),(upper,'upper'),(data,'data')]:
            if self.u32(obj)!=spec[key+'_vtable']:raise ValueError('Unexpected starter object type')
        if byte(data+4)!=0 or ptr(lower+0x80)!=data or ptr(upper+0x7c)!=data:
            raise ValueError('Unexpected starter data mode/ownership')
        index=self.u32(lower+spec['index_offset']);upper_index=self.u32(upper+0xec)
        phase=byte(lower+spec['phase_offset']);enabled=byte(lower+spec['input_enabled_offset'])
        proc_phase=self.u32(process+4);complete=byte(process+0x48)
        if index>3 or upper_index>3 or phase not in range(1,8) or enabled not in (0,1):
            raise ValueError('Unknown starter selection/state')
        # Initial lower index3 means NONE; upper display index is still zero.
        if (index<3 and index!=upper_index) or (index==3 and upper_index!=0) or proc_phase!=6 or complete!=0:
            raise ValueError('Contradictory or unfinished starter process')
        models=[ptr(upper+0x84+i*4) for i in range(3)]
        if len(set(models))!=3:raise ValueError('Aliased starter models')
        species=[];motion=[]
        for model in models:
            if self.u32(model)!=spec['model_vtable']:raise ValueError('Unexpected Pokémon model type')
            species.append(struct.unpack('<H',self.g.read(model+0xc,2))[0])
            motion.append(byte(model+0x7c))
        if species!=spec['species'] or any(v not in (0,1,2) for v in motion):
            raise ValueError('Unknown starter models/species/motion')
        upper_camera=ptr(upper+0xa0);lower_camera=ptr(lower+0xa8)
        camera_active=[byte(upper_camera+0x20),byte(lower_camera+0x20)]
        if any(v not in (0,1) for v in camera_active):raise ValueError('Unknown camera state')
        wrapper=ptr(lower+0xb8);active=byte(wrapper+8)
        if active not in (0,1):raise ValueError('Unknown confirmation lifecycle')
        settled=not any(motion+camera_active)
        result=dict(state='STARTER_SELECT_BUSY',module=module,process=process,view=view,lower=lower,
                    upper=upper,data=data,index=index,upper_index=upper_index,phase=phase,input_enabled=enabled,
                    proc_phase=proc_phase,complete=complete,models=models,species=species,model_motion=motion,
                    upper_camera=upper_camera,lower_camera=lower_camera,camera_active=camera_active,
                    wrapper=wrapper,confirmation_active=active,selected_starter=None if index==3 else spec['names'][index],
                    selected_species=None if index==3 else species[index])
        if phase==2:
            if enabled!=1 or active:raise ValueError('Contradictory selector input state')
            if settled:result['state']='STARTER_SELECT_READY'
        elif phase==6:
            if enabled!=0 or active!=1 or index==3:raise ValueError('Contradictory confirmation state')
            menu=ptr(wrapper+4);controller=ptr(menu+0x1c);cursor_obj=ptr(controller+0xc)
            if ptr(wrapper)!=cursor_obj or ptr(menu+0x14)!=cursor_obj:
                raise ValueError('Confirmation object ownership mismatch')
            if [self.u32(a) for a in [menu,controller,cursor_obj]]!=spec['confirmation_types']:
                raise ValueError('Unexpected confirmation types')
            dimensions=[self.u32(cursor_obj+0x14),self.u32(cursor_obj+0x18)]
            count=self.u32(cursor_obj+0x24);cursor=self.u32(cursor_obj+0x2c)
            if dimensions!=[2,1] or count!=2 or cursor>=2:raise ValueError('Invalid confirmation bounds')
            options=ptr(cursor_obj+0x20)
            values=[self.u32(options+i*28+8) for i in range(2)]
            available=[byte(options+i*28+0x10) for i in range(2)]
            if values!=[0,1] or available!=[1,1]:raise ValueError('Unknown confirmation option semantics')
            menu_phase=byte(menu+0x11);cursor_phase=self.u32(cursor_obj+4);accepted=byte(cursor_obj+0x30)
            if menu_phase not in (0,1,2,3) or cursor_phase!=1 or accepted not in (0,1):
                raise ValueError('Unknown confirmation input state')
            result['confirmation']=dict(menu=menu,controller=controller,cursor_obj=cursor_obj,
                dimensions=dimensions,count=count,cursor=cursor,options=options,values=values,
                menu_phase=menu_phase,cursor_phase=cursor_phase,accepted=accepted)
            if menu_phase==1 and accepted==0 and settled:
                result['state']='CONFIRM_MENU_YES' if cursor==0 else 'CONFIRM_MENU_NO'
        return result
    def snapshot(self):
        out={'state':'UNKNOWN'}
        context=self.u32(0x005eda08)
        if not self.pointer(context):return out
        manager=self.u32(context+0x14)
        if not self.pointer(manager) or self.type_name(manager)!='N10gamesystem15GameProcManagerE':return out
        handle=self.u32(manager+0x10)
        if not self.pointer(handle):return out
        lifecycle=self.g.read(handle,1)[0];proc=self.u32(handle+0xc)
        out.update(context=context,manager=manager,handle=handle,process=proc,lifecycle=lifecycle)
        if lifecycle!=2 or not self.pointer(proc):return out
        kind=self.type_name(proc);out['process_type']=kind
        if kind=='N3app11poke3select4ProcE' and self.profile.get('starter_selector'):
            selector=self.starter_selector(proc)
            out['state']=selector.pop('state');out['starter_selector']=selector
        elif kind==TITLE:
            ui=self.u32(proc+0x20)
            if not self.pointer(ui):return out
            state=self.u32(ui+0x5c);out.update(ui=ui,title_state=state)
            if state==3:out['state']='TITLE'
        elif kind==CONTINUE:
            frame=self.u32(proc+0x24)
            if not self.pointer(frame):return out
            ui=self.u32(frame+0x18)
            if not self.pointer(ui):return out
            phase=self.u32(frame+8);stage=self.u32(frame+0x10);cursor=self.u32(ui+0xa8)
            out.update(frame=frame,ui=ui,frame_phase=phase,frame_stage=stage,cursor=cursor)
            if phase==stage==3 and cursor==0:out['state']='CONTINUE'
        elif kind==FIELD:
            field=self.u32(context+0x48);event_root=self.u32(context+0x18)
            if not self.pointer(field) or event_root!=self.profile['event']['pointer_address']:return out
            event=self.u32(event_root);flag=self.u32(self.profile['event']['flag_address'])
            out.update(field=field,event=event,event_flag=flag)
            # This predicate is scoped to the observed loaded Aquacorde field.
            # General pause/menu exclusion is not yet established.
            if event==flag==0:
                out['candidate_state']='OVERWORLD'
            elif self.pointer(event):
                out['event_type']=self.type_name(event)
                if (flag==1 and out['event_type']=='N5field15EventScriptCallE'
                        and self.profile['dialogue'].get('wait_mark')):
                    pane=self.dialogue_pane(context,field)
                    out['dialogue_pane']=pane
                    out['state']='DIALOGUE_READY' if pane['bit'] else 'DIALOGUE_BUSY'
        return out
    def __call__(self):
        try:a=self.snapshot();b=self.snapshot()
        except (ValueError,struct.error) as exc:
            return Observation('UNKNOWN',self.session,{'reason':str(exc)})
        if a!=b:return Observation('UNKNOWN',self.session,{'reason':'Unstable process/state pointers'})
        return Observation(b.pop('state'),self.session,b)
