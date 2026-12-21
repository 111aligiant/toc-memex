"""Where the app runs from, where its data lives, and how it re-invokes itself.

Three facts every entry point needs, and which differ between a source
checkout and a packaged Windows build:

* **Is this a frozen executable?**  PyInstaller sets ``sys.frozen``; a
  packaged build has no Python interpreter to hand to a child process and no
  source tree to use as ``cwd``.
* **Where is the library?**  In a source checkout it is ``./data`` (the
  documented developer layout, and what ``start-web.bat`` uses). A packaged
  build must never keep user data next to the executable: installers put the
  program under ``Program Files`` (read-only for a normal user) and an
  upgrade or uninstall would take the library with it. There the library is
  ``%LOCALAPPDATA%\\TocMemex``.
* **How do I start another copy of myself?**  ``python -m app.cli`` in a
  checkout; ``TocMemexCLI.exe`` in a packaged build, because a windowed
  ``TocMemex.exe`` has no usable stdio for a headless ingest child.

Everything here is deliberately import-free of the heavy stack (no
SQLAlchemy, FastAPI or MCP) so the launcher can use it before deciding which
of those it needs.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Name of the windowed executable and of the console companion produced by
# ``packaging/tocmemex.spec``. Kept here so the launcher, the ingest child
# spawner and the docs cannot drift apart.
DESKTOP_EXE = "TocMemex.exe"
CLI_EXE = "TocMemexCLI.exe"


def is_frozen() -> bool:
    """True when running from a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def install_dir() -> Path:
    """Directory holding the executable (frozen) or the repository (source)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def default_data_dir() -> Path:
    """The library location when no setting overrides it.

    ``TOCMEMEX_HOME`` lets an operator (or a test) relocate the whole home
    without touching the database path separately. The source-checkout
    default stays the relative ``data`` the README documents, so developer
    workflows and ``start-web.bat`` are unchanged.
    """
    override = os.environ.get("TOCMEMEX_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    if is_frozen():
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / "TocMemex"
        return Path.home() / "TocMemex"
    return Path("data")


def default_db_path() -> Path:
    return default_data_dir() / "tocmemex.db"


def env_file_candidates() -> tuple[Path, ...]:
    """``.env`` locations, later files taking precedence (pydantic order).

    A source checkout keeps reading ``./.env`` exactly as before. A packaged
    build reads the install directory's ``.env`` (useful for a shared
    deployment) and then the per-user one, which wins.
    """
    candidates: list[Path] = []
    if is_frozen():
        candidates.append(install_dir() / ".env")
        candidates.append(default_data_dir() / "config" / ".env")
    else:
        candidates.append(Path(".env"))
    return tuple(candidates)


def cli_argv(*args: str) -> list[str]:
    """Command that runs the CLI surface (``app.cli``) with ``args``.

    Frozen: the console companion executable, whose first argument selects
    the command. Source: this interpreter, ``-m app.cli``. Used by the
    ingest child spawner so a packaged build never tries to run "Python".
    """
    if is_frozen():
        exe = Path(sys.executable)
        # A frozen ingest child is normally started by the windowed desktop
        # executable, which has no console. Prefer the sibling console build
        # so stdout/stderr and Ctrl+C semantics stay sane for `mcp`.
        companion = exe.with_name(CLI_EXE)
        if companion.is_file():
            exe = companion
        return [str(exe), *args]
    return [sys.executable, "-m", "app.cli", *args]


def mcp_command() -> str:
    """Human-facing command for an MCP client config on this install."""
    if is_frozen():
        exe = Path(sys.executable)
        companion = exe.with_name(CLI_EXE)
        if companion.is_file():
            exe = companion
        return f'"{exe}" mcp'
    return "toc-memex-mcp"


def child_working_dir() -> Path:
    """``cwd`` for detached children.

    In a source checkout the repository root, so ``-m app.cli`` and the
    project ``.env`` resolve as they do for the server. A frozen build has no
    source tree; the data dir is stable, writable and always exists.
    """
    if is_frozen():
        return default_data_dir()
    return install_dir()
