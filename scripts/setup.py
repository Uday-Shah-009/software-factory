"""Moved: the installer is now `python setup.py` at the project root. This shim forwards to it."""
import runpy, sys
from pathlib import Path
sys.argv[0] = str(Path(__file__).resolve().parents[1] / "setup.py")
runpy.run_path(sys.argv[0], run_name="__main__")
