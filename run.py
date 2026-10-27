"""Lancement en développement : python run.py"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from cscom.app import run  # noqa: E402

if __name__ == "__main__":
    sys.exit(run())
