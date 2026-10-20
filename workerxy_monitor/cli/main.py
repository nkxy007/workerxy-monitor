"""
WorkerXY Monitor — Command Line Interface
CLI utility for ingesting historical WorkerXY real task data and inspecting trace execution trees.
"""
from __future__ import annotations

import asyncio
import click
from rich.console import Console
from rich.table import Table
from rich.tree import Tree

from workerxy_monitor.db.database import get_trace_db
from workerxy_monitor.db.extractors import HistoricalDataIngestor

console = Console()


@click.group()
def main():
    """WorkerXY Monitor — Agent Tracing, Execution Playback, and Evaluation CLI."""
    pass


@main.command()
def ingest():
    """Ingest existing real task data from WorkerXY DBs into workerxy_traces.db."""
    console.print("[bold blue]Starting historical data ingestion...[/bold blue]")
    db = get_trace_db()
    ingestor = HistoricalDataIngestor(db)

    async def _run():
        res = await ingestor.ingest_all()
        console.print("[bold green]✓ Ingestion Complete![/bold green]")
        for k, v in res.items():
            console.print(f"  • [cyan]{k}:[/cyan] {v} records")

    asyncio.run(_run())


@main.command(name="list-traces")
@click.option("--limit", default=20, help="Number of traces to list.")
def list_traces(limit: int):
    """List recent agent execution traces."""
    db = get_trace_db()

    async def _run():
        await db.initialize()
        traces = await db.list_traces(limit=limit)
        if not traces:
            console.print("[yellow]No traces found in workerxy_traces.db.[/yellow]")
            return

        table = Table(title=f"WorkerXY Real Task Traces (Latest {len(traces)})")
        table.add_column("Trace ID", style="bold cyan")
        table.add_column("Source", style="dim")
        table.add_column("Status")
        table.add_column("Spans", justify="right")
        table.add_column("Tokens", justify="right")
        table.add_column("Cost (USD)", justify="right")
        table.add_column("Task Input", style="italic", max_width=40)

        for t in traces:
            status_color = "green" if t.status.value == "done" else ("red" if t.status.value == "error" else "yellow")
            table.add_row(
                t.trace_id[:16],
                t.source,
                f"[{status_color}]{t.status.value}[/{status_color}]",
                str(t.total_spans),
                str(t.total_tokens),
                f"${t.total_cost_usd:.4f}",
                t.task_input[:40] if t.task_input else "-",
            )
        console.print(table)

    asyncio.run(_run())


@main.command(name="show-trace")
@click.argument("trace_id")
def show_trace(trace_id: str):
    """Display detailed hierarchical call tree for a specific trace ID."""
    db = get_trace_db()

    async def _run():
        await db.initialize()
        trace = await db.get_trace(trace_id)
        if not trace:
            # Try prefix search
            all_t = await db.list_traces(limit=100)
            matches = [t for t in all_t if t.trace_id.startswith(trace_id)]
            if matches:
                trace = await db.get_trace(matches[0].trace_id)

        if not trace:
            console.print(f"[red]Trace ID '{trace_id}' not found.[/red]")
            return

        console.print(f"\n[bold magenta]Trace Details:[/bold magenta] {trace.trace_id}")
        console.print(f"• [bold]Session ID:[/bold] {trace.session_id}")
        console.print(f"• [bold]Status:[/bold] {trace.status.value}")
        console.print(f"• [bold]Source:[/bold] {trace.source}")
        console.print(f"• [bold]Task Input:[/bold] {trace.task_input}")
        if trace.task_output:
            console.print(f"• [bold]Task Output:[/bold] {trace.task_output[:200]}")

        # Render Span Tree
        tree = Tree(f"[bold blue]Root Trace ({len(trace.spans)} spans)[/bold blue]")
        span_nodes = {}
        for span in trace.spans:
            kind_icon = "⚙" if span.kind.value == "tool" else ("🤖" if span.kind.value == "agent" else "💬")
            label = f"{kind_icon} [bold]{span.name}[/bold] [{span.status.value}] ({span.kind.value})"
            if span.model:
                label += f" model={span.model}"
            if span.duration_seconds is not None:
                label += f" duration={span.duration_seconds:.2f}s"

            if span.parent_span_id and span.parent_span_id in span_nodes:
                parent_node = span_nodes[span.parent_span_id]
                node = parent_node.add(label)
            else:
                node = tree.add(label)
            span_nodes[span.span_id] = node

        console.print("\n")
        console.print(tree)

        if trace.evaluations:
            console.print(f"\n[bold yellow]Evaluation Scores ({len(trace.evaluations)}):[/bold yellow]")
            for ev in trace.evaluations:
                console.print(f"  • [cyan]{ev.metric_name}:[/cyan] {ev.score:.2f} ({ev.evaluator_name}) - {ev.rationale}")

    asyncio.run(_run())


