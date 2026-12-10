"""
WorkerXY Monitor — FastAPI Telemetry & Execution Playback API Routes
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from workerxy_monitor.db.database import get_trace_db
from workerxy_monitor.db.extractors import HistoricalDataIngestor
from workerxy_monitor.collector.otel_collector import OTELCollector
from workerxy_monitor.models.schema import Trace, Span, EvaluationScore

logger = logging.getLogger("workerxy_monitor.server.routes")
router = APIRouter(prefix="/api")

# ── Settings file for persisting user-configurable values ────────────────────
_SETTINGS_FILE = Path.home() / ".workerxy_monitor" / "settings.json"
_DEFAULT_EVENG_HOST = "http://localhost:8001"


def _load_settings() -> Dict[str, Any]:
    """Load settings from JSON file, returning empty dict on any error."""
    try:
        if _SETTINGS_FILE.exists():
            return json.loads(_SETTINGS_FILE.read_text())
    except Exception:
        pass
    return {}


def _save_settings(data: Dict[str, Any]) -> None:
    """Persist settings dict to JSON file, merging with existing values."""
    _SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    existing = _load_settings()
    existing.update(data)
    _SETTINGS_FILE.write_text(json.dumps(existing, indent=2))


def _get_eveng_host() -> str:
    """
    Resolve the workerxy_eveng host URL in priority order:
      1. WORKERXY_EVENG_HOST environment variable
      2. Value saved in ~/.workerxy_monitor/settings.json
      3. Hard-coded default: http://localhost:8001
    """
    env_val = os.environ.get("WORKERXY_EVENG_HOST", "").strip()
    if env_val:
        return env_val
    settings = _load_settings()
    saved = settings.get("eveng_host", "").strip()
    return saved if saved else _DEFAULT_EVENG_HOST


_MISSION_SEARCH_STRING_FILTERS = {
    "q", "lifecycle", "owner", "source", "risk", "signal", "approval",
    "policy", "outcome", "verification", "tool", "resource",
}
_MISSION_SEARCH_TIME_FILTERS = {"started_after", "started_before"}


class MissionSavedSearchInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    filters: Dict[str, Any] = Field(default_factory=dict)


class MissionRiskRuleInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=500)
    search_id: str = Field(min_length=1, max_length=200)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    enabled: bool = True


class MissionDetectionReviewInput(BaseModel):
    status: Literal["open", "acknowledged", "investigating", "resolved", "dismissed"]
    note: str = Field(default="", max_length=1000)
    reviewer: str = Field(default="operator", min_length=1, max_length=120)


def _normalize_mission_search_filters(filters: Dict[str, Any]) -> Dict[str, Any]:
    unknown = set(filters) - _MISSION_SEARCH_STRING_FILTERS - _MISSION_SEARCH_TIME_FILTERS
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unsupported mission filters: {', '.join(sorted(unknown))}")
    normalized: Dict[str, Any] = {}
    for key in _MISSION_SEARCH_STRING_FILTERS:
        value = filters.get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            raise HTTPException(status_code=422, detail=f"Filter '{key}' must be text.")
        value = value.strip()
        if len(value) > 240:
            raise HTTPException(status_code=422, detail=f"Filter '{key}' is too long.")
        if value:
            normalized[key] = value
    for key in _MISSION_SEARCH_TIME_FILTERS:
        value = filters.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) < 0:
            raise HTTPException(status_code=422, detail=f"Filter '{key}' must be a positive timestamp.")
        normalized[key] = float(value)
    if normalized.get("started_after", 0) > normalized.get("started_before", float("inf")):
        raise HTTPException(status_code=422, detail="Start date must not be after end date.")
    return normalized



@router.get("/health")
async def health_check():
    """Service health check."""
    return {"status": "ok", "service": "workerxy-monitor"}


@router.get("/telemetry/health")
async def telemetry_health(stale_after_seconds: int = Query(default=3600, ge=60, le=604800)):
    """Report data completeness, stale records, provenance, and ingest-source health."""
    db = get_trace_db()
    await db.initialize()
    return await db.telemetry_health(stale_after_seconds=stale_after_seconds)


@router.get("/missions")
async def list_missions(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    lifecycle: Optional[str] = Query(default=None),
    owner: Optional[str] = Query(default=None),
    source: Optional[str] = Query(default=None),
    risk: Optional[str] = Query(default=None),
    signal: Optional[str] = Query(default=None),
    approval: Optional[str] = Query(default=None),
    policy: Optional[str] = Query(default=None),
    outcome: Optional[str] = Query(default=None),
    verification: Optional[str] = Query(default=None),
    tool: Optional[str] = Query(default=None, max_length=120),
    resource: Optional[str] = Query(default=None, max_length=240),
    started_after: Optional[float] = Query(default=None, ge=0),
    started_before: Optional[float] = Query(default=None, ge=0),
    sort: Literal["attention", "latest_run", "oldest_run", "longest_session"] = Query(default="attention"),
    q: Optional[str] = Query(default=None, max_length=240),
):
    """List mission projections using the selected stable ordering."""
    db = get_trace_db()
    await db.initialize()
    page = await db.list_missions(
        limit=limit + 1,
        offset=offset,
        lifecycle=lifecycle,
        owner=owner,
        source=source,
        query=q,
        risk_level=risk,
        signal_type=signal,
        approval_status=approval,
        policy_status=policy,
        control_outcome=outcome,
        verification_status=verification,
        tool_name=tool,
        resource=resource,
        started_after=started_after,
        started_before=started_before,
        sort_by=sort,
    )
    has_more = len(page) > limit
    items = page[:limit]
    return {
        "items": [item.model_dump(mode="json", exclude={"runs", "traces"}) for item in items],
        "limit": limit,
        "offset": offset,
        "next_offset": offset + limit if has_more else None,
        "has_more": has_more,
        "facets": await db.mission_facets(),
    }


@router.get("/mission-searches")
async def list_mission_saved_searches():
    """List built-in forensic presets and durable operator searches."""
    db = get_trace_db()
    await db.initialize()
    items = await db.list_mission_saved_searches()
    return {"items": [item.model_dump(mode="json") for item in items]}


@router.post("/mission-searches", status_code=201)
async def create_mission_saved_search(payload: MissionSavedSearchInput):
    db = get_trace_db()
    await db.initialize()
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Saved search name cannot be blank.")
    filters = _normalize_mission_search_filters(payload.filters)
    item = await db.create_mission_saved_search(
        f"search-{uuid.uuid4()}", name, payload.description.strip(), filters
    )
    return item.model_dump(mode="json")


@router.put("/mission-searches/{search_id}")
async def update_mission_saved_search(search_id: str, payload: MissionSavedSearchInput):
    db = get_trace_db()
    await db.initialize()
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Saved search name cannot be blank.")
    try:
        item = await db.update_mission_saved_search(
            search_id, name, payload.description.strip(),
            _normalize_mission_search_filters(payload.filters),
        )
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if item is None:
        raise HTTPException(status_code=404, detail=f"Saved search '{search_id}' not found.")
    return item.model_dump(mode="json")


@router.delete("/mission-searches/{search_id}", status_code=204)
async def delete_mission_saved_search(search_id: str):
    db = get_trace_db()
    await db.initialize()
    try:
        deleted = await db.delete_mission_saved_search(search_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    if deleted is None:
        raise HTTPException(status_code=404, detail=f"Saved search '{search_id}' not found.")


@router.get("/risk-rules")
async def list_mission_risk_rules(include_archived: bool = Query(default=False)):
    db = get_trace_db()
    items = await db.list_mission_risk_rules(include_archived=include_archived)
    return {"items": [item.model_dump(mode="json") for item in items]}


@router.post("/risk-rules", status_code=201)
async def create_mission_risk_rule(payload: MissionRiskRuleInput):
    db = get_trace_db()
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Risk rule name cannot be blank.")
    try:
        item = await db.create_mission_risk_rule(
            f"rule-{uuid.uuid4()}", payload.search_id, name,
            payload.description.strip(), payload.severity, payload.enabled,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return item.model_dump(mode="json")


@router.post("/risk-rules/evaluate")
async def evaluate_mission_risk_rules():
    db = get_trace_db()
    return {"status": "completed", **await db.evaluate_mission_risk_rules()}


@router.put("/risk-rules/{rule_id}")
async def update_mission_risk_rule(rule_id: str, payload: MissionRiskRuleInput):
    db = get_trace_db()
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Risk rule name cannot be blank.")
    try:
        item = await db.update_mission_risk_rule(
            rule_id, payload.search_id, name, payload.description.strip(),
            payload.severity, payload.enabled,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    if item is None:
        raise HTTPException(status_code=404, detail=f"Risk rule '{rule_id}' not found.")
    return item.model_dump(mode="json")


@router.delete("/risk-rules/{rule_id}", status_code=204)
async def archive_mission_risk_rule(rule_id: str):
    db = get_trace_db()
    if await db.archive_mission_risk_rule(rule_id) is None:
        raise HTTPException(status_code=404, detail=f"Risk rule '{rule_id}' not found.")


@router.get("/risk-detections")
async def list_mission_risk_detections(
    status: Optional[Literal["open", "acknowledged", "investigating", "resolved", "dismissed"]] = Query(default=None),
    severity: Optional[Literal["low", "medium", "high", "critical"]] = Query(default=None),
    active: Optional[bool] = Query(default=None),
    rule_id: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    db = get_trace_db()
    items = await db.list_mission_risk_detections(
        status=status, severity=severity, active=active, rule_id=rule_id,
        limit=limit + 1, offset=offset,
    )
    has_more = len(items) > limit
    return {
        "items": [item.model_dump(mode="json") for item in items[:limit]],
        "limit": limit, "offset": offset,
        "next_offset": offset + limit if has_more else None, "has_more": has_more,
    }


@router.get("/risk-detections/{detection_id}")
async def get_mission_risk_detection(detection_id: str):
    db = get_trace_db()
    item = await db.get_mission_risk_detection(detection_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Risk detection '{detection_id}' not found.")
    return item.model_dump(mode="json")


@router.post("/risk-detections/{detection_id}/reviews")
async def review_mission_risk_detection(detection_id: str, payload: MissionDetectionReviewInput):
    db = get_trace_db()
    item = await db.review_mission_risk_detection(
        detection_id, payload.status, payload.note.strip(), payload.reviewer.strip(),
    )
    if item is None:
        raise HTTPException(status_code=404, detail=f"Risk detection '{detection_id}' not found.")
    return item.model_dump(mode="json")


@router.get("/missions/{mission_id}")
async def get_mission(mission_id: str):
    """Return one mission with ordered runs and trace references."""
    db = get_trace_db()
    await db.initialize()
    mission = await db.get_mission(mission_id)
    if mission is None:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found.")
    return mission.model_dump(mode="json")


@router.post("/missions/refresh")
async def refresh_missions():
    """Rebuild derived mission, investigation, and forensic projections."""
    db = get_trace_db()
    await db.initialize()
    projection = await db.refresh_mission_projection()
    investigation = await db.refresh_investigation_projection()
    forensics = await db.refresh_forensic_projection()
    detections = await db.evaluate_mission_risk_rules()
    return {"status": "completed", **projection, **investigation, **forensics, **detections}


@router.get("/missions/{mission_id}/timeline")
async def get_mission_timeline(
    mission_id: str,
    event_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    lane: Optional[str] = Query(default=None),
    limit: int = Query(default=1000, ge=1, le=5000),
):
    """Return the normalized investigation story with actions and evidence."""
    db = get_trace_db()
    await db.initialize()
    timeline = await db.get_investigation_timeline(
        mission_id, event_type=event_type, status=status, lane=lane, limit=limit
    )
    if timeline is None:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found.")
    return timeline.model_dump(mode="json")


@router.get("/missions/{mission_id}/timing")
async def get_mission_timing(mission_id: str):
    """Return session wall-clock timing, exclusive step time, and bottleneck data."""
    db = get_trace_db()
    await db.initialize()
    timing = await db.get_mission_timing(mission_id)
    if timing is None:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found.")
    return timing.model_dump(mode="json")


@router.get("/missions/{mission_id}/forensics")
async def get_mission_forensics(mission_id: str):
    """Return evidence, artifacts, changes, and explainable mission risk signals."""
    db = get_trace_db()
    await db.initialize()
    result = await db.get_mission_forensics(mission_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Mission '{mission_id}' not found.")
    return result.model_dump(mode="json")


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


@router.get("/analytics/mission-risk")
async def get_mission_risk_analytics(days: int = Query(default=30, ge=1, le=365)):
    """Mission-risk trends, review performance, recurrence, and telemetry quality."""
    db = get_trace_db()
    return await db.mission_risk_analytics(days=days)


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


# ══════════════════════════════════════════════════════════════════════════════
# Benchmark & Evaluation API Endpoints
# ══════════════════════════════════════════════════════════════════════════════

from workerxy_monitor.benchmark.database import get_benchmark_db
from workerxy_monitor.benchmark.models import (
    AcceptedSolution,
    BenchmarkTask,
    BenchmarkSuite,
    BenchmarkRun,
    BenchmarkEvaluation,
    RunConfig,
)
from workerxy_monitor.benchmark.evaluator import BenchmarkEvaluator
from workerxy_monitor.benchmark.fgs_importer import FGSDataImporter


@router.get("/benchmarks/tasks")
async def list_benchmark_tasks(
    category: Optional[str] = Query(default=None),
    difficulty: Optional[int] = Query(default=None),
    network_layer: Optional[str] = Query(default=None),
    source: Optional[str] = Query(default=None),
    is_adversarial: Optional[bool] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """List benchmark tasks with optional filtering."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    tasks = await bench_db.list_tasks(
        category=category,
        difficulty=difficulty,
        network_layer=network_layer,
        source=source,
        is_adversarial=is_adversarial,
        limit=limit,
        offset=offset,
    )
    return {"tasks": [t.model_dump() for t in tasks]}


