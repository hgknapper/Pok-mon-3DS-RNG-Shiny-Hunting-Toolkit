"""Fail-closed RAM observation primitives. Unverified signatures cannot drive input."""
from dataclasses import dataclass
import time
from .profiles import is_xy_starter_profile

class ManualMode(RuntimeError): pass

@dataclass(frozen=True)
class Observation:
    state: str
    session: str
    evidence: object = None

class StateObserver:
    def __init__(self, read, release_all, session, profile, stop=lambda: False,
                 clock=time.monotonic, sleep=time.sleep):
        self.read,self.release_all,self.session=read,release_all,session
        self.profile,self.stop,self.clock,self.sleep=profile,stop,clock,sleep

    def fail(self, reason):
        self.release_all()
        raise ManualMode(reason)

    def observe_state(self):
        try:
            if self.stop(): self.fail('Stop requested')
            if self.profile!='XY_X_1.0' and not is_xy_starter_profile(self.profile): self.fail('Incorrect game/profile')
            result=self.read()
            if self.stop(): self.fail('Stop requested')
            if not isinstance(result,Observation) or result.session != self.session:
                self.fail('Invalid observation or stale RNG session')
            if result.state == 'UNKNOWN': self.fail('UNKNOWN RAM state')
            return result
        except ManualMode: raise
        except Exception as exc:
            self.fail(f'Observation failed: {exc}')
        except BaseException:
            self.release_all()
            raise

    def _wait(self, predicate, timeout):
        if timeout <= 0: self.fail('Invalid timeout')
        deadline=self.clock()+timeout
        while True:
            result=self.observe_state()
            if self.clock() >= deadline: self.fail('State wait timed out')
            if predicate(result): return result
            self.sleep(min(.025,max(0,deadline-self.clock())))

    def wait_for_state(self, expected, timeout):
        if expected == 'UNKNOWN': self.fail('Cannot wait successfully for UNKNOWN')
        return self._wait(lambda r:r.state==expected,timeout)

    def wait_for_state_change(self, previous, timeout):
        if previous.session != self.session or previous.state == 'UNKNOWN':
            self.fail('Invalid previous observation')
        return self._wait(lambda r:r.state!=previous.state,timeout)

    def guarded_press(self, expected, press, button):
        if self.observe_state().state != expected: self.fail('Unexpected state before input')
        try:
            if self.stop(): self.fail('Stop before input')
            result=press(button)
            if self.stop(): self.fail('Stop after input')
            return result
        except Exception as exc: self.fail(f'Input failed: {exc}')
        finally: self.release_all()


def inspect_xy_player(data):
    """PROBABLE local movement structure, discovered in third_state_pass.

    Input is 0x200 bytes at 0x08C67000. These are world-unit candidates,
    not independently verified map IDs or universally valid tile coordinates.
    """
    import struct,math
    if len(data)!=0x200:raise ValueError('Short player structure')
    xyz=struct.unpack_from('<fff',data,0xac)
    if not all(math.isfinite(v) and abs(v)<1e7 for v in xyz):
        raise ValueError('Invalid position candidate')
    return {'position_candidate':xyz,'direction_candidate':struct.unpack_from('<H',data,0xa2)[0],
            'event_pointer':struct.unpack_from('<I',data,0x1c)[0],
            'event_flag':struct.unpack_from('<I',data,0x28)[0],
            'status':'PROBABLE','readiness_verified':False}


def inspect_xy_candidates(g):
    """Read candidates through their current object pointer. Never authorizes A.

    Object type 0x5991A8 was seen during dialogue; 0x599294 during starter
    selection. The latter did NOT distinguish Fennekin/Froakie or Yes/No.
    """
    import struct
    first=g.read(0x08c67000,0x200);second=g.read(0x08c67000,0x200)
    a,b=inspect_xy_player(first),inspect_xy_player(second)
    if a!=b:raise ValueError('Unstable player/event candidates')
    ptr=b['event_pointer']
    b['candidate_state']='OVERWORLD' if ptr==0 and b['event_flag']==0 else 'UNKNOWN'
    if ptr:
        if not 0x08000000<=ptr<0x10000000 or ptr%4:raise ValueError('Invalid event pointer')
        kind=struct.unpack('<I',g.read(ptr,4))[0]
        if struct.unpack('<I',g.read(0x08c6701c,4))[0]!=ptr:raise ValueError('Event pointer changed')
        b['event_object_type']=kind
        b['candidate_state']={0x5991a8:'DIALOGUE_OBJECT',0x599294:'STARTER_SELECTION_OBJECT'}.get(kind,'UNKNOWN')
        if kind==0x5991a8:
            menu_ptr=struct.unpack('<I',g.read(ptr+0x90,4))[0]
            if 0x08000000<=menu_ptr<0x10000000 and menu_ptr%4==0:
                menu=g.read(menu_ptr,0xd0)
                if struct.unpack_from('<I',menu)[0]==0x5987c0:
                    cursor,count=struct.unpack_from('<I',menu,0xbc)[0],struct.unpack_from('<I',menu,0xc4)[0]
                    if struct.unpack_from('<I',menu,0x44)[0]!=menu_ptr or count not in (2,4) or cursor>=count:
                        raise ValueError('Ambiguous menu object')
                    if g.read(menu_ptr,0xd0)!=menu or struct.unpack('<I',g.read(ptr+0x90,4))[0]!=menu_ptr:
                        raise ValueError('Unstable menu object')
                    b['menu_candidate']={'address':menu_ptr,'cursor':cursor,'options':count,'status':'PROBABLE'}
                    b['candidate_state']='NICKNAME_MENU' if count==4 else 'YES_NO_MENU'
            if struct.unpack('<I',g.read(0x08c6701c,4))[0]!=ptr:
                raise ValueError('Event object changed during menu read')
    return b


class XYRamReader:
    """Verified PK6 presence plus diagnostic candidates; other states fail closed.

    Executable/profile validation must precede constructing this reader.
    No guessed dialogue-ready or cursor state is returned as actionable.
    """
    def __init__(self,g,trainer,session):self.g,self.trainer,self.session=g,trainer,session
    def __call__(self):
        from .encounter import stable_party_slots,PARTY_CANDIDATE,STRIDE
        a=self.g.read(PARTY_CANDIDATE,STRIDE*6);b=self.g.read(PARTY_CANDIDATE,STRIDE*6)
        slots=stable_party_slots(a,b,self.trainer)
        if any(s['status'] in ('invalid','unstable') for s in slots):
            raise ValueError('Invalid or unstable PK6')
        first=slots[0]
        if first['status']=='decoded_candidate':
            if not first['pokemon']['player_ids_match']:raise ValueError('Wrong Pokémon trainer')
            return Observation('PK6_PRESENT',self.session,first)
        return Observation('UNKNOWN',self.session,inspect_xy_candidates(self.g))
