import asyncio
import json

import pytest
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select, text

from agent_helpers import seed
from app.agent.models import AgentRun, AgentStep
from app.db import make_engine, session_factory
from test_agent_console import _patch_mcp_session


@pytest.fixture
async def traced(tmp_path, monkeypatch):
    from app import mcp_server

    db_path = await seed(tmp_path)
    _patch_mcp_session(monkeypatch, db_path)
    server = mcp_server.build_server("default")
    engine = make_engine(db_path)
    yield server, Context(mcp_server=server), engine, tmp_path
    await mcp_server.dispose_cached_engines()
    await engine.dispose()


async def steps_for(engine, call_id=None):
    async with session_factory(engine)() as db:
        stmt = select(AgentStep).where(AgentStep.call_id.is_not(None))
        if call_id:
            stmt = stmt.where(AgentStep.call_id == call_id)
        return (await db.execute(stmt.order_by(AgentStep.id))).scalars().all()


async def test_start_committed_before_body_and_full_response_saved(traced, monkeypatch):
    from app import mcp_server

    server, ctx, engine, root = traced
    body = "正文" * 25000

    async def read(*args, **kwargs):
        started = await steps_for(engine)
        assert len(started) == 1
        assert started[0].phase == "start"
        assert started[0].status == "started"
        return {"doc_id": "doc1", "body": body}

    monkeypatch.setattr(mcp_server, "_get_toc", read)
    response = await server.call_tool("get_toc", {"doc_id": "doc1"}, ctx)
    meta = response.meta["tocmemex"]
    assert meta["trace_status"] == "complete"
    assert meta["client_received"] == "unknown"
    steps = await steps_for(engine, meta["call_id"])
    assert [step.phase for step in steps] == ["start", "end"]
    assert steps[1].status == "success"
    assert json.loads(steps[1].result_json)["_truncated"]
    stored = json.loads((root / steps[1].evidence_ref).read_text(encoding="utf-8"))
    assert stored == response.model_dump(mode="json", by_alias=True, exclude_none=True)
    normalized = json.loads(steps[1].trace_json)["normalized_arguments"]
    assert normalized == {"doc_id": "doc1", "depth": 2}


async def test_concurrent_calls_pair_by_id_not_completion_order(traced, monkeypatch):
    from app import mcp_server

    server, ctx, engine, _ = traced
    entered = asyncio.Event()
    release = asyncio.Event()

    async def read(db, doc_id, *args, **kwargs):
        if doc_id == "first":
            entered.set()
            await release.wait()
        return {"doc_id": doc_id}

    monkeypatch.setattr(mcp_server, "_get_toc", read)
    first = asyncio.create_task(server.call_tool("get_toc", {"doc_id": "first"}, ctx))
    await asyncio.wait_for(entered.wait(), 10)
    try:
        second = await server.call_tool("get_toc", {"doc_id": "second"}, ctx)
    finally:
        release.set()
    first_result = await first
    first_id = first_result.meta["tocmemex"]["call_id"]
    second_id = second.meta["tocmemex"]["call_id"]
    steps = await steps_for(engine)
    assert [step.call_id for step in steps] == [first_id, second_id, second_id, first_id]
    assert len({step.run_id for step in steps}) == 1


async def test_validation_and_unknown_tool_are_traced(traced):
    server, ctx, engine, root = traced
    failed = await server.call_tool("read_section", {}, ctx)
    unknown = await server.call_tool("unknown-private-input", {"password": "private"}, ctx)
    for response in (failed, unknown):
        assert response.is_error
        steps = await steps_for(engine, response.meta["tocmemex"]["call_id"])
        assert [step.phase for step in steps] == ["start", "end"]
        assert steps[-1].status == "failed"
    unknown_start = (await steps_for(engine, unknown.meta["tocmemex"]["call_id"]))[0]
    assert unknown_start.name == "unknown_tool"
    assert json.loads(unknown_start.args_json) == {"unknown_tool": True}
    assert "private" not in (root / unknown_start.evidence_ref).read_text(encoding="utf-8")
    for step in await steps_for(engine, unknown.meta["tocmemex"]["call_id"]):
        assert "private" not in (root / step.evidence_ref).read_text(encoding="utf-8")


