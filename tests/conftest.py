"""Make the panel modules importable from the repository root."""
import sys
from pathlib import Path

PANEL = Path(__file__).resolve().parents[1] / "panel"
if str(PANEL) not in sys.path:
    sys.path.insert(0, str(PANEL))