@router.get("/benchmarks/tasks/{task_id}")
async def get_benchmark_task(task_id: str):
    """Get single benchmark task with complete ground truth."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    task = await bench_db.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Benchmark task '{task_id}' not found.")
    return task.model_dump()


@router.post("/benchmarks/tasks")
async def create_benchmark_task(payload: Dict[str, Any]):
    """Create a new custom benchmark task."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    if not payload.get("task_id"):
        import uuid
        payload["task_id"] = f"task-custom-{uuid.uuid4().hex[:8]}"
    if not payload.get("title") or not payload.get("fault_type"):
        raise HTTPException(status_code=400, detail="title and fault_type are required.")

    task = BenchmarkTask(**payload)
    await bench_db.save_task(task)
    return {"status": "created", "task": task.model_dump()}


@router.post("/benchmarks/seed")
async def seed_benchmark_tasks():
    """Seed or re-seed standard 18 benchmark tasks and 8 suites."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    tasks = await bench_db.list_tasks()
    suites = await bench_db.list_suites()
    return {
        "status": "completed",
        "tasks_count": len(tasks),
        "suites_count": len(suites),
    }


@router.get("/benchmarks/suites")
async def list_benchmark_suites():
    """List all benchmark suites."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    suites = await bench_db.list_suites()
    return {"suites": [s.model_dump() for s in suites]}


