"""English Gen 6 ability IDs from the existing 3DSRNGTool English resource.
Names describe the decoded PK6 ability, not a guess based on species.
"""
import json
from pathlib import Path

_NAMES = json.loads((Path(__file__).parent / 'data/ability_names_gen6.json').read_text())

def ability_name(value):
    if type(value) is not int:
        return 'Unknown ability'
    return _NAMES.get(str(value), f'Unknown ability (#{value})')
