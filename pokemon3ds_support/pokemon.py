"""Strict PK6 core decoding. Source: PKHeX PK6.cs and PokeCrypto.cs.
A valid checksum is a candidate filter, not proof of encounter ownership.
"""
import struct
PERMS=('0123','0132','0213','0312','0231','0321','1023','1032','2013','3012','2031','3021','1203','1302','2103','3102','2301','3201','1230','1320','2130','3120','2310','3210')
NATURES='Hardy Lonely Brave Adamant Naughty Bold Docile Relaxed Impish Lax Timid Hasty Serious Jolly Naive Modest Mild Quiet Bashful Rash Calm Gentle Sassy Careful Quirky'.split()

def shiny_xor(pid,tid,sid): return (pid>>16)^(pid&65535)^tid^sid

def decrypt(data):
    if len(data) not in (232,260): raise ValueError('PK6 length must be 232 or 260')
    ec=struct.unpack_from('<I',data)[0]; seed=ec
    raw=bytearray(data[:232])
    for offset in range(8,232,2):
        seed=(seed*0x41C64E6D+0x6073)&0xFFFFFFFF
        value=struct.unpack_from('<H',raw,offset)[0]^(seed>>16)
        struct.pack_into('<H',raw,offset,value)
    order=PERMS[((ec>>13)&31)%24]
    return bytes(raw[:8])+b''.join(raw[8+int(i)*56:8+(int(i)+1)*56] for i in order)

def decode(data,encrypted=True,trainer=None):
    if len(data) not in (232,260): raise ValueError('PK6 length must be 232 or 260')
    raw=decrypt(data) if encrypted else bytes(data[:232])
    u16=lambda off: struct.unpack_from('<H',raw,off)[0]
    u32=lambda off: struct.unpack_from('<I',raw,off)[0]
    if u16(4)!=0 or (sum(struct.unpack('<112H',raw[8:232]))&65535)!=u16(6):
        raise ValueError('Invalid sanity/checksum')
    species=u16(8); nature=raw[0x1C]
    if not 1<=species<=721 or nature>=25: raise ValueError('Invalid Gen6 species/nature')
    pid=u32(0x18); tid=u16(0xC); sid=u16(0xE); iv=u32(0x74)
    xor=shiny_xor(pid,tid,sid)
    result={'species':species,'pid':pid,'ec':u32(0),'tid':tid,'sid':sid,'nature':NATURES[nature],
            'ivs':dict(zip(('HP','Attack','Defense','Speed','SpAttack','SpDefense'),((iv>>(5*i))&31 for i in range(6)))),
            'egg':bool(iv&(1<<30)),'psv':((pid>>16)^(pid&65535))>>4,
            'shiny_xor':xor,'shiny':xor<16,'checksum_valid':True,
            'verification':'decoded candidate; encounter identity unverified'}
    if trainer is not None:
        result['player_shiny_xor']=shiny_xor(pid,trainer['tid'],trainer['sid'])
        result['player_ids_match']=(tid,sid)==(trainer['tid'],trainer['sid'])
    return result


def decode_nickname(data, encrypted=True):
    """Return a bounded nickname only after standard PK6 validation.

    Kept separate from ``decode`` so historical evidence manifests retain their
    established schema.  Callers must still reject duplicate party names.
    """
    decode(data, encrypted=encrypted)
    raw = decrypt(data) if encrypted else bytes(data[:232])
    return raw[0x40:0x58].decode("utf-16le", "replace").split("\0")[0]


def decode_ability_id(data, encrypted=True):
    """Read a validated Gen 6 PK6's in-record ability identifier.

    Kept separate from :func:`decode` so long-lived identity evidence keeps
    its established schema.  Callers that present ability data opt in.
    """
    decode(data, encrypted=encrypted)
    raw=decrypt(data) if encrypted else bytes(data[:232])
    return raw[0x14]
