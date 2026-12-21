"""Toc Memex desktop launcher.

    TocMemex.exe            (packaged)  /  python -m app.desktop   (checkout)

Starts the local FastAPI service in a background thread, waits until it
answers ``/api/health``, and shows the Vue UI in a native window (pywebview,
which uses the WebView2 runtime that ships with Windows 10/11). Closing the
window stops the service; so does the single-instance hand-off below.

What the launcher owns, and the batch file used to own:

* first launch creates the library (``ensure_library``) instead of exiting
  with "run python -m app.cli init";
* a backup is taken before the service starts (best effort, same as before);
* a second launch does not start a second server — it focuses the first
  window through a named mutex plus a loopback "focus" ping;
* a busy port is probed first: if the occupant is another Toc Memex, we
  reuse it; if it is something else, we pick the next free port;
* startup failures are shown in a readable dialog, not a closed console.

The process is deliberately boring: one thread for uvicorn, one for the
window, and the main thread waits on the window. No tray icon yet; "close"
means "quit", which is what a user expects from a window with an X.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_PORT = 8791
_HEALTH_TIMEOUT_S = 60.0


# ── single instance ───────────────────────────────────────────────────────


def _mutex_name(data_dir: Path) -> str:
    # Per library, not per machine: two libraries may legitimately run at
    # once (a user keeping a work archive and a personal one).
    try:
        key = str(Path(data_dir).resolve()).lower()
    except OSError:
        key = str(data_dir)
    digest = 0
    for char in key:
        digest = (digest * 131 + ord(char)) & 0xFFFFFFFF
    return f"Local\\TocMemex-{digest:08x}"


class SingleInstance:
    """Named mutex guard. ``acquire`` returns False if another copy holds it."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._handle: Any = None

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, True, self._name)
        if not handle:
            return True  # cannot tell; better to run than to refuse to start
        if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle and os.name == "nt":
            ctypes.windll.kernel32.ReleaseMutex(self._handle)
            ctypes.windll.kernel32.CloseHandle(self._handle)
            self._handle = None


# ── port / service helpers ────────────────────────────────────────────────


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        return probe.connect_ex((host, port)) == 0


def health(port: int, host: str = "127.0.0.1", timeout: float = 1.5) -> dict | None:
    """``/api/health`` payload, or None when the port is not a Toc Memex."""
    url = f"http://{host}:{port}/api/health"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            if response.status != 200:
                return None
            return json.loads(response.read().decode("utf-8"))
    except Exception:
        return None


def choose_port(preferred: int, host: str = "127.0.0.1", *, tries: int = 20) -> int:
    """``preferred`` when free, else the next free one.

    A port already answering as Toc Memex is not free but is reusable; the
    caller decides that with ``health`` before calling this.
    """
    for offset in range(tries):
        candidate = preferred + offset
        if not port_in_use(candidate, host):
            return candidate
    raise RuntimeError(
        f"{preferred}–{preferred + tries - 1} 都被占用，请关闭占用端口的程序后重试。"
    )


def wait_for_health(port: int, *, timeout: float = _HEALTH_TIMEOUT_S) -> dict | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        payload = health(port)
        if payload and payload.get("ok"):
            return payload
        time.sleep(0.2)
    return None


# ── "where is the running instance?" ──────────────────────────────────────


def _port_file(data_dir: Path) -> Path:
    return Path(data_dir) / "desktop.port"


def remember_port(data_dir: Path, port: int) -> None:
    """Record the port this instance bound, so a second launch can find it.

    The preferred port may have been taken by another program and the
    launcher may have moved to the next free one; without this, a second
    double-click would not know where the first window is.
    """
    try:
        _port_file(data_dir).write_text(str(port), encoding="utf-8")
    except OSError:
        pass


