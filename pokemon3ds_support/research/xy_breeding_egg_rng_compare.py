"""Offline comparison of the captured XY egg against local Egg6 logic."""
from __future__ import annotations
import json, struct
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pokemon3ds_support.pokemon import decrypt
try:
    from .xy_breeding_egg_model import NATURES, normalize_pk6_ivs, stored_seed_frame
except ImportError:  # direct research-script execution
    from xy_breeding_egg_model import NATURES, normalize_pk6_ivs, stored_seed_frame
try:
    from ..gen6_shiny import gen6_shiny_values
except ImportError:
    from pokemon3ds_support.gen6_shiny import gen6_shiny_values

N=624; M=397; MASK=0xffffffff
def init_key(keys):
    # Mirrors the modified MersenneTwister.init_by_array in 3DSRNGTool.
    def init(seed):
        a=[0]*N; a[0]=seed
        for i in range(1,N): a[i]=(1812433253*((a[i-1]^(a[i-1]>>30))&MASK)+i)&MASK
        return a
    a=init(0x12BD6AA); i=1; j=0; k=max(N,len(keys))
    for _ in range(k):
        a[i]=((a[i]^(((a[i-1]^(a[i-1]>>30))*0x19660D)&MASK))+keys[j]+j)&MASK
        i+=1; j+=1
        if i>=N: a[0]=a[N-1]; i=1
        if j>=len(keys): j=0
    for _ in range(N-1):
        a[i]=((a[i]^(((a[i-1]^(a[i-1]>>30))*0x5D588B65)&MASK))-i)&MASK
        i+=1
        if i>=N: a[0]=a[N-1]; i=1
    a[0]=0x80000000
    return a, 0
class MT:
    def __init__(self,keys): self.a,self.idx=init_key(keys)
    def next(self):
        kk=self.idx+1 if self.idx<N-1 else 0; jj=self.idx+M if self.idx<N-M else self.idx+M-N
        y=(self.a[self.idx]&0x80000000)|(self.a[kk]&0x7fffffff)
        self.a[self.idx]=(self.a[jj]^(y>>1)^(0x9908b0df if y&1 else 0))&MASK
        y=self.a[self.idx]; y^=y>>11; y^=(y<<7)&0x9d2c5680; y^=(y<<15)&0xefc60000; y^=y>>18
        self.idx=kk; return y&MASK
    def rand(self,n): return (self.next()*n)>>32
    def rand2(self): return self.next()<0x80000000
def gen(keys,male,female,male_item=2,female_item=0,rerolls=8,gender=31,
        tid=None, sid=None, tsv=None, iv_only=False, pid_only=False):
    if (tid is None) != (sid is None):
        raise ValueError("both trainer TID and SID are required for shiny classification")
    if tid is not None:
        expected_tsv = (int(tid) ^ int(sid)) >> 4
        if tsv is not None and int(tsv) != expected_tsv:
            raise ValueError("TSV is inconsistent with trainer TID/SID")
        tsv = expected_tsv
    r=MT(keys); out={}
    r.rand(252) # gender, Bulbasaur ratio
    out['nature_index']=r.rand(25)
    # Everstone selection (none here), ability consumes one random
    r.rand(100)
    chosen=[None]*6
    # Destiny Knot: 5 inherited IVs; parent item order follows Egg6 MaleIV/FemaleIV
    for _ in range(5):
        while True:
            t=r.rand(6)
            if chosen[t] is None: break
        chosen[t]=bool(r.rand2())
    vals=[]
    # Egg6 consumes one RNG value for every stat.  Inheritance replaces the
    # resulting value; it does not skip the draw.
    for j in range(6):
        random_iv = r.next() >> 27
        vals.append(random_iv if chosen[j] is None else (male[j] if chosen[j] else female[j]))
    if not pid_only:
        out['ivs'] = vals
    if iv_only:
        # The search can reject an IV-ineligible frame before spending time
        # generating EC and PID rerolls.  The already-consumed RNG path up to
        # all six IVs remains identical to the full predictor.
        return out
    # EC is one RNG draw before PID, so PID-only mode consumes it while
    # avoiding the stored EC/result formatting for rejected candidates.
    ec = r.next()
    if not pid_only:
        out['ec'] = ec
    pids=[]; shiny=False if tid is not None else None; shiny_xor=None
    shiny_values = None
    for _ in range(rerolls):
        pid = r.next(); pids.append(pid)
        if tid is not None:
            shiny_values = gen6_shiny_values(pid, tid, sid)
            shiny_xor = int(shiny_values['shiny_xor'])
        if tid is not None and bool(shiny_values['shiny']):
            shiny=True
            break
    out['pid_candidates']=pids; out['pid']=pids[-1]
    out['pid_attempt_count']=len(pids); out['shiny']=shiny
    out['shiny_xor']=shiny_xor; out['tsv']=int(tsv) if tid is not None else None
    out['tid']=int(tid) if tid is not None else None
    out['sid']=int(sid) if sid is not None else None
    return out


def predict_waiting_egg(seed, male_ivs, female_ivs, *, masuda=True,
                        shiny_charm=True, destiny_knot=True,
                        everstone=False, power_items=False, gender=31,
                        tsv=None, tid=None, sid=None, iv_only=False, pid_only=False):
    """Predict the currently waiting egg for the verified Gen-6 route."""
    if tsv is not None and (tid is None or sid is None):
        raise ValueError("trainer TID and SID are required to classify shiny status")
    if not (masuda or shiny_charm):
        raise ValueError("no-Masuda/no-Charm PID branch is separate research")
    if everstone or power_items or not destiny_knot:
        raise ValueError("only Masuda/Charm + Destiny Knot is currently verified")
    if isinstance(seed, str):
        # Reports display the 64-bit value HIGH32||LOW32.  Convert that
        # display form to the Egg6 key order [LOW32, HIGH32].
        value = int(seed, 16)
        low, high = value & 0xffffffff, (value >> 32) & 0xffffffff
    else:
        if len(seed) != 8:
            raise ValueError("daycare seed must contain exactly 8 bytes")
        low = int.from_bytes(seed[:4], 'little')
        high = int.from_bytes(seed[4:], 'little')
    rerolls = 8 if (masuda and shiny_charm) else (6 if masuda else 2)
    result = gen((low, high), list(male_ivs), list(female_ivs),
                 rerolls=rerolls, gender=gender, tsv=tsv, tid=tid, sid=sid,
                 iv_only=iv_only, pid_only=pid_only)
    if not pid_only:
        result['nature'] = NATURES[result['nature_index']]
    result['key_words'] = [low, high]
    if not iv_only:
        result['pid_attempts'] = list(result['pid_candidates'])
    result['seed_source'] = 'daycare_seed_direct_low32_high32'
    result['frame'] = -1
    return result
