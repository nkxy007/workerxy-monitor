"""Mission-level read models built from WorkerXY trace telemetry."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from workerxy_monitor.models.schema import DataOrigin


class MissionRun(BaseModel):
    run_id: str
    mission_id: str
    trace_id: Optional[str] = None
    parent_run_id: Optional[str] = None
    kind: str = "trace"
    state: str = "unknown"
    title: str = ""
    agent: Optional[str] = None
    current_step: Optional[str] = None
    started_at: float
    updated_at: float
    completed_at: Optional[float] = None
    total_spans: int = 0
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    error_count: int = 0
    data_origin: DataOrigin = DataOrigin.DERIVED
    completeness: float = Field(default=1.0, ge=0.0, le=1.0)
    quality_flags: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class Mission(BaseModel):
    mission_id: str
    session_id: str
    title: str
    objective: str = ""
    owner: Optional[str] = None
    lifecycle: str = "idle"
    severity: str = "none"
    current_step: Optional[str] = None
    pending_action: Optional[str] = None
    started_at: float
    updated_at: float
    completed_at: Optional[float] = None
    latest_run_started_at: Optional[float] = None
    active_agent_count: int = 0
    active_agents: List[str] = Field(default_factory=list)
    affected_resources: List[str] = Field(default_factory=list)
    verification_status: str = "unknown"
    run_count: int = 0
    trace_count: int = 0
    total_spans: int = 0
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    error_count: int = 0
    risk_level: str = "none"
    risk_signal_count: int = 0
    finding_count: int = 0
    change_count: int = 0
    data_origin: DataOrigin = DataOrigin.DERIVED
    completeness: float = Field(default=1.0, ge=0.0, le=1.0)
    quality_flags: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    runs: List[MissionRun] = Field(default_factory=list)
    traces: List[Dict[str, Any]] = Field(default_factory=list)


class MissionSavedSearch(BaseModel):
    """Durable operator-defined or built-in mission investigation criteria."""
    search_id: str
    name: str
    description: str = ""
    filters: Dict[str, Any] = Field(default_factory=dict)
    builtin: bool = False
    created_at: float
    updated_at: float