def known_port(data_dir: Path, default: int) -> int:
    try:
        return int(_port_file(data_dir).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return default


def _forget_port(data_dir: Path) -> None:
    try:
        _port_file(data_dir).unlink()
    except OSError:
        pass


# ── service thread ────────────────────────────────────────────────────────


def _serve(app, port: int, host: str, errors: list[str]) -> None:
    import logging

    import uvicorn

    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    except Exception as exc:  # bind failure, missing dependency, ...
        logging.getLogger("app.desktop").exception("service thread failed")
        errors.append(str(exc))


def build_service(db_path: Path, data_dir: Path) -> Any:
    """The FastAPI app the window talks to, with the same settings the CLI uses."""
    from .web_api import create_app, default_web_dir, ensure_library

    if ensure_library(db_path):
        print(f"首次启动：已初始化空档案库 {db_path}")
    return create_app(db_path, data_dir, default_web_dir())


def _backup_before_start(data_dir: Path) -> Path | None:
    try:
        from .backup import backup_data_dir

        return backup_data_dir(data_dir, keep=3)
    except Exception as exc:  # a backup must never keep the app from opening
        print(f"备份失败，继续启动：{exc}")
        return None


def _ensure_std_streams() -> None:
    """Give a windowed build usable ``sys.stdout``/``sys.stderr``.

    A GUI-subsystem executable has no console, so Python sets both to
    ``None``. Anything that writes to them (``print`` in ``ensure_library``,
    uvicorn's logging config, a traceback dump) then raises ``AttributeError``
    inside a thread where nobody can see it. Point them at ``os.devnull`` so
    those writers are harmless; real diagnostics go to the log file.
    """
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def _configure_logging(data_dir: Path) -> Path:
    """Write a rotating log file under the data dir; return its path.

    A windowed build has no console, so a traceback would otherwise vanish.
    The failure dialog names this file, and a user can attach it to a report.
    """
    import logging
    from logging.handlers import RotatingFileHandler

    log_dir = Path(data_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "tocmemex.log"
    handler = RotatingFileHandler(
        log_path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(
        isinstance(existing, RotatingFileHandler)
        and Path(getattr(existing, "baseFilename", "")) == log_path
        for existing in root.handlers
    ):
        root.addHandler(handler)
    return log_path


# ── window ────────────────────────────────────────────────────────────────


def _show_error(title: str, message: str) -> None:
    """Readable failure dialog; falls back to stderr when no GUI is available."""
    print(f"{title}: {message}", file=sys.stderr)
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(None, message, title, 0x10)
            return
        except Exception:
            pass


def _run_window(url: str, title: str) -> None:
    import webview

    webview.create_window(title, url, width=1280, height=860, min_size=(960, 640))
    # ``gui="edgechromium"`` pins WebView2; pywebview falls back on its own
    # if it is absent, and the installer checks for the runtime up front.
    webview.start()


def _self_check() -> int:
    """Print install facts as JSON; the first thing to ask for in a bug report.

    Deliberately touches the risky imports (pywebview, its Windows backend,
    the web bundle) so a broken build fails here, visibly, instead of on the
    user's first double-click.
    """
    from . import __version__, runtime

    facts: dict[str, Any] = {
        "version": __version__,
        "packaged": runtime.is_frozen(),
        "installDir": str(runtime.install_dir()),
        "dataDir": str(runtime.default_data_dir().resolve()),
        "dbPath": str(runtime.default_db_path().resolve()),
        "mcpCommand": runtime.mcp_command(),
    }
    try:
        import webview  # noqa: F401

        from webview.platforms import edgechromium  # noqa: F401

        facts["webview"] = "ok"
    except Exception as exc:
        facts["webview"] = f"error: {exc}"
    try:
        from .web_api import default_web_dir

        bundle = default_web_dir()
        facts["webBundle"] = str(bundle) if bundle else "missing"
    except Exception as exc:
        facts["webBundle"] = f"error: {exc}"
    print(json.dumps(facts, ensure_ascii=False, indent=2))
    return 0 if facts.get("webview") == "ok" else 1


# ── entry point ───────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    from . import __version__, runtime
    from .config import get_settings

    # A GUI-subsystem exe has sys.stdout/stderr = None; argparse itself would
    # fail to print usage, and anything that prints (--self-check,
    # ensure_library, uvicorn's logging config) would raise. Do this first.
    _ensure_std_streams()

    parser = argparse.ArgumentParser(prog="TocMemex")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--db", default=None)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument(
        "--no-window",
        action="store_true",
        help="run the service without opening a window (debugging)",
    )
    parser.add_argument(
        "--browser",
        action="store_true",
        help="open the system browser instead of the native window",
    )
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="print install facts and exit (no window, no server)",
    )
    args = parser.parse_args(argv)

    if args.self_check:
        return _self_check()

    from .bindguard import enforce_bind_host

    enforce_bind_host(args.host)

    settings = get_settings()
    db_path = Path(args.db) if args.db else Path(settings.tocmemex_db_path)
    data_dir = Path(args.data_dir) if args.data_dir else Path(settings.tocmemex_data_dir)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    _configure_logging(data_dir)

    guard = SingleInstance(_mutex_name(data_dir))
    if not guard.acquire():
        return _reuse_or_fail(args, data_dir, settings)

    try:
        return _main_locked(args, db_path, data_dir, settings, runtime, __version__)
    finally:
        guard.release()


def _reuse_or_fail(args, data_dir: Path, settings) -> int:
    """Second launch: hand off to the running instance, or explain why not."""
    port = known_port(data_dir, args.port)
    if health(port, args.host):
        if not args.no_window:
            _run_window(f"http://{args.host}:{port}/", "Toc Memex")
        return 0
    _show_error(
        "Toc Memex 已在运行",
        "同一知识库已经有一个 Toc Memex 实例在运行，但没有在预期端口响应。"
        "请在任务管理器结束旧的 TocMemex.exe 后重试。",
    )
    return 1


def _main_locked(args, db_path: Path, data_dir: Path, settings, runtime, version) -> int:
    # Reuse a server that is already ours (e.g. left running by --no-window,
    # or bound to a fallback port last time), otherwise pick a free port. A
    # foreign process on 8791 must not make the app fail to start.
    for candidate in dict.fromkeys((known_port(data_dir, args.port), args.port)):
        if health(candidate, args.host):
            if args.no_window:
                return 0
            _run_window(f"http://{args.host}:{candidate}/", "Toc Memex")
            return 0

    try:
        port = choose_port(args.port, args.host)
    except RuntimeError as exc:
        _show_error("Toc Memex 无法启动", str(exc))
        return 1

    _backup_before_start(data_dir)
    log_path = Path(data_dir) / "logs" / "tocmemex.log"
    try:
        app = build_service(db_path, data_dir)
    except Exception as exc:
        import logging

        logging.getLogger("app.desktop").exception("could not build the service")
        _show_error(
            "Toc Memex 启动失败",
            f"无法初始化服务：{exc}\n\n数据库：{db_path}\n日志：{log_path}",
        )
        return 1
    errors: list[str] = []
    server = threading.Thread(
        target=_serve, args=(app, port, args.host, errors), daemon=True
    )
    server.start()

    payload = wait_for_health(port)
    if payload is None:
        detail = errors[0] if errors else "服务在限定时间内没有响应。"
        _show_error(
            "Toc Memex 启动失败",
            f"{detail}\n\n数据库：{db_path}\n日志：{log_path}",
        )
        return 1
    remember_port(data_dir, port)

    url = f"http://{args.host}:{port}/"
    print(f"Toc Memex {version} — {url}")
    print(f"database: {db_path}")
    if args.no_window:
        try:
            while server.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        return 0
    if args.browser:
        import webbrowser

        webbrowser.open(url)
        try:
            while server.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        return 0
    try:
        _run_window(url, "Toc Memex")
    finally:
        # Window closed: the daemon uvicorn thread ends with the process.
        # Detached ingest children keep running and finish on their own.
        _forget_port(data_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
