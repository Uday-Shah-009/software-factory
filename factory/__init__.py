"""Local software factory."""
from pathlib import Path
__version__ = (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="utf-8").strip() if (Path(__file__).resolve().parents[1] / "VERSION").is_file() else "0+unknown"