async def test_live_polling_has_independent_trace(traced, monkeypatch):
    from app.ingest import jobs

    server, ctx, engine, _ = traced
    states = iter(("parsing", "ready"))

    async def get_job(*args):
        return {"id": "job1", "status": next(states)}

    monkeypatch.setattr(jobs, "get_job", get_job)
    first = await server.call_tool("get_ingest", {"job_id": "job1"}, ctx)
    second = await server.call_tool("get_ingest", {"job_id": "job1"}, ctx)
    assert json.loads(first.content[0].text)["job"]["status"] == "parsing"
    assert json.loads(second.content[0].text)["job"]["status"] == "ready"
    assert first.meta["tocmemex"]["call_id"] != second.meta["tocmemex"]["call_id"]
    assert len(await steps_for(engine)) == 4


async def test_write_replay_has_source_call_and_no_duplicate_note(traced):
    from app.models import AgentNote

    server, ctx, engine, _ = traced
    first = await server.call_tool("add_note", {"body": "可复用经验"}, ctx)
    second = await server.call_tool("add_note", {"body": "可复用经验"}, ctx)
    original = first.meta["tocmemex"]["call_id"]
    assert second.meta["tocmemex"]["replayed_from_call_id"] == original
    assert second.meta["tocmemex"]["call_id"] != original
    assert "note" in json.loads(second.content[0].text)
    async with session_factory(engine)() as db:
        assert len((await db.execute(select(AgentNote))).scalars().all()) == 1
    assert len(await steps_for(engine)) == 4


async def test_trace_start_failure_degrades_reads_and_rejects_writes(traced, monkeypatch):
    from app.agent import external
    from app.models import AgentNote

    server, ctx, engine, _ = traced

    async def fail(*args, **kwargs):
        raise OSError("audit unavailable")

    monkeypatch.setattr(external, "begin_call", fail)
    read = await server.call_tool("get_toc", {"doc_id": "doc1"}, ctx)
    assert not read.is_error
    assert read.meta["tocmemex"]["trace_status"] == "degraded"
    write = await server.call_tool("add_note", {"body": "must not write"}, ctx)
    assert write.is_error
    async with session_factory(engine)() as db:
        assert not (await db.execute(select(AgentNote))).scalars().all()


async def test_trace_end_failure_is_visible(traced, monkeypatch):
    from app.agent import external

    server, ctx, engine, _ = traced

    async def fail(*args, **kwargs):
        raise OSError("audit unavailable")

    monkeypatch.setattr(external, "end_call", fail)
    result = await server.call_tool("get_toc", {"doc_id": "doc1"}, ctx)
    assert not result.is_error
    assert result.meta["tocmemex"]["trace_status"] == "degraded"
    steps = await steps_for(engine)
    assert len(steps) == 1
    assert steps[0].status == "started"


