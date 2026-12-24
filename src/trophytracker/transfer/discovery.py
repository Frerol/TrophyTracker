"""Default locations for the explicit legacy import workflow."""
import os
from pathlib import Path
import sys

LEGACY_VAULT_SERVICE = "Retrocheevos"


def discover_legacy_database() -> Path:
    """Suggest the first existing database, or the primary legacy location."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    installed = Path(base) / "Retrocheevos" if base else Path.home() / ".retrocheevos"
    roots = [installed]
    if not getattr(sys, "frozen", False):
        roots.insert(0, Path(__file__).resolve().parents[3])
    candidates = [root / "database" / "retrocheevos.db" for root in roots]
    return next((path for path in candidates if path.is_file()), candidates[0])
