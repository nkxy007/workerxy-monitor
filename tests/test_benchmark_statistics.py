"""
Unit tests for benchmark statistical analysis functions:
Pass@k, confidence intervals, significance tests, regression detection, cost efficiency.
"""
import pytest
from workerxy_monitor.benchmark.statistics import (
    compute_pass_at_k,
    compute_confidence_interval,
    is_statistically_significant,
    detect_regression,
    compute_cost_efficiency,
    compute_aggregate_stats,
)


def test_compute_pass_at_k():
    # If all trials pass, Pass@k is 1.0
    assert compute_pass_at_k(n=5, c=5, k=1) == 1.0
    assert compute_pass_at_k(n=5, c=5, k=3) == 1.0

    # If 0 trials pass, Pass@k is 0.0
    assert compute_pass_at_k(n=5, c=0, k=1) == 0.0

    # If 3 out of 5 pass: Pass@1 = 3/5 = 0.6
    p1 = compute_pass_at_k(n=5, c=3, k=1)
    assert abs(p1 - 0.6) < 0.01

    # Pass@k increases as k increases
    p2 = compute_pass_at_k(n=5, c=3, k=2)
    assert p2 > p1

    # Edge cases
    assert compute_pass_at_k(n=0, c=0, k=1) == 0.0
    assert compute_pass_at_k(n=5, c=2, k=10) == 1.0


def test_compute_confidence_interval():
    scores = [0.85, 0.90, 0.88, 0.92, 0.86]
    lower, upper = compute_confidence_interval(scores, confidence=0.95)
    mean = sum(scores) / len(scores)
    assert lower <= mean <= upper
    assert 0.0 <= lower <= 1.0
    assert 0.0 <= upper <= 1.0

    # Single score returns itself
    assert compute_confidence_interval([0.75]) == (0.75, 0.75)
    # Empty list returns (0.0, 0.0)
    assert compute_confidence_interval([]) == (0.0, 0.0)


def test_is_statistically_significant():
    # Distinct distributions: Agent A clearly beats Agent B
    scores_a = [0.95, 0.94, 0.96, 0.93, 0.95]
    scores_b = [0.45, 0.50, 0.48, 0.42, 0.44]
    is_sig, p_val = is_statistically_significant(scores_a, scores_b, alpha=0.05)
    assert is_sig is True
    assert p_val < 0.01

    # Identical distributions
    is_sig2, p_val2 = is_statistically_significant(scores_a, scores_a, alpha=0.05)
    assert is_sig2 is False
    assert p_val2 >= 0.05


def test_detect_regression():
    baseline = [0.92, 0.90, 0.94]
    current_good = [0.91, 0.89, 0.93]
    current_regressed = [0.60, 0.55, 0.58]

    # No regression
    alert_none = detect_regression(current_good, baseline, threshold=0.10, task_id="task-1")
    assert alert_none is None

    # Regression detected
    alert = detect_regression(current_regressed, baseline, threshold=0.10, task_id="task-1", agent_tag="test-agent")
    assert alert is not None
    assert alert.percentage_drop > 0.30
    assert alert.is_severe is True
    assert "test-agent" in alert.message


def test_compute_cost_efficiency():
    eff = compute_cost_efficiency(mean_score=0.90, mean_cost_usd=0.03)
    assert eff == 30.0
    assert compute_cost_efficiency(mean_score=0.90, mean_cost_usd=0.0) is None


def test_compute_aggregate_stats():
    evals = [
        {"overall_score": 0.90, "passed": True, "detection_accuracy": 0.95},
        {"overall_score": 0.80, "passed": True, "detection_accuracy": 0.85},
        {"overall_score": 0.70, "passed": False, "detection_accuracy": 0.75},
    ]
    costs = [0.02, 0.03, 0.02]
    stats = compute_aggregate_stats(evals, costs=costs, k_eval=3, pass_threshold=0.75)
    assert stats["sample_size"] == 3
    assert abs(stats["mean_score"] - 0.80) < 0.01
    assert stats["pass_at_1"] == round(2/3, 4)
    assert stats["min_score"] == 0.70
    assert stats["max_score"] == 0.90
    assert "detection_accuracy" in stats["per_dimension_means"]