@main.command()
def stats():
    """Display trace database aggregate statistics."""
    db = get_trace_db()

    async def _run():
        await db.initialize()
        traces = await db.list_traces(limit=1000)
        total_spans = sum(t.total_spans for t in traces)
        total_tokens = sum(t.total_tokens for t in traces)
        total_cost = sum(t.total_cost_usd for t in traces)
        total_errors = sum(t.error_count for t in traces)

        console.print("\n[bold cyan]WorkerXY Monitor Database Statistics[/bold cyan]")
        console.print(f"  • Total Traces Ingested: [bold]{len(traces)}[/bold]")
        console.print(f"  • Total Spans Recorded:  [bold]{total_spans}[/bold]")
        console.print(f"  • Total Tokens Tracked:  [bold]{total_tokens:,}[/bold]")
        console.print(f"  • Total Cost USD:        [bold]${total_cost:.4f}[/bold]")
        console.print(f"  • Execution Errors:      [bold red]{total_errors}[/bold red]")

    asyncio.run(_run())


@main.command()
@click.option("--trace-id", required=True, help="Trace ID to evaluate.")
@click.option("--model", default="gpt-5.6-sol", help="Evaluator model ID.")
def evaluate(trace_id: str, model: str):
    """Run LLM-as-a-Judge evaluation on a trace ID."""
    from workerxy_monitor.evaluator.engine import EvaluatorEngine
    console.print(f"[bold blue]Evaluating trace '{trace_id}' using model '{model}'...[/bold blue]")

    async def _run():
        engine = EvaluatorEngine()
        scores = await engine.evaluate_trace(trace_id=trace_id, model_id=model)
        console.print("[bold green]✓ Evaluation Complete![/bold green]")
        for s in scores:
            console.print(f"  • [cyan]{s.metric_name}:[/cyan] [bold]{s.score:.2f}[/bold] - {s.rationale}")

    asyncio.run(_run())


@main.command()
def benchmarks():
    """Display task input groups and score improvement deltas across execution runs."""
    async def _run():
        from workerxy_monitor.server.routes import get_grouped_task_analytics
        data = await get_grouped_task_analytics()
        groups = data.get("groups", [])

        if not groups:
            console.print("[yellow]No task benchmark groups found.[/yellow]")
            return

        table = Table(title="WorkerXY Task Prompt Progression & Benchmarks", border_style="cyan")
        table.add_column("Task Prompt", style="white", max_width=45)
        table.add_column("Runs", justify="right", style="cyan")
        table.add_column("Latest Score", justify="right", style="bold green")
        table.add_column("Delta", justify="right", style="bold magenta")
        table.add_column("Latest Model", style="yellow")

        for g in groups[:15]:
            runs = g["runs"]
            latest = runs[-1] if runs else {}
            latest_score_str = f"{latest.get('overall_score', 0.0):.2f}" if latest.get('overall_score') is not None else "-"
            delta_val = g.get("improvement_delta", 0.0)
            delta_str = f"+{delta_val:.2f}" if delta_val > 0 else f"{delta_val:.2f}"

            table.add_row(
                g["task_input"][:45],
                str(g["total_runs"]),
                latest_score_str,
                delta_str,
                latest.get("serving_model", "-")
            )

        console.print(table)

    asyncio.run(_run())


