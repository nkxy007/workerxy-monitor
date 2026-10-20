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
             metadata={"approval_status": "not_requested", "before_state": {"admin": "down"}, "after_state": {"admin": "up"}}),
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
    assert result.changes[0].approval_status == "not_requested"
    assert result.changes[0].execution_disposition == "executed"
    assert result.changes[0].control_outcome == "unapproved_action_executed"
    assert {signal.signal_type for signal in result.risk_signals} >= {
        "mutation_without_approval", "unverified_change", "approval_denied",
        "unsafe_tool_denied", "tool_failure", "repeated_retries",
    }
    assert any(artifact.kind == "command" for artifact in result.artifacts)
    assert any(finding.status == "supported" for finding in result.findings)

    with sqlite3.connect(db.db_path) as conn:
        assert {row[0] for row in conn.execute("SELECT version FROM schema_migrations")} == {1, 2, 3, 4, 5, 6, 7}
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

            approvals = await client.get("/api/missions", params={"approval": "not_requested"})
            assert approvals.status_code == 200
            assert approvals.json()["items"][0]["risk_level"] == "critical"

            outcomes = await client.get("/api/missions", params={"outcome": "unapproved_action_executed"})
            assert outcomes.status_code == 200
            assert [item["mission_id"] for item in outcomes.json()["items"]] == ["forensic-mission"]
    finally:
        routes.get_trace_db = original


@pytest.mark.asyncio
async def test_forensics_normalizes_legacy_tools_and_avoids_coordination_false_positives(tmp_path):
    db = TraceDB(tmp_path / "forensic-classification.db")
    await db.initialize()
    await db.save_trace(Trace(
        trace_id="classification-trace", session_id="classification-mission",
        task_input="Review and repair edge", status=SpanStatus.DONE,
        start_time=10, end_time=30,
    ))
    spans = (
        Span(span_id="task-call", trace_id="classification-trace", name="task",
             kind=SpanKind.TOOL, status=SpanStatus.DONE, start_time=11, end_time=12,
             input_payload={"description": "Perform an approved configuration rollback"}),
        Span(span_id="memory-call", trace_id="classification-trace", name="network_tools_server__memory_episode_add_step",
             kind=SpanKind.TOOL, status=SpanStatus.DONE, start_time=13, end_time=14,
             input_payload={"content": "Created and verified the change"}),
        Span(span_id="serialized-read", trace_id="classification-trace",
             name="{'name': 'execute_shell_command', 'args': {'command': 'ping -c 2 8.8.8.8'}}",
             kind=SpanKind.TOOL, status=SpanStatus.DONE, start_time=15, end_time=16),
        Span(span_id="diagnostic-shell", trace_id="classification-trace", name="cloud_ssh_tool",
             kind=SpanKind.TOOL, status=SpanStatus.DONE, start_time=16, end_time=17,
             input_payload={"command": "set -o pipefail; aws configure list; curl -s https://example.com > /dev/null"}),
        Span(span_id="html-diagnostic", trace_id="classification-trace", name="execute_shell_command",
             kind=SpanKind.TOOL, status=SpanStatus.DONE, start_time=17, end_time=18,
             input_payload={"command": "echo '<title>status</title>'; curl -s https://example.com | grep '<title>'"}),
        Span(span_id="unknown-approval", trace_id="classification-trace", name="write_file",
             kind=SpanKind.TOOL, status=SpanStatus.DONE, start_time=19, end_time=20,
             input_payload={"path": "/tmp/example", "content": "value"}),
    )
    for span in spans:
        await db.save_span(span)

    await db.refresh_forensic_projection()
    timeline = await db.get_investigation_timeline("classification-mission")
    result = await db.get_mission_forensics("classification-mission")

    assert timeline is not None and result is not None
    actions = {event.span_id: event.action for event in timeline.events if event.action}
    assert actions["serialized-read"].tool_name == "execute_shell_command"
    assert actions["serialized-read"].mutation_kind == "read"
    assert actions["diagnostic-shell"].mutation_kind == "unknown"
    assert actions["html-diagnostic"].mutation_kind == "unknown"
    assert actions["task-call"].mutation_kind == "unknown"
    assert actions["memory-call"].mutation_kind == "unknown"
    assert [change.tool_name for change in result.changes] == ["write_file"]
    assert result.changes[0].risk_level == "medium"
    assert "approval_unknown" in result.changes[0].quality_flags
    signal_types = {signal.signal_type for signal in result.risk_signals}
    assert "mutation_approval_unknown" in signal_types
    assert "mutation_without_approval" not in signal_types


@pytest.mark.asyncio
async def test_forensic_refresh_reuses_fresh_investigation_projection(tmp_path, monkeypatch):
    db = TraceDB(tmp_path / "forensic-refresh.db")
    await _fixture(db)
    await db.refresh_mission_projection()
    await db.refresh_investigation_projection()
    original = db.refresh_investigation_projection
    calls = 0

    async def counted_refresh(mission_id=None):
        nonlocal calls
        calls += 1
        return await original(mission_id)

    monkeypatch.setattr(db, "refresh_investigation_projection", counted_refresh)
    await db.refresh_forensic_projection()
    assert calls == 0
