# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Toc Memex desktop build (onedir).

Build from the repository root:

    .venv\\Scripts\\pyinstaller.exe packaging\\tocmemex.spec --noconfirm

Produces ``dist/TocMemex/`` containing:

    TocMemex.exe        windowed launcher (app.main, no console)
    TocMemexCLI.exe     console companion (ingest children, MCP, curator)
    _internal/          Python runtime, dependencies, app/web_dist, vendor

Why onedir and two executables
------------------------------
The ingest queue runs each parse in a *detached child process*. A onefile
build would re-extract the whole bundle for every child, and a windowed
``sys.executable`` has no usable stdio. So: one shared ``_internal`` tree,
one GUI exe, one console exe that the child spawner and MCP clients use
(``app.runtime.cli_argv`` / ``mcp_command``).
"""

from __future__ import annotations

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent

# ── data files ────────────────────────────────────────────────────────────
datas = [
    # The Vue bundle the web API serves when no web/dist exists.
    (str(ROOT / "app" / "web_dist"), "app/web_dist"),
    # The standalone inspector UI (shipped, not always used, but tiny).
    (str(ROOT / "app" / "inspector_ui"), "app/inspector_ui"),
    (str(ROOT / "LICENSE"), "."),
]
# jieba loads its dictionary from package data at runtime.
datas += collect_data_files("jieba")
datas += collect_data_files("pypdfium2")
datas += collect_data_files("pdfplumber")

hiddenimports = [
    # Entry points and lazy imports the static analysis cannot see.
    "app.main",
    "app.desktop",
    "app.cli",
    "app.web_api",
    "app.mcp_server",
    "app.curator",
    "app.inspector",
    "app.db",
    "app.ingest.pipeline",
    "app.ingest.jobs",
    "app.ingest.word",
    "app.ingest.docx_direct",
    "app.ocr.providers.paddle",
    "app.ocr.providers.mistral",
    "app.ocr.providers.mineru",
    "app.ocr.providers.azure",
    # SQLAlchemy imports its async DBAPI by string at engine creation.
    "aiosqlite",
    "greenlet",
    "sqlalchemy.dialects.sqlite.aiosqlite",
    "sqlalchemy.dialects.sqlite.pysqlite",
    "sqlalchemy.ext.asyncio",
    # uvicorn resolves loop/protocol implementations by name.
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    # pywebview's Windows backend is chosen at runtime.
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    # MCP transports are selected by --transport.
    "mcp.server.stdio",
    "mcp.server.streamable_http",
]
hiddenimports += collect_submodules("vendor.pageindex")

# ── binaries / excludes ───────────────────────────────────────────────────
binaries = []
excludes = [
    # Never ship the test/build toolchain.
    "pytest",
    "pytest_asyncio",
    "reportlab",
    "PyInstaller",
    "tkinter",
    "matplotlib",
    "numpy",
    "pandas",
]

common = dict(
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# ── GUI executable ────────────────────────────────────────────────────────
gui = Analysis([str(ROOT / "packaging" / "entry_desktop.py")], **common)
gui_pyz = PYZ(gui.pure, gui.zipped_data)
gui_exe = EXE(
    gui_pyz,
    gui.scripts,
    [],
    exclude_binaries=True,
    name="TocMemex",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,          # windowed: no black console on launch
    icon=str(ROOT / "assets" / "icon.ico"),
    version=None,
)

# ── console companion ─────────────────────────────────────────────────────
cli = Analysis([str(ROOT / "packaging" / "entry_cli.py")], **common)
cli_pyz = PYZ(cli.pure, cli.zipped_data)
cli_exe = EXE(
    cli_pyz,
    cli.scripts,
    [],
    exclude_binaries=True,
    name="TocMemexCLI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    icon=str(ROOT / "assets" / "icon.ico"),
    version=None,
)

coll = COLLECT(
    gui_exe,
    gui.binaries,
    gui.zipfiles,
    gui.datas,
    cli_exe,
    cli.binaries,
    cli.zipfiles,
    cli.datas,
    strip=False,
    upx=False,
    name="TocMemex",
)