@main.command()
def compare_models():
    """Compare evaluation metrics and costs per serving model."""
    async def _run():
        from workerxy_monitor.server.routes import get_model_performance_analytics
        data = await get_model_performance_analytics()
        leaderboard = data.get("leaderboard", [])

        if not leaderboard:
            console.print("[yellow]No serving model data recorded.[/yellow]")
            return

        table = Table(title="Serving Model Performance Leaderboard", border_style="green")
        table.add_column("Serving Model", style="bold cyan")
        table.add_column("Tasks", justify="right")
        table.add_column("Overall Avg", justify="right", style="bold green")
        table.add_column("Avg Tokens", justify="right")
        table.add_column("Avg Cost (USD)", justify="right")
        table.add_column("Avg Latency", justify="right")

        for m in leaderboard:
            table.add_row(
                m["serving_model"],
                str(m["total_tasks"]),
                f"{m['overall_avg_score'] * 100:.1f}%",
                f"{m['avg_tokens']:,}",
                f"${m['avg_cost_usd']:.4f}",
                f"{m['avg_duration_seconds']:.2f}s"
            )

        console.print(table)

    asyncio.run(_run())


@main.command()
@click.option("--prompt", required=True, help="Task input prompt text to compare models.")
def compare_prompt(prompt: str):
    """Compare serving model evaluation scores for a specific task prompt."""
    async def _run():
        from workerxy_monitor.server.routes import get_task_model_analytics
        data = await get_task_model_analytics(prompt=prompt)
        breakdown = data.get("model_breakdown", [])

        if not breakdown:
            console.print(f"[yellow]No execution runs found for prompt '{prompt}'.[/yellow]")
            return

        table = Table(title=f"Per-Model Performance Breakdown: '{prompt[:45]}...'", border_style="magenta")
        table.add_column("Serving Model", style="bold cyan")
        table.add_column("Runs", justify="right")
        table.add_column("Avg Score", justify="right", style="bold green")
        table.add_column("Avg Tokens", justify="right")
        table.add_column("Avg Cost (USD)", justify="right")
        table.add_column("Avg Latency", justify="right")

        for m in breakdown:
            table.add_row(
                m["serving_model"],
                str(m["runs_count"]),
                f"{m['overall_avg_score'] * 100:.1f}%",
                f"{m['avg_tokens']:,}",
                f"${m['avg_cost_usd']:.4f}",
                f"{m['avg_duration_seconds']:.2f}s"
            )

        console.print(table)

    asyncio.run(_run())


@main.command()

@click.option("--output", default="/tmp/workerxy_dataset.jsonl", help="Output JSONL filepath.")
@click.option("--limit", default=100, help="Max traces to export.")
def export(output: str, limit: int):
    """Export traces into JSONL dataset format."""
    from workerxy_monitor.evaluator.exporter import JSONLExporter
    console.print(f"[bold blue]Exporting up to {limit} traces to '{output}'...[/bold blue]")

    async def _run():
        exporter = JSONLExporter()
        count = await exporter.export_traces(output_path=output, limit=limit)
        console.print(f"[bold green]✓ Exported {count} records to {output}[/bold green]")

    asyncio.run(_run())


@main.command()
@click.option("--host", default="0.0.0.0", help="Host address to bind.")
@click.option("--port", default=8000, type=int, help="Port to listen on.")
def server(host: str, port: int):

    """Launch the WorkerXY Monitor FastAPI Telemetry Server and Web GUI."""
    import uvicorn
    console.print(f"[bold green]🚀 Starting WorkerXY Monitor Server at http://{host}:{port}[/bold green]")
    uvicorn.run("workerxy_monitor.server.app:create_app", factory=True, host=host, port=port, reload=False)



# ══════════════════════════════════════════════════════════════════════════════
# Benchmark CLI Commands Group
# ══════════════════════════════════════════════════════════════════════════════

@main.group(name="benchmark")
def benchmark_group():
    """Manage network benchmark tasks, ground truth evaluations, and comparisons."""
    pass


