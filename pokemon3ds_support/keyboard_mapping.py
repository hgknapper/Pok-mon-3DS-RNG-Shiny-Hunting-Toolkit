"""Read the saved active Azahar profile. Live acceptance requires a UI/game test."""
import configparser
import hashlib
import json
from pathlib import Path

BUTTONS = ('UP','DOWN','LEFT','RIGHT','A','B','X','Y','L','R','START','SELECT')
QT_SPECIAL = {16777234:'LEFT',16777235:'UP',16777236:'RIGHT',16777237:'DOWN',
              16777220:'ENTER',16777221:'KPENTER',16777219:'BACKSPACE',32:'SPACE'}
DEFAULT_CONFIG = Path.home()/'.config/azahar-emu/qt-config.ini'

# CATCH ALL currently emits only these semantic controls.  This is deliberately
# narrower than BUTTONS: it must not reject a profile for L/R or B when the
# live worker never sends them.  The source keys are the keyboard events
# KeyboardController emits for the established desktop bot profile.
AUTOCATCH_REQUIRED_BUTTONS = ('A', 'UP', 'DOWN', 'LEFT', 'RIGHT')
AUTOCATCH_EXPECTED_KEYS = {
    'A': 'X',
    'UP': 'UP',
    'DOWN': 'DOWN',
    'LEFT': 'LEFT',
    'RIGHT': 'RIGHT',
}


def _read_controls(path):
    parser=configparser.ConfigParser(interpolation=None, delimiters=('=',), strict=True)
    parser.optionxform=str
    with Path(path).open() as source:
        parser.read_file(source)
    if 'Controls' not in parser:
        raise ValueError('Controls section is missing')
    return parser['Controls']


def _active_profile_section(section):
    try:
        index=int(section['profile'])
        size=int(section['profiles\\size'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError('active profile metadata is invalid') from exc
    if not 0 <= index < size:
        raise ValueError('Active profile index out of range')
    prefix=f'profiles\\{index+1}\\'
    try:
        name=section[prefix+'name']
    except KeyError as exc:
        raise ValueError('active profile has no name') from exc
    return index, prefix, name


def _binding_description(raw):
    """Return a sanitized source description and keyboard key, if present."""
    try:
        fields=dict(part.split(':',1) for part in raw.split(',') if ':' in part)
    except ValueError:
        return {'source':'malformed', 'key':None}
    engine=fields.get('engine')
    if engine != 'keyboard':
        # Do not copy GUID/device details into ordinary diagnostics.
        return {'source': ('unbound' if not raw else str(engine or 'unknown')),
                'key':None}
    try:
        qt=int(fields['code'])
    except (KeyError, TypeError, ValueError):
        return {'source':'keyboard-invalid', 'key':None}
    key=QT_SPECIAL.get(qt)
    if key is None and (65 <= qt <= 90 or 48 <= qt <= 57):
        key=chr(qt)
    return {'source':'keyboard', 'key':key}


def autocatch_input_profile_preflight(path=DEFAULT_CONFIG):
    """Validate the saved active Azahar bindings needed by CATCH ALL.

    This is configuration evidence only; the existing focused input and
    inventory-consumption guards remain separate runtime protections.  The
    returned mapping intentionally contains only the five controls the worker
    can currently emit, never the user's unrelated controller configuration.
    """
    try:
        section=_read_controls(path)
        index,prefix,name=_active_profile_section(section)
    except (OSError, configparser.Error, ValueError) as exc:
        return {'state':'UNKNOWN', 'reason':str(exc), 'config_path':str(path),
                'profile_index':None, 'profile_name':None,
                'required_controls':list(AUTOCATCH_REQUIRED_BUTTONS),
                'expected_mappings':dict(AUTOCATCH_EXPECTED_KEYS),
                'actual_mappings':{}, 'controls':{}, 'signature':None}

    controls={}
    actual={}
    seen={}
    for button in AUTOCATCH_REQUIRED_BUTTONS:
        expected=AUTOCATCH_EXPECTED_KEYS[button]
        raw=section.get(prefix+'button_'+button.lower(), '')
        parsed=_binding_description(raw.strip('"')) if raw else {'source':'unbound','key':None}
        actual_value=(parsed['key'] if parsed['source']=='keyboard' and parsed['key'] is not None
                      else parsed['source'])
        actual[button]=actual_value
        if parsed['source'] != 'keyboard':
            status='INVALID'; reason=f'{button} is {parsed["source"]}, expected keyboard {expected}'
        elif parsed['key'] is None:
            status='INVALID'; reason=f'{button} has unsupported keyboard binding, expected keyboard {expected}'
        elif parsed['key'] != expected:
            status='INVALID'; reason=f'{button} expected keyboard {expected}, active profile maps {parsed["key"]}'
        else:
            status='READY'; reason=''
            seen.setdefault(parsed['key'], []).append(button)
        controls[button]={'expected':'keyboard '+expected,
                          'actual':('keyboard '+parsed['key'] if parsed['source']=='keyboard' and parsed['key'] else parsed['source']),
                          'state':status, 'reason':reason}
    for key, buttons in seen.items():
        if len(buttons) > 1:
            for button in buttons:
                controls[button]['state']='INVALID'
                controls[button]['reason']=f'duplicate required keyboard binding {key}: '+', '.join(buttons)
    state='READY' if all(row['state']=='READY' for row in controls.values()) else 'INVALID'
    failed=[button for button,row in controls.items() if row['state']!='READY']
    signature_data={'profile_index':index, 'profile_name':name,
                    'actual_mappings':actual,
                    'required_controls':list(AUTOCATCH_REQUIRED_BUTTONS)}
    signature=hashlib.sha256(json.dumps(signature_data,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    reason=('all required keyboard bindings match the CATCH ALL input contract'
            if state=='READY' else '; '.join(controls[button]['reason'] for button in failed))
    return {'state':state, 'reason':reason, 'config_path':str(path),
            'profile_index':index, 'profile_name':name,
            'required_controls':list(AUTOCATCH_REQUIRED_BUTTONS),
            'expected_mappings':dict(AUTOCATCH_EXPECTED_KEYS),
            'actual_mappings':actual, 'controls':controls,
            'failed_controls':failed, 'signature':signature}

def active_keyboard_mapping(path=DEFAULT_CONFIG, require_all=True):
    section=_read_controls(path)
    index,prefix,name=_active_profile_section(section)
    result={'index':index,'name':name,'buttons':{}}
    for button in BUTTONS:
        value=section[prefix+'button_'+button.lower()].strip('"')
        fields=dict(part.split(':',1) for part in value.split(',') if ':' in part)
        if fields.get('engine') != 'keyboard':
            if not require_all:continue
            raise ValueError(f'{button} is not a keyboard binding in active profile {result["name"]}')
        qt=int(fields['code'])
        key=QT_SPECIAL.get(qt)
        if key is None and (65 <= qt <= 90 or 48 <= qt <= 57):key=chr(qt)
        if key is None:raise ValueError(f'Unsupported Qt key {qt} for {button}')
        result['buttons'][button]=key
    if len(set(result['buttons'].values())) != len(result['buttons']):
        raise ValueError('Duplicate keyboard bindings in active profile')
    return result
