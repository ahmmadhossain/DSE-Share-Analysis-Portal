"""Make `dse_core` and `app` importable when a script is run directly (python scripts/xxx.py)."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("core", "backend"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)
