"""Optional target-specific settings stay with the local observation exports."""

import json
from pathlib import Path

EXPORTS = Path(__file__).resolve().parents[1] / "exports"
try:
    PROFILE = json.loads((EXPORTS / "local_focus.json").read_text())
except FileNotFoundError:
    PROFILE = {}
TIC = PROFILE.get("tic")