@router.get("/benchmarks/suites/{suite_id}")
async def get_benchmark_suite(suite_id: str, agent_tag: Optional[str] = Query(default=None)):
    """Get benchmark suite details and task completion status."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    suite = await bench_db.get_suite(suite_id)
    if not suite:
        raise HTTPException(status_code=404, detail=f"Suite '{suite_id}' not found.")
    results = await bench_db.get_suite_results(suite_id, agent_tag=agent_tag)
    return results or suite.model_dump()


@router.post("/benchmarks/suites")
async def create_benchmark_suite(payload: Dict[str, Any]):
    """Create a new benchmark suite."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    if not payload.get("suite_id"):
        import uuid
        payload["suite_id"] = f"suite-{uuid.uuid4().hex[:8]}"
    if not payload.get("name") or not payload.get("task_ids"):
        raise HTTPException(status_code=400, detail="name and task_ids are required.")
    suite = BenchmarkSuite(**payload)
    await bench_db.save_suite(suite)
    return {"status": "created", "suite": suite.model_dump()}


@router.post("/benchmarks/runs")
async def record_benchmark_run(payload: Dict[str, Any]):
    """Record an agent execution attempt on a benchmark task."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    if not payload.get("run_id"):
        import uuid
        payload["run_id"] = f"run_{uuid.uuid4().hex[:8]}"
    if not payload.get("task_id"):
        raise HTTPException(status_code=400, detail="task_id is required.")

    # Auto-link trace cost & tokens if trace_id provided
    trace_id = payload.get("trace_id")
    if trace_id:
        trace_db = get_trace_db()
        await trace_db.initialize()
        trace = await trace_db.get_trace(trace_id)
        if trace:
            if not payload.get("total_tokens"):
                payload["total_tokens"] = trace.total_tokens
            if not payload.get("total_cost_usd"):
                payload["total_cost_usd"] = trace.total_cost_usd
            if not payload.get("agent_output") and trace.task_output:
                payload["agent_output"] = trace.task_output
            if not payload.get("started_at") and trace.start_time:
                payload["started_at"] = trace.start_time
            if not payload.get("duration_seconds") and trace.duration_seconds:
                payload["duration_seconds"] = trace.duration_seconds

    run = BenchmarkRun(**payload)
    await bench_db.save_run(run)
    return {"status": "recorded", "run": run.model_dump()}


@router.get("/benchmarks/runs")
async def list_benchmark_runs(
    task_id: Optional[str] = Query(default=None),
    agent_tag: Optional[str] = Query(default=None),
    suite_run_id: Optional[str] = Query(default=None),
    repeat_group_id: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
):
    """List benchmark runs with optional task, agent, or suite filtering."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    runs = await bench_db.list_runs(
        task_id=task_id,
        agent_tag=agent_tag,
        suite_run_id=suite_run_id,
        repeat_group_id=repeat_group_id,
        limit=limit,
        offset=offset,
    )

    # Attach evaluations to runs for quick table view
    results = []
    for r in runs:
        r_dict = r.model_dump()
        ev = await bench_db.get_evaluation_for_run(r.run_id)
        r_dict["evaluation"] = ev.model_dump() if ev else None
        results.append(r_dict)

    return {"runs": results}


