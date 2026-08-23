"""
WorkerXY Monitor — FastAPI Telemetry & Replay API Routes
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, HTTPException, Query

from workerxy_monitor.db.database import get_trace_db
from workerxy_monitor.db.extractors import HistoricalDataIngestor
from workerxy_monitor.collector.otel_collector import OTELCollector
from workerxy_monitor.models.schema import Trace, Span, EvaluationScore

logger = logging.getLogger("workerxy_monitor.server.routes")
router = APIRouter(prefix="/api")


@router.get("/health")
async def health_check():
    """Service health check."""
    return {"status": "ok", "service": "workerxy-monitor"}


@router.get("/traces", response_model=List[Trace])
async def list_traces(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    source: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
):
    """List agent execution traces with optional source and status filtering."""
    db = get_trace_db()
    await db.initialize()
    return await db.list_traces(limit=limit, offset=offset, source=source, status=status)


@router.get("/traces/{trace_id}", response_model=Trace)
async def get_trace(trace_id: str):
    """Get full execution trace including spans and evaluations."""
    db = get_trace_db()
    await db.initialize()
    trace = await db.get_trace(trace_id)
    if not trace:
        # Try prefix matching
        all_traces = await db.list_traces(limit=500)
        matches = [t for t in all_traces if t.trace_id.startswith(trace_id)]
        if matches:
            trace = await db.get_trace(matches[0].trace_id)

    if not trace:
        raise HTTPException(status_code=404, detail=f"Trace '{trace_id}' not found.")

    if (trace.total_tokens == 0 or trace.total_cost_usd == 0.0) and trace.session_id:
        summary = await db.get_session_token_summary(trace.session_id)
        if summary and summary.get("total_tokens", 0) > 0:
            if trace.total_tokens == 0:
                trace.total_tokens = summary["total_tokens"]
            if trace.total_cost_usd == 0.0:
                trace.total_cost_usd = summary["estimated_cost_usd"]

    return trace


@router.get("/sessions/{session_id}/cost")
async def get_session_cost(session_id: str):
    """Get aggregated token usage and USD cost breakdown for a session."""
    db = get_trace_db()
    await db.initialize()
    summary = await db.get_session_token_summary(session_id)
    return summary


@router.get("/analytics/costs")
async def get_cost_analytics():
    """Get cost and token analytics across all ingested traces."""
    db = get_trace_db()
    await db.initialize()
    traces = await db.list_traces(limit=1000)
    total_cost = sum(t.total_cost_usd for t in traces)
    total_tokens = sum(t.total_tokens for t in traces)
    avg_cost = (total_cost / len(traces)) if traces else 0.0
    return {
        "total_traces": len(traces),
        "total_cost_usd": round(total_cost, 6),
        "total_tokens": total_tokens,
        "avg_cost_per_task_usd": round(avg_cost, 6),
    }


@router.post("/traces/ingest-event")
async def ingest_event(payload: Dict[str, Any]):
    """Ingest a live telemetry event / span from an agent runtime or external harness."""
    collector = OTELCollector()
    span = await collector.ingest_event(payload)
    return {"status": "success", "span_id": span.span_id, "trace_id": span.trace_id}


@router.post("/ingest-historical")
async def ingest_historical():
    """Trigger ingestion of WorkerXY historical databases."""
    db = get_trace_db()
    ingestor = HistoricalDataIngestor(db)
    counts = await ingestor.ingest_all()
    return {"status": "completed", "ingested_records": counts}


from workerxy_monitor.evaluator.engine import EvaluatorEngine, EVALUATOR_MODELS
from workerxy_monitor.evaluator.exporter import JSONLExporter


@router.get("/evaluations/models")
async def list_evaluator_models():
    """List available LLM judge models for evaluation."""
    return {"models": EVALUATOR_MODELS}


@router.post("/evaluations/run")
async def run_evaluation(payload: Dict[str, Any]):
    """Trigger LLM-as-a-Judge evaluation for a trace."""
    trace_id = payload.get("trace_id")
    if not trace_id:
        raise HTTPException(status_code=400, detail="trace_id is required.")

    model_id = payload.get("model_id", "gpt-5.6-sol")
    engine = EvaluatorEngine()
    try:
        scores = await engine.evaluate_trace(trace_id=trace_id, model_id=model_id)
        return {
            "status": "completed",
            "trace_id": trace_id,
            "model_id": model_id,
            "evaluations": [s.model_dump() for s in scores],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/evaluations/{trace_id}")
async def get_trace_evaluations(trace_id: str):
    """Fetch stored evaluation scores for a trace."""
    db = get_trace_db()
    await db.initialize()
    trace = await db.get_trace(trace_id)
    if not trace:
        raise HTTPException(status_code=404, detail=f"Trace '{trace_id}' not found.")
    return {"trace_id": trace_id, "evaluations": trace.evaluations}


@router.post("/export/jsonl")
async def export_jsonl(payload: Dict[str, Any]):
    """Export traces to JSONL dataset file."""
    output_path = payload.get("output_path", "/tmp/workerxy_dataset.jsonl")
    limit = payload.get("limit", 100)
    source_filter = payload.get("source")

    exporter = JSONLExporter()
    count = await exporter.export_traces(output_path=output_path, limit=limit, source_filter=source_filter)
    return {"status": "completed", "output_path": str(output_path), "exported_count": count}


@router.get("/analytics/grouped-tasks")
async def get_grouped_task_analytics():
    """Group execution traces by task_input prompt to calculate progression and improvement deltas."""
    db = get_trace_db()
    await db.initialize()
    traces = await db.list_traces(limit=1000)

    prompt_groups: Dict[str, List[Any]] = {}
    for summary_t in traces:
        raw_prompt = summary_t.task_input.strip() if summary_t.task_input else ""
        if not raw_prompt:
            continue
        key = " ".join(raw_prompt.split()).lower()
        prompt_groups.setdefault(key, []).append(summary_t)

    results = []
    for key, group_summaries in prompt_groups.items():
        full_group = []
        for s_t in group_summaries:
            t = await db.get_trace(s_t.trace_id)
            if t:
                full_group.append(t)

        if not full_group:
            continue

        full_group.sort(key=lambda t: t.start_time)
        original_prompt = full_group[0].task_input or key

        runs = []
        for t in full_group:
            model_tag = "unknown"
            for s in t.spans:
                if s.model:
                    model_tag = s.model
                    break

            scores_dict = {ev.metric_name: ev.score for ev in t.evaluations}
            overall = (
                sum(scores_dict.values()) / len(scores_dict)
                if scores_dict
                else None
            )

            runs.append({
                "trace_id": t.trace_id,
                "timestamp": t.start_time,
                "status": t.status.value if hasattr(t.status, "value") else str(t.status),
                "serving_model": model_tag,
                "duration_seconds": t.duration_seconds,
                "total_tokens": t.total_tokens,
                "total_cost_usd": t.total_cost_usd,
                "scores": scores_dict,
                "overall_score": round(overall, 4) if overall is not None else None,
            })

        evaluated_runs = [r for r in runs if r["overall_score"] is not None]
        delta = 0.0
        if len(evaluated_runs) >= 2:
            first_score = evaluated_runs[0]["overall_score"]
            last_score = evaluated_runs[-1]["overall_score"]
            delta = round(last_score - first_score, 4)

        results.append({
            "task_input": original_prompt,
            "total_runs": len(full_group),
            "improvement_delta": delta,
            "runs": runs,
        })

    results.sort(key=lambda x: x["total_runs"], reverse=True)
    return {"groups": results}


@router.get("/analytics/model-performance")
async def get_model_performance_analytics():
    """Aggregate evaluation scores, cost, latency, and tokens grouped by serving model."""
    db = get_trace_db()
    await db.initialize()
    traces = await db.list_traces(limit=1000)

    model_groups: Dict[str, List[Any]] = {}
    for summary_t in traces:
        full_t = await db.get_trace(summary_t.trace_id)
        if not full_t:
            continue

        model_tag = "default"
        for s in full_t.spans:
            if s.model:
                model_tag = s.model
                break

        model_groups.setdefault(model_tag, []).append(full_t)

    leaderboard = []
    for model_name, model_traces in model_groups.items():
        total_tasks = len(model_traces)
        total_tokens = sum(t.total_tokens for t in model_traces)
        total_cost = sum(t.total_cost_usd for t in model_traces)
        durations = [t.duration_seconds for t in model_traces if t.duration_seconds]
        avg_duration = sum(durations) / len(durations) if durations else 0.0

        metric_scores: Dict[str, List[float]] = {}
        for t in model_traces:
            for ev in t.evaluations:
                metric_scores.setdefault(ev.metric_name, []).append(ev.score)

        avg_metrics = {}
        for m_name, score_list in metric_scores.items():
            avg_metrics[m_name] = round(sum(score_list) / len(score_list), 4)

        overall_avg = (
            round(sum(avg_metrics.values()) / len(avg_metrics), 4)
            if avg_metrics
            else 0.0
        )

        leaderboard.append({
            "serving_model": model_name,
            "total_tasks": total_tasks,
            "overall_avg_score": overall_avg,
            "average_scores": avg_metrics,
            "avg_tokens": round(total_tokens / total_tasks, 1) if total_tasks else 0,
            "avg_cost_usd": round(total_cost / total_tasks, 4) if total_tasks else 0.0,
            "avg_duration_seconds": round(avg_duration, 2),
        })

    leaderboard.sort(key=lambda x: x["overall_avg_score"], reverse=True)
    return {"leaderboard": leaderboard}


@router.get("/analytics/task-models")
async def get_task_model_analytics(prompt: str = Query(..., description="Target task input prompt")):
    """Get serving model performance breakdown for a specific task input prompt."""
    db = get_trace_db()
    await db.initialize()
    traces = await db.list_traces(limit=1000)

    target_key = " ".join(prompt.strip().split()).lower()
    matching_traces = []

    for summary_t in traces:
        raw_prompt = summary_t.task_input.strip() if summary_t.task_input else ""
        if not raw_prompt:
            continue
        key = " ".join(raw_prompt.split()).lower()
        if target_key in key or key in target_key:
            full_t = await db.get_trace(summary_t.trace_id)
            if full_t:
                matching_traces.append(full_t)

    if not matching_traces:
        return {"task_input": prompt, "model_breakdown": []}

    model_groups: Dict[str, List[Any]] = {}
    for t in matching_traces:
        model_tag = "unknown"
        for s in t.spans:
            if s.model:
                model_tag = s.model
                break
        model_groups.setdefault(model_tag, []).append(t)

    breakdown = []
    for model_name, m_traces in model_groups.items():
        total_runs = len(m_traces)
        total_tokens = sum(t.total_tokens for t in m_traces)
        total_cost = sum(t.total_cost_usd for t in m_traces)
        durations = [t.duration_seconds for t in m_traces if t.duration_seconds]
        avg_dur = sum(durations) / len(durations) if durations else 0.0

        metric_scores: Dict[str, List[float]] = {}
        trace_summaries = []
        for t in m_traces:
            scores_dict = {ev.metric_name: ev.score for ev in t.evaluations}
            for ev in t.evaluations:
                metric_scores.setdefault(ev.metric_name, []).append(ev.score)

            ovr = sum(scores_dict.values()) / len(scores_dict) if scores_dict else None
            trace_summaries.append({
                "trace_id": t.trace_id,
                "start_time": t.start_time,
                "status": t.status.value if hasattr(t.status, "value") else str(t.status),
                "overall_score": round(ovr, 4) if ovr is not None else None,
            })

        avg_metrics = {k: round(sum(v) / len(v), 4) for k, v in metric_scores.items()}
        overall_avg = round(sum(avg_metrics.values()) / len(avg_metrics), 4) if avg_metrics else 0.0

        breakdown.append({
            "serving_model": model_name,
            "runs_count": total_runs,
            "overall_avg_score": overall_avg,
            "average_scores": avg_metrics,
            "avg_tokens": round(total_tokens / total_runs, 1) if total_runs else 0,
            "avg_cost_usd": round(total_cost / total_runs, 4) if total_runs else 0.0,
            "avg_duration_seconds": round(avg_dur, 2),
            "traces": trace_summaries,
        })

    breakdown.sort(key=lambda x: x["overall_avg_score"], reverse=True)
    return {"task_input": prompt, "model_breakdown": breakdown}



@router.get("/stats")
async def get_stats():
    """Get database aggregate statistics."""
    db = get_trace_db()
    await db.initialize()
    traces = await db.list_traces(limit=1000)
    total_spans = sum(t.total_spans for t in traces)
    total_tokens = sum(t.total_tokens for t in traces)
    total_cost = sum(t.total_cost_usd for t in traces)
    total_errors = sum(t.error_count for t in traces)

    return {
        "total_traces": len(traces),
        "total_spans": total_spans,
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost, 4),
        "error_count": total_errors,
    }


