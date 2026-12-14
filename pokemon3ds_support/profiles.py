"""Version-specific evidence profiles. Unlisted builds have no memory support."""
import json
from pathlib import Path

PROFILE_DIRECTORY=Path(__file__).with_suffix('')
XY_STARTER_PROFILES=frozenset(('XY_X_1.5','XY_Y_1.5'))

def is_xy_starter_profile(value):
    name=value.get('id') if isinstance(value,dict) else value
    return name in XY_STARTER_PROFILES

def load_profile(name):
    if name not in ('XY_X_1.0',*XY_STARTER_PROFILES):
        raise ValueError('No verified memory profile for '+str(name))
    return json.loads((PROFILE_DIRECTORY/(name+'.json')).read_text())