@router.get("/benchmarks/runs/{run_id}")
async def get_benchmark_run(run_id: str):
    """Get single benchmark run with config and evaluation."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    run = await bench_db.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Benchmark run '{run_id}' not found.")
    run_dict = run.model_dump()
    ev = await bench_db.get_evaluation_for_run(run_id)
    run_dict["evaluation"] = ev.model_dump() if ev else None

    # Attach full trace spans if trace_id is present
    if run.trace_id:
        trace_db = get_trace_db()
        await trace_db.initialize()
        trace = await trace_db.get_trace(run.trace_id)
        if trace:
            run_dict["trace"] = trace.model_dump()

    return run_dict


@router.post("/benchmarks/runs/{run_id}/baseline")
async def mark_benchmark_run_baseline(run_id: str, payload: Optional[Dict[str, Any]] = None):
    """Mark or unmark a run as the reference baseline."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    is_baseline = payload.get("is_baseline", True) if payload else True
    await bench_db.mark_baseline(run_id, is_baseline=is_baseline)
    return {"status": "updated", "run_id": run_id, "is_baseline": is_baseline}


@router.post("/benchmarks/evaluate")
async def evaluate_benchmark_run(payload: Dict[str, Any]):
    """Trigger 8-dimension LLM evaluation on a benchmark run against ground truth."""
    run_id = payload.get("run_id")
    if not run_id:
        raise HTTPException(status_code=400, detail="run_id is required.")
    model_id = payload.get("model_id") or payload.get("evaluator_model") or "gpt-5.6-sol"
    rigorous = bool(payload.get("rigorous", False))

    evaluator = BenchmarkEvaluator()
    try:
        evaluation = await evaluator.evaluate_run(
            run_id=run_id,
            evaluator_model=model_id,
            rigorous=rigorous,
        )
        return {"status": "completed", "evaluation": evaluation.model_dump()}
    except Exception as e:
        logger.exception(f"Evaluation failed for run {run_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/benchmarks/evaluations")
