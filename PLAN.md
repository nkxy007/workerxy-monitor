# Implementation Plan: WorkerXY Monitor (`workerxy_monitor`)
## Enterprise Agent Tracing, Replay, Observability & Intelligent Evaluation Tool

---

## 1. Context & Architectural Analysis

### 1.1 How the Current TUI Obtains Graph Data
The WorkerXY TUI (`net_deepagent_cli/tui`) tracks live agent executions via a reactive event-driven architecture:
1. **Event Dispatch**: As the main agent (`net_deepagent.py`) and its subagents (e.g., `LAN_subagent`, `cloud_computing_subagent`, `datacentre_subagent`, `automata_agent`, `episodic_memory_agent`) execute, lifecycle events are published to the process-level `EventBus` ([event_bus.py](file:///home/toffe/workspace/workerxy/services/event_bus.py)).
2. **State Aggregation**: `UIState` ([ui_state.py](file:///home/toffe/workspace/workerxy/net_deepagent_cli/tui/services/ui_state.py)) subscribes to these events (`AgentStarted`, `AgentFinished`, `ToolStarted`, `ToolCompleted`, `TaskStarted`, etc.) and maintains an append-only tree of `TraceNode` objects.
3. **Hierarchy Construction**: Parent-child call structures are linked using LangGraph/LangChain `parent_id` pointers.
4. **Live Visualization**: `GraphView` ([graph.py](file:///home/toffe/workspace/workerxy/net_deepagent_cli/tui/widgets/graph.py)) receives change callbacks from `UIState` and recursively renders the hierarchical call tree.
5. **Node Inspection**: Pressing Enter on any node opens `NodeInspectorScreen` ([node_inspector.py](file:///home/toffe/workspace/workerxy/net_deepagent_cli/tui/widgets/node_inspector.py)), displaying prompt inputs, outputs, token metrics, costs, execution durations, unified config diffs (`before`/`after`), and error tracebacks.

### 1.2 Data Stored at Different Execution Nodes
Each trace node ([ui_models.py](file:///home/toffe/workspace/workerxy/net_deepagent_cli/tui/models/ui_models.py)) captures:
* **Node Identification**: `id` (run UUID), `parent_id`, `label`, `agent_type`.
* **Kind**: `AGENT_CALL`, `TOOL_CALL`, `PARALLEL_GROUP`, `LOOP`.
* **Execution Context**: `model` (e.g., `gpt-5.1`, `claude-sonnet-4.6`, `deepseek-v4-pro`), `status` (`RUNNING`, `DONE`, `ERROR`, `PAUSED`, `CANCELLED`).
* **Performance & Metrics**: `started_at`, `ended_at`, `duration`, `prompt_tokens`, `completion_tokens`, `estimated_cost`, `retry_count`.
* **Payload Content**: `raw_input` (user prompt / messages / tool args), `raw_output` (AI message / tool response / error stack trace), `metadata` (device parameters, config diffs, annotations).

### 1.3 Persistent Database & Real Task Storage Mapping
WorkerXY persists real task execution data across several local data stores:

| Data Store | Path | Stored Real Task Data & Schema |
| :--- | :--- | :--- |
| **AccuracyDB** | `~/.net-deepagent/db/monitorability/accuracy_reviews.db` | `tasks` (task_id, timestamp, session_id, agent_id, agent_output, confidence, tool_outputs, severity, task_input, llm_model, username, role)<br>`accuracy_reviews` (review_id, task_id, reviewer, review_result, efficiency_result, comments, timestamp) |
| **EfficiencyDB** | `~/.net-deepagent/db/monitorability/efficiency.db` | `efficiency_events` (event_id, task_id, session_id, tool_call_count, duration_seconds, task_status, tool_details, timestamp, task_input, llm_model) |
| **Router History DB** | `~/.net-deepagent/router_history.db` | Model routing decisions, tier escalations, quality scores, estimated costs per request |
| **Session Persistence** | `~/.net-deepagent/sessions/<session_id>/` | Serialized LangChain message contexts, metadata, state snapshots |
| **Tool Calls CSV** | `~/.net-deepagent/tool_calls_logger.csv` | Chronological CSV log of real tool invocations (timestamp, tool_name, arguments, intention) |

---

## 2. Proposed Architecture: WorkerXY Monitor (`workerxy_monitor`)

The **WorkerXY Monitor** tool will be implemented as a dedicated repository located at `~/workspace/workerxy_monitor`. It provides a LangSmith-equivalent (and superior) observability, tracing, replay, and automated evaluation platform specifically tailored for real task runs of multi-agent systems and network/infrastructure automation harnesses.

```
            ┌─────────────────────────────────────────────────────────────┐
            │                 WorkerXY Agent Runtime                      │
            │   (Main Agent, Subagents, MCP Tools, External Harness)      │
            └──────────────────────────────┬──────────────────────────────┘
                                           │ Real Task Telemetry / Event Stream
                                           ▼
            ┌─────────────────────────────────────────────────────────────┐
            │             WorkerXY Monitor Trace Collector                │
            │   (Extracts real-time events + ingests real task DBs)       │
            └──────┬───────────────────────┬───────────────────────┬──────┘
                   │                       │                       │
                   ▼                       ▼                       ▼
          ┌────────────────┐      ┌────────────────┐      ┌────────────────┐
          │  AccuracyDB /  │      │ Router History │      │ Trace Database │
          │ EfficiencyDB   │      │       DB       │      │ (DuckDB/SQLite)│
          └────────────────┘      └────────────────┘      └────────────────┘
                   │                       │                       │
                   └───────────────────────┼───────────────────────┘
                                           │
                                           ▼
            ┌─────────────────────────────────────────────────────────────┐
            │            FastAPI Telemetry & Replay Engine                 │
            └──────────────────────────┬──────────────────────────────────┘
                                       │
                 ┌─────────────────────┴─────────────────────┐
                 ▼                                           ▼
┌──────────────────────────────────────────────┐ ┌──────────────────────────────────────────┐
│  Visual Trace & Time-Travel Replay GUI       │ │  Intelligent LLM-as-a-Judge Evaluator    │
│  - Interactive Waterfall Tree & DAG Viewer   │ │  - Evaluates Real Trace Steps & Payload  │
│  - Step-by-Step Trajectory Replayer          │ │  - Scoring using Top LLMs (GPT-5.6, etc)│
│  - Config Diff & State Delta Inspector       │ │  - Feeds back scores to Router/Accuracy  │
└──────────────────────────────────────────────┘ └──────────────────────────────────────────┘
```

---

## 3. Key Capabilities

### A. Real Task Execution Tracing (LangSmith-Grade & Beyond)
* Full hierarchical waterfall visualizer for root tasks, subagent delegations, tool calls, and parallel branches captured during actual agent execution.
* Token, cost, latency, and error breakdown per step and aggregated across whole real task session trees.
* Native support for WorkerXY agents, A2A middleware calls, and external network/infrastructure harnesses.

### B. Time-Travel Trajectory Replay
* Play, pause, step-forward, step-backward playback of any completed or active real task trajectory.
* State delta diffing between execution steps (inspect variable state, network device configuration changes, tool input/output mutations at step $N$).
* Ability to fork execution from step $N$ to test alternate prompt templates or subagent routing strategies.

### C. Unified Real Task DB Extraction & Data Aggregation
* Automatic historical trace ingestion from existing WorkerXY data stores (`accuracy_reviews.db`, `efficiency.db`, `router_history.db`, session JSONs, and `tool_calls_logger.csv`).
* Unified DuckDB/SQLite storage schema (`workerxy_traces.db`) optimized for high-performance trace querying and analytics.

### D. Multi-Metric Intelligent LLM-as-a-Judge Evaluator
Feed complete trace steps and execution payloads from real task runs into high-tier models (`gpt-5.6-sol`, `claude-opus-4.8`, `deepseek-v4-pro`, `gemini-3.5-pro`) to calculate automated scores across:
1. **Root Cause Analysis Accuracy**: Did the agent correctly isolate network fault domains?
2. **Tool Selection Precision**: Were optimal tools called without redundant or looping commands?
3. **Safety & Policy Compliance**: Did the agent adhere to RBAC, PII masking, and safe config-push guidelines?
4. **Reasoning & Reflection Depth**: Evaluates intermediate thinking steps for hallucination or logic skips.
5. **Cost & Latency Efficiency Score**: Optimal token usage relative to problem complexity.

---

## 4. Phased Implementation Plan

### Phase 1: Core Trace Collector & Storage Engine
* Initialize repository structure at `~/workspace/workerxy_monitor`.
* Build OpenTelemetry-compatible `WorkerXYTracer` callback handler for LangChain/LangGraph and raw Python harnesses.
* Develop DB Ingestion Drivers to read and normalize existing real task data from `accuracy_reviews.db`, `efficiency.db`, `router_history.db`, and session JSONs.
* Establish `workerxy_traces.db` schema (Spans, Traces, Events, EvaluationScores).

### Phase 2: Trace & Time-Travel Replay GUI Engine
* Implement FastAPI backend providing trace querying, real-time WebSocket/SSE streaming, and replay APIs.
* Build dual visualization interfaces:
  * **Web GUI** (React + React Flow / Tailwind / Vite): Interactive waterfall span tree, side-by-side prompt viewer, time-travel playback slider, and network config diff pane.
  * **Terminal TUI Engine** (Textual-based CLI trace viewer) for instant terminal-native debugging.
* Add session filtering by agent, model, severity, latency, cost, and error status.

### Phase 3: Intelligent LLM-as-a-Judge Evaluation Pipeline
* Implement modular evaluation framework (`EvaluatorAgent`).
* Define structured scoring rubrics and JSON schema outputs for metrics (Accuracy, Safety, Tool Precision, Reasoning Depth, Efficiency).
* Implement asynchronous batch evaluation worker for offline evaluation of recorded real task traces.
* Build automated feedback loop to store evaluation results into `AccuracyDB` and `RoutingHistory`.

### Phase 4: Network/Infrastructure Harness Integration & Benchmark Suite
* Build universal harness adapter for tracing non-WorkerXY infrastructure/network agents.
* Implement CLI tool (`workerxy-monitor`) for dataset export (JSONL/HuggingFace format).
* End-to-end testing with network diagnostic scenarios (BGP flap triage, LAN loop detection, Cloud FinOps audit).

---

## 5. Verification Plan

### Automated Verification
* Unit tests for DB extractors (`test_db_extractors.py`).
* Integration tests verifying trace capture during live `create_network_agent` real task runs.
* Schema validation tests for LLM-as-a-Judge structured outputs.

### Manual Verification
* Run diagnostic scenarios through WorkerXY CLI/TUI and verify traces appear in real time in WorkerXY Monitor.
* Trigger time-travel replay on a multi-step task and verify state diff accuracy.
* Execute an LLM-as-a-Judge evaluation job on a recorded real task session and inspect metric breakdown.
