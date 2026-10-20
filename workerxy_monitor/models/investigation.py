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
