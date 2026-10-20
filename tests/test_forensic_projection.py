import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.models.schema import Span, SpanKind, SpanStatus, Trace
from workerxy_monitor.server.app import create_app


async def _fixture(db: TraceDB) -> None:
    await db.initialize()
    await db.save_trace(Trace(
        trace_id="forensic-trace", session_id="forensic-mission",
        task_input="Repair critical edge", task_output="Attempted repair",
        status=SpanStatus.DONE, start_time=10, end_time=20,
    ))
    for span in (
        Span(span_id="change", trace_id="forensic-trace", name="apply_config",
             kind=SpanKind.TOOL, status=SpanStatus.DONE, start_time=11, end_time=12,
             input_payload={"target": "edge-1", "command": "set interface up"},
             output_payload={"result": "applied"},
             metadata={"before_state": {"admin": "down"}, "after_state": {"admin": "up"}}),
        Span(span_id="denied", trace_id="forensic-trace", name="dangerous_exec",
             kind=SpanKind.TOOL, status=SpanStatus.ERROR, start_time=13, end_time=14,
             input_payload={"target": "edge-1"}, error_message="blocked by policy",
             metadata={"approval_status": "denied", "policy_status": "unsafe"}),
        Span(span_id="retry-1", trace_id="forensic-trace", name="retry check",
             kind=SpanKind.LOOP, status=SpanStatus.DONE, start_time=15, end_time=16),
        Span(span_id="retry-2", trace_id="forensic-trace", name="retry check again",
             kind=SpanKind.LOOP, status=SpanStatus.DONE, start_time=17, end_time=18),
    ):
        await db.save_span(span)


@pytest.mark.asyncio
async def test_forensics_projects_changes_evidence_and_explainable_risk(tmp_path):
    db = TraceDB(tmp_path / "forensics.db")
    await _fixture(db)

    counts = await db.refresh_forensic_projection()
    result = await db.get_mission_forensics("forensic-mission")

    assert result is not None
    assert counts["changes"] == 1
    assert result.risk_level == "critical"
    assert result.changes[0].state_replay_available is True
    assert result.changes[0].before_state == {"admin": "down"}
    assert result.changes[0].approval_status == "unknown"
    assert {signal.signal_type for signal in result.risk_signals} >= {
        "mutation_without_approval", "unverified_change", "approval_denied",
        "unsafe_tool_denied", "tool_failure", "repeated_retries",
    }
    assert any(artifact.kind == "command" for artifact in result.artifacts)
    assert any(finding.status == "supported" for finding in result.findings)

    with sqlite3.connect(db.db_path) as conn:
        assert {row[0] for row in conn.execute("SELECT version FROM schema_migrations")} == {1, 2, 3}
        plan = " ".join(str(value) for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM mission_risk_signals WHERE mission_id='forensic-mission' AND severity='critical'"
        ) for value in row)
    assert "idx_mission_risk_signals_mission_severity" in plan


@pytest.mark.asyncio
async def test_forensic_api_and_mission_risk_search(tmp_path):
    db = TraceDB(tmp_path / "forensic-api.db")
    await _fixture(db)

    from workerxy_monitor.server import routes
    original = routes.get_trace_db
    routes.get_trace_db = lambda path=None: db
    try:
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
            detail = await client.get("/api/missions/forensic-mission/forensics")
            assert detail.status_code == 200
            assert detail.json()["summary"]["risk_signals"] >= 6

            missions = await client.get("/api/missions", params={"signal": "unsafe_tool_denied"})
            assert missions.status_code == 200
            assert [item["mission_id"] for item in missions.json()["items"]] == ["forensic-mission"]

            approvals = await client.get("/api/missions", params={"approval": "unknown"})
            assert approvals.status_code == 200
            assert approvals.json()["items"][0]["risk_level"] == "critical"
    finally:
        routes.get_trace_db = original