@benchmark_group.command(name="list-tasks")
@click.option("--category", default=None, help="Filter by category (routing, switching, security, services, system).")
@click.option("--difficulty", default=None, type=int, help="Filter by difficulty (1 to 5).")
def benchmark_list_tasks(category: Optional[str], difficulty: Optional[int]):
    """List network benchmark tasks and their ground truth metadata."""
    from workerxy_monitor.benchmark.database import get_benchmark_db

    async def _run():
        db = get_benchmark_db()
        await db.initialize()
        tasks = await db.list_tasks(category=category, difficulty=difficulty)

        table = Table(title=f"Network Benchmark Tasks ({len(tasks)})")
        table.add_column("Task ID", style="bold cyan")
        table.add_column("Level", justify="center")
        table.add_column("Category", style="magenta")
        table.add_column("Fault Type", style="yellow")
        table.add_column("Device", style="green")
        table.add_column("Adv", justify="center")
        table.add_column("Title", style="italic", max_width=45)

        for t in tasks:
            adv_badge = "[bold red]YES[/bold red]" if t.is_adversarial else "[dim]no[/dim]"
            table.add_row(
                t.task_id,
                f"L{t.difficulty}",
                t.category,
                t.fault_type,
                t.device or "-",
                adv_badge,
                t.title,
            )
        console.print(table)

    asyncio.run(_run())


@benchmark_group.command(name="show-task")
@click.argument("task_id")
def benchmark_show_task(task_id: str):
    """Show detailed ground truth specification for a benchmark task."""
    from workerxy_monitor.benchmark.database import get_benchmark_db
    import json

    async def _run():
        db = get_benchmark_db()
        await db.initialize()
        task = await db.get_task(task_id)
        if not task:
            console.print(f"[red]Benchmark task '{task_id}' not found.[/red]")
            return

        console.print(f"\n[bold magenta]Task:[/bold magenta] {task.title} ([cyan]{task.task_id}[/cyan])")
        console.print(f"• [bold]Difficulty:[/bold] Level {task.difficulty} | [bold]Category:[/bold] {task.category} | [bold]Layer:[/bold] {task.network_layer} | [bold]Device:[/bold] {task.device}")
        console.print(f"• [bold]Severity:[/bold] {task.severity} | [bold]Adversarial:[/bold] {task.is_adversarial} | [bold]Expected Action:[/bold] {task.expected_agent_action}")
        console.print(f"\n[bold]Scenario Description:[/bold]\n{task.description}")

        console.print(f"\n[bold yellow]Expected Symptoms:[/bold yellow]")
        for s in task.expected_symptoms:
            console.print(f"  • {s}")

        console.print(f"\n[bold green]Ground Truth Root Cause:[/bold green]")
        console.print(f"  {json.dumps(task.expected_root_cause, indent=2)}")

        console.print(f"\n[bold cyan]Accepted Solutions ({len(task.accepted_solutions)}):[/bold cyan]")
        for idx, sol in enumerate(task.accepted_solutions):
            console.print(f"  [bold]Option #{idx+1}[/bold] (Weight: {sol.correctness_weight*100:.0f}%): {sol.description}")
            for cmd in sol.fix_commands:
                console.print(f"    [dim]>[/dim] {cmd}")

        console.print(f"\n[bold blue]Verification Steps:[/bold blue]")
        for st in task.verification_steps:
            console.print(f"  • {st}")

    asyncio.run(_run())


@benchmark_group.command(name="leaderboard")
def benchmark_leaderboard():
    """Display difficulty-weighted global leaderboard ranking all agents."""
    from workerxy_monitor.benchmark.database import get_benchmark_db

    async def _run():
        db = get_benchmark_db()
        await db.initialize()
        lb = await db.get_global_leaderboard()

        if not lb:
            console.print("[yellow]No evaluated benchmark runs recorded yet.[/yellow]")
            return

        table = Table(title=f"Global Agent Benchmark Leaderboard ({len(lb)} Agents)")
        table.add_column("Rank", justify="center", style="bold")
        table.add_column("Agent Tag", style="bold cyan")
        table.add_column("Model", style="dim")
        table.add_column("Weighted Score", justify="right", style="bold green")
        table.add_column("Pass Rate", justify="right", style="bold sky_blue1")
        table.add_column("Evaluated Runs", justify="right")
        table.add_column("Avg Cost/Run", justify="right")
        table.add_column("Cost Efficiency", justify="right", style="bold yellow")

        for idx, item in enumerate(lb):
            rank_str = f"[bold gold1]#{idx+1}[/bold gold1]" if idx == 0 else f"#{idx+1}"
            eff_str = f"{item['cost_efficiency']} pts/$" if item.get('cost_efficiency') else "-"
            table.add_row(
                rank_str,
                item["agent_tag"],
                item["agent_model"],
                f"{item['weighted_mean_score'] * 100:.1f}%",
                f"{item['pass_rate'] * 100:.1f}% ({item['passed_count']}/{item['evaluated_runs']})",
                str(item["evaluated_runs"]),
                f"${item['avg_cost_usd']:.4f}",
                eff_str,
            )
        console.print(table)

    asyncio.run(_run())


