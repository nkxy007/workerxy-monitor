"""
WorkerXY Monitor — Benchmarking & Evaluation Package
Provides structured network benchmark tasks, ground-truth comparison,
8-dimension weighted evaluation, statistical analysis, and multi-agent comparisons.
"""
from workerxy_monitor.benchmark.models import (
    AcceptedSolution,
    BenchmarkTask,
    BenchmarkSuite,
    RunConfig,
    BenchmarkRun,
    BenchmarkEvaluation,
    AggregateStats,
)
from workerxy_monitor.benchmark.database import BenchmarkDB, get_benchmark_db
from workerxy_monitor.benchmark.evaluator import BenchmarkEvaluator
from workerxy_monitor.benchmark.statistics import (
    compute_aggregate_stats,
    compute_pass_at_k,
    compute_confidence_interval,
    is_statistically_significant,
    detect_regression,
    compute_cost_efficiency,
)

__all__ = [
    "AcceptedSolution",
    "BenchmarkTask",
    "BenchmarkSuite",
    "RunConfig",
    "BenchmarkRun",
    "BenchmarkEvaluation",
    "AggregateStats",
    "BenchmarkDB",
    "get_benchmark_db",
    "BenchmarkEvaluator",
    "compute_aggregate_stats",
    "compute_pass_at_k",
    "compute_confidence_interval",
    "is_statistically_significant",
    "detect_regression",
    "compute_cost_efficiency",
]
