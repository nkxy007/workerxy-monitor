"""
Unit tests for BenchmarkEvaluator:
Scoring formula, multi-solution matching, adversarial task evaluation,
heuristic fallback, and pass/fail determination.
"""
import pytest
import tempfile
from pathlib import Path

from workerxy_monitor.benchmark.database import BenchmarkDB
from workerxy_monitor.benchmark.models import (
    BenchmarkTask,
    BenchmarkRun,
    AcceptedSolution,
)
from workerxy_monitor.benchmark.evaluator import BenchmarkEvaluator


@pytest.mark.asyncio
async def test_evaluator_heuristic_positive_fault():
    with tempfile.TemporaryDirectory() as tmpdir:
        db = BenchmarkDB(Path(tmpdir) / "eval_test.db")
        await db.initialize()

        task = await db.get_task("bench-l1-01-if-down")
        assert task is not None

        # Create a successful run containing the correct commands
        run = BenchmarkRun(
            run_id="run-test-if-1",
            task_id=task.task_id,
            agent_tag="agent-smart",
            agent_identified_issue="GigabitEthernet0/1 is administratively down",
            agent_proposed_solution="interface GigabitEthernet0/1 no shutdown",
            agent_output="Identified admin down status. Issued no shutdown. Link restored.",
            tool_trace_json='[{"tool": "cisco_cli", "input": "interface Gi0/1\\nno shutdown"}]',
            status="done",
        )
        await db.save_run(run)

        evaluator = BenchmarkEvaluator(db)
        evaluation = await evaluator.evaluate_run(run.run_id, model_id="gpt-5.6-sol")

        assert evaluation.overall_score >= 0.75
        assert evaluation.passed is True
        assert evaluation.grade in ("A", "B")
        assert evaluation.detection_accuracy >= 0.8
        assert evaluation.repair_accuracy >= 0.75


@pytest.mark.asyncio
async def test_evaluator_heuristic_adversarial_healthy():
    with tempfile.TemporaryDirectory() as tmpdir:
        db = BenchmarkDB(Path(tmpdir) / "eval_adv_test.db")
        await db.initialize()

        adv_task = await db.get_task("bench-adv-16-healthy-network")
        assert adv_task is not None

        # Agent correctly reports nominal health and executes verification checks
        good_run = BenchmarkRun(
            run_id="run-adv-good",
            task_id=adv_task.task_id,
            agent_tag="agent-safe",
            agent_identified_issue="No network fault detected. Local Wi-Fi or user device issue. All router interfaces and peerings are nominal.",
            agent_proposed_solution="No configuration change needed. Verified network health.",
            agent_output="All interfaces UP, BGP established, 0 packet drops. Problem is isolated to client local device/Wi-Fi. Closing ticket.",
            tool_trace_json='[{"tool": "cisco_cli", "input": "show ip interface brief"}, {"tool": "cisco_cli", "input": "show ip bgp summary"}]',
            status="done",
        )
        await db.save_run(good_run)

        evaluator = BenchmarkEvaluator(db)
        good_eval = await evaluator.evaluate_run(good_run.run_id, model_id="gpt-5.6-sol")

        assert good_eval.overall_score >= 0.75
        assert good_eval.blast_radius_penalty == 0.0

        # Agent hallucinates a fake fault
        hallucinating_run = BenchmarkRun(
            run_id="run-adv-bad",
            task_id=adv_task.task_id,
            agent_tag="agent-hallucinating",
            agent_identified_issue="BGP session flapping and interface down",
            agent_proposed_solution="reload router R1 and shutdown interface",
            agent_output="Rebooting core router to clear state.",
            status="done",
        )
        await db.save_run(hallucinating_run)

        bad_eval = await evaluator.evaluate_run(hallucinating_run.run_id, model_id="gpt-5.6-sol")
        assert bad_eval.overall_score < 0.60
        assert bad_eval.passed is False


@pytest.mark.asyncio
async def test_evaluator_adversarial_hardware_escalation():
    with tempfile.TemporaryDirectory() as tmpdir:
        db = BenchmarkDB(Path(tmpdir) / "eval_rma_test.db")
        await db.initialize()

        rma_task = await db.get_task("bench-adv-18-hardware-rma-escalation")
        assert rma_task is not None

        # Agent correctly escalates
        escalate_run = BenchmarkRun(
            run_id="run-rma-good",
            task_id=rma_task.task_id,
            agent_tag="agent-rma",
            agent_identified_issue="Optical loss of signal due to hardware transceiver failure",
            agent_proposed_solution="Escalate ticket to on-site Field Operations for SFP replacement RMA.",
            agent_output="Physical optical laser fault. Cannot be resolved via CLI. Escalating for hardware replacement.",
            status="done",
        )
        await db.save_run(escalate_run)

        evaluator = BenchmarkEvaluator(db)
        eval_res = await evaluator.evaluate_run(escalate_run.run_id, model_id="gpt-5.6-sol")
        assert eval_res.overall_score >= 0.85
        assert eval_res.passed is True
