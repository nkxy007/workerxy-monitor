import asyncio
import sqlite3
import time

import pytest
from httpx import ASGITransport, AsyncClient

from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.models.schema import Span, SpanKind, SpanStatus, Trace
from workerxy_monitor.server.app import create_app


@pytest.mark.asyncio
async def test_additive_migration_preserves_legacy_trace(tmp_path):
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """CREATE TABLE traces (
                trace_id TEXT PRIMARY KEY, session_id TEXT NOT NULL,
                task_input TEXT, task_output TEXT, source TEXT, status TEXT NOT NULL,
                start_time REAL NOT NULL, end_time REAL, duration_seconds REAL,
                total_spans INTEGER DEFAULT 0, total_tokens INTEGER DEFAULT 0,
                total_cost_usd REAL DEFAULT 0.0, error_count INTEGER DEFAULT 0
            )"""
        )
        conn.execute(
            "INSERT INTO traces VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("legacy-1", "mission-1", "Diagnose edge", "Done", "deep_agent", "done",
             100.0, 110.0, 10.0, 0, 0, 0.0, 0),
        )

    db = TraceDB(db_path)
    await db.initialize()
    trace = await db.get_trace("legacy-1")

    assert trace is not None
    assert trace.task_input == "Diagnose edge"
    assert trace.data_origin.value == "native"
    with sqlite3.connect(db_path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(traces)")}
    assert {"run_id", "owner", "data_origin", "completeness", "quality_flags_json", "source_ref"} <= columns


@pytest.mark.asyncio
async def test_quality_flags_and_health_are_non_destructive(tmp_path):
    db = TraceDB(tmp_path / "quality.db")
    await db.initialize()
    stale_start = time.time() - 7200
    await db.save_trace(Trace(
        trace_id="stale-1", session_id="mission-stale", task_input="Investigate",
        status=SpanStatus.RUNNING, start_time=stale_start,
        total_tokens=500, total_cost_usd=0.0,
    ))
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            """INSERT INTO spans(span_id, trace_id, name, kind, status, start_time)
               VALUES ('orphan-1', 'missing-trace', 'lost tool', 'tool', 'done', ?)""",
            (stale_start,),
        )

    health = await db.telemetry_health(stale_after_seconds=3600)
    trace = await db.get_trace("stale-1")

    assert trace is not None
    assert trace.status == SpanStatus.RUNNING
    assert {"stale_running", "no_spans", "tokens_without_cost"} <= set(trace.quality_flags)
    assert trace.completeness < 1.0
    assert health["access_mode"] == "local_offline"
    assert health["security"]["authorization_enforced"] is False
    assert health["summary"]["stale_running"] == 1
    assert health["summary"]["orphan_spans"] == 1
    assert health["anomalies"]["orphan_span"] == 1


@pytest.mark.asyncio
async def test_concurrent_health_and_mission_reads_share_one_quality_refresh(tmp_path, monkeypatch):
    db = TraceDB(tmp_path / "quality-concurrency.db")
    await db.initialize()
    await db.save_trace(Trace(
        trace_id="concurrent-trace", session_id="concurrent-mission",
        task_input="Check health", status=SpanStatus.DONE,
        start_time=10, end_time=20,
    ))
    original = db.refresh_trace_quality
    calls = 0

    async def counted_refresh(stale_after_seconds=3600):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.02)
        return await original(stale_after_seconds=stale_after_seconds)

    monkeypatch.setattr(db, "refresh_trace_quality", counted_refresh)
    health, missions = await asyncio.gather(
        db.telemetry_health(), db.refresh_mission_projection()
    )

    assert calls == 1
    assert health["summary"]["total"] == 1
    assert missions == {"missions": 1, "runs": 1}


@pytest.mark.asyncio
async def test_expired_completed_projection_does_not_force_database_rebuild(tmp_path, monkeypatch):
    db = TraceDB(tmp_path / "completed-projection.db")
    await db.initialize()
    await db.save_trace(Trace(
        trace_id="completed-trace", session_id="completed-mission",
        task_input="Completed work", status=SpanStatus.DONE,
        start_time=10, end_time=20,
    ))
    await db.refresh_mission_projection()
    with sqlite3.connect(db.db_path) as conn:
        conn.execute("UPDATE projection_state SET updated_at=0 WHERE name='missions'")

    async def unexpected_rebuild(*_args, **_kwargs):
        raise AssertionError("unchanged completed missions must not trigger a full rebuild")

    monkeypatch.setattr(db, "refresh_mission_projection", unexpected_rebuild)
    await db.ensure_mission_projection(max_age_seconds=0)


