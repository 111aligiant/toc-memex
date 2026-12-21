import base64
import hashlib
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from mcp.types import CallToolResult, ImageContent, TextContent

from app.agent import evidence


def _load(data_dir, result):
    raw = (data_dir / result["ref"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == result["sha256"]
    assert raw == json.dumps(json.loads(raw), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
    return json.loads(raw)


def _image(raw=b"historical image", kind="image"):
    return {"type": kind, "mimeType": "image/png" if kind == "image" else "audio/wav",
            "data": base64.b64encode(raw).decode("ascii")}


def _objects(tmp_path):
    return [p for p in (tmp_path / "evidence").iterdir() if p.name != ".lock"]


def test_exact_serialized_mcp_long_response_roundtrip(tmp_path):
    # Serialize on the caller's side, retaining aliases and the actual text
    # envelope, not an internal normalized approximation of the response.
    text = "普通 document prose: input/output and/or. " * 2000
    response = CallToolResult(content=[TextContent(type="text", text=text)],
                              structuredContent={"page": 3, "has_more": False})
    value = response.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert len(text) > 40000
    result = evidence.store_payload(tmp_path, value)
    assert result["status"] == "complete"
    assert result["reason"] is None
    assert result["redacted_fields"] == []
    assert _load(tmp_path, result) == value
    assert result == evidence.store_payload(tmp_path, value)
    assert len(_objects(tmp_path)) == 1


def test_canonical_address_ignores_dict_order(tmp_path):
    a = evidence.store_payload(tmp_path, {"z": 1, "a": "中文"})
    b = evidence.store_payload(tmp_path, {"a": "中文", "z": 1})
    assert a == b


@pytest.mark.parametrize("key", ["Authorization", "api_key", "apiKey", "OPENAI_API_KEY",
                                    "token", "access_token", "refreshToken", "password",
                                    "client_secret", "env", "environment", "credentials",
                                    "private_key", "Cookie", "secret_key", "env_vars", "auth"])
def test_secret_keys_are_redacted(tmp_path, key):
    result = evidence.store_payload(tmp_path, {key: {"nested": "never-store-this"}})
    assert _load(tmp_path, result) == {key: evidence.REDACTED}
    assert result["status"] == "complete"
    assert result["redacted_fields"] == [f"$.{key}"]
    assert b"never-store-this" not in (tmp_path / result["ref"]).read_bytes()


def test_credentials_in_prose_json_and_fenced_blocks(tmp_path):
    secrets = ["alpha-hidden", "beta-hidden", "gamma-hidden", "delta-hidden", "epsilon-hidden"]
    value = {"content": [
        {"type": "text", "text": 'Configuration OPENAI_API_KEY="alpha-hidden"; password=beta-hidden; Bearer gamma-hidden'},
        {"type": "text", "text": json.dumps({"env": {"CUSTOM": secrets[3]}, "ok": "keep prose"})},
        {"type": "text", "text": 'Example:\n```json\n{"token":"epsilon-hidden","ok":true}\n```'},
    ], "url": "https://user:hidden-password@example.com/resource"}
    result = evidence.store_payload(tmp_path, value)
    raw = (tmp_path / result["ref"]).read_text("utf-8")
    assert all(secret not in raw for secret in secrets + ["hidden-password"])
    safe = _load(tmp_path, result)
    assert json.loads(safe["content"][1]["text"]) == {"env": evidence.REDACTED, "ok": "keep prose"}
    assert result["redacted_fields"]
    assert result["status"] == "complete"


def test_paths_are_basename_only_but_document_prose_is_unchanged(tmp_path):
    prose = "The input/output ratio is 1/2; and/or is ordinary prose. https://example.com/docs/page"
    value = {"text": prose, "path": "relative/private/report.pdf",
             "error": 'Failed at "C:\\Users\\Private Name\\folder\\report.pdf" and /home/private/report.pdf',
             "windows": "D:\\private\\folder\\report.pdf", "file": "file:///private/data/report.pdf",
             "token_count": 999, "max_tokens": 1024, "heading_path": "GB/T 1.1 / 标题"}
    result = evidence.store_payload(tmp_path, value)
    safe = _load(tmp_path, result)
    assert safe["text"] == prose
    assert safe["heading_path"] == value["heading_path"]
    assert safe["path"] == safe["windows"] == safe["file"] == "report.pdf"
    assert safe["error"] == 'Failed at "report.pdf" and report.pdf'
    assert safe["token_count"] == 999 and safe["max_tokens"] == 1024


@pytest.mark.parametrize("kind", ["image", "audio"])
def test_binary_hash_and_historical_immutability(tmp_path, kind):
    first_bytes = b"original binary\x00\xff"
    value = {"content": [_image(first_bytes, kind)]}
    first = evidence.store_payload(tmp_path, value)
    original_json = (tmp_path / first["ref"]).read_bytes()
    blob = _load(tmp_path, first)["content"][0]["data"]
    assert blob["status"] == "complete"
    assert blob["sha256"] == hashlib.sha256(first_bytes).hexdigest()
    assert (tmp_path / blob["ref"]).read_bytes() == first_bytes
    assert first["status"] == "complete"
    assert value["content"][0]["data"].encode() not in original_json
    value["content"][0] = _image(b"newer content", kind)
    second = evidence.store_payload(tmp_path, value)
    assert second["ref"] != first["ref"]
    assert (tmp_path / first["ref"]).read_bytes() == original_json
    assert (tmp_path / blob["ref"]).read_bytes() == first_bytes


def test_mcp_image_serialization_and_safe_preview(tmp_path):
    response = CallToolResult(content=[ImageContent(**_image())])
    value = response.model_dump(mode="json", by_alias=True, exclude_none=True)
    preview = evidence.sanitize(value)
    assert preview["content"][0]["data"]["reason"] == "not_stored"
    assert _image()["data"] not in json.dumps(preview)
    result = evidence.store_payload(tmp_path, value)
    assert _load(tmp_path, result)["content"][0]["data"]["ref"]


def test_blob_in_json_text_and_embedded_resource(tmp_path):
    block = {"resource": {"uri": "memex://resources/1", "mimeType": "image/png",
                          "blob": _image()["data"]}}
    result = evidence.store_payload(tmp_path, {"content": [block, {"type": "text", "text": json.dumps(_image())}]})
    safe = _load(tmp_path, result)
    blob = safe["content"][0]["resource"]["blob"]
    assert blob["ref"] == json.loads(safe["content"][1]["text"])["data"]["ref"]
    assert len(list((tmp_path / "evidence").glob("*.bin"))) == 1


def test_oversized_image_is_explicitly_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence, "MAX_OBJECT_BYTES", 400)
    result = evidence.store_payload(tmp_path, _image(b"x" * 401))
    assert result["status"] == "incomplete"
    assert result["reason"] == "object_too_large"
    blob = _load(tmp_path, result)["data"]
    assert blob["status"] == "incomplete" and blob["ref"] is None
    assert blob["reason"] == "object_too_large"
    assert not list((tmp_path / "evidence").glob("*.bin"))


@pytest.mark.parametrize("bad", ["not base64!", "\u4e2d\u6587", None])
def test_invalid_base64_is_missing_not_dropped(tmp_path, bad):
    value = _image()
    value["data"] = bad
    result = evidence.store_payload(tmp_path, value)
    assert result["reason"] == "invalid_base64"
    assert _load(tmp_path, result)["data"]["reason"] == "invalid_base64"


def test_json_object_limit_and_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence, "MAX_OBJECT_BYTES", 5)
    result = evidence.store_payload(tmp_path, {"text": "a long response"})
    assert result["status"] == "incomplete" and result["ref"] is None
    assert result["reason"] == "object_too_large"
    assert result["sha256"] == hashlib.sha256(b'{"text":"a long response"}').hexdigest()
    assert _objects(tmp_path) == []


def test_total_limit_preserves_existing_objects_and_dedup(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence, "MAX_TOTAL_BYTES", 5)
    first = evidence.store_payload(tmp_path, "abc")  # exactly five JSON bytes
    assert first["status"] == "complete"
    assert evidence.store_payload(tmp_path, "abc") == first
    second = evidence.store_payload(tmp_path, "def")
    assert second["reason"] == "total_size_limit" and second["ref"] is None
    assert _load(tmp_path, first) == "abc"
    assert len(_objects(tmp_path)) == 1


def test_concurrent_writers_respect_total_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(evidence, "MAX_TOTAL_BYTES", 5)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda i: evidence.store_payload(tmp_path, str(i) * 3), range(8)))
    assert sum(r["status"] == "complete" for r in results) == 1
    assert sum(p.stat().st_size for p in _objects(tmp_path)) == 5


