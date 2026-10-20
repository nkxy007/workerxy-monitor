"""
WorkerXY Monitor — Core Telemetry Data Schemas
Defines traces, spans, evaluation scores, and status enums.
"""
from __future__ import annotations

import enum
import time
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class SpanKind(str, enum.Enum):
    AGENT = "agent"
    LLM = "llm"
    TOOL = "tool"
    CHAIN = "chain"
    PARALLEL = "parallel"
    LOOP = "loop"
    ROUTING = "routing"


class SpanStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    PAUSED = "paused"
    CANCELLED = "cancelled"


class DataOrigin(str, enum.Enum):
    """How a monitor record was produced."""

    NATIVE = "native"
    IMPORTED = "imported"
    DERIVED = "derived"


from pydantic import BaseModel, Field, model_validator


class Span(BaseModel):
    """Represents a single execution step within a trace (node in the call tree)."""
    span_id: str
    trace_id: str
    parent_span_id: Optional[str] = None
    name: str
    kind: SpanKind = SpanKind.AGENT
    agent_name: Optional[str] = None
    model: Optional[str] = None
    status: SpanStatus = SpanStatus.RUNNING
    start_time: float = Field(default_factory=time.time)
    end_time: Optional[float] = None
    duration_seconds: Optional[float] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    input_payload: Optional[Any] = None
    output_payload: Optional[Any] = None
    error_message: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def compute_total_tokens(self) -> Span:
        if self.total_tokens == 0 and (self.prompt_tokens > 0 or self.completion_tokens > 0):
            self.total_tokens = self.prompt_tokens + self.completion_tokens
        return self

    def finish(
        self,
        status: SpanStatus = SpanStatus.DONE,
        output_payload: Optional[Any] = None,
        error_message: Optional[str] = None,
    ) -> None:
        self.end_time = time.time()
        self.duration_seconds = max(0.0, self.end_time - self.start_time)
        self.status = status
        if output_payload is not None:
            self.output_payload = output_payload
        if error_message is not None:
            self.error_message = error_message
        self.total_tokens = self.prompt_tokens + self.completion_tokens


class EvaluationScore(BaseModel):
    """Represents an automated (LLM-as-a-Judge) or human evaluation score."""
    score_id: str
    trace_id: str
    span_id: Optional[str] = None
    metric_name: str  # e.g., 'accuracy', 'tool_precision', 'safety', 'reasoning_depth', 'efficiency'
    score: float      # Normalized 0.0 to 1.0 (or 0-100)
    evaluator_name: str = "llm-judge"  # e.g., 'gpt-5.6-sol', 'human'
    evaluator_model: Optional[str] = None
    rationale: str = ""
    timestamp: float = Field(default_factory=time.time)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class Trace(BaseModel):
    """Represents a complete execution trajectory for a task."""
    trace_id: str
    session_id: str
    run_id: Optional[str] = None
    owner: Optional[str] = None
    task_input: str = ""
    task_output: Optional[str] = None
    source: str = "workerxy"  # "workerxy", "harness", "historical_import"
    status: SpanStatus = SpanStatus.RUNNING
    start_time: float = Field(default_factory=time.time)
    end_time: Optional[float] = None
    duration_seconds: Optional[float] = None
    total_spans: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    error_count: int = 0
    data_origin: DataOrigin = DataOrigin.NATIVE
    completeness: float = Field(default=1.0, ge=0.0, le=1.0)
    quality_flags: List[str] = Field(default_factory=list)
    source_ref: Optional[str] = None
    spans: List[Span] = Field(default_factory=list)
    evaluations: List[EvaluationScore] = Field(default_factory=list)
    token_breakdown: Optional[Dict[str, Any]] = None

    def calculate_totals(self) -> None:
        """Recalculate token, cost, duration, and error metrics from child spans if present."""
        if self.spans:
            self.total_spans = len(self.spans)
            span_p_tokens = sum(s.prompt_tokens for s in self.spans)
            span_c_tokens = sum(s.completion_tokens for s in self.spans)
            span_tokens = sum(s.total_tokens for s in self.spans)
            span_cost = sum(s.cost_usd for s in self.spans)
            if span_tokens > 0 or self.total_tokens == 0:
                self.prompt_tokens = span_p_tokens
                self.completion_tokens = span_c_tokens
                self.total_tokens = span_tokens
            if span_cost > 0.0 or self.total_cost_usd == 0.0:
                self.total_cost_usd = span_cost
            self.error_count = sum(1 for s in self.spans if s.status == SpanStatus.ERROR)
        if self.end_time and self.start_time:
            self.duration_seconds = max(0.0, self.end_time - self.start_time)