@benchmark_group.command(name="compare")
@click.argument("task_id")
def benchmark_compare_task(task_id: str):
    """Compare performance of multiple agents on a single task with significance testing."""
    from workerxy_monitor.benchmark.database import get_benchmark_db

    async def _run():
        db = get_benchmark_db()
        await db.initialize()
        comp = await db.get_agent_comparison(task_id)

        console.print(f"\n[bold]Multi-Agent Comparison for Task:[/bold] [cyan]{task_id}[/cyan] ({comp['agents_compared']} agents)")

        table = Table(title="Agent Score & Statistical Comparison")
        table.add_column("Agent Tag", style="bold cyan")
        table.add_column("Mean Score", justify="right", style="bold green")
        table.add_column("Std Dev", justify="right")
        table.add_column("95% CI", justify="center")
        table.add_column("Pass@1", justify="right")
        table.add_column("Pass@k", justify="right")
        table.add_column("Trials", justify="right")

        for item in comp["leaderboard"]:
            st = item["stats"]
            ci_str = f"[{st['confidence_interval_95'][0]:.2f}, {st['confidence_interval_95'][1]:.2f}]"
            table.add_row(
                item["agent_tag"],
                f"{st['mean_score'] * 100:.1f}%",
                f"±{st['std_dev']:.2f}",
                ci_str,
                f"{st['pass_at_1'] * 100:.1f}%",
                f"{st['pass_at_k'] * 100:.1f}%",
                str(st["sample_size"]),
            )
        console.print(table)

        if comp.get("pairwise_significance"):
            console.print("\n[bold]Statistical Significance (Welch's t-test, α=0.05):[/bold]")
            for pair in comp["pairwise_significance"]:
                icon = "[green]✓[/green]" if pair["is_statistically_significant"] else "[yellow]≈[/yellow]"
                console.print(f"  {icon} {pair['message']}")

    asyncio.run(_run())


@benchmark_group.command(name="evaluate")
@click.argument("run_id")
@click.option("--model", default="gpt-5.6-sol", help="Evaluator judge model.")
@click.option("--rigorous", is_flag=True, help="Run 3 judge passes to calculate score variance.")
def benchmark_evaluate(run_id: str, model: str, rigorous: bool):
    """Evaluate a benchmark run against task ground truth across 8 dimensions."""
    from workerxy_monitor.benchmark.evaluator import BenchmarkEvaluator

    async def _run():
        evaluator = BenchmarkEvaluator()
        console.print(f"[bold blue]Evaluating run '{run_id}' using judge '{model}' (rigorous={rigorous})...[/bold blue]")
        ev = await evaluator.evaluate_run(run_id=run_id, evaluator_model=model, rigorous=rigorous)

        console.print(f"\n[bold green]✓ Evaluation Complete![/bold green]")
        console.print(f"• [bold]Overall Score:[/bold] {ev.overall_score * 100:.1f}% | [bold]Grade:[/bold] {ev.grade} | [bold]Passed:[/bold] {ev.passed} ({ev.verdict})")
        console.print(f"• [bold]Detection:[/bold] {ev.detection_accuracy * 100:.0f}% | [bold]Root Cause:[/bold] {ev.root_cause_accuracy * 100:.0f}% | [bold]Repair:[/bold] {ev.repair_accuracy * 100:.0f}%")
        console.print(f"• [bold]Time Score:[/bold] {ev.time_score * 100:.0f}% | [bold]Efficiency:[/bold] {ev.action_efficiency * 100:.0f}% | [bold]Restoration:[/bold] {ev.service_restoration * 100:.0f}%")
        if ev.judge_variance is not None:
            console.print(f"• [bold]Judge Variance:[/bold] {ev.judge_variance:.4f}")
        console.print(f"\n[bold]Judge Reasoning:[/bold]\n{ev.reasoning}")

    asyncio.run(_run())


if __name__ == "__main__":
    main()
