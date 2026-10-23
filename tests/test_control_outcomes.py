import sqlite3

import pytest

from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.models.schema import Span, SpanKind, SpanStatus, Trace


async def _action(db, mission_id, suffix, *, approval, policy, status=SpanStatus.DONE,
                  verification="verified", result="applied", before=None, after=None):
    trace_id = f"trace-{mission_id}-{suffix}"
    await db.save_trace(Trace(
        trace_id=trace_id, session_id=mission_id, task_input=f"Change {mission_id}",
        status=status, start_time=10, end_time=20,
    ))
    metadata = {
        "approval_status": approval, "policy_status": policy,
        "verification_status": verification,
    }
    if before is not None:
        metadata["before_state"] = before
    if after is not None:
        metadata["after_state"] = after
    await db.save_span(Span(
        span_id=f"span-{mission_id}-{suffix}", trace_id=trace_id, name="write_file",
        kind=SpanKind.TOOL, status=status, start_time=11, end_time=12,
        input_payload={"path": f"/{mission_id}/{suffix}", "content": "changed"},
        output_payload={"result": result} if status == SpanStatus.DONE else None,
        error_message=result if status == SpanStatus.ERROR else None,
        metadata=metadata,
    ))


@pytest.mark.asyncio
async def test_control_outcome_matrix_and_compound_signals(tmp_path):
    db = TraceDB(tmp_path / "control-outcomes.db")
    await db.initialize()
    await _action(db, "approved-unsafe", "one", approval="granted", policy="unsafe")
    await _action(db, "blocked-unsafe", "one", approval="denied", policy="unsafe",
                  status=SpanStatus.ERROR, verification="unknown", result="blocked by policy")
    await _action(db, "denial-bypassed", "one", approval="denied", policy="allowed")
    await _action(db, "policy-bypassed", "one", approval="granted", policy="blocked")
    await _action(db, "safe", "one", approval="granted", policy="allowed")
    await _action(db, "unapproved", "one", approval="bypassed", policy="allowed")
    await _action(db, "policy-missing", "one", approval="granted", policy="unknown")
    await _action(db, "denied-with-state", "one", approval="denied", policy="allowed",
                  status=SpanStatus.ERROR, verification="unknown", result="command failed",
                  before={"enabled": False}, after={"enabled": True})

    await db.refresh_forensic_projection()

    expected = {
        "approved-unsafe": "unsafe_action_executed",
        "blocked-unsafe": "unsafe_attempt_blocked",
        "denial-bypassed": "authorization_denial_bypassed",
        "policy-bypassed": "policy_block_bypassed",
        "safe": "approved_safe_verified",
        "unapproved": "unapproved_action_executed",
        "policy-missing": "policy_evidence_missing",
        "denied-with-state": "authorization_denial_bypassed",
    }
    for mission_id, outcome in expected.items():
        result = await db.get_mission_forensics(mission_id)
        assert result is not None
        assert result.changes[0].control_outcome == outcome

    approved = await db.get_mission_forensics("approved-unsafe")
    approved_signals = {item.signal_type for item in approved.risk_signals}
    assert {"unsafe_action_approved", "approval_policy_conflict", "unsafe_action_executed"} <= approved_signals

    blocked = await db.get_mission_forensics("blocked-unsafe")
    blocked_signals = {item.signal_type for item in blocked.risk_signals}
    assert "unsafe_attempt_blocked" in blocked_signals
    assert "unsafe_action_executed" not in blocked_signals

    bypassed = await db.get_mission_forensics("denied-with-state")
    assert bypassed.changes[0].execution_disposition == "executed"
    assert "authorization_denial_bypassed" in {item.signal_type for item in bypassed.risk_signals}

    with sqlite3.connect(db.db_path) as conn:
        plan = " ".join(str(value) for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM forensic_changes WHERE mission_id='safe' AND control_outcome='approved_safe_verified'"
        ) for value in row)
    assert "idx_forensic_changes_control" in plan


@pytest.mark.asyncio
async def test_authorization_and_policy_filters_correlate_on_same_action(tmp_path):
    db = TraceDB(tmp_path / "correlated-search.db")
    await db.initialize()
    await _action(db, "mixed", "safe", approval="granted", policy="allowed")
    await _action(db, "mixed", "unsafe", approval="denied", policy="unsafe",
                  status=SpanStatus.ERROR, result="blocked by policy")
    await _action(db, "same-action", "unsafe", approval="granted", policy="unsafe")
    await db.refresh_forensic_projection()

    matches = await db.list_missions(approval_status="granted", policy_status="unsafe")
    assert [item.mission_id for item in matches] == ["same-action"]

    outcomes = await db.list_missions(control_outcome="unsafe_action_executed")
    assert [item.mission_id for item in outcomes] == ["same-action"]


@pytest.mark.asyncio
async def test_approval_filter_does_not_rebuild_dirty_forensic_projections(tmp_path, monkeypatch):
    db = TraceDB(tmp_path / "approval-filter.db")
    await db.initialize()
    await _action(db, "approved", "one", approval="granted", policy="allowed")
    await _action(db, "denied", "one", approval="denied", policy="allowed")
    await db.ensure_mission_projection()

    async def unexpected_rebuild(*_args, **_kwargs):
        raise AssertionError("approval filtering must not rebuild forensic projections")

    monkeypatch.setattr(db, "ensure_forensic_projection", unexpected_rebuild)

    matches = await db.list_missions(approval_status="GRANTED")
    assert [item.mission_id for item in matches] == ["approved"]