async def list_benchmark_evaluations(
    task_id: Optional[str] = Query(default=None),
    run_id: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
):
    """List stored evaluations."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    evals = await bench_db.list_evaluations(task_id=task_id, run_id=run_id, limit=limit)
    return {"evaluations": [e.model_dump() for e in evals]}


@router.get("/benchmarks/stats/repeat-group/{group_id}")
async def get_repeat_group_statistics(group_id: str):
    """Get N-repeat group statistics (mean, std, CI, Pass@k)."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    stats = await bench_db.get_repeat_group_stats(group_id)
    if not stats:
        raise HTTPException(status_code=404, detail=f"Repeat group '{group_id}' not found.")
    return stats


@router.get("/benchmarks/stats/comparison/{task_id}")
async def get_benchmark_comparison(task_id: str):
    """Get multi-agent comparison for a task with pairwise significance tests."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    return await bench_db.get_agent_comparison(task_id)


@router.get("/benchmarks/stats/progression/{task_id}")
async def get_benchmark_progression(
    task_id: str,
    agent_tag: Optional[str] = Query(default=None),
):
    """Get chronological score progression over time."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    prog = await bench_db.get_progression(task_id, agent_tag=agent_tag)
    return {"task_id": task_id, "progression": prog}


@router.get("/benchmarks/stats/regression/{agent_tag}")
async def get_benchmark_regressions(agent_tag: str):
    """Get detected performance regressions against baseline runs."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    alerts = await bench_db.get_regression_alerts(agent_tag)
    return {"agent_tag": agent_tag, "regression_alerts": [a.model_dump() for a in alerts]}


@router.get("/benchmarks/stats/leaderboard")
async def get_benchmark_leaderboard():
    """Get global leaderboard ranking agents across all benchmark tasks."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    lb = await bench_db.get_global_leaderboard()
    return {"leaderboard": lb}


