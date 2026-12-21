"""One executable, several surfaces.

The packaged build ships two entry points from this module:

    TocMemex.exe        windowed; no arguments opens the desktop window
    TocMemexCLI.exe     console; used for ingest children and MCP clients

Both dispatch on the first argument:

    (none)        desktop window          TocMemex.exe
    mcp           MCP server (stdio)      TocMemexCLI.exe mcp
    web           web API only            TocMemexCLI.exe web --port 8791
    curator       maintenance pass        TocMemexCLI.exe curator run --once
    <cli command> ingest / search / ...   TocMemexCLI.exe ingest file.pdf

``ingest`` and the other library commands fall through to ``app.cli``, so the
command surface a developer knows from ``python -m app.cli`` is unchanged.
This is what lets the ingest child spawner call a real executable instead of
``sys.executable -m app.cli``, which does not exist inside a frozen bundle.
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else ""

    if command in ("", "desktop"):
        from .desktop import main as desktop_main

        return desktop_main(argv[1:] if command else argv)

    if command == "mcp":
        from .mcp_server import main as mcp_main

        return mcp_main(argv[1:])

    if command == "web":
        from .web_api import main as web_main

        return web_main(argv[1:])

    if command == "curator":
        from .curator import main as curator_main

        return curator_main(argv[1:])

    # ``ingest``, ``init``, ``search`` … — the library CLI.
    from .cli import main as cli_main

    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
