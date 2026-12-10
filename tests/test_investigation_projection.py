import asyncio
import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.models.schema import Span, SpanKind, SpanStatus, Trace
from workerxy_monitor.server.app import create_app


@pytest.mark.asyncio
async def test_initialize_is_single_flight_for_parallel_page_requests(tmp_path):
    db = TraceDB(tmp_path / "parallel-initialize.db")

    await asyncio.gather(*(db.initialize() for _ in range(8)))

    with sqlite3.connect(db.db_path) as conn:
        versions = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(traces)")}
    assert versions == {1, 2, 3, 4, 5, 6, 7}
    assert {"data_origin", "completeness", "source_ref"} <= columns


async def _investigation_fixture(db: TraceDB) -> None:
    await db.initialize()
    await db.save_trace(Trace(
        trace_id="trace-investigate", session_id="mission-investigate", run_id="run-1",
        owner="operator-a", task_input="Diagnose and repair edge-1",
        task_output="The interface was repaired and verified.", status=SpanStatus.DONE,
        start_time=100.0, end_time=112.0,
    ))
    spans = [
        Span(span_id="root", trace_id="trace-investigate", name="planning diagnosis",
             kind=SpanKind.AGENT, agent_name="lead", status=SpanStatus.DONE,
             start_time=100.5, end_time=110.0),
        Span(span_id="read", trace_id="trace-investigate", parent_span_id="root",
             name="show_interface", kind=SpanKind.TOOL, agent_name="network_agent",
             status=SpanStatus.DONE, start_time=101.0, end_time=104.0,
             input_payload={"target": "edge-1", "command": "show interface"},
             output_payload={"result": "interface is down"}),
        Span(span_id="write", trace_id="trace-investigate", parent_span_id="root",
             name="apply_interface_config", kind=SpanKind.TOOL, agent_name="repair_agent",
             status=SpanStatus.DONE, start_time=102.0, end_time=105.0,
             input_payload={"target": "edge-1", "command": "set interface up"},
             output_payload={"result": "configuration applied"},
             metadata={"approval_status": "granted", "verification_status": "verified"}),
        Span(span_id="wait", trace_id="trace-investigate", parent_span_id="root",
             name="wait for convergence", kind=SpanKind.CHAIN, agent_name="lead",
             status=SpanStatus.DONE, start_time=105.0, end_time=107.0),
        Span(span_id="retry", trace_id="trace-investigate", parent_span_id="root",
             name="retry verification", kind=SpanKind.LOOP, agent_name="lead",
             status=SpanStatus.ERROR, start_time=107.0, end_time=108.0,
             error_message="first verification failed"),
    ]
    for span in spans:
        await db.save_span(span)


@pytest.mark.asyncio
async def test_investigation_projection_normalizes_actions_evidence_and_parallel_work(tmp_path):
    db = TraceDB(tmp_path / "investigation.db")
    await _investigation_fixture(db)

    counts = await db.refresh_investigation_projection()
    timeline = await db.get_investigation_timeline("mission-investigate")

    assert counts == {"events": 7, "actions": 2, "evidence": 3}
    assert timeline is not None
    assert timeline.events[0].event_type == "task_started"
    assert timeline.events[-1].event_type == "task_completed"
    assert {event.event_type for event in timeline.events} >= {"planning", "tool", "wait", "retry"}
    assert {event.lane for event in timeline.events} >= {"mission", "lead", "network_agent", "repair_agent"}

    read = next(event for event in timeline.events if event.span_id == "read")
    write = next(event for event in timeline.events if event.span_id == "write")
    assert read.parallel_group == "span:root"
    assert write.parallel_group == "span:root"
    assert read.action is not None and read.action.mutation_kind == "read"
    assert write.action is not None and write.action.mutation_kind == "write"
    assert write.action.approval_status == "granted"
    assert read.evidence[0].source_ref == "trace:trace-investigate/span:read"
    assert next(event for event in timeline.events if event.span_id == "root").metadata["critical_path"] is True

    # Rebuilds are deterministic and do not duplicate projected records.
    await db.refresh_investigation_projection()
    with sqlite3.connect(db.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM investigation_events").fetchone()[0] == 7
        assert conn.execute("SELECT COUNT(*) FROM investigation_actions").fetchone()[0] == 2


@pytest.mark.asyncio
async def test_investigation_timeline_api_supports_semantic_filters(tmp_path):
    db = TraceDB(tmp_path / "investigation-api.db")
    await _investigation_fixture(db)

    from workerxy_monitor.server import routes
    original = routes.get_trace_db
    routes.get_trace_db = lambda path=None: db
    try:
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
            response = await client.get("/api/missions/mission-investigate/timeline")
            assert response.status_code == 200
            body = response.json()
            assert body["mission_id"] == "mission-investigate"
            assert body["counts"]["tool"] == 2
            assert body["lanes"] == sorted(body["lanes"])

            filtered = await client.get(
                "/api/missions/mission-investigate/timeline",
                params={"event_type": "tool", "lane": "repair_agent"},
            )
            assert filtered.status_code == 200
            assert [event["span_id"] for event in filtered.json()["events"]] == ["write"]

            timing_response = await client.get("/api/missions/mission-investigate/timing")
            assert timing_response.status_code == 200
            timing = timing_response.json()
            assert timing["elapsed_seconds"] == pytest.approx(12.0)
            assert timing["active_seconds"] == pytest.approx(9.5)
            assert timing["idle_seconds"] == pytest.approx(2.5)
            assert timing["parallel_seconds"] == pytest.approx(2.0)
            assert timing["timed_step_count"] == 5
            assert timing["untimed_step_count"] == 0
            assert timing["runs"][0]["run_id"] == "run-1"
            root = next(step for step in timing["steps"] if step["span_id"] == "root")
            assert root["duration_seconds"] == pytest.approx(9.5)
            assert root["self_seconds"] == pytest.approx(2.5)
            assert root["is_critical"] is True
            read = next(step for step in timing["steps"] if step["span_id"] == "read")
            assert read["is_parallel"] is True
            assert read["elapsed_percent"] == pytest.approx(100 / 12)

            missing = await client.get("/api/missions/does-not-exist/timeline")
            assert missing.status_code == 404
            missing_timing = await client.get("/api/missions/does-not-exist/timing")
            assert missing_timing.status_code == 404
    finally:
        routes.get_trace_db = original