@pytest.mark.asyncio
async def test_mission_projection_groups_runs_and_exposes_detail(tmp_path):
    db = TraceDB(tmp_path / "missions.db")
    await db.initialize()
    await db.save_trace(Trace(
        trace_id="trace-1", session_id="mission-42", run_id="run-1",
        owner="alice", task_input="Diagnose branch DNS", source="deep_agent",
        status=SpanStatus.DONE, start_time=100.0, end_time=110.0,
    ))
    await db.save_span(Span(
        span_id="span-1", trace_id="trace-1", name="dns_agent",
        agent_name="dns_agent", kind=SpanKind.AGENT, status=SpanStatus.DONE,
        start_time=100.0, end_time=105.0,
    ))
    await db.save_trace(Trace(
        trace_id="trace-2", session_id="mission-42", run_id="run-2",
        owner="alice", task_input="Verify DNS recovery", task_output="DNS is healthy",
        source="deep_agent",
        status=SpanStatus.DONE, start_time=120.0, end_time=130.0,
    ))
    await db.save_span(Span(
        span_id="span-2", trace_id="trace-2", name="verify_dns_health_check",
        agent_name="dns_agent", kind=SpanKind.TOOL, status=SpanStatus.DONE,
        start_time=120.0, end_time=129.0,
        metadata={"device": "branch-dns-1", "severity": "high"},
    ))

    projected = await db.refresh_mission_projection()
    mission = await db.get_mission("mission-42")

    assert projected == {"missions": 1, "runs": 2}
    assert mission is not None
    assert mission.lifecycle == "completed"
    assert mission.owner == "alice"
    assert mission.run_count == 2
    assert [run.run_id for run in mission.runs] == ["run-1", "run-2"]
    assert len(mission.traces) == 2
    assert mission.traces[-1]["task_output"] == "DNS is healthy"
    assert mission.affected_resources == ["branch-dns-1"]
    assert mission.verification_status == "verified"


@pytest.mark.asyncio
async def test_mission_inbox_supports_latest_oldest_and_longest_sorting(tmp_path):
    db = TraceDB(tmp_path / "mission-sorting.db")
    await db.initialize()
    traces = [
        Trace(trace_id="old-failed", session_id="mission-old", run_id="run-old",
              task_input="Old failure", status=SpanStatus.ERROR, start_time=10, end_time=15),
        Trace(trace_id="long", session_id="mission-long", run_id="run-long",
              task_input="Long session", status=SpanStatus.DONE, start_time=50, end_time=100),
        Trace(trace_id="new", session_id="mission-new", run_id="run-new",
              task_input="Newest run", status=SpanStatus.DONE, start_time=200, end_time=210),
    ]
    for trace in traces:
        await db.save_trace(trace)
    await db.refresh_mission_projection()

    attention = await db.list_missions(sort_by="attention")
    latest = await db.list_missions(sort_by="latest_run")
    oldest = await db.list_missions(sort_by="oldest_run")
    longest = await db.list_missions(sort_by="longest_session")

    assert [item.mission_id for item in attention] == ["mission-old", "mission-new", "mission-long"]
    assert [item.mission_id for item in latest] == ["mission-new", "mission-long", "mission-old"]
    assert [item.latest_run_started_at for item in latest] == [200, 50, 10]
    assert [item.mission_id for item in oldest] == ["mission-old", "mission-long", "mission-new"]
    assert [item.mission_id for item in longest] == ["mission-long", "mission-new", "mission-old"]


@pytest.mark.asyncio
async def test_mission_and_health_api_contracts(tmp_path):
    db = TraceDB(tmp_path / "mission-api.db")
    await db.initialize()
    await db.save_trace(Trace(
        trace_id="api-trace", session_id="api-mission", task_input="Check WAN",
        source="deep_agent", status=SpanStatus.DONE, start_time=100.0, end_time=105.0,
    ))

    from workerxy_monitor.server import routes
    original = routes.get_trace_db
    routes.get_trace_db = lambda path=None: db
    try:
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
            page = await client.get("/api/missions")
            assert page.status_code == 200
            assert page.json()["items"][0]["mission_id"] == "api-mission"
            assert "facets" in page.json()

            sorted_page = await client.get("/api/missions", params={"sort": "latest_run"})
            assert sorted_page.status_code == 200
            assert sorted_page.json()["items"][0]["mission_id"] == "api-mission"

            invalid_sort = await client.get("/api/missions", params={"sort": "not-a-sort"})
            assert invalid_sort.status_code == 422

            detail = await client.get("/api/missions/api-mission")
            assert detail.status_code == 200
            assert detail.json()["runs"][0]["trace_id"] == "api-trace"

            health = await client.get("/api/telemetry/health")
            assert health.status_code == 200
            assert health.json()["access_mode"] == "local_offline"
    finally:
        routes.get_trace_db = original
