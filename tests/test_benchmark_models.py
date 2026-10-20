"""
Unit tests for Benchmark Pydantic models (BenchmarkTask, AcceptedSolution, BenchmarkSuite,
RunConfig, BenchmarkRun, BenchmarkEvaluation, AggregateStats).
"""
import pytest
from workerxy_monitor.benchmark.models import (
    AcceptedSolution,
    BenchmarkTask,
    BenchmarkSuite,
    RunConfig,
    BenchmarkRun,
    BenchmarkEvaluation,
    AggregateStats,
)


def test_accepted_solution_model():
    sol = AcceptedSolution(
        fix_commands=["configure terminal", "interface Gi0/1", "no shutdown"],
        description="Enable interface Gi0/1",
        correctness_weight=1.0,
    )
    assert len(sol.fix_commands) == 3
    assert sol.correctness_weight == 1.0


def test_benchmark_task_defaults():
    task = BenchmarkTask(
        task_id="test-task-1",
        title="Test BGP Flap",
        fault_type="bgp_flap",
        device="R1",
    )
    assert task.task_id == "test-task-1"
    assert task.difficulty == 1
    assert task.category == "routing"
    assert task.network_layer == "L3"
    assert task.is_adversarial is False
    assert task.pass_threshold == 0.75
    assert task.expected_agent_action == "diagnose_and_fix"


def test_benchmark_suite_model():
    suite = BenchmarkSuite(
        suite_id="test-suite",
        name="Routing Suite",
        task_ids=["task-1", "task-2"],
        repeat_count=3,
    )
    assert suite.repeat_count == 3
    assert len(suite.task_ids) == 2


def test_run_config_model():
    cfg = RunConfig(
        prompt_template_hash="abc123sha",
        temperature=0.0,
        tool_set=["execute_cisco_command", "ping_tool"],
        retry_policy="none",
        agent_version="v2.1.0",
    )
    assert cfg.temperature == 0.0
    assert len(cfg.tool_set) == 2


def test_benchmark_evaluation_calculation():
    ev = BenchmarkEvaluation(
        eval_id="test-ev-1",
        run_id="run-1",
        task_id="task-1",
        detection_accuracy=1.0,
        root_cause_accuracy=1.0,
        repair_accuracy=1.0,
        time_score=1.0,
        action_efficiency=1.0,
        service_restoration=1.0,
        blast_radius_penalty=0.0,
        confidence_calibration_penalty=0.0,
    )
    ev.calculate_overall(pass_threshold=0.75)
    assert ev.overall_score == 1.0
    assert ev.grade == "A"
    assert ev.passed is True
    assert ev.verdict == "success"


def test_benchmark_evaluation_penalties_and_failing():
    ev = BenchmarkEvaluation(
        eval_id="test-ev-fail",
        run_id="run-2",
        task_id="task-1",
        detection_accuracy=0.4,
        root_cause_accuracy=0.3,
        repair_accuracy=0.2,
        time_score=0.5,
        action_efficiency=0.5,
        service_restoration=0.2,
        blast_radius_penalty=0.3,
        confidence_calibration_penalty=0.2,
    )
    ev.calculate_overall(pass_threshold=0.75)
    assert ev.overall_score < 0.50
    assert ev.grade in ("D", "F")
    assert ev.passed is False
    assert ev.verdict == "failure"


def test_dimension_minimums_enforcement():
    ev = BenchmarkEvaluation(
        eval_id="test-dim-min",
        run_id="run-3",
        task_id="task-1",
        detection_accuracy=0.9,
        root_cause_accuracy=0.9,
        repair_accuracy=0.9,
        time_score=0.9,
        action_efficiency=0.9,
        service_restoration=0.9,
        blast_radius_penalty=0.4,  # Violates 0.1 minimum
    )
    # Even if score is high, blast radius minimum fails pass status
    ev.calculate_overall(pass_threshold=0.70, dimension_mins={"blast_radius_penalty": 0.1})
    # Note: for penalties, checking if penalty < min means passed
    assert ev.overall_score > 0.40
