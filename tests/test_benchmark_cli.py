"""
Unit tests for WorkerXY Monitor Benchmark CLI commands:
list-tasks, show-task, leaderboard, compare, evaluate.
"""
from click.testing import CliRunner
from workerxy_monitor.cli.main import main


def test_cli_benchmark_list_tasks():
    runner = CliRunner()
    res = runner.invoke(main, ["benchmark", "list-tasks"])
    assert res.exit_code == 0
    assert "Network Benchmark Tasks" in res.output
    assert "bench-l1" in res.output



def test_cli_benchmark_show_task():
    runner = CliRunner()
    res = runner.invoke(main, ["benchmark", "show-task", "bench-l1-01-if-down"])
    assert res.exit_code == 0
    assert "Interface Administratively Down" in res.output
    assert "Expected Symptoms" in res.output
    assert "Accepted Solutions" in res.output


def test_cli_benchmark_leaderboard():
    runner = CliRunner()
    res = runner.invoke(main, ["benchmark", "leaderboard"])
    assert res.exit_code == 0


def test_cli_benchmark_compare():
    runner = CliRunner()
    res = runner.invoke(main, ["benchmark", "compare", "bench-l1-01-if-down"])
    assert res.exit_code == 0
    assert "Multi-Agent Comparison" in res.output
