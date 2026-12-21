"""Toc Memex package.

The runtime version comes from the installed distribution so the MCP
handshake, backups and ``--version`` all report the same number as
``pyproject.toml``. The fallback covers a source checkout that was never
installed; it must be bumped with ``pyproject.toml``.

A frozen build must NOT read distribution metadata: PyInstaller copies
whatever ``*.dist-info`` it finds in site-packages, which is the version of
the editable install used to build — not the version of the code in the
bundle. ``_FALLBACK_VERSION`` is the single source of truth there.
"""

from importlib.metadata import PackageNotFoundError, version

from . import runtime

_FALLBACK_VERSION = "0.3.0"

if runtime.is_frozen():
    __version__ = _FALLBACK_VERSION
else:
    try:
        __version__ = version("toc-memex")
    except PackageNotFoundError:  # running from a source tree without an install
        __version__ = _FALLBACK_VERSION