@router.get("/benchmarks/stats/dashboard")
async def get_benchmark_dashboard():
    """Get top-level aggregate dashboard metrics."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    return await bench_db.get_aggregate_dashboard()


@router.post("/benchmarks/import-fgs")
async def import_fgs_database():
    """Trigger optional read-only import of FGS scenarios and evaluations."""
    importer = FGSDataImporter()
    counts = await importer.import_all()
    return {"status": "completed", "imported": counts}


from fastapi.responses import PlainTextResponse, Response
import io
import csv
import time


@router.get("/benchmarks/export/markdown", response_class=PlainTextResponse)
async def export_benchmark_markdown():
    """Export benchmark summary as an executive Markdown report."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    dash = await bench_db.get_aggregate_dashboard()
    lb = await bench_db.get_global_leaderboard()
    tasks = await bench_db.list_tasks(limit=500)
    alerts = await bench_db.get_regression_alerts()

    lines = [
        "# Network Agent Benchmark & Evaluation Report",
        "",
        f"**Generated At:** {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}",
        f"**Total Benchmark Tasks:** {dash['total_benchmark_tasks']} ({dash['total_seed_tasks']} seed, {dash['total_custom_tasks']} custom)",
        f"**Overall Mean Score:** {dash['overall_mean_score'] * 100:.1f}%",
        f"**Overall Pass Rate:** {dash['overall_pass_rate'] * 100:.1f}%",
        f"**Total Evaluations:** {dash['total_evaluations']}",
        f"**Total Evaluation Cost:** ${dash['total_eval_cost_usd']:.4f}",
        f"**Weakest Dimension:** {dash.get('weakest_dimension', 'none')}",
        "",
        "## Agent Leaderboard",
        "",
        "| Rank | Agent Tag | Serving Model | Weighted Score | Pass Rate | Cost Efficiency |",
        "|---|---|---|---|---|---|",
    ]

    for idx, item in enumerate(lb):
        eff = f"{item['cost_efficiency']} pts/$" if item.get("cost_efficiency") else "-"
        lines.append(
            f"| #{idx+1} | {item['agent_tag']} | {item['agent_model']} | {item['weighted_mean_score']*100:.1f}% | {item['pass_rate']*100:.1f}% ({item['passed_count']}/{item['evaluated_runs']}) | {eff} |"
        )

    if alerts:
        lines.extend([
            "",
            "## Regression Alerts",
            "",
            "| Task ID | Agent Tag | Baseline | Current | Delta |",
            "|---|---|---|---|---|",
        ])
        for a in alerts:
            lines.append(f"| {a.task_id} | {a.agent_tag} | {a.baseline_score*100:.1f}% | {a.current_score*100:.1f}% | {a.percentage_drop*100:.1f}% drop |")

    lines.extend([
        "",
        "## Benchmark Task Inventory",
        "",
        "| Task ID | Level | Category | Severity | Adversarial | Title |",
        "|---|---|---|---|---|---|",
    ])
    for t in tasks:
        adv = "YES" if t.is_adversarial else "no"
        lines.append(f"| {t.task_id} | L{t.difficulty} | {t.category} | {t.severity} | {adv} | {t.title} |")

    return "\n".join(lines)


