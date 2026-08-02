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
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    source: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
):
    """List agent execution traces with optional source and status filtering."""
    db = get_trace_db()
    await db.initialize()
    traces = await db.list_traces(limit=limit, offset=offset)

    if source:
        traces = [t for t in traces if source.lower() in t.source.lower()]
    if status:
        traces = [t for t in traces if t.status.value.lower() == status.lower()]

    return traces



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
    return trace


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

