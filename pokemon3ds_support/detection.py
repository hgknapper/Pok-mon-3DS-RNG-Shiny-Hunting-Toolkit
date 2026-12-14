"""Log identity and read-only installed-content/save discovery."""
from pathlib import Path
import re
import struct
import hashlib

GAMES = dict(zip(('0004000000055D00','0004000000055E00','000400000011C400','000400000011C500','0004000000164800','0004000000175E00','00040000001B5000','00040000001B5100'), ('X','Y','Omega Ruby','Alpha Sapphire','Sun','Moon','Ultra Sun','Ultra Moon')))
KNOWN_UPDATE_REVISIONS={
    ('0004000E00055D00',5232):(5,'1.5','XY_X_1.5'),
    ('0004000E00055E00',5216):(5,'1.5','XY_Y_1.5'),
    # These are exact installed update builds observed in the current
    # Azahar SDMC.  They identify the build for tab selection only; no
    # ORAS/Alola RAM profile is implied until its readers are verified.
    ('0004000E0011C400',7280):(7,'update-7280','Omega Ruby_UPDATE_7280'),
    ('0004000E0011C500',7280):(7,'update-7280','Alpha Sapphire_UPDATE_7280'),
    ('0004000E001B5000',2080):(2,'update-2080','Ultra Sun_UPDATE_2080'),
    ('0004000E001B5100',2080):(2,'update-2080','Ultra Moon_UPDATE_2080'),
}
DATA = Path.home()/'.local/share/azahar-emu'
CONFIG = Path.home()/'.config/azahar-emu/qt-config.ini'
LOG = DATA/'log/azahar_log.txt'

def read_tmd(data):
    """Read bounded signed TMD metadata; this does not authenticate its signature."""
    if len(data)<4:
        raise ValueError('Truncated TMD signature')
    signature=struct.unpack_from('>I',data)[0]
    offsets={0x10000:0x240,0x10001:0x140,0x10002:0x80,
             0x10003:0x240,0x10004:0x140,0x10005:0x80}
    if signature not in offsets:
        raise ValueError('Unknown TMD signature type')
    body=offsets[signature]
    if len(data)<body+0x9C4:
        raise ValueError('Truncated TMD body')
    version,count=struct.unpack_from('>HH',data,body+0x9C)
    if not 1<=count<=64 or len(data)<body+0x9C4+count*0x30:
        raise ValueError('Invalid/truncated TMD contents')
    contents=[]
    for i in range(count):
        offset=body+0x9C4+i*0x30
        cid,index,kind,size=struct.unpack_from('>IHHQ',data,offset)
        contents.append({'id':f'{cid:08x}','index':index,'type':kind,'size':size,
                         'sha256':data[offset+16:offset+48].hex()})
    return {'title_id':data[body+0x4C:body+0x54].hex().upper(),
            'title_version':version,'contents':contents}

def installed_revision(paths,update_id):
    """Recognize an exact installed XY update tuple and verify its content."""
    tmds=[Path(p) for p in paths if Path(p).suffix.lower()=='.tmd']
    if len(tmds)!=1:
        raise ValueError('Expected one unambiguous update TMD')
    tmd=read_tmd(tmds[0].read_bytes())
    if tmd['title_id']!=update_id:
        raise ValueError('Update TMD title mismatch')
    # Exact installed-build mappings, NOT arithmetic version conversion or an
    # assumption that X and Y use the same numeric title_version.
    revision=KNOWN_UPDATE_REVISIONS.get((update_id,tmd['title_version']))
    if revision is None:
        raise ValueError('Unrecognized update revision')
    if len(tmd['contents'])!=1:
        raise ValueError('Unexpected XY update content layout')
    entry=tmd['contents'][0]
    content=tmds[0].with_name(entry['id']+'.app')
    data=content.read_bytes()
    if len(data)!=entry['size'] or hashlib.sha256(data).hexdigest()!=entry['sha256']:
        raise ValueError('Installed update content hash/size mismatch')
    remaster,version,profile=revision
    if data[0x100:0x104]!=b'NCCH' or len(data)<0x210 or struct.unpack_from('<H',data,0x20E)[0]!=remaster:
        raise ValueError('Unexpected NCCH/remaster revision')
    tmd.update(tmd_path=str(tmds[0]),content_path=str(content),remaster=remaster,
               signature_authenticated=False,active_revision_verified=False)
    return version,profile,tmd

def roots(config=CONFIG):
    text = config.read_text() if config.exists() else ''
    out = {}
    for kind in ('sdmc','nand'):
        match = re.search(r'^'+kind+r'_directory=(.+)$', text, re.M)
        out[kind] = Path(match[1].strip()) if match else DATA/kind
    return out

