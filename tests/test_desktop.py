"""Packaged-build behaviour: runtime paths, dispatch, first launch, launcher.

These tests never open a window or start a real server. They pin the
contracts the packaged build depends on:

* ``app.runtime`` picks the right library location and the right way to
  re-invoke the CLI, frozen or not;
* ``app.main`` dispatches a first argument to the matching surface;
* a missing database is created (with namespaces) instead of an error;
* the launcher reuses a healthy server, avoids a foreign port, and refuses a
  second instance for the same library.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app import main as dispatch
from app import runtime


# ── runtime ───────────────────────────────────────────────────────────────


def test_source_checkout_keeps_relative_data_dir(monkeypatch):
    monkeypatch.delenv("TOCMEMEX_HOME", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert runtime.is_frozen() is False
    assert runtime.default_data_dir() == Path("data")
    assert runtime.default_db_path() == Path("data/tocmemex.db")
    assert runtime.env_file_candidates() == (Path(".env"),)


def test_frozen_build_uses_localappdata(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "TocMemex.exe"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.delenv("TOCMEMEX_HOME", raising=False)
    assert runtime.is_frozen() is True
    assert runtime.default_data_dir() == tmp_path / "Local" / "TocMemex"
    assert runtime.default_db_path() == tmp_path / "Local" / "TocMemex" / "tocmemex.db"
    assert runtime.install_dir() == tmp_path
    # The install dir is read-only under Program Files; config lives per user.
    assert runtime.env_file_candidates()[-1] == (
        tmp_path / "Local" / "TocMemex" / "config" / ".env"
    )
    assert runtime.child_working_dir() == tmp_path / "Local" / "TocMemex"
    # A caller that resolved its own data dir gets that as cwd, so a library
    # started with --data-dir does not fall back to the default home.
    assert runtime.child_working_dir(tmp_path / "elsewhere") == tmp_path / "elsewhere"


def test_home_override_wins(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("TOCMEMEX_HOME", str(tmp_path / "custom"))
    assert runtime.default_data_dir() == tmp_path / "custom"


def test_frozen_cli_argv_prefers_console_companion(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "TocMemex.exe"))
    (tmp_path / "TocMemexCLI.exe").write_bytes(b"MZ")
    argv = runtime.cli_argv("ingest", "a.pdf", "--job-id", "j1")
    assert argv[0] == str(tmp_path / "TocMemexCLI.exe")
    assert argv[1:] == ["ingest", "a.pdf", "--job-id", "j1"]
    assert runtime.mcp_command().endswith("TocMemexCLI.exe\" mcp")


def test_source_cli_argv_uses_the_windowless_interpreter(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    argv = runtime.cli_argv("ingest", "a.pdf")
    assert argv[0] == runtime.windowless_python()
    assert argv[1:3] == ["-m", "app.cli"]
    assert runtime.mcp_command() == "toc-memex-mcp"


def test_windowless_python_prefers_pythonw_on_windows(monkeypatch, tmp_path):
    if sys.platform != "win32":
        assert runtime.windowless_python() == sys.executable
        return
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    (tmp_path / "pythonw.exe").write_bytes(b"MZ")
    assert runtime.windowless_python() == str(tmp_path / "pythonw.exe")
    (tmp_path / "pythonw.exe").unlink()
    assert runtime.windowless_python() == str(tmp_path / "python.exe")


def test_settings_default_to_runtime_paths(monkeypatch, tmp_path):
    from app.config import Settings

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("TOCMEMEX_HOME", raising=False)
    monkeypatch.delenv("TOCMEMEX_DB_PATH", raising=False)
    monkeypatch.delenv("TOCMEMEX_DATA_DIR", raising=False)
    settings = Settings()
    assert settings.tocmemex_data_dir == tmp_path / "TocMemex"
    assert settings.tocmemex_db_path == tmp_path / "TocMemex" / "tocmemex.db"


def test_frozen_build_does_not_read_stale_dist_metadata(monkeypatch):
    """PyInstaller bundles whatever *.dist-info it finds; the version must not."""
    import importlib

    import app

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    try:
        reloaded = importlib.reload(app)
        assert reloaded.__version__ == app._FALLBACK_VERSION
    finally:
        monkeypatch.delattr(sys, "frozen", raising=False)
        importlib.reload(app)


def test_pyproject_version_matches_the_fallback():
    import tomllib

    from pathlib import Path

    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    with pyproject.open("rb") as handle:
        declared = tomllib.load(handle)["project"]["version"]
    import app

    assert declared == app._FALLBACK_VERSION


# ── dispatch ──────────────────────────────────────────────────────────────


def test_main_dispatches_each_surface(monkeypatch):
    calls: list[tuple[str, list[str]]] = []

    def recorder(name):
        def _main(argv=None):
            calls.append((name, list(argv or [])))
            return 0

        return _main

    import app.cli
    import app.curator
    import app.desktop
    import app.mcp_server
    import app.web_api

    monkeypatch.setattr(app.desktop, "main", recorder("desktop"))
    monkeypatch.setattr(app.mcp_server, "main", recorder("mcp"))
    monkeypatch.setattr(app.web_api, "main", recorder("web"))
    monkeypatch.setattr(app.curator, "main", recorder("curator"))
    monkeypatch.setattr(app.cli, "main", recorder("cli"))

    assert dispatch.main([]) == 0
    assert dispatch.main(["mcp", "--transport", "stdio"]) == 0
    assert dispatch.main(["web", "--port", "9000"]) == 0
    assert dispatch.main(["curator", "run", "--once"]) == 0
    assert dispatch.main(["ingest", "a.pdf"]) == 0
    # Options with no command reach the default surface (the GUI launcher),
    # and the console build's default is the CLI.
    assert dispatch.main(["--no-window"]) == 0
    assert dispatch.main([], default="cli") == 0
    assert calls == [
        ("desktop", []),
        ("mcp", ["--transport", "stdio"]),
        ("web", ["--port", "9000"]),
        ("curator", ["run", "--once"]),
        ("cli", ["ingest", "a.pdf"]),
        ("desktop", ["--no-window"]),
        ("cli", []),
    ]


# ── first launch ──────────────────────────────────────────────────────────


def test_ensure_library_creates_database_and_namespaces(tmp_path):
    import sqlite3

    from app.web_api import ensure_library

    db_path = tmp_path / "lib" / "tocmemex.db"
    assert ensure_library(db_path) is True
    assert db_path.is_file()
    with sqlite3.connect(db_path) as connection:
        names = {
            row[0]
            for row in connection.execute("SELECT id FROM namespaces").fetchall()
        }
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    assert {"shared", "human"} <= names
    assert {"documents", "ingest_jobs", "toc_nodes"} <= tables
    # Second call is a no-op, not an error.
    assert ensure_library(db_path) is False


def test_health_endpoint_reports_install_facts(tmp_path):
    from fastapi.testclient import TestClient

    from app.web_api import create_app

    db_path = tmp_path / "tocmemex.db"
    app = create_app(db_path, tmp_path, None)
    with TestClient(app) as client:
        payload = client.get("/api/health").json()
    assert payload["ok"] is True
    assert payload["packaged"] is False
    assert Path(payload["dbPath"]) == db_path.resolve()
    assert Path(payload["dataDir"]) == tmp_path.resolve()
    assert payload["mcpCommand"] == "toc-memex-mcp"


def test_launcher_writes_a_log_file(tmp_path):
    from app.desktop import _configure_logging

    log_path = _configure_logging(tmp_path)
    assert log_path == tmp_path / "logs" / "tocmemex.log"
    import logging

    logging.getLogger("app.test").warning("diagnostic line")
    for handler in logging.getLogger().handlers:
        handler.flush()
    assert "diagnostic line" in log_path.read_text(encoding="utf-8")


def test_windowed_build_gets_usable_std_streams(monkeypatch):
    """A GUI-subsystem exe has sys.stdout/stderr = None; printing must not raise."""
    import app.desktop as desktop

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    desktop._ensure_std_streams()
    assert sys.stdout is not None and sys.stderr is not None
    print("no AttributeError")
    sys.stderr.write("no AttributeError\n")


# ── launcher ──────────────────────────────────────────────────────────────


def test_single_instance_is_exclusive_per_library(tmp_path):
    from app.desktop import SingleInstance, _mutex_name

    name = _mutex_name(tmp_path / "lib-a")
    assert name == _mutex_name(tmp_path / "lib-a")
    assert name != _mutex_name(tmp_path / "lib-b")

    first = SingleInstance(name)
    second = SingleInstance(name)
    try:
        assert first.acquire() is True
        if sys.platform == "win32":
            assert second.acquire() is False
    finally:
        first.release()
        second.release()


def test_choose_port_skips_a_busy_port():
    import socket

    from app.desktop import choose_port

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        taken = busy.getsockname()[1]
        chosen = choose_port(taken)
        assert chosen != taken


def test_launcher_reuses_an_existing_health_server(monkeypatch, tmp_path):
    """A second launch on a live Toc Memex port must not start a new server."""
    from app import desktop

    monkeypatch.setattr(
        desktop, "health", lambda *a, **k: {"ok": True, "version": "0.3.0"}
    )
    started: list[bool] = []
    monkeypatch.setattr(desktop, "_run_window", lambda url, title: started.append(True))
    monkeypatch.setattr(
        desktop, "build_service", lambda *a: pytest.fail("must not build a server")
    )
    monkeypatch.setattr(desktop, "_backup_before_start", lambda *a: None)

    from app.config import Settings

    settings = Settings(tocmemex_db_path=tmp_path / "db", tocmemex_data_dir=tmp_path)
    code = desktop._main_locked(
        _args(tmp_path), tmp_path / "db", tmp_path, settings, runtime, "0.3.0"
    )
    assert code == 0
    assert started == [True]


def test_launcher_picks_a_new_port_when_the_preferred_one_is_foreign(
    monkeypatch, tmp_path
):
    from app import desktop

    # The preferred port answers, but not as Toc Memex -> choose another.
    monkeypatch.setattr(desktop, "health", lambda port, host="127.0.0.1", timeout=1.5: None)
    monkeypatch.setattr(desktop, "choose_port", lambda preferred, host="127.0.0.1": 9999)
    monkeypatch.setattr(desktop, "wait_for_health", lambda port, timeout=0: {"ok": True})
    monkeypatch.setattr(desktop, "_backup_before_start", lambda *a: None)
    monkeypatch.setattr(desktop, "build_service", lambda *a: object())
    monkeypatch.setattr(desktop, "_serve", lambda *a: None)
    shown: list[str] = []
    monkeypatch.setattr(desktop, "_run_window", lambda url, title: shown.append(url))

    from app.config import Settings

    settings = Settings(tocmemex_db_path=tmp_path / "db", tocmemex_data_dir=tmp_path)
    code = desktop._main_locked(
        _args(tmp_path), tmp_path / "db", tmp_path, settings, runtime, "0.3.0"
    )
    assert code == 0
    assert shown == ["http://127.0.0.1:9999/"]


def test_second_launch_with_no_window_does_not_open_a_window(monkeypatch, tmp_path):
    """--no-window must mean no window on every path, including the
    single-instance hand-off (otherwise a scripted launch hangs forever)."""
    from app import desktop

    monkeypatch.setattr(desktop, "health", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(
        desktop, "_run_window", lambda *a: pytest.fail("must not open a window")
    )

    from app.config import Settings

    settings = Settings(tocmemex_db_path=tmp_path / "db", tocmemex_data_dir=tmp_path)
    args = _args(tmp_path)
    args.no_window = True
    assert desktop._reuse_or_fail(args, tmp_path, settings) == 0

    # With a window allowed, the same path focuses the running instance.
    shown: list[str] = []
    monkeypatch.setattr(desktop, "_run_window", lambda url, title: shown.append(url))
    args.no_window = False
    assert desktop._reuse_or_fail(args, tmp_path, settings) == 0
    assert shown == ["http://127.0.0.1:8791/"]


def test_second_launch_without_a_responding_instance_reports_an_error(
    monkeypatch, tmp_path
):
    from app import desktop

    monkeypatch.setattr(desktop, "health", lambda *a, **k: None)
    messages: list[str] = []
    monkeypatch.setattr(
        desktop, "_show_error", lambda title, message: messages.append(title)
    )
    from app.config import Settings

    settings = Settings(tocmemex_db_path=tmp_path / "db", tocmemex_data_dir=tmp_path)
    assert desktop._reuse_or_fail(_args(tmp_path), tmp_path, settings) == 1
    assert messages == ["Toc Memex 已在运行"]


def _args(tmp_path: Path):
    from types import SimpleNamespace

    return SimpleNamespace(
        port=8791, host="127.0.0.1", no_window=False, browser=False
    )
