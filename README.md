# WorkerXY Monitor (`workerxy_monitor`)

> Enterprise Agent Tracing, Execution Playback, Observability, and LLM-as-a-Judge Evaluation Tool for WorkerXY and Infrastructure/Network Agent Harnesses.

## Features
- **LangSmith-Grade Hierarchical Tracing**: Capture real task trace trees, spans, token metrics, costs, and latencies across agents, subagents, and MCP tools.
- **Unified DB Extraction**: Ingest and normalize historical data from WorkerXY native stores (`accuracy_reviews.db`, `efficiency.db`, `router_history.db`, session JSONs, CSV tool logs).
- **Execution Playback**: Step-by-step trace and span playback, explicitly distinguished from reconstructed state replay.
- **Session Timing**: Mission-level wall-clock waterfall, slow-step ranking, self-time analysis, parallel-work visibility, and source-span drill-down.
- **Intelligent LLM-as-a-Judge Evaluator**: Automated scoring using top LLMs evaluating Root Cause Accuracy, Tool Selection Precision, Safety/Policy Compliance, Reasoning Depth, and Efficiency.
- **Multi-Harness Support**: Instrument any network or infrastructure automation agent runtime.

## Installation & Setup

```bash
cd ~/workspace/workerxy_monitor
pip install -e .
```

## CLI Usage

```bash
# Initialize trace database and ingest existing WorkerXY real task data
workerxy-monitor ingest

# Inspect trace summary
workerxy-monitor list-traces

# Launch FastAPI Telemetry server and Trace UI
workerxy-monitor server --port 8000
```
