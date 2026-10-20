"""Evidence, change, and risk read models for mission forensics."""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ForensicFinding(BaseModel):
    finding_id: str
    mission_id: str
    event_id: str
    trace_id: Optional[str] = None
    span_id: Optional[str] = None
    title: str
    claim: str
    status: str = "unverified"
    severity: str = "info"
    confidence: float = Field(default=.5, ge=0, le=1)
    resource: Optional[str] = None
    evidence_ids: List[str] = Field(default_factory=list)
    source_ref: Optional[str] = None
    data_origin: str = "derived"
    completeness: float = Field(default=1, ge=0, le=1)
    quality_flags: List[str] = Field(default_factory=list)


class ForensicArtifact(BaseModel):
    artifact_id: str
    mission_id: str
    event_id: str
    kind: str
    name: str
    summary: str
    resource: Optional[str] = None
    locator: Optional[str] = None
    source_ref: Optional[str] = None
    data_origin: str = "derived"


class ForensicChange(BaseModel):
    change_id: str
    mission_id: str
    event_id: str
    trace_id: Optional[str] = None
    span_id: Optional[str] = None
    tool_name: str
    intent: str
    target: Optional[str] = None
    status: str = "unknown"
    approval_status: str = "unknown"
    policy_status: str = "unknown"
    verification_status: str = "unknown"
    rollback_status: str = "unknown"
    execution_disposition: str = "unknown"
    control_outcome: str = "control_outcome_other"
    risk_level: str = "medium"
    before_state: Optional[Any] = None
    after_state: Optional[Any] = None
    delta_summary: Optional[str] = None
    state_replay_available: bool = False
    source_ref: Optional[str] = None
    completeness: float = Field(default=1, ge=0, le=1)
    quality_flags: List[str] = Field(default_factory=list)


class MissionRiskSignal(BaseModel):
    signal_id: str
    mission_id: str
    event_id: Optional[str] = None
    change_id: Optional[str] = None
    signal_type: str
    severity: str
    title: str
    summary: str
    status: str = "open"
    source_ref: Optional[str] = None


class MissionForensics(BaseModel):
    mission_id: str
    generated_at: float
    risk_level: str = "none"
    summary: Dict[str, int] = Field(default_factory=dict)
    findings: List[ForensicFinding] = Field(default_factory=list)
    artifacts: List[ForensicArtifact] = Field(default_factory=list)
    changes: List[ForensicChange] = Field(default_factory=list)
    risk_signals: List[MissionRiskSignal] = Field(default_factory=list)
