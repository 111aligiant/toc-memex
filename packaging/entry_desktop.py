"""PyInstaller entry script for the windowed TocMemex.exe.

PyInstaller needs a real script file (not ``-m app.main``). All behaviour
lives in ``app.main``; this only makes sure the bundle's own directory is
importable when the frozen runtime did not add it itself.
"""

from __future__ import annotations

import multiprocessing
import sys
from pathlib import Path

if __name__ == "__main__":
    # A frozen app that uses multiprocessing (PyInstaller's own child
    # bootstrap) must freeze support before anything else starts.
    multiprocessing.freeze_support()
    here = Path(sys.executable).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))

    from app.main import main

    raise SystemExit(main())
