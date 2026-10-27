"""Point d'entrée : ``python -m cscom``."""

from __future__ import annotations

import sys

from cscom.app import run

if __name__ == "__main__":
    sys.exit(run())
