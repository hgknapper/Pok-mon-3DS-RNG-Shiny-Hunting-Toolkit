#!/usr/bin/env python3
"""Install a per-user shortcut; no root access or emulator changes."""
from pathlib import Path
import os
root = Path(__file__).resolve().parent
# Desktop Exec quoting has its own syntax (not shell expansion).
def quoted(value):
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$').replace('%', '%%') + '"'
target = Path(os.environ.get('XDG_DATA_HOME', Path.home()/'.local/share'))/'applications/pokemon3ds-toolkit.desktop'
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text('[Desktop Entry]\nType=Application\nName=Pokémon 3DS Toolkit\nComment=RNG and shiny hunting toolkit\nExec='+quoted(root/'launch.sh')+'\nTerminal=false\nIcon=applications-games\nCategories=Game;\n')
print('Installed shortcut:',target)
