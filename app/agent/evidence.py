"""Publish immutable safe evidence before its database reference is committed."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import os
import re
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MAX_OBJECT_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
REDACTED = "[REDACTED]"
_THREAD_LOCK = threading.Lock()
_SECRET_KEY = re.compile(
    r"(?:authorization|authentication|apikey|accesskey|accesstoken|refreshtoken|idtoken|token|password|passwd|"
    r"secret|secretkey|clientsecret|privatekey|credential|credentials|cookie|setcookie)$"
)
_ASSIGNMENT = re.compile(
    r'''(?ix)(\b[\w.-]*(?:api[_-]?key|access[_-]?key|secret[_-]?key|private[_-]?key|token|password|passwd|secret|authorization|credential)s?\b["']?\s*[:=]\s*)'''
    r'''(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|(?:(?:Bearer|Basic)\s+)?[^\s,;\}\]\)]+)'''
)
_BEARER = re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+")
_WINDOWS_PATH = re.compile(r'''(?i)(?<![\w])(?:[a-z]:[\\/]|\\\\)[^\s"'<>|]+''')
_UNIX_PATH = re.compile(r'''(?<![\w:/])/(?:[^\s/"'<>:,;]+/)+[^\s"'<>:,;\)\]]+''')
_QUOTED_PATH = re.compile(r'''(["'])((?:[a-zA-Z]:[\\/]|/|\\\\)[^\n]*?)\1''')
_FILE_URL = re.compile(r'''file://[^\s"'<>]+''', re.I)
_FENCED_JSON = re.compile(r"(```(?:json)?\s*\n)(.*?)(\n```)", re.S | re.I)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _basename(value: str) -> str:
    return value.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _secret_key(key: str) -> bool:
    key = re.sub(r"[^a-z0-9]", "", key.lower())
    return key in {"auth", "env", "envvars", "environment", "environ", "environmentvariables"} or bool(_SECRET_KEY.search(key))


class _Sanitizer:
    def __init__(self, publish=None):
        self.publish = publish
        self.redacted: list[str] = []
        self.reasons: list[str] = []
        self.active: set[int] = set()

    def changed(self, path: str) -> None:
        if path not in self.redacted:
            self.redacted.append(path)

    def text(self, value: str, path: str) -> str:
        # MCP text blocks often wrap structured results in a JSON string. Keep
        # unchanged text byte-for-byte; recursively sanitize only real JSON.
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except (ValueError, RecursionError):
                pass
            else:
                safe = self.walk(parsed, path + "#json")
                if safe != parsed:
                    self.changed(path)
                    return _canonical(safe).decode("utf-8")
                return value
        value = _FENCED_JSON.sub(
            lambda m: m[1] + self.text(m[2], path + "#json") + m[3], value
        )
        value = _ASSIGNMENT.sub(lambda m: m[1] + REDACTED, value)
        value = _BEARER.sub(lambda m: m[1] + " " + REDACTED, value)
        value = re.sub(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/@]+:[^\s/@]+@", r"\1[REDACTED]@", value)
        # A whole-string absolute filename can contain spaces. Embedded paths
        # with spaces are handled when quoted, as in Python exception stacks.
        if "\n" not in value and re.match(r"^(?:[a-zA-Z]:[\\/]|\\\\|/(?!/))", value):
            value = _basename(value)
        value = _FILE_URL.sub(lambda m: _basename(m[0]), value)
        value = _QUOTED_PATH.sub(lambda m: m[1] + _basename(m[2]) + m[1], value)
        value = _WINDOWS_PATH.sub(lambda m: _basename(m[0]), value)
        return _UNIX_PATH.sub(lambda m: _basename(m[0]), value)

    def blob(self, value: Any, path: str) -> dict:
        result = {"status": "incomplete", "ref": None, "sha256": None,
                  "reason": None, "bytes": None}
        # Bound decoding memory as well as disk use. Oversize data stays
        # explicitly missing, never embedded in a preview or silently omitted.
        if not isinstance(value, str):
            result["reason"] = "invalid_base64"
        elif len(value) > 4 * ((MAX_OBJECT_BYTES + 2) // 3):
            result["reason"] = "object_too_large"
        else:
            try:
                raw = base64.b64decode(value, validate=True)
            except (ValueError, binascii.Error):
                result["reason"] = "invalid_base64"
            else:
                result["bytes"] = len(raw)
                result["sha256"] = hashlib.sha256(raw).hexdigest()
                if len(raw) > MAX_OBJECT_BYTES:
                    result["reason"] = "object_too_large"
                elif self.publish is None:
                    result["reason"] = "not_stored"
                else:
                    result["ref"], result["reason"] = self.publish(raw, ".bin")
                    if result["reason"] is None:
                        result["status"] = "complete"
        if result["reason"]:
            self.reasons.append(result["reason"])
        self.changed(path)
        return result

    def walk(self, value: Any, path: str = "$") -> Any:
        if isinstance(value, str):
            safe = self.text(value, path)
            if safe != value:
                self.changed(path)
            return safe
        if value is None or isinstance(value, (bool, int)):
            return value
        if isinstance(value, float) and math.isfinite(value):
            return value
        if isinstance(value, (dict, list, tuple)):
            if id(value) in self.active:
                self.reasons.append("invalid_value")
                self.changed(path)
                return "[CIRCULAR]"
            self.active.add(id(value))
            try:
                if not isinstance(value, dict):
                    return [self.walk(v, f"{path}[{i}]") for i, v in enumerate(value)]
                result = {}
                transport = value.get("type") in ("image", "audio")
                # EmbeddedResource's blob is also base64 transport, not prose.
                resource_blob = "blob" in value and ("mimeType" in value or "uri" in value)
                for key, item in value.items():
                    if not isinstance(key, str):
                        self.reasons.append("invalid_value")
                        self.changed(path)
                        continue
                    child = f"{path}.{key}"
                    if _secret_key(key):
                        result[key] = REDACTED
                        self.changed(child)
                    elif (transport and key == "data") or (resource_blob and key == "blob"):
                        result[key] = self.blob(item, child)
                    elif (
                        isinstance(item, str)
                        and key.lower().endswith(("path", "filename"))
                        and key.lower() not in {"heading_path", "headingpath"}
                    ):
                        result[key] = self.text(_basename(item), child)
                        if result[key] != item:
                            self.changed(child)
                    else:
                        result[key] = self.walk(item, child)
                return result
            finally:
                self.active.remove(id(value))
        self.reasons.append("invalid_value")
        self.changed(path)
        return "[UNSUPPORTED]"


def sanitize(value: Any) -> Any:
    """Sanitize JSON-safe previews without publishing their binary objects."""
    return _Sanitizer().walk(value)


class _StoreError(Exception):
    pass


@contextmanager
def _store_lock(root: Path):
    # Serialize capacity checks across threads AND service/CLI processes. The
    # persistent one-byte lock is control data, not part of the evidence quota.
    with _THREAD_LOCK:
        root.mkdir(parents=True, exist_ok=True)
        if root.is_symlink():
            raise _StoreError("unsafe_path")
        lock_path = root / ".lock"
        if lock_path.is_symlink():
            raise _StoreError("unsafe_path")
        with lock_path.open("a+b") as lock:
            if lock.tell() == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise _StoreError("store_busy") from exc
            try:
                yield
            finally:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _verify(path: Path, data: bytes) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size != len(data):
        raise _StoreError("corrupt_existing")
    if path.read_bytes() != data:
        raise _StoreError("corrupt_existing")


def _publish(root: Path, data: bytes, suffix: str) -> tuple[str | None, str | None]:
    temp = None
    try:
        if len(data) > MAX_OBJECT_BYTES:
            raise _StoreError("object_too_large")
        name = hashlib.sha256(data).hexdigest() + suffix
        target = root / name
        if target.exists() or target.is_symlink():
            _verify(target, data)
            return f"evidence/{name}", None
        total = 0
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.name == ".lock":
                    continue
                info = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise _StoreError("unsafe_path")
                # Count abandoned temporary files too; never auto-clean them.
                total += info.st_size
        if total + len(data) > MAX_TOTAL_BYTES:
            raise _StoreError("total_size_limit")
        fd, temp = tempfile.mkstemp(prefix=".tmp-", dir=root)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # A hard link atomically publishes the fully flushed inode, without
            # replacing even a corrupt existing historical object.
            os.link(temp, target)
        except FileExistsError:
            _verify(target, data)
        if os.name != "nt":
            directory_fd = os.open(root, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        return f"evidence/{name}", None
    except _StoreError as exc:
        return None, str(exc)
    except OSError:
        return None, "io_error"
    finally:
        if temp is not None:
            try:
                os.unlink(temp)
            except OSError:
                pass


def _store(root: Path | None, value: Any, failure: str | None = None) -> dict:
    def publish(data: bytes, suffix: str):
        return _publish(root, data, suffix) if root is not None else (None, failure)

    cleaner = _Sanitizer(publish)
    try:
        safe = cleaner.walk(value)
        encoded = _canonical(safe)
    except (ValueError, RecursionError, UnicodeError):
        encoded = _canonical("[INVALID JSON]")
        cleaner.reasons.append("invalid_value")
    digest = hashlib.sha256(encoded).hexdigest()
    ref, reason = publish(encoded, ".json")
    reason = reason or failure or next(iter(cleaner.reasons), None)
    return {"status": "incomplete" if reason else "complete", "ref": ref,
            "sha256": digest, "reason": reason,
            "redacted_fields": sorted(cleaner.redacted)}


def store_payload(data_dir: Path, value: Any) -> dict:
    """Store serialized JSON; a returned ref may still describe missing blobs."""
    root = Path(data_dir) / "evidence"
    try:
        with _store_lock(root):
            return _store(root, value)
    except _StoreError as exc:
        return _store(None, value, str(exc))
    except OSError:
        return _store(None, value, "io_error")