def detect(log=LOG, config=CONFIG, title_id=None, identity_source=None):
    """Resolve installed revision/save data for a supplied or logged title.

    ``title_id`` is reserved for a separately verified live identity source.
    The historical log remains useful offline, but an empty/rotated log is not
    evidence that no game is running.
    """
    text = log.read_text(errors='replace') if log.exists() else ''
    ids = re.findall(r'(?:Program ID: |config file for title )([0-9A-Fa-f]{16})', text)
    title = str(title_id).upper() if title_id is not None else (ids[-1].upper() if ids else None)
    result = {'game':GAMES.get(title), 'title_id':title, 'identity_source':str(log),
              'identity_scope':'last logged title; live connection must be checked',
              'version':'unknown', 'profile':None, 'save_candidates':[], 'update_candidates':[]}
    if title_id is not None:
        result.update(identity_source=identity_source or 'verified live Azahar window',
                      identity_scope='current live Azahar game window; executable fingerprint remains a runtime gate')
    if title not in GAMES:
        return result
    storage = roots(config)
    low = title[8:].lower()
    result['update_id'] = '0004000E'+title[8:]
    accessible = all(p.is_dir() for p in storage.values())
    for kind, root in storage.items():
        if not root.is_dir():
            continue
        patterns = [f'*/ */title/0004000e/{low}/content'.replace(' ', '')] if kind=='sdmc' else [f'title/0004000e/{low}/content']
        for pattern in patterns:
            for folder in root.glob(('Nintendo 3DS/' if kind=='sdmc' else '')+pattern):
                result['update_candidates'].extend(str(p) for p in folder.iterdir() if p.is_file())
    if result['update_candidates']:
        result['version'] = 'installed update; revision unverified'
        try:
            version,profile,evidence=installed_revision(result['update_candidates'],result['update_id'])
            result.update(version=version,profile=profile,update_evidence=evidence,
                          profile_scope=('installed revision and bounded executable identity' if
                                         profile=='XY_Y_1.5' else
                                         'installed revision only; live executable fingerprint required'))
        except (OSError,ValueError) as exc:
            result['update_error']=str(exc)
    elif accessible:
        result['version'] = '1.0'
    if title=='0004000000055D00' and result['version']=='1.0':
        result['profile'] = 'XY_X_1.0'
    sd = storage['sdmc']
    if sd.is_dir():
        result['save_candidates'] = sorted(str(p) for p in sd.glob(f'Nintendo 3DS/*/*/title/00040000/{low}/data/00000001/main'))
    return result


def live_window_identity(window_query=None):
    """Return a title ID from one current Azahar game window, read-only."""
    if window_query is None:
        try:
            from .control import window
            window_query=window
        except ImportError as exc:
            raise RuntimeError('Host window detection dependency unavailable: '+str(exc)) from exc
    try:
        windows=window_query(all_azahar=True)
    except (ImportError,ModuleNotFoundError) as exc:
        raise RuntimeError('Host window detection dependency unavailable: '+str(exc)) from exc
    except Exception as exc:
        raise RuntimeError('Azahar window query failed: '+str(exc)) from exc
    recognized=[]
    for item in windows:
        caption=str(item.get('caption',''))
        for title_id,game in GAMES.items():
            names=(f'Pokémon {game}',f'Pokemon {game}')
            if any(name.casefold() in caption.casefold() for name in names):
                recognized.append((title_id,item));break
    if len(recognized)!=1:
        captions=[str(item.get('caption','')) for item in windows]
        raise RuntimeError(f'Expected one recognized Azahar game window; found {len(recognized)}; captions={captions}')
    title_id,item=recognized[0]
    return {'title_id':title_id,'game':GAMES[title_id],'window':item,
            'source':'live KDE/Azahar window caption'}


def detect_live(log=LOG,config=CONFIG,window_query=None):
    """Identify the current game live, then apply existing installed-data checks."""
    live=live_window_identity(window_query)
    result=detect(log,config,live['title_id'],live['source'])
    result['live_window']=live['window']
    result['live_identity_verified']=True
    return result

def trainer_xy(path):
    data = Path(path).read_bytes()
    if len(data)!=0x65600:
        raise ValueError(f'Not an XY save: size {len(data)}')
    tid,sid = struct.unpack_from('<HH', data, 0x14000)
    name = data[0x14048:0x14062].decode('utf-16-le').split('\0')[0]
    if not name or not name.isprintable():
        raise ValueError('Invalid trainer name')
    return {'name':name,'tid':tid,'sid':sid,'tsv':(tid^sid)>>4,
            'source':str(path),'sha256':hashlib.sha256(data).hexdigest()}
