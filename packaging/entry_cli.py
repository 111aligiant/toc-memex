"""PyInstaller entry script for TocMemexCLI.exe (console companion).

Used by the ingest child spawner (``app.runtime.cli_argv``), by MCP clients
(``TocMemexCLI.exe mcp``), and by anyone who wants the CLI without Python.
"""

from __future__ import annotations

import multiprocessing
import sys
from pathlib import Path

if __name__ == "__main__":
    multiprocessing.freeze_support()
    here = Path(sys.executable).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))

    from app.main import main

    raise SystemExit(main(default="cli"))