async def test_cancellation_leaves_paired_terminal(traced, monkeypatch):
    from app import mcp_server

    server, ctx, engine, _ = traced
    entered = asyncio.Event()
    blocker = asyncio.Event()

    async def read(*args, **kwargs):
        entered.set()
        await blocker.wait()

    monkeypatch.setattr(mcp_server, "_get_toc", read)
    task = asyncio.create_task(server.call_tool("get_toc", {"doc_id": "doc1"}, ctx))
    await asyncio.wait_for(entered.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    steps = await steps_for(engine)
    assert [step.phase for step in steps] == ["start", "end"]
    assert steps[-1].status == "cancelled"


async def test_same_client_reconnect_gets_distinct_run(traced, monkeypatch):
    from app import mcp_server

    server, ctx, engine, _ = traced
    first = await server.call_tool("get_toc", {"doc_id": "doc1"}, ctx)
    monkeypatch.setattr(mcp_server, "_session_id", lambda ctx: "new-connection")
    second = await server.call_tool("get_toc", {"doc_id": "doc1"}, ctx)
    assert first.meta["tocmemex"]["run_id"] != second.meta["tocmemex"]["run_id"]
    async with session_factory(engine)() as db:
        runs = (await db.execute(select(AgentRun))).scalars().all()
        assert len(runs) == 2
        assert len({run.task_id for run in runs}) == 1
    for step in await steps_for(engine):
        if step.phase == "start":
            assert json.loads(step.trace_json)["task_association"] == "heuristic"


async def test_stale_start_is_preserved_without_inventing_a_terminal(traced):
    from datetime import datetime, timedelta, timezone
    from app.agent import external
    from app.config import Settings

    _, _, engine, root = traced
    trace = external.CallTrace(call_id="interrupted", tool="search", session_id="crashed")
    await external.begin_call(
        Settings(tocmemex_db_path=root / "tocmemex.db", tocmemex_data_dir=root),
        trace, client="reader", args={"query": "old request"},
    )
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    async with session_factory(engine)() as db:
        run = await db.get(AgentRun, trace.run_id)
        run.last_seen_at = old
        start = (await db.execute(select(AgentStep).where(
            AgentStep.call_id == trace.call_id
        ))).scalars().one()
        start.created_at = old
        await db.commit()
        await external.prune_stale_runs(db)
        await external.prune_stale_runs(db)
        await db.commit()
    steps = await steps_for(engine, trace.call_id)
    assert [step.phase for step in steps] == ["start"]
    assert steps[0].status == "started"
    async with session_factory(engine)() as db:
        run = await db.get(AgentRun, trace.run_id)
        assert run.status == "abandoned"


async def test_protocol_error_records_actual_error_shape(traced, monkeypatch):
    from mcp.shared.exceptions import MCPError
    from app import mcp_server

    server, ctx, engine, root = traced

    async def fail(*args, **kwargs):
        raise MCPError(code=-32000, message="not available", data={"api_key": "secret-value"})

    monkeypatch.setattr(mcp_server, "_get_toc", fail)
    with pytest.raises(MCPError) as raised:
        await server.call_tool("get_toc", {"doc_id": "doc1"}, ctx)
    error = raised.value
    assert error.data["details"]["api_key"] == "[REDACTED]"
    steps = await steps_for(engine, error.data["tocmemex"]["call_id"])
    stored = json.loads((root / steps[-1].evidence_ref).read_text(encoding="utf-8"))
    assert stored == {"error": error.error.model_dump(mode="json", by_alias=True, exclude_none=True)}


async def test_read_after_document_and_note_mutation_is_fresh(traced):
    from app.models import AgentNote, Document

    server, ctx, engine, _ = traced
    first = await server.call_tool("get_document", {"doc_id": "doc1"}, ctx)
    async with session_factory(engine)() as db:
        doc = await db.get(Document, "doc1")
        doc.title = "当前版本标题"
        db.add(AgentNote(body="当前入库背景", kind="ingest", author="human", doc_id="doc1"))
        await db.commit()
    second = await server.call_tool("get_document", {"doc_id": "doc1"}, ctx)
    assert "当前版本标题" not in first.content[0].text
    assert "当前版本标题" in second.content[0].text
    assert "当前入库背景" in second.content[0].text
    async with session_factory(engine)() as db:
        note = (await db.execute(select(AgentNote))).scalars().one()
        note.body = "修订后的背景"
        note.current_rev += 1
        await db.commit()
    third = await server.call_tool("get_document", {"doc_id": "doc1"}, ctx)
    assert "当前入库背景" not in third.content[0].text
    assert "修订后的背景" in third.content[0].text


async def test_failed_lifecycle_does_not_bind_task_and_cross_session_end_closes_task(traced, monkeypatch):
    from app import mcp_server
    from app.index.activity import Task

    _, _, engine, _ = traced
    server = mcp_server.build_server("full")
    ctx = Context(mcp_server=server)
    async with session_factory(engine)() as db:
        db.add(Task(id="other-task", title="other", status="doing", kind="task"))
        await db.commit()
    invalid = await server.call_tool("run_start", {"task_id": "other-task"}, ctx)
    assert invalid.is_error
    read = await server.call_tool("get_toc", {"doc_id": "doc1"}, ctx)
    async with session_factory(engine)() as db:
        read_run = await db.get(AgentRun, read.meta["tocmemex"]["run_id"])
        assert read_run.task_id != "other-task"
    started = await server.call_tool("run_start", {"question": "named task"}, ctx)
    payload = json.loads(started.content[0].text)
    monkeypatch.setattr(mcp_server, "_session_id", lambda ctx: "closing-connection")
    for _ in range(2):
        ended = await server.call_tool("run_end", {"run_id": payload["run_id"]}, ctx)
        assert not ended.is_error
    async with session_factory(engine)() as db:
        task = await db.get(Task, payload["task_id"])
        assert task.status == "done"
        closing_runs = (await db.execute(select(AgentRun).where(
            AgentRun.session_id == "closing-connection"
        ))).scalars().all()
        assert all(run.status == "done" and run.task_id is None for run in closing_runs)


async def test_valid_first_run_start_keeps_explicit_task(traced):
    from app import mcp_server
    from app.index.activity import Task

    _, _, engine, _ = traced
    server = mcp_server.build_server("full")
    ctx = Context(mcp_server=server)
    async with session_factory(engine)() as db:
        db.add(Task(id="chosen", title="chosen task", status="doing", kind="task"))
        await db.commit()
    started = await server.call_tool("run_start", {"question": "work", "task_id": "chosen"}, ctx)
    assert not started.is_error
    assert json.loads(started.content[0].text)["task_id"] == "chosen"
    async with session_factory(engine)() as db:
        assert len((await db.execute(select(Task))).scalars().all()) == 1


async def test_cancellation_during_terminal_save_finishes_persistence(traced, monkeypatch):
    from app.agent import external

    server, ctx, engine, _ = traced
    saving = asyncio.Event()
    release = asyncio.Event()
    original = external.end_call

    async def delayed(*args, **kwargs):
        saving.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(external, "end_call", delayed)
    call = asyncio.create_task(server.call_tool("get_toc", {"doc_id": "doc1"}, ctx))
    await asyncio.wait_for(saving.wait(), 10)
    call.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await call
    steps = await steps_for(engine)
    assert [step.phase for step in steps] == ["start", "end"]
    assert steps[-1].status == "success"
    assert json.loads(steps[-1].trace_json)["client_received"] == "unknown"


async def test_business_error_envelope_is_not_recorded_as_success(traced, monkeypatch):
    from app import mcp_server

    server, ctx, engine, _ = traced

    async def fail(*args, **kwargs):
        return {"error": "read failed"}

    monkeypatch.setattr(mcp_server, "_get_toc", fail)
    response = await server.call_tool("get_toc", {"doc_id": "doc1"}, ctx)
    steps = await steps_for(engine, response.meta["tocmemex"]["call_id"])
    assert steps[-1].status == "failed"


@pytest.mark.parametrize(("mode", "expected_runs"), [("legacy", 2), ("auto", 4)])
async def test_sdk_transport_preserves_metadata_and_connection_identity(tmp_path, monkeypatch, mode, expected_runs):
    from mcp import Client
    from mcp.types import Implementation
    from app import mcp_server
    from app.config import Settings

    db_path = await seed(tmp_path)
    settings = Settings(tocmemex_db_path=db_path, tocmemex_data_dir=tmp_path)
    monkeypatch.setattr(mcp_server, "get_settings", lambda: settings)
    server = mcp_server.build_server("default")
    engine = make_engine(db_path)
    responses = []
    try:
        for _ in range(2):
            async with Client(server, mode=mode, client_info=Implementation(name="same-reader", version="1")) as client:
                responses.append(await client.call_tool("get_toc", {"doc_id": "doc1"}))
                invalid = await client.call_tool("read_section", {})
                assert invalid.is_error
                assert invalid.meta["tocmemex"]["trace_status"] == "complete"
        assert responses[0].meta["tocmemex"]["run_id"] != responses[1].meta["tocmemex"]["run_id"]
        async with session_factory(engine)() as db:
            runs = (await db.execute(select(AgentRun))).scalars().all()
            assert len(runs) == expected_runs
            assert len({run.session_id for run in runs}) == expected_runs
            assert {run.client for run in runs} == {"same-reader"}
        for response in responses:
            steps = await steps_for(engine, response.meta["tocmemex"]["call_id"])
            assert len(steps) == 2
            stored = json.loads((tmp_path / steps[-1].evidence_ref).read_text(encoding="utf-8"))
            received = response.model_dump(mode="json", by_alias=True, exclude_none=True)
            # Modern SDK adds discovery metadata after the application result.
            if mode == "auto":
                assert stored.pop("_meta")["tocmemex"] == received.pop("_meta")["tocmemex"]
            assert stored == received
    finally:
        await mcp_server.dispose_cached_engines()
        await engine.dispose()


async def test_trace_migration_preserves_legacy_steps(tmp_path):
    from app.db import init_db

    engine = make_engine(tmp_path / "old.db")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE agent_steps (id INTEGER PRIMARY KEY, run_id VARCHAR(36), seq INTEGER, type VARCHAR(30), name VARCHAR(60), args_json TEXT, result_json TEXT, content TEXT, tokens_json TEXT, elapsed_ms INTEGER, created_at VARCHAR(40))"))
        await conn.execute(text("INSERT INTO agent_steps (id, run_id, seq, type, content) VALUES (1, 'old', 1, 'answer', 'legacy')"))
    await init_db(engine)
    await init_db(engine)
    async with session_factory(engine)() as db:
        step = await db.get(AgentStep, 1)
        assert step.content == "legacy"
        assert step.call_id is None
        indexes = (await db.execute(text("PRAGMA index_list(agent_steps)"))).all()
        assert any(row[1] == "uq_agent_step_call_phase" and row[2] for row in indexes)
    await engine.dispose()
