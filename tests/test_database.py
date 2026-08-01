"""
Unit tests for WorkerXY Monitor database store.
"""
import pytest
from pathlib import Path
from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.models.schema import Trace, Span, EvaluationScore, SpanKind, SpanStatus


@pytest.mark.asyncio
async def test_trace_db_lifecycle(tmp_path: Path):
    db_path = tmp_path / "test_traces.db"
    db = TraceDB(db_path)
    await db.initialize()

    # Create trace
    trace = Trace(
        trace_id="test_trace_101",
        session_id="test_sess_001",
        task_input="Check BGP status",
        source="unit_test",
        status=SpanStatus.RUNNING,
    )
    await db.save_trace(trace)

    # Create spans
    span1 = Span(
        span_id="span_101_root",
        trace_id="test_trace_101",
        name="LAN_subagent",
        kind=SpanKind.AGENT,
        agent_name="LAN_subagent",
        status=SpanStatus.DONE,
        prompt_tokens=100,
        completion_tokens=50,
    )
    span2 = Span(
        span_id="span_102_tool",
        trace_id="test_trace_101",
        parent_span_id="span_101_root",
        name="net_get_bgp",
        kind=SpanKind.TOOL,
        status=SpanStatus.DONE,
        output_payload="BGP established",
    )
    await db.save_span(span1)
    await db.save_span(span2)

    # Save evaluation
    eval_score = EvaluationScore(
        score_id="eval_001",
        trace_id="test_trace_101",
        metric_name="accuracy",
        score=0.95,
        rationale="BGP accurately triaged",
    )
    await db.save_evaluation(eval_score)

    # Retrieve and verify
    fetched = await db.get_trace("test_trace_101")
    assert fetched is not None
    assert fetched.trace_id == "test_trace_101"
    assert len(fetched.spans) == 2
    assert len(fetched.evaluations) == 1
    assert fetched.total_tokens == 150
    assert fetched.evaluations[0].score == 0.95