@pytest.mark.parametrize("blob_corruption", [False, True])
def test_corrupt_existing_objects_are_never_overwritten(tmp_path, blob_corruption):
    value = _image() if blob_corruption else {"a": 1}
    first = evidence.store_payload(tmp_path, value)
    safe = _load(tmp_path, first)
    target = tmp_path / (safe["data"]["ref"] if blob_corruption else first["ref"])
    # Same length corruption must also be detected, not merely stat-checked.
    corrupt = b"x" * target.stat().st_size
    target.write_bytes(corrupt)
    result = evidence.store_payload(tmp_path, value)
    assert result["status"] == "incomplete" and result["reason"] == "corrupt_existing"
    assert target.read_bytes() == corrupt
    if blob_corruption:
        assert _load(tmp_path, result)["data"]["ref"] is None
    else:
        assert result["ref"] is None


@pytest.mark.parametrize("operation", ["link", "fsync"])
def test_io_failure_leaves_no_partial_published_file(tmp_path, monkeypatch, operation):
    def fail(*args, **kwargs):
        raise OSError("secret path must not be included in metadata")

    monkeypatch.setattr(evidence.os, operation, fail)
    result = evidence.store_payload(tmp_path, {"text": "some response"})
    assert result["status"] == "incomplete" and result["reason"] == "io_error"
    assert result["ref"] is None
    assert _objects(tmp_path) == []


