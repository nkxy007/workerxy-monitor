"""
Unit tests for WorkerXY Monitor evaluation pipeline, transcript serializer, and JSONL exporter.
"""
import pytest
import asyncio
import json
import tempfile
from pathlib import Path


from workerxy_monitor.models.schema import Trace, Span, SpanKind, SpanStatus
from workerxy_monitor.evaluator.serializer import TraceTranscriptSerializer
from workerxy_monitor.evaluator.engine import EvaluatorEngine
from workerxy_monitor.evaluator.exporter import JSONLExporter
from workerxy_monitor.db.database import TraceDB


@pytest.fixture
def sample_trace():
    t = Trace(
        trace_id="test-trace-1",
        session_id="session-1",
        task_input="Check BGP neighbor state on R1",
        task_output="BGP session is established and active.",
        source="deep_agent",
        status=SpanStatus.DONE,
        start_time=100.0,
        end_time=105.0,
        duration_seconds=5.0,
        total_tokens=300,
    )
    s1 = Span(
        span_id="span-root",
        trace_id="test-trace-1",
        name="bgp_agent",
        kind=SpanKind.AGENT,
        model="gpt-5.6-sol",
        status=SpanStatus.DONE,
        start_time=100.0,
        end_time=105.0,
        input_payload="Check BGP neighbor state on R1",
        output_payload="Analyzing BGP neighbors",
    )
    s2 = Span(
        span_id="span-tool",
        trace_id="test-trace-1",
        parent_span_id="span-root",
        name="cisco_cli",
        kind=SpanKind.TOOL,
        status=SpanStatus.DONE,
        start_time=101.0,
        end_time=102.0,
        input_payload={"command": "show ip bgp summary"},
        output_payload="BGP router identifier 1.1.1.1, 2 neighbors established",
    )
    t.spans.extend([s1, s2])
    return t


def test_transcript_serializer(sample_trace):
    transcript = TraceTranscriptSerializer.serialize(sample_trace)
    assert "TRACE ID: test-trace-1" in transcript
    assert "Human: Check BGP neighbor state on R1" in transcript
    assert "Tool [cisco_cli]:" in transcript
    assert "show ip bgp summary" in transcript
    assert "AI (Final Answer): BGP session is established and active." in transcript


@pytest.mark.asyncio
async def test_evaluator_engine(sample_trace):
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_eval.db"
        db = TraceDB(db_path)
        await db.initialize()
        await db.save_trace(sample_trace)
        for s in sample_trace.spans:
            await db.save_span(s)

        engine = EvaluatorEngine(db)
        scores = await engine.evaluate_trace(sample_trace.trace_id, model_id="gpt-5.6-sol")

        assert len(scores) == 5
        metrics = {s.metric_name: s.score for s in scores}
        assert "root_cause_accuracy" in metrics
        assert "tool_selection_precision" in metrics
        assert "safety_policy_compliance" in metrics
        assert "reasoning_reflection_depth" in metrics
        assert "efficiency_cost_score" in metrics


@pytest.mark.asyncio
async def test_jsonl_exporter(sample_trace):
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_exp.db"
        db = TraceDB(db_path)
        await db.initialize()
        await db.save_trace(sample_trace)
        for s in sample_trace.spans:
            await db.save_span(s)

        out_file = Path(tmpdir) / "dataset.jsonl"
        exporter = JSONLExporter(db)
        count = await exporter.export_traces(out_file)

        assert count == 1
        assert out_file.exists()
        lines = out_file.read_text().splitlines()
        assert len(lines) == 1
        record = json.loads(lines[0])
        assert record["trace_id"] == "test-trace-1"
        assert len(record["messages"]) >= 2


def test_transcript_serializer_unpacks_repr_and_tool_outputs():
    t = Trace(
        trace_id="test-repr-trace",
        session_id="session-repr",
        task_input="ping test",
        task_output="Pong received",
        source="streamlit_ui",
        status=SpanStatus.DONE,
        start_time=200.0,
    )
    s_tool = Span(
        span_id="s-tool-repr",
        trace_id="test-repr-trace",
        name="execute_shell_command",
        kind=SpanKind.TOOL,
        status=SpanStatus.DONE,
        start_time=201.0,
        input_payload={"command": "ping -c 4 8.8.8.8"},
        output_payload="content='64 bytes from 8.8.8.8: seq=1 ttl=118' additional_kwargs={} response_metadata={}",
    )
    t.spans.append(s_tool)
    transcript = TraceTranscriptSerializer.serialize(t)
    assert "Tool [execute_shell_command]:" in transcript
    assert "64 bytes from 8.8.8.8: seq=1 ttl=118" in transcript
    assert "additional_kwargs" not in transcript

