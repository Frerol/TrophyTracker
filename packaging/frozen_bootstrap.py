"""PyInstaller runtime hook for bundled resource roots and packaged paths."""
from __future__ import annotations

from pathlib import Path
import sys

_bundle = getattr(sys, "_MEIPASS", None)
if _bundle:
    _root = Path(_bundle)
    for _candidate in (_root, _root / "assets", _root / "tools"):
        if _candidate.is_dir():
            _text = str(_candidate)
            if _text not in sys.path:
                sys.path.insert(0, _text)
    from trophytracker.paths import resolve_paths

    resolve_paths(packaged=True)
