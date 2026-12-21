"""One executable, several surfaces.

The packaged build ships two entry points from this module:

    TocMemex.exe        windowed; opens the desktop window
    TocMemexCLI.exe     console; used for ingest children and MCP clients

Both dispatch on the first argument:

    (none) / options   default surface        TocMemex.exe --port 9000
    mcp                MCP server (stdio)     TocMemexCLI.exe mcp
    web                web API only           TocMemexCLI.exe web --port 8791
    curator            maintenance pass       TocMemexCLI.exe curator run --once
    <cli command>      ingest / search / ...  TocMemexCLI.exe ingest file.pdf

The default surface differs per executable: with no command the GUI build
opens the window (so `--port` and friends still reach the launcher), and the
console build runs the library CLI. ``ingest`` and the other library
commands always fall through to ``app.cli``, so the command surface a
developer knows from ``python -m app.cli`` is unchanged. This is what lets
the ingest child spawner call a real executable instead of
``sys.executable -m app.cli``, which does not exist inside a frozen bundle.
"""

from __future__ import annotations

import sys

_COMMANDS = {"desktop", "mcp", "web", "curator"}
_CLI_COMMANDS = {
    "init",
    "ingest",
    "stats",
    "provenance",
    "overview",
    "docs",
    "doc",
    "toc",
    "search",
    "read",
    "ask",
    "reindex",
    "images",
    "backfill-simhash",
    "baseline",
    "anchor-ids",
    "collections",
    "toc-review",
}


def main(argv: list[str] | None = None, default: str = "desktop") -> int:
    """Dispatch ``argv``; ``default`` is the surface when there is no command.

    ``default="desktop"`` for TocMemex.exe, ``default="cli"`` for
    TocMemexCLI.exe and the ``toc-memex`` console script.
    """
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else ""

    if command in _COMMANDS:
        return _run(command, argv[1:])
    if command in _CLI_COMMANDS:
        from .cli import main as cli_main

        return cli_main(argv)
    if command.startswith("-") or not command:
        return _run(default, argv)
    # An unknown first word: the CLI gives the clearest error ("invalid
    # choice"), and every command it accepts is already handled above.
    from .cli import main as cli_main

    return cli_main(argv)


def _run(surface: str, argv: list[str]) -> int:
    if surface == "desktop":
        from .desktop import main as desktop_main

        return desktop_main(argv)
    if surface == "mcp":
        from .mcp_server import main as mcp_main

        return mcp_main(argv)
    if surface == "web":
        from .web_api import main as web_main

        return web_main(argv)
    if surface == "curator":
        from .curator import main as curator_main

        return curator_main(argv)
    from .cli import main as cli_main

    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
