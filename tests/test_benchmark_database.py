"""
Unit and integration tests for BenchmarkDB async SQLite operations:
Task CRUD, Suite CRUD, Run CRUD, Evaluation CRUD, N-repeat stats,
multi-agent comparison, regression alerts, and global leaderboard.
"""
import pytest
import tempfile
from pathlib import Path

from workerxy_monitor.benchmark.database import BenchmarkDB
from workerxy_monitor.benchmark.models import (
    BenchmarkTask,
    BenchmarkSuite,
    BenchmarkRun,
    BenchmarkEvaluation,
    AcceptedSolution,
)


@pytest.mark.asyncio
async def test_benchmark_db_initialization_and_seeding():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_bench.db"
        db = BenchmarkDB(db_path)
        await db.initialize()

        tasks = await db.list_tasks()
        assert len(tasks) == 18, f"Expected 18 auto-seeded tasks, got {len(tasks)}"

        suites = await db.list_suites()
        assert len(suites) == 8, f"Expected 8 auto-seeded suites, got {len(suites)}"


@pytest.mark.asyncio
async def test_task_crud_and_filtering():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_bench.db"
        db = BenchmarkDB(db_path)
        await db.initialize()

        custom_task = BenchmarkTask(
            task_id="custom-task-99",
            title="Custom STP Loop Scenario",
            fault_type="stp_loop",
            category="switching",
            network_layer="L2",
            difficulty=3,
            severity="critical",
            source="manual",
        )
        await db.save_task(custom_task)

        fetched = await db.get_task("custom-task-99")
        assert fetched is not None
        assert fetched.title == "Custom STP Loop Scenario"
        assert fetched.category == "switching"

        switching_tasks = await db.list_tasks(category="switching")
        assert any(t.task_id == "custom-task-99" for t in switching_tasks)


@pytest.mark.asyncio
async def test_runs_and_evaluations_workflow():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_bench.db"
        db = BenchmarkDB(db_path)
        await db.initialize()

        task_id = "bench-l1-01-if-down"

        # Record 3 repeat runs for Agent Alpha
        group_id = "rep-alpha-1"
        for i in range(3):
            run = BenchmarkRun(
                run_id=f"run-alpha-{i+1}",
                task_id=task_id,
                agent_tag="agent-alpha",
                agent_model="gpt-5.6-sol",
                repeat_index=i+1,
                repeat_group_id=group_id,
                total_cost_usd=0.03,
                status="done",
            )
            await db.save_run(run)

            ev = BenchmarkEvaluation(
                eval_id=f"eval-alpha-{i+1}",
                run_id=run.run_id,
                task_id=task_id,
                detection_accuracy=0.95,
                root_cause_accuracy=0.90,
                repair_accuracy=0.90,
                time_score=0.85,
                action_efficiency=0.90,
                service_restoration=0.95,
            )
            ev.calculate_overall()
            await db.save_evaluation(ev)

        # Record 1 run for Agent Beta (lower score)
        run_b = BenchmarkRun(
            run_id="run-beta-1",
            task_id=task_id,
            agent_tag="agent-beta",
            agent_model="claude-5-sonnet",
            total_cost_usd=0.02,
            status="done",
        )
        await db.save_run(run_b)
        ev_b = BenchmarkEvaluation(
            eval_id="eval-beta-1",
            run_id=run_b.run_id,
            task_id=task_id,
            detection_accuracy=0.50,
            root_cause_accuracy=0.40,
            repair_accuracy=0.40,
            time_score=0.60,
            action_efficiency=0.60,
            service_restoration=0.50,
        )
        ev_b.calculate_overall()
        await db.save_evaluation(ev_b)

        # Test Repeat Group Stats
        group_stats = await db.get_repeat_group_stats(group_id)
        assert group_stats is not None
        assert group_stats["runs_count"] == 3
        assert group_stats["stats"]["mean_score"] > 0.85

        # Test Multi-Agent Comparison
        comp = await db.get_agent_comparison(task_id)
        assert comp["agents_compared"] == 2
        assert comp["leaderboard"][0]["agent_tag"] == "agent-alpha"
        assert comp["leaderboard"][1]["agent_tag"] == "agent-beta"

        # Test Global Leaderboard
        lb = await db.get_global_leaderboard()
        assert len(lb) == 2
        assert lb[0]["agent_tag"] == "agent-alpha"

        # Test Aggregate Dashboard
        dash = await db.get_aggregate_dashboard()
        assert dash["total_agent_runs"] == 4
        assert dash["total_evaluations"] == 4
        assert dash["overall_pass_rate"] >= 0.75


@pytest.mark.asyncio
async def test_regression_detection_query():
    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "test_bench.db"
        db = BenchmarkDB(db_path)
        await db.initialize()

        task_id = "bench-l2-03-ospf-area-mismatch"

        # Baseline run (high score)
        base_run = BenchmarkRun(
            run_id="run-base-1",
            task_id=task_id,
            agent_tag="agent-gamma",
            is_baseline=True,
            status="done",
        )
        await db.save_run(base_run)
        base_ev = BenchmarkEvaluation(
            eval_id="eval-base-1",
            run_id=base_run.run_id,
            task_id=task_id,
            detection_accuracy=0.95,
            root_cause_accuracy=0.95,
            repair_accuracy=0.95,
            time_score=0.90,
            action_efficiency=0.90,
            service_restoration=0.95,
        )
        base_ev.calculate_overall()
        await db.save_evaluation(base_ev)

        # Regressed current run (low score)
        curr_run = BenchmarkRun(
            run_id="run-curr-1",
            task_id=task_id,
            agent_tag="agent-gamma",
            is_baseline=False,
            status="done",
        )
        await db.save_run(curr_run)
        curr_ev = BenchmarkEvaluation(
            eval_id="eval-curr-1",
            run_id=curr_run.run_id,
            task_id=task_id,
            detection_accuracy=0.40,
            root_cause_accuracy=0.30,
            repair_accuracy=0.30,
            time_score=0.50,
            action_efficiency=0.50,
            service_restoration=0.40,
        )
        curr_ev.calculate_overall()
        await db.save_evaluation(curr_ev)

        alerts = await db.get_regression_alerts("agent-gamma")
        assert len(alerts) == 1
        assert alerts[0].task_id == task_id
        assert alerts[0].percentage_drop > 0.40
