# SPDX-License-Identifier: GPL-3.0-or-later
"""Open in Blender's Text Editor and Run Script. Safe to rerun after edits."""
import importlib
import sys
from pathlib import Path

# Set this path if the script was pasted rather than opened from disk.
ROOT = Path('/home/mc/Dokumente/GitHub/blender-codex')
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if 'codex_blender' in sys.modules:
    module = sys.modules['codex_blender']
    if module._registered:
        module.unregister()
    importlib.reload(module)
else:
    module = importlib.import_module('codex_blender')
module.register()
print('Codex loaded: 3D View → N → Codex')
