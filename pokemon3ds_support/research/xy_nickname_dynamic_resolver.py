"""Fail-closed Y 1.5 nickname selection resolver (read-only research).

The heap addresses are session-dynamic.  The only fixed probe is the reported
runtime anchor at 0x08000248; every subsequent pointer is validated before use.
"""
from __future__ import annotations
import struct

ANCHOR = 0x08000248
EXPECTED_VTABLE = 0x0059BAE8
BACKREF_DELTA = 0x38
RECORD_SIZE = 0x120

def _u32(read, address):
    raw = read(address, 4)
    if len(raw) != 4: raise ValueError("short read")
    return struct.unpack('<I', raw)[0]

def resolve(read, profile='XY_Y_1.5'):
    if profile != 'XY_Y_1.5':
        return {'state':'UNKNOWN','reason':'unsupported revision'}
    try:
        obj = _u32(read, ANCHOR)
        if not (0x08000000 <= obj < 0x09000000) or obj % 4:
            return {'state':'UNKNOWN','reason':'invalid anchor pointer','object':hex(obj)}
        vt = _u32(read, obj)
        if vt != EXPECTED_VTABLE:
            return {'state':'UNKNOWN','reason':'unexpected vtable','object':hex(obj),'vtable':hex(vt)}
        ref_addr = obj - BACKREF_DELTA
        record = _u32(read, ref_addr)
        if not (0x08000000 <= record < 0x09000000) or record % 4:
            return {'state':'UNKNOWN','reason':'invalid selection reference','object':hex(obj),'reference':hex(record)}
        backlink = _u32(read, record)
        if backlink != obj:
            return {'state':'UNKNOWN','reason':'selection backlink mismatch','object':hex(obj),'record':hex(record),'backlink':hex(backlink)}
        count = _u32(read, record + 0x10)
        a = read(record + 0x14, 1); b = read(record + 0x15, 1)
        if len(a) != 1 or len(b) != 1:
            return {'state':'UNKNOWN','reason':'short flag read'}
        yes_flag, no_flag = a[0], b[0]
        if count == 2 and (yes_flag, no_flag) == (0,0):
            return {'state':'CURSOR_UNINITIALIZED','reason':'valid two-option record has not initialized selection',
                    'object':hex(obj),'vtable':hex(vt),'reference_address':hex(ref_addr),
                    'record':hex(record),'backlink':hex(backlink),'count':count,
                    'yes_flag':yes_flag,'no_flag':no_flag}
        if count != 2 or (yes_flag, no_flag) not in ((0,1),(1,0)):
            return {'state':'UNKNOWN','reason':'invalid option state','object':hex(obj),'vtable':hex(vt),
                    'reference_address':hex(ref_addr),'record':hex(record),'backlink':hex(backlink),
                    'count':count,'yes_flag':yes_flag,'no_flag':no_flag}
        return {'state':'YES' if (yes_flag,no_flag)==(0,1) else 'NO',
                'object':hex(obj),'vtable':hex(vt),'reference_address':hex(ref_addr),
                'record':hex(record),'backlink':hex(backlink),'count':count,
                'yes_flag':yes_flag,'no_flag':no_flag}
    except Exception as exc:
        return {'state':'UNKNOWN','reason':str(exc)}
