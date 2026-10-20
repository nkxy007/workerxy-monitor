"""Configurable mission-risk rules and durable operator review models."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class MissionRiskRule(BaseModel):
    rule_id: str
    search_id: str
    search_name: str
    name: str
    description: str = ""
    severity: str = "medium"
    enabled: bool = True
    archived: bool = False
    detection_count: int = 0
    filters: Dict[str, Any] = Field(default_factory=dict)
    created_at: float
    updated_at: float
    last_evaluated_at: Optional[float] = None


class MissionDetectionReview(BaseModel):
    review_id: str
    detection_id: str
    previous_status: str
    new_status: str
    note: str = ""
    reviewer: str = "operator"
    created_at: float


class MissionRiskDetection(BaseModel):
    detection_id: str
    rule_id: str
    rule_name: str
    search_id: str
    search_name: str
    mission_id: str
    mission_title: str
    mission_objective: str = ""
    mission_risk_level: str = "none"
    severity: str
    status: str = "open"
    active: bool = True
    filters: Dict[str, Any] = Field(default_factory=dict)
    risk_signal_count: int = 0
    source_refs: List[str] = Field(default_factory=list)
    first_detected_at: float
    last_detected_at: float
    last_reviewed_at: Optional[float] = None
    reviews: List[MissionDetectionReview] = Field(default_factory=list)
