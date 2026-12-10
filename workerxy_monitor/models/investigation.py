"""Investigation-oriented read models derived from WorkerXY telemetry."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class InvestigationAction(BaseModel):
    action_id: str
    event_id: str
    tool_name: str
    intent: str
    target: Optional[str] = None
    mutation_kind: str = "unknown"
    approval_status: str = "unknown"
    result_summary: Optional[str] = None
    rollback_status: str = "unknown"
    verification_status: str = "unknown"
    status: str = "unknown"


class InvestigationEvidence(BaseModel):
    evidence_id: str
    event_id: str
    kind: str
    title: str
    summary: str
    resource: Optional[str] = None
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    status: str = "observed"
    source_ref: Optional[str] = None
    payload: Optional[Any] = None


class InvestigationEvent(BaseModel):
    event_id: str
    mission_id: str
    run_id: Optional[str] = None
    trace_id: Optional[str] = None
    span_id: Optional[str] = None
    parent_event_id: Optional[str] = None
    event_type: str
    category: str
    actor: Optional[str] = None
    title: str
    summary: str = ""
    status: str = "unknown"
    occurred_at: float
    ended_at: Optional[float] = None
    duration_seconds: Optional[float] = None
    sequence: int = 0
    lane: str = "mission"
    parallel_group: Optional[str] = None
    resource: Optional[str] = None
    is_mutating: Optional[bool] = None
    confidence: float = Field(default=0.7, ge=0.0, le=1.0)
    data_origin: str = "derived"
    completeness: float = Field(default=1.0, ge=0.0, le=1.0)
    quality_flags: List[str] = Field(default_factory=list)
    input_payload: Optional[Any] = None
    output_payload: Optional[Any] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    action: Optional[InvestigationAction] = None
    evidence: List[InvestigationEvidence] = Field(default_factory=list)


class InvestigationTimeline(BaseModel):
    mission_id: str
    generated_at: float
    partial: bool = False
    counts: Dict[str, int] = Field(default_factory=dict)
    lanes: List[str] = Field(default_factory=list)
    events: List[InvestigationEvent] = Field(default_factory=list)


class MissionTimingStep(BaseModel):
    """A timed span normalized for session-level bottleneck analysis."""
    event_id: str
    parent_event_id: Optional[str] = None
    run_id: Optional[str] = None
    trace_id: str
    span_id: str
    title: str
    actor: Optional[str] = None
    lane: str
    category: str
    status: str
    started_at: float
    ended_at: Optional[float] = None
    duration_seconds: float = 0.0
    self_seconds: float = 0.0
    offset_seconds: float = 0.0
    elapsed_percent: float = 0.0
    duration_percent: float = 0.0
    is_critical: bool = False
    is_parallel: bool = False
    timing_complete: bool = True
    quality_flags: List[str] = Field(default_factory=list)


class MissionTimingRun(BaseModel):
    run_id: str
    trace_id: str
    started_at: float
    ended_at: Optional[float] = None
    elapsed_seconds: float = 0.0
    step_count: int = 0
    timed_step_count: int = 0


class MissionTiming(BaseModel):
    """Wall-clock and exclusive-time analysis for every run in a mission."""
    mission_id: str
    generated_at: float
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    elapsed_seconds: float = 0.0
    active_seconds: float = 0.0
    idle_seconds: float = 0.0
    parallel_seconds: float = 0.0
    timed_step_count: int = 0
    untimed_step_count: int = 0
    partial: bool = False
    runs: List[MissionTimingRun] = Field(default_factory=list)
    steps: List[MissionTimingStep] = Field(default_factory=list)