def test_blob_io_failure_can_still_publish_missing_descriptor(tmp_path, monkeypatch):
    link = evidence.os.link

    def fail_blob(source, target):
        if Path(target).suffix == ".bin":
            raise OSError("disk failure")
        return link(source, target)

    monkeypatch.setattr(evidence.os, "link", fail_blob)
    result = evidence.store_payload(tmp_path, _image())
    assert result["reason"] == "io_error"
    assert _load(tmp_path, result)["data"]["reason"] == "io_error"
    assert not list((tmp_path / "evidence").glob(".tmp-*"))


def test_unwritable_root_returns_safe_hash_and_failure(tmp_path):
    (tmp_path / "evidence").write_text("not a directory", encoding="utf-8")
    result = evidence.store_payload(tmp_path, {"password": "hidden"})
    assert result["reason"] == "io_error" and result["ref"] is None
    assert result["sha256"] == hashlib.sha256(b'{"password":"[REDACTED]"}').hexdigest()
    assert result["redacted_fields"] == ["$.password"]


def test_publication_does_not_replace_racing_object(tmp_path, monkeypatch):
    def race(source, target):
        Path(target).write_bytes(b"corrupt racing object")
        raise FileExistsError()

    monkeypatch.setattr(evidence.os, "link", race)
    result = evidence.store_payload(tmp_path, {"x": 1})
    assert result["reason"] == "corrupt_existing"
    assert not list((tmp_path / "evidence").glob(".tmp-*"))
    assert _objects(tmp_path)[0].read_bytes() == b"corrupt racing object"


def test_unsupported_and_cyclic_values_are_explicitly_incomplete(tmp_path):
    cycle = []
    cycle.append(cycle)
    result = evidence.store_payload(tmp_path, {"bad": object(), "cycle": cycle, "nan": float("nan")})
    assert result["reason"] == "invalid_value"
    assert _load(tmp_path, result) == {"bad": "[UNSUPPORTED]", "cycle": ["[CIRCULAR]"], "nan": "[UNSUPPORTED]"}


def test_abandoned_temp_is_counted_but_never_cleaned(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir()
    abandoned = root / ".tmp-abandoned"
    abandoned.write_bytes(b"12345")
    monkeypatch.setattr(evidence, "MAX_TOTAL_BYTES", 5)
    result = evidence.store_payload(tmp_path, "abc")
    assert result["reason"] == "total_size_limit"
    assert abandoned.read_bytes() == b"12345"


def test_process_writers_share_capacity_lock(tmp_path):
    code = (
        "import json, sys; from pathlib import Path; from app.agent import evidence; "
        "evidence.MAX_TOTAL_BYTES = 5; "
        "print(json.dumps(evidence.store_payload(Path(sys.argv[1]), sys.argv[2])))"
    )
    processes = [subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path), str(i) * 3],
        cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
    ) for i in range(4)]
    results = []
    for process in processes:
        out, err = process.communicate(timeout=30)
        assert process.returncode == 0, err
        results.append(json.loads(out))
    assert sum(r["status"] == "complete" for r in results) == 1
    assert all(r["reason"] in (None, "store_busy", "total_size_limit") for r in results)
    assert sum(p.stat().st_size for p in _objects(tmp_path)) == 5


def test_basic_authorization_and_database_url_secrets():
    value = {"text": 'Authorization: Basic dXNlcjpwYXNz; postgres://alice:hidden@db.local/name; AWS_SECRET_ACCESS_KEY=hidden; secret_key="hidden"'}
    safe = evidence.sanitize(value)
    assert "dXNlcjpwYXNz" not in safe["text"]
    assert "hidden" not in safe["text"]
    assert "db.local/name" in safe["text"]


def test_paths_with_spaces_and_camel_case_path_keys():
    value = {"filePath": "relative/private folder/file.pdf",
             "source": "C:\\Users\\Private Name\\folder\\file.pdf"}
    assert evidence.sanitize(value) == {"filePath": "file.pdf", "source": "file.pdf"}


def test_embedded_blob_without_optional_mime_type(tmp_path):
    value = {"type": "resource", "resource": {"uri": "memex://resources/1", "blob": _image()["data"]}}
    result = evidence.store_payload(tmp_path, value)
    safe = _load(tmp_path, result)
    blob = safe["resource"]["blob"]
    assert result["status"] == "complete"
    assert (tmp_path / blob["ref"]).read_bytes() == b"historical image"
    assert evidence.sanitize(value)["resource"]["blob"]["reason"] == "not_stored"


def test_process_lock_contention_is_explicitly_degraded(tmp_path):
    code = (
        "import json, sys; from pathlib import Path; from app.agent import evidence; "
        "print(json.dumps(evidence.store_payload(Path(sys.argv[1]), {'safe': True})))"
    )
    with evidence._store_lock(tmp_path / "evidence"):
        process = subprocess.run(
            [sys.executable, "-c", code, str(tmp_path)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
            timeout=30, check=True,
        )
    result = json.loads(process.stdout)
    assert result["status"] == "incomplete"
    assert result["reason"] == "store_busy" and result["ref"] is None
    assert _objects(tmp_path) == []
