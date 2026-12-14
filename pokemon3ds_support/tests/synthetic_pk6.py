"""Fabricated records, never extracted from a game or save."""
import struct
from pokemon3ds_support.pokemon import PERMS

def encrypt(raw):
    raw=bytearray(raw);struct.pack_into('<H',raw,6,sum(struct.unpack('<112H',raw[8:232]))&65535)
    ec=int.from_bytes(raw[:4],'little');wire=bytearray(raw)
    for target,source in enumerate(PERMS[((ec>>13)&31)%24]):
        source=int(source);wire[8+56*source:8+56*(source+1)]=raw[8+56*target:8+56*(target+1)]
    seed=ec
    for off in range(8,232,2):
        seed=(seed*0x41c64e6d+0x6073)&0xffffffff
        struct.pack_into('<H',wire,off,struct.unpack_from('<H',wire,off)[0]^(seed>>16))
    return bytes(wire)

def record(species=656,ec=0x10203040,pid=0x50607080,tid=12345,sid=20255,name='Tests',nickname='Testmon',nature=0,ivs=(31,31,31,31,31,31),language=2,item=0,egg=False,encrypted=True):
    raw=bytearray(232)
    struct.pack_into('<I',raw,0,ec);struct.pack_into('<HHHH',raw,8,species,item,tid,sid)
    raw[0x14]=59;struct.pack_into('<I',raw,0x18,pid);raw[0x1c]=nature
    raw[0x40:0x40+len(nickname)*2]=nickname.encode('utf-16le')
    raw[0xb0:0xb0+len(name)*2]=name.encode('utf-16le');raw[0xe3]=language
    # Canonical input HP/Atk/Def/SpA/SpD/Spe -> PK6 storage HP/Atk/Def/Spe/SpA/SpD.
    stored=[ivs[i] for i in (0,1,2,5,3,4)]
    struct.pack_into('<I',raw,0x74,sum(v<<(5*i) for i,v in enumerate(stored))|(int(egg)<<30))
    struct.pack_into('<H',raw,6,sum(struct.unpack('<112H',raw[8:]))&65535)
    return encrypt(raw) if encrypted else bytes(raw)

def party(first=None, stride=484):
    empty=encrypt(bytes(232))+bytes(stride-232)
    return (first+bytes(stride-232) if first else empty)+empty*5

def tmd(title='0004000E00055D00',version=5232):
    data=bytearray(0x140+0x9c4+48);struct.pack_into('>I',data,0,0x10001)
    data[0x18c:0x194]=bytes.fromhex(title);struct.pack_into('>HH',data,0x1dc,version,1)
    struct.pack_into('>IHHQ',data,0x140+0x9c4,4,0,0,0)
    return bytes(data)