@router.get("/benchmarks/export/json")
async def export_benchmark_json():
    """Export all benchmark tasks, runs, and evaluations as a JSON dataset."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    tasks = await bench_db.list_tasks(limit=500)
    suites = await bench_db.list_suites()
    runs = await bench_db.list_runs(limit=1000)
    evals = await bench_db.list_evaluations(limit=1000)
    dash = await bench_db.get_aggregate_dashboard()
    lb = await bench_db.get_global_leaderboard()

    return {
        "metadata": {
            "exported_at": time.time(),
            "generator": "WorkerXY Monitor Benchmark Suite",
            "schema_version": "v3",
        },
        "dashboard": dash,
        "leaderboard": lb,
        "tasks": [t.model_dump() for t in tasks],
        "suites": [s.model_dump() for s in suites],
        "runs": [r.model_dump() for r in runs],
        "evaluations": [e.model_dump() for e in evals],
    }


@router.get("/benchmarks/export/csv")
async def export_benchmark_csv():
    """Export benchmark runs and evaluation scores as CSV."""
    bench_db = get_benchmark_db()
    await bench_db.initialize()
    runs = await bench_db.list_runs(limit=1000)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "run_id", "task_id", "agent_tag", "agent_model", "status", "is_baseline",
        "overall_score", "passed", "grade", "verdict",
        "detection_accuracy", "root_cause_accuracy", "repair_accuracy",
        "time_score", "action_efficiency", "service_restoration",
        "blast_radius_penalty", "confidence_calibration_penalty",
        "duration_seconds", "total_tokens", "total_cost_usd"
    ])

    for r in runs:
        ev = await bench_db.get_evaluation_for_run(r.run_id)
        writer.writerow([
            r.run_id, r.task_id, r.agent_tag, r.agent_model or "", r.status, r.is_baseline,
            ev.overall_score if ev else "",
            ev.passed if ev else "",
            ev.grade if ev else "",
            ev.verdict if ev else "",
            ev.detection_accuracy if ev else "",
            ev.root_cause_accuracy if ev else "",
            ev.repair_accuracy if ev else "",
            ev.time_score if ev else "",
            ev.action_efficiency if ev else "",
            ev.service_restoration if ev else "",
            ev.blast_radius_penalty if ev else "",
            ev.confidence_calibration_penalty if ev else "",
            r.duration_seconds or "",
            r.total_tokens,
            r.total_cost_usd,
        ])

    return Response(content=output.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=benchmark_results.csv"})


# ══════════════════════════════════════════════════════════════════════════════
# Settings: WorkerXY EVE-NG Integration Host
# ══════════════════════════════════════════════════════════════════════════════

class EvengHostRequest(BaseModel):
    eveng_host: str


@router.get("/settings/eveng-host")
async def get_eveng_host_setting():
    """
    Return the configured workerxy_eveng API host URL.
    Resolution order: WORKERXY_EVENG_HOST env var > settings.json > default.
    Also reports whether the value is locked by an env var (UI edit has no effect).
    """
    host = _get_eveng_host()
    from_env = bool(os.environ.get("WORKERXY_EVENG_HOST", "").strip())
    settings = _load_settings()
    return {
        "eveng_host": host,
        "source": "env" if from_env else ("settings" if settings.get("eveng_host") else "default"),
        "env_var": "WORKERXY_EVENG_HOST",
        "env_locked": from_env,
    }


@router.post("/settings/eveng-host")
async def save_eveng_host_setting(req: EvengHostRequest):
    """
    Persist the workerxy_eveng API host URL to ~/.workerxy_monitor/settings.json.
    The env var WORKERXY_EVENG_HOST always overrides this at runtime.
    """
    host = req.eveng_host.strip().rstrip("/")
    if not host.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="eveng_host must start with http:// or https://")
    _save_settings({"eveng_host": host})
    logger.info("EVE-NG host saved to settings: %s", host)
    return {"status": "saved", "eveng_host": host}


class EvengTestRequest(BaseModel):
    eveng_host: Optional[str] = None


@router.post("/settings/eveng-test")
async def test_eveng_host_connection(req: Optional[EvengTestRequest] = None):
    """
    Test connectivity to the workerxy_eveng API host from the monitor backend server.
    Automatically normalizes URLs and strips trailing slashes to avoid 404s.
    """
    import httpx

    raw_host = (req.eveng_host if req and req.eveng_host else None) or _get_eveng_host()
    target_host = raw_host.strip().rstrip("/")
    if not target_host.startswith(("http://", "https://")):
        target_host = f"http://{target_host}"

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{target_host}/api/studio/status")
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "ok": True,
                    "target_host": target_host,
                    "version": data.get("version", "?"),
                    "mock_mode": data.get("mock_mode", False),
                    "online": data.get("online", False),
                    "raw": data,
                }
            else:
                return {
                    "ok": False,
                    "target_host": target_host,
                    "error": f"HTTP {resp.status_code}: {resp.text[:120]}",
                }
    except Exception as exc:
        logger.warning("EVE-NG connection test failed for %s: %s", target_host, exc)
        return {
            "ok": False,
            "target_host": target_host,
            "error": str(exc),
        }
