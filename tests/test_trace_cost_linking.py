import pytest
import aiosqlite
import json
from pathlib import Path
from httpx import AsyncClient, ASGITransport

from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.db.extractors import HistoricalDataIngestor
from workerxy_monitor.models.schema import Trace, Span, SpanStatus, SpanKind
from workerxy_monitor.server.app import create_app


@pytest.mark.asyncio
async def test_trace_db_session_token_usage(tmp_path):
    db_file = tmp_path / "test_traces.db"
    db = TraceDB(db_path=db_file)
    await db.initialize()

    session_id = "test-session-xyz-1"

    await db.record_session_tokens(
        session_id=session_id,
        model="gpt-5-mini",
        agent_name="main_agent",
        prompt_tokens=4000,
        completion_tokens=1000,
        cost_usd=0.0012,
    )
    await db.record_session_tokens(
        session_id=session_id,
        model="claude-4.6-sonnet",
        agent_name="cloud_subagent",
        prompt_tokens=2000,
        completion_tokens=500,
        cost_usd=0.0135,
    )

    summary = await db.get_session_token_summary(session_id)
    assert summary["session_id"] == session_id
    assert summary["total_tokens"] == 5000 + 2500
    assert summary["prompt_tokens"] == 6000
    assert summary["completion_tokens"] == 1500
    assert pytest.approx(summary["estimated_cost_usd"], rel=1e-3) == (0.0012 + 0.0135)

    assert "gpt-5-mini" in summary["by_model"]
    assert "claude-4.6-sonnet" in summary["by_model"]
    assert summary["by_agent"]["main_agent"]["model"] == "gpt-5-mini"
    assert summary["by_agent"]["cloud_subagent"]["model"] == "claude-4.6-sonnet"


@pytest.mark.asyncio
async def test_ingest_workerxy_traces_db_with_session_tokens(tmp_path):
    # Create external workerxy_traces.db
    ext_dir = tmp_path / "ext_traces"
    ext_dir.mkdir(parents=True, exist_ok=True)
    ext_db_file = ext_dir / "workerxy_traces.db"

    async with aiosqlite.connect(ext_db_file) as conn:
        await conn.executescript("""
            CREATE TABLE traces (
                trace_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                task_input TEXT,
                task_output TEXT,
                source TEXT,
                status TEXT,
                start_time REAL,
                end_time REAL,
                duration_seconds REAL,
                total_spans INTEGER,
                total_tokens INTEGER,
                total_cost_usd REAL,
                error_count INTEGER
            );
            CREATE TABLE spans (
                span_id TEXT PRIMARY KEY,
                trace_id TEXT,
                parent_span_id TEXT,
                name TEXT,
                kind TEXT,
                agent_name TEXT,
                model TEXT,
                status TEXT,
                start_time REAL,
                end_time REAL,
                duration_seconds REAL,
                prompt_tokens INTEGER,
                completion_tokens INTEGER,
                total_tokens INTEGER,
                cost_usd REAL,
                input_payload TEXT,
                output_payload TEXT,
                error_message TEXT,
                metadata_json TEXT
            );
            CREATE TABLE session_token_usage (
                session_id TEXT NOT NULL,
                model TEXT NOT NULL,
                agent_name TEXT NOT NULL,
                prompt_tokens INTEGER,
                completion_tokens INTEGER,
                total_tokens INTEGER,
                cost_usd REAL,
                calls_count INTEGER,
                last_updated REAL,
                PRIMARY KEY(session_id, model, agent_name)
            );
            INSERT INTO traces VALUES (
                'trace-101', 'sess-101', 'Diagnose BGP flap', 'Flap resolved', 'workerxy',
                'done', 1700000000.0, 1700000005.0, 5.0, 1, 3500, 0.0025, 0
            );
            INSERT INTO spans VALUES (
                'span-101', 'trace-101', NULL, 'main_agent', 'agent', 'main_agent', 'gpt-5-mini',
                'done', 1700000000.0, 1700000005.0, 5.0, 3000, 500, 3500, 0.0025,
                'input', 'output', NULL, '{}'
            );
            INSERT INTO session_token_usage VALUES (
                'sess-101', 'gpt-5-mini', 'main_agent', 3000, 500, 3500, 0.0025, 1, 1700000005.0
            );
        """)
        await conn.commit()

    monitor_db_file = tmp_path / "monitor_traces.db"
    monitor_db = TraceDB(db_path=monitor_db_file)
    await monitor_db.initialize()

    ingestor = HistoricalDataIngestor(trace_db=monitor_db, base_dir=ext_dir)
    count = await ingestor.ingest_workerxy_traces_db()
    assert count == 1

    trace = await monitor_db.get_trace("trace-101")
    assert trace is not None
    assert trace.total_tokens == 3500
    assert pytest.approx(trace.total_cost_usd, rel=1e-3) == 0.0025

    summary = await monitor_db.get_session_token_summary("sess-101")
    assert summary["total_tokens"] == 3500
    assert pytest.approx(summary["estimated_cost_usd"], rel=1e-3) == 0.0025

    # A repeated import is a no-op and must not double aggregate usage.
    second_count = await ingestor.ingest_workerxy_traces_db()
    assert second_count == 0
    repeated_summary = await monitor_db.get_session_token_summary("sess-101")
    assert repeated_summary["total_tokens"] == 3500
    assert pytest.approx(repeated_summary["estimated_cost_usd"], rel=1e-3) == 0.0025


@pytest.mark.asyncio
async def test_session_cost_api_endpoints(tmp_path):
    db_file = tmp_path / "api_test_traces.db"
    db = TraceDB(db_path=db_file)
    await db.initialize()

    # Pre-populate trace and session token usage
    trace = Trace(
        trace_id="api-trace-202",
        session_id="api-sess-202",
        task_input="Test API cost",
        source="workerxy",
        status=SpanStatus.DONE,
        total_tokens=4200,
        total_cost_usd=0.0031,
    )
    await db.save_trace(trace)
    await db.record_session_tokens(
        session_id="api-sess-202",
        model="gpt-5-mini",
        agent_name="main_agent",
        prompt_tokens=3500,
        completion_tokens=700,
        cost_usd=0.0031,
    )

    from workerxy_monitor.db import database
    from workerxy_monitor.server import routes
    orig_fn = database.get_trace_db
    database.get_trace_db = lambda path=None: db
    routes.get_trace_db = lambda path=None: db

    app = create_app()
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/sessions/api-sess-202/cost")
            assert res.status_code == 200
            data = res.json()
            assert data["session_id"] == "api-sess-202"
            assert data["total_tokens"] == 4200
            assert pytest.approx(data["estimated_cost_usd"], rel=1e-3) == 0.0031
            assert "gpt-5-mini" in data["by_model"]

            res_analytics = await client.get("/api/analytics/costs")
            assert res_analytics.status_code == 200
            a_data = res_analytics.json()
            assert a_data["total_traces"] >= 1
            assert a_data["total_tokens"] >= 4200
            assert a_data["total_cost_usd"] >= 0.0031
    finally:
        database.get_trace_db = orig_fn
