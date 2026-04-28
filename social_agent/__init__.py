"""Source-layout import shim for running `python -m social_agent` from a fresh checkout."""
from pathlib import Path
_src_pkg = Path(__file__).resolve().parent.parent / "src" / "social_agent"
__path__ = [str(_src_pkg)]
__version__ = "0.1.0"
