"""Narrow AS 1.4 stat-panel gate from the 2026-11-12 live transition.

This does not authorize move learning or general experience dialogue. The
battle-owned stat display must be open; a retained EXPH message is insufficient.
"""
import hashlib


def read_level_stats(read):
    from .oras_wild import AS_BATTLE_PROCESS
    def raw(a,n):
        r=read(a,n)
        if len(r)!=n: raise ValueError('short level read')
        return r
    def u(a):return int.from_bytes(raw(a,4),'little')
    def ptr(a):
        v=u(a)
        if not 0x08000000 <= v < 0x09000000 or v%4:raise ValueError('level pointer')
        return v
    try:
        p=AS_BATTLE_PROCESS
        if u(p)!=0x7d85d0:raise ValueError('not battle process')
        parent=ptr(p+0x34);root=parent+0xd4
        if u(parent)!=0x5de4ac or u(root)!=0x7d87e0:raise ValueError('level owner')
        ex=ptr(parent+0x44)
        if u(ex)!=0x45585048:raise ValueError('EXPH owner')
        fields=tuple(u(ex+x) for x in (0x14,0x3c,0x40,0x50))
        if fields!=(0x40000,0xee,1,0x137):raise ValueError('unmapped level message')
        panel=ptr(root+0x19c)
        if u(panel)!=root or u(panel+0x18)!=5 or u(panel+0x1c)!=1:
            raise ValueError('stat display not open')
        action=ptr(root+0x190)
        if u(action)!=root or u(action+0x194)!=0:raise ValueError('another active menu')
        # Owned text builders change from signed gains to absolute totals.
        # Hash only length/text, excluding timer and allocator bookkeeping.
        text=[]
        for off in (0x1e0,0x1e4):
            obj=ptr(root+off)
            if u(obj)!=0x5de3bc or u(obj+4)!=obj+0x40:raise ValueError('stat text owner')
            text.append(raw(obj+8,4)+raw(obj+0x40,0x20))
        if u(p+0x34)!=parent or u(panel+0x1c)!=1:raise ValueError('level changed')
        return dict(status='AS_LEVEL_STATS_VERIFIED',parent=parent,root=root,
                    exph=ex,panel=panel,fields=fields,
                    fingerprint=hashlib.sha256(b''.join(text)).hexdigest(),
                    input_authorized=False)
    except (ValueError,OSError,IndexError,TypeError) as exc:
        return dict(status='UNKNOWN',reason=str(exc),input_authorized=False)


def advance_level_stats(read,press,stop,sleep,seen):
    """One observed page, one input; ignored input never authorizes another A."""
    if stop():raise RuntimeError('USER_STOPPED')
    before=read_level_stats(read)
    if before['status']!='AS_LEVEL_STATS_VERIFIED':return False
    key=(before['panel'],before['fingerprint'])
    if key in seen or len(seen)>=12:raise RuntimeError('ORAS_LEVEL_PAGE_STUCK')
    fresh=read_level_stats(read)
    if fresh!=before:raise RuntimeError('ORAS_LEVEL_OWNER_CHANGED')
    if stop():raise RuntimeError('USER_STOPPED')
    press('A',hold=.1,abort=stop);seen.add(key)
    for _ in range(40):
        if stop():raise RuntimeError('USER_STOPPED')
        after=read_level_stats(read)
        if after['status']!='AS_LEVEL_STATS_VERIFIED' or after['fingerprint']!=before['fingerprint']:
            return True
        sleep(.1)
    raise RuntimeError('ORAS_LEVEL_INPUT_UNVERIFIED')
