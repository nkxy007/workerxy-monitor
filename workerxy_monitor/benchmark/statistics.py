"""
WorkerXY Monitor — Benchmark Statistical Analysis Engine
Pure mathematical and statistical helper functions for Pass@k, confidence intervals,
significance tests, regression detection, and cost efficiency.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel


class RegressionAlert(BaseModel):
    """Details of a detected score drop against a baseline run."""
    task_id: str
    agent_tag: str
    baseline_score: float
    current_score: float
    delta: float
    percentage_drop: float
    is_severe: bool = False
    message: str = ""


def compute_pass_at_k(n: int, c: int, k: int) -> float:
    """
    Compute Pass@k metric: probability of at least 1 successful attempt in k draws.
    Formula: 1.0 - comb(n - c, k) / comb(n, k)

    Args:
        n: Total number of attempts/trials (sample size)
        c: Number of successful/passed attempts (c <= n)
        k: Draw count (1 <= k <= n)
    """
    if n <= 0:
        return 0.0
    if c <= 0:
        return 0.0
    if c >= n:
        return 1.0
    if k <= 0:
        return 0.0
    if k > n:
        k = n
    if n - c < k:
        return 1.0

    try:
        # 1 - ( (n-c)! / (n-c-k)! ) / ( n! / (n-k)! )
        comb_total = math.comb(n, k)
        comb_fails = math.comb(n - c, k)
        return round(1.0 - (comb_fails / comb_total), 4)
    except Exception:
        return round(float(c) / float(n), 4)


def compute_confidence_interval(
    scores: List[float],
    confidence: float = 0.95,
) -> Tuple[float, float]:
    """
    Calculate confidence interval for a list of scores using Student's t or normal approximation.
    Returns (lower_bound, upper_bound) clamped to [0.0, 1.0].
    """
    if not scores:
        return (0.0, 0.0)
    if len(scores) == 1:
        val = max(0.0, min(1.0, scores[0]))
        return (val, val)

    n = len(scores)
    mean = sum(scores) / n
    variance = sum((x - mean) ** 2 for x in scores) / (n - 1)
    std_dev = math.sqrt(variance)

    # Approximate critical t-values for 95% confidence
    t_table = {
        2: 12.706, 3: 4.303, 4: 3.182, 5: 2.776,
        6: 2.571, 7: 2.447, 8: 2.365, 9: 2.306, 10: 2.262,
        15: 2.145, 20: 2.093, 30: 2.045
    }
    if n in t_table:
        t_crit = t_table[n]
    elif n < 30:
        t_crit = 2.2
    else:
        t_crit = 1.96

    margin_of_error = t_crit * (std_dev / math.sqrt(n))
    lower = max(0.0, min(1.0, mean - margin_of_error))
    upper = max(0.0, min(1.0, mean + margin_of_error))
    return (round(lower, 4), round(upper, 4))


def is_statistically_significant(
    scores_a: List[float],
    scores_b: List[float],
    alpha: float = 0.05,
) -> Tuple[bool, float]:
    """
    Two-sample Welch's t-test to check if Agent A and Agent B perform significantly differently.
    Returns (is_significant: bool, p_value: float).
    """
    if not scores_a or not scores_b:
        return (False, 1.0)
    if len(scores_a) < 2 or len(scores_b) < 2:
        return (False, 1.0)

    n_a, n_b = len(scores_a), len(scores_b)
    mean_a = sum(scores_a) / n_a
    mean_b = sum(scores_b) / n_b

    var_a = sum((x - mean_a) ** 2 for x in scores_a) / (n_a - 1)
    var_b = sum((x - mean_b) ** 2 for x in scores_b) / (n_b - 1)

    denom = math.sqrt((var_a / n_a) + (var_b / n_b))
    if denom == 0:
        return (False, 1.0 if mean_a == mean_b else 0.0)

    t_stat = abs(mean_a - mean_b) / denom

    # Approximate p-value from t-stat via standard normal CDF approximation
    # For large t, p is small; for t > 2.0 approx p < 0.05
    z = t_stat
    # Approximation of complementary error function for normal tail
    p_approx = math.erfc(z / math.sqrt(2.0))
    p_value = round(max(0.0, min(1.0, p_approx)), 4)
    is_sig = p_value < alpha
    return (is_sig, p_value)


def detect_regression(
    current_scores: List[float],
    baseline_scores: List[float],
    threshold: float = 0.10,
    task_id: str = "",
    agent_tag: str = "",
) -> Optional[RegressionAlert]:
    """
    Compare current trial scores against a baseline set.
    Returns a RegressionAlert if mean score dropped by more than threshold percentage.
    """
    if not current_scores or not baseline_scores:
        return None

    mean_base = sum(baseline_scores) / len(baseline_scores)
    mean_curr = sum(current_scores) / len(current_scores)

    if mean_base <= 0:
        return None

    drop = mean_base - mean_curr
    pct_drop = drop / mean_base

    if pct_drop >= threshold:
        is_severe = pct_drop >= 0.25
        msg = f"Performance regression detected for {agent_tag or 'agent'} on task {task_id or 'task'}: dropped by {pct_drop*100:.1f}% (baseline={mean_base:.2f}, current={mean_curr:.2f})."
        return RegressionAlert(
            task_id=task_id,
            agent_tag=agent_tag,
            baseline_score=round(mean_base, 4),
            current_score=round(mean_curr, 4),
            delta=round(-drop, 4),
            percentage_drop=round(pct_drop, 4),
            is_severe=is_severe,
            message=msg,
        )
    return None


def compute_cost_efficiency(mean_score: float, mean_cost_usd: float) -> Optional[float]:
    """
    Compute score points per USD dollar spent: overall_score / cost_usd.
    Higher ratio represents better production ROI.
    """
    if mean_cost_usd <= 0.0:
        return None
    return round(mean_score / mean_cost_usd, 2)


def compute_aggregate_stats(
    evaluations: List[Any],
    costs: Optional[List[float]] = None,
    k_eval: int = 3,
    pass_threshold: float = 0.75,
) -> Dict[str, Any]:
    """
    Compute full AggregateStats dict from a list of BenchmarkEvaluation or dict objects.
    """
    if not evaluations:
        return {
            "mean_score": 0.0,
            "std_dev": 0.0,
            "min_score": 0.0,
            "max_score": 0.0,
            "confidence_interval_95": (0.0, 0.0),
            "pass_at_1": 0.0,
            "pass_at_k": 0.0,
            "k": k_eval,
            "sample_size": 0,
            "per_dimension_means": {},
            "per_dimension_std": {},
            "cost_efficiency": None,
        }

    scores = []
    dim_lists: Dict[str, List[float]] = {
        "detection_accuracy": [],
        "root_cause_accuracy": [],
        "repair_accuracy": [],
        "time_score": [],
        "action_efficiency": [],
        "service_restoration": [],
        "blast_radius_penalty": [],
        "confidence_calibration_penalty": [],
    }

    pass_count = 0
    for ev in evaluations:
        score = getattr(ev, "overall_score", None)
        if score is None and isinstance(ev, dict):
            score = ev.get("overall_score", 0.0)
        score = float(score if score is not None else 0.0)
        scores.append(score)

        passed = getattr(ev, "passed", None)
        if passed is None and isinstance(ev, dict):
            passed = ev.get("passed", score >= pass_threshold)
        if passed:
            pass_count += 1

        for d in dim_lists.keys():
            v = getattr(ev, d, None)
            if v is None and isinstance(ev, dict):
                v = ev.get(d, 0.0)
            dim_lists[d].append(float(v if v is not None else 0.0))

    n = len(scores)
    mean_s = sum(scores) / n
    variance = (sum((x - mean_s) ** 2 for x in scores) / (n - 1)) if n > 1 else 0.0
    std_s = math.sqrt(variance)
    ci = compute_confidence_interval(scores, confidence=0.95)

    p1 = round(float(pass_count) / float(n), 4)
    pk = compute_pass_at_k(n, pass_count, min(k_eval, n))

    dim_means = {}
    dim_stds = {}
    for d, vals in dim_lists.items():
        if vals:
            dm = sum(vals) / len(vals)
            dvar = (sum((x - dm) ** 2 for x in vals) / (len(vals) - 1)) if len(vals) > 1 else 0.0
            dim_means[d] = round(dm, 4)
            dim_stds[d] = round(math.sqrt(dvar), 4)

    avg_cost = (sum(costs) / len(costs)) if costs and len(costs) > 0 else 0.0
    eff = compute_cost_efficiency(mean_s, avg_cost) if avg_cost > 0 else None

    return {
        "mean_score": round(mean_s, 4),
        "std_dev": round(std_s, 4),
        "min_score": round(min(scores), 4),
        "max_score": round(max(scores), 4),
        "confidence_interval_95": ci,
        "pass_at_1": p1,
        "pass_at_k": pk,
        "k": min(k_eval, n),
        "sample_size": n,
        "per_dimension_means": dim_means,
        "per_dimension_std": dim_stds,
        "cost_efficiency": eff,
    }
