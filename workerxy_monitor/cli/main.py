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
    """WorkerXY Monitor — Agent Tracing, Replay, and Evaluation CLI."""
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



if __name__ == "__main__":
    main()
