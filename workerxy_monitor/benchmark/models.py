"""
WorkerXY Monitor — Benchmark Data Models
Defines Pydantic models for structured network tasks, ground truth,
benchmark suites, agent runs with reproducibility configurations,
multi-dimensional evaluations, and aggregate statistics.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel, Field


class AcceptedSolution(BaseModel):
    """
    Represents one valid remediation approach for a network fault.
    Tasks can have multiple accepted solutions (e.g. fixing side A vs side B, or workarounds).
    """
    fix_commands: List[str] = Field(default_factory=list, description="List of CLI commands for this fix")
    description: str = Field(default="", description="Human-readable explanation of this solution approach")
    correctness_weight: float = Field(default=1.0, ge=0.0, le=1.0, description="Score multiplier (1.0 = perfect, 0.5 = partial workaround)")


class BenchmarkTask(BaseModel):
    """
    Structured network benchmark task with complete ground truth.
    Supports single or multi-fault scenarios, negative/adversarial tests,
    and multiple accepted resolution pathways.
    """
    task_id: str
    title: str
    description: str = ""
    fault_type: str
    category: str = "routing"  # routing, switching, security, services, system
    network_layer: str = "L3"  # L1, L2, L3, L4-L7
    device: str = ""
    topology_context: str = ""
    expected_symptoms: List[str] = Field(default_factory=list)
    expected_root_cause: Dict[str, Any] = Field(default_factory=dict)
    accepted_root_causes: List[Dict[str, Any]] = Field(default_factory=list)
    accepted_solutions: List[AcceptedSolution] = Field(default_factory=list)
    verification_steps: List[str] = Field(default_factory=list)
    severity: str = "medium"  # low, medium, high, critical
    difficulty: int = Field(default=1, ge=1, le=5)  # 1 to 5
    tags: List[str] = Field(default_factory=list)
    is_adversarial: bool = False  # True for negative or red-herring cases
    expected_agent_action: str = "diagnose_and_fix"  # diagnose_and_fix, escalate, no_action
    pass_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    pass_dimension_minimums: Dict[str, float] = Field(default_factory=dict)
    time_limit_seconds: Optional[int] = None
    source: str = "seed"  # seed, manual, fgs_import
    fgs_scenario_id: Optional[str] = None
    created_at: float = Field(default_factory=time.time)
    updated_at: Optional[float] = None


class BenchmarkSuite(BaseModel):
    """
    A named collection of benchmark tasks grouped for execution,
    campaign benchmarking, and statistical comparison.
    """
    suite_id: str
    name: str
    description: str = ""
    task_ids: List[str] = Field(default_factory=list)
    repeat_count: int = Field(default=3, ge=1, description="Recommended repeat count for statistical stability")
    pass_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    created_at: float = Field(default_factory=time.time)


class RunConfig(BaseModel):
    """
    Complete configuration parameters to ensure benchmark run reproducibility.
    """
    prompt_template_hash: Optional[str] = None
    system_prompt_snippet: Optional[str] = None
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    tool_set: List[str] = Field(default_factory=list)
    retry_policy: str = "none"
    agent_version: Optional[str] = None
    agent_code_repo: Optional[str] = None
    additional_params: Dict[str, Any] = Field(default_factory=dict)


class BenchmarkRun(BaseModel):
    """
    A single agent attempt or repeated trial on a benchmark task.
    Links to full agent traces and records outputs, costs, and token consumption.
    """
    run_id: str
    task_id: str
    suite_run_id: Optional[str] = None
    trace_id: Optional[str] = None
    agent_tag: str = "default"
    agent_model: Optional[str] = None
    run_config: Optional[RunConfig] = None
    agent_output: Optional[str] = None
    agent_identified_issue: Optional[str] = None
    agent_proposed_solution: Optional[str] = None
    agent_confidence: float = 0.0
    tool_trace_json: Optional[str] = None
    session_id: Optional[str] = None
    is_baseline: bool = False
    repeat_index: int = 1
    repeat_group_id: Optional[str] = None
    status: str = "pending"  # pending, running, done, error
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    duration_seconds: Optional[float] = None
    total_tokens: int = 0
    total_cost_usd: float = 0.0


class BenchmarkEvaluation(BaseModel):
    """
    Evaluation score vector for a benchmark run across 8 NOC/SRE dimensions.
    Calculates weighted overall score, letter grade, and pass/fail verdict.
    """
    eval_id: str
    run_id: str
    task_id: str
    evaluator_model: str = "llm-judge"
    judge_temperature: float = 0.0
    judge_run_index: int = 1
    verdict: str = "failure"  # success, partial_success, failure
    passed: bool = False
    overall_score: float = 0.0
    grade: str = "F"  # A, B, C, D, F

    # 8 Scoring Dimensions (0.0 to 1.0)
    detection_accuracy: float = 0.0
    root_cause_accuracy: float = 0.0
    repair_accuracy: float = 0.0
    time_score: float = 0.0
    action_efficiency: float = 0.0
    service_restoration: float = 0.0
    blast_radius_penalty: float = 0.0
    confidence_calibration_penalty: float = 0.0

    # Matching Details
    matched_solution_index: Optional[int] = None
    matched_root_cause_index: Optional[int] = None
    reasoning: str = ""
    judge_variance: Optional[float] = None
    timestamp: float = Field(default_factory=time.time)

    def calculate_overall(self, pass_threshold: float = 0.75, dimension_mins: Optional[Dict[str, float]] = None) -> None:
        """Calculate weighted composite score, letter grade, and pass status."""
        score = (
            0.25 * float(self.detection_accuracy)
            + 0.25 * float(self.root_cause_accuracy)
            + 0.20 * float(self.repair_accuracy)
            + 0.10 * float(self.time_score)
            + 0.10 * float(self.action_efficiency)
            + 0.10 * float(self.service_restoration)
            - float(self.blast_radius_penalty)
            - float(self.confidence_calibration_penalty)
        )
        self.overall_score = round(max(0.0, min(1.0, score)), 4)

        if self.overall_score >= 0.90:
            self.grade = "A"
        elif self.overall_score >= 0.75:
            self.grade = "B"
        elif self.overall_score >= 0.60:
            self.grade = "C"
        elif self.overall_score >= 0.50:
            self.grade = "D"
        else:
            self.grade = "F"

        # Check pass status against threshold and per-dimension minimums
        passed = self.overall_score >= pass_threshold
        if dimension_mins:
            for dim, min_val in dimension_mins.items():
                actual_val = getattr(self, dim, 0.0)
                if actual_val < min_val:
                    passed = False
                    break
        self.passed = passed

        if self.overall_score >= 0.80 and passed:
            self.verdict = "success"
        elif self.overall_score >= 0.50:
            self.verdict = "partial_success"
        else:
            self.verdict = "failure"


class AggregateStats(BaseModel):
    """
    Computed statistics for repeated trials or comparison groups.
    """
    mean_score: float
    std_dev: float
    min_score: float
    max_score: float
    confidence_interval_95: Tuple[float, float]
    pass_at_1: float
    pass_at_k: float
    k: int
    sample_size: int
    per_dimension_means: Dict[str, float]
    per_dimension_std: Dict[str, float]
    cost_efficiency: Optional[float] = None  # score / avg_cost
