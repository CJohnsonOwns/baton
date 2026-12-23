"""Baton: a live desktop tool any agent session can call. The plan is a checklist on screen,
and the checklist is the controls."""
import os
from pathlib import Path

__version__ = "0.6.0"

ROOT = Path(__file__).resolve().parent.parent
# Where settings, memory and logs live. Tests point this somewhere else, so they can run beside the real one.
HOME = Path(os.environ.get("BATON_HOME") or ROOT)
