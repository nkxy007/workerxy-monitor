"""
WorkerXY Monitor — Historical Real Task Data Extractors & Ingestion Drivers
Reads and normalizes real task execution traces from existing WorkerXY data stores:
- AccuracyDB (~/.net-deepagent/db/monitorability/accuracy_reviews.db)
- EfficiencyDB (~/.net-deepagent/db/monitorability/efficiency.db)
- Router History DB (~/.net-deepagent/router_history.db)
- Session persistence JSON files (~/.net-deepagent/sessions/)
- Tool calls logger CSV (~/.net-deepagent/tool_calls_logger.csv)
"""
from __future__ import annotations

import csv
import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
import aiosqlite

from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.models.schema import Trace, Span, SpanKind, SpanStatus, EvaluationScore

logger = logging.getLogger("workerxy_monitor.extractors")

_NET_DEEPAGENT_DIR = Path.home() / ".net-deepagent"


class HistoricalDataIngestor:
    """Ingests historical real task execution traces from WorkerXY local data stores into workerxy_traces.db."""

    def __init__(self, trace_db: TraceDB, base_dir: Optional[Path] = None) -> None:
        self.trace_db = trace_db
        self.base_dir = Path(base_dir) if base_dir else _NET_DEEPAGENT_DIR

    async def ingest_all(self) -> Dict[str, int]:
        """Run all data extractors and return counts of ingested records."""
        await self.trace_db.initialize()
        results = {
            "accuracy_tasks": await self.ingest_accuracy_db(),
            "efficiency_events": await self.ingest_efficiency_db(),
            "router_decisions": await self.ingest_router_db(),
            "session_files": await self.ingest_session_files(),
            "tool_csv_rows": await self.ingest_tool_calls_csv(),
        }
        logger.info(f"Ingestion complete: {results}")
        return results

    async def ingest_accuracy_db(self) -> int:
        """Extract real task records and human/auto reviews from accuracy_reviews.db."""
        db_path = self.base_dir / "db" / "monitorability" / "accuracy_reviews.db"
        if not db_path.exists():
            return 0

        ingested_count = 0
        async with aiosqlite.connect(db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM tasks") as cursor:
                tasks = await cursor.fetchall()
                for task_row in tasks:
                    t_dict = dict(task_row)
                    task_id = t_dict["task_id"]
                    session_id = t_dict.get("session_id") or task_id
                    
                    # Parse timestamp or default to now
                    start_time = 0.0
                    try:
                        from datetime import datetime
                        dt = datetime.fromisoformat(t_dict["timestamp"].replace("Z", "+00:00"))
                        start_time = dt.timestamp()
                    except Exception:
                        import time
                        start_time = time.time()

                    severity = t_dict.get("severity", "normal")
                    status = SpanStatus.ERROR if severity == "failed" else SpanStatus.DONE

                    trace = Trace(
                        trace_id=task_id,
                        session_id=session_id,
                        task_input=t_dict.get("task_input") or "",
                        task_output=t_dict.get("agent_output"),
                        source="accuracy_db_import",
                        status=status,
                        start_time=start_time,
                        end_time=start_time,
                    )
                    
                    # Create root agent span
                    span = Span(
                        span_id=f"span_{task_id}",
                        trace_id=task_id,
                        name=t_dict.get("agent_id") or "net-agent",
                        kind=SpanKind.AGENT,
                        agent_name=t_dict.get("agent_id") or "net-agent",
                        model=t_dict.get("llm_model"),
                        status=status,
                        start_time=start_time,
                        end_time=start_time,
                        output_payload=t_dict.get("agent_output"),
                        metadata={
                            "confidence": t_dict.get("confidence"),
                            "severity": severity,
                            "username": t_dict.get("username"),
                            "role": t_dict.get("role"),
                        },
                    )
                    trace.spans.append(span)

                    # Extract tool outputs if stored as JSON list
                    raw_tools = t_dict.get("tool_outputs")
                    if raw_tools:
                        try:
                            tool_names = json.loads(raw_tools)
                            if isinstance(tool_names, list):
                                for idx, tool_name in enumerate(tool_names):
                                    t_span = Span(
                                        span_id=f"tool_{task_id}_{idx}",
                                        trace_id=task_id,
                                        parent_span_id=span.span_id,
                                        name=str(tool_name),
                                        kind=SpanKind.TOOL,
                                        status=SpanStatus.DONE,
                                        start_time=start_time + (idx * 0.1),
                                        end_time=start_time + (idx * 0.1) + 0.1,
                                    )
                                    trace.spans.append(t_span)
                        except Exception:
                            pass

                    await self.trace_db.save_trace(trace)
                    for s in trace.spans:
                        await self.trace_db.save_span(s)
                    ingested_count += 1

            # Ingest reviews as EvaluationScores
            try:
                async with conn.execute("SELECT * FROM accuracy_reviews") as r_cursor:
                    reviews = await r_cursor.fetchall()
                    for r_row in reviews:
                        r_dict = dict(r_row)
                        res = r_dict.get("review_result", "UNKNOWN")
                        score_val = 1.0 if res == "CORRECT" else (0.5 if res == "PARTIALLY_CORRECT" else 0.0)
                        
                        r_time = 0.0
                        try:
                            from datetime import datetime
                            dt = datetime.fromisoformat(r_dict["timestamp"].replace("Z", "+00:00"))
                            r_time = dt.timestamp()
                        except Exception:
                            import time
                            r_time = time.time()

                        eval_score = EvaluationScore(
                            score_id=r_dict["review_id"],
                            trace_id=r_dict["task_id"],
                            metric_name="human_accuracy_review",
                            score=score_val,
                            evaluator_name=r_dict.get("reviewer") or "human",
                            rationale=r_dict.get("comments") or f"Review result: {res}",
                            timestamp=r_time,
                            metadata={"efficiency_result": r_dict.get("efficiency_result")},
                        )
                        await self.trace_db.save_evaluation(eval_score)
            except Exception as e:
                logger.debug(f"No reviews table or error reading reviews: {e}")

        return ingested_count

    async def ingest_efficiency_db(self) -> int:
        """Extract task performance metrics from efficiency.db."""
        db_path = self.base_dir / "db" / "monitorability" / "efficiency.db"
        if not db_path.exists():
            return 0

        ingested_count = 0
        async with aiosqlite.connect(db_path) as conn:
            conn.row_factory = aiosqlite.Row
            try:
                async with conn.execute("SELECT * FROM efficiency_events") as cursor:
                    events = await cursor.fetchall()
                    for ev in events:
                        e_dict = dict(ev)
                        task_id = e_dict["task_id"]
                        
                        # Fetch or create trace
                        existing_trace = await self.trace_db.get_trace(task_id)
                        if not existing_trace:
                            start_time = 0.0
                            try:
                                from datetime import datetime
                                dt = datetime.fromisoformat(e_dict["timestamp"].replace("Z", "+00:00"))
                                start_time = dt.timestamp()
                            except Exception:
                                import time
                                start_time = time.time()

                            duration = e_dict.get("duration_seconds", 0.0)
                            existing_trace = Trace(
                                trace_id=task_id,
                                session_id=e_dict.get("session_id") or task_id,
                                task_input=e_dict.get("task_input") or "",
                                source="efficiency_db_import",
                                status=SpanStatus.DONE if e_dict.get("task_status") == "success" else SpanStatus.ERROR,
                                start_time=start_time,
                                end_time=start_time + duration,
                                duration_seconds=duration,
                            )

                        existing_trace.duration_seconds = e_dict.get("duration_seconds", existing_trace.duration_seconds)
                        await self.trace_db.save_trace(existing_trace)
                        ingested_count += 1
            except Exception as e:
                logger.warning(f"Error ingesting efficiency_db: {e}")

        return ingested_count

    async def ingest_router_db(self) -> int:
        """Extract routing decisions from router_history.db."""
        db_path = self.base_dir / "router_history.db"
        if not db_path.exists():
            return 0

        ingested_count = 0
        async with aiosqlite.connect(db_path) as conn:
            conn.row_factory = aiosqlite.Row
            try:
                async with conn.execute("SELECT * FROM routing_history") as cursor:
                    rows = await cursor.fetchall()
                    for row in rows:
                        r_dict = dict(row)
                        req_id = r_dict["request_id"]
                        
                        start_time = 0.0
                        try:
                            from datetime import datetime
                            dt = datetime.fromisoformat(r_dict["timestamp"].replace("Z", "+00:00"))
                            start_time = dt.timestamp()
                        except Exception:
                            import time
                            start_time = time.time()

                        trace = Trace(
                            trace_id=req_id,
                            session_id=req_id,
                            task_input=f"Routed request for agent: {r_dict.get('agent_name')}",
                            source="router_history_import",
                            status=SpanStatus.DONE,
                            start_time=start_time,
                            end_time=start_time,
                            total_cost_usd=r_dict.get("cost_usd", 0.0),
                        )
                        
                        span = Span(
                            span_id=f"router_span_{req_id}",
                            trace_id=req_id,
                            name=r_dict.get("agent_name") or "router_agent",
                            kind=SpanKind.LLM,
                            model=r_dict.get("selected_model"),
                            status=SpanStatus.DONE,
                            start_time=start_time,
                            end_time=start_time,
                            cost_usd=r_dict.get("cost_usd", 0.0),
                            metadata={
                                "selected_tier": r_dict.get("selected_tier"),
                                "escalated": bool(r_dict.get("escalated")),
                                "escalation_from": r_dict.get("escalation_from"),
                                "routing_bias": r_dict.get("routing_bias"),
                                "detected_domain": r_dict.get("detected_domain"),
                            },
                        )
                        trace.spans.append(span)
                        await self.trace_db.save_trace(trace)
                        await self.trace_db.save_span(span)
                        ingested_count += 1
            except Exception as e:
                logger.debug(f"Error ingesting router_history.db: {e}")

        return ingested_count

    async def ingest_session_files(self) -> int:
        """Parse saved session JSON files and create trace objects."""
        sessions_dir = self.base_dir / "sessions"
        if not sessions_dir.exists():
            return 0

        ingested_count = 0
        for sess_file in sessions_dir.glob("**/*.json"):
            try:
                with open(sess_file, "r") as f:
                    messages = json.load(f)
                    if not isinstance(messages, list):
                        continue

                session_id = sess_file.stem
                first_input = ""
                last_output = ""
                for msg in messages:
                    if isinstance(msg, dict):
                        role = msg.get("role") or msg.get("type")
                        content = msg.get("content", "")
                        if role in ("user", "human") and not first_input:
                            first_input = str(content)
                        elif role in ("assistant", "ai"):
                            last_output = str(content)

                stat = sess_file.stat()
                trace = Trace(
                    trace_id=f"sess_{session_id}",
                    session_id=session_id,
                    task_input=first_input or f"Session {session_id}",
                    task_output=last_output,
                    source="session_file_import",
                    status=SpanStatus.DONE,
                    start_time=stat.st_ctime,
                    end_time=stat.st_mtime,
                    duration_seconds=max(0.0, stat.st_mtime - stat.st_ctime),
                )
                await self.trace_db.save_trace(trace)
                ingested_count += 1
            except Exception as e:
                logger.debug(f"Failed to parse session file {sess_file}: {e}")

        return ingested_count

    async def ingest_tool_calls_csv(self) -> int:
        """Parse tool_calls_logger.csv and append tool spans to traces."""
        csv_path = self.base_dir / "tool_calls_logger.csv"
        if not csv_path.exists():
            return 0

        ingested_count = 0
        try:
            with open(csv_path, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for idx, row in enumerate(reader):
                    tool_name = row.get("tool_name", "unknown_tool")
                    args = row.get("arguments", "")
                    intention = row.get("intention", "")
                    ts_str = row.get("timestamp", "")
                    
                    t_val = 0.0
                    try:
                        from datetime import datetime
                        dt = datetime.fromisoformat(ts_str)
                        t_val = dt.timestamp()
                    except Exception:
                        import time
                        t_val = time.time()

                    trace_id = f"csv_trace_{t_val}"
                    span = Span(
                        span_id=f"csv_span_{idx}",
                        trace_id=trace_id,
                        name=tool_name,
                        kind=SpanKind.TOOL,
                        status=SpanStatus.DONE,
                        start_time=t_val,
                        end_time=t_val + 0.05,
                        input_payload=args,
                        metadata={"intention": intention},
                    )
                    
                    existing_trace = await self.trace_db.get_trace(trace_id)
                    if not existing_trace:
                        existing_trace = Trace(
                            trace_id=trace_id,
                            session_id="csv_logger_session",
                            task_input=f"Tool call: {tool_name} ({intention})",
                            source="csv_logger_import",
                            status=SpanStatus.DONE,
                            start_time=t_val,
                            end_time=t_val + 0.05,
                        )
                    existing_trace.spans.append(span)
                    await self.trace_db.save_trace(existing_trace)
                    await self.trace_db.save_span(span)
                    ingested_count += 1
        except Exception as e:
            logger.warning(f"Error parsing tool_calls_logger.csv: {e}")

        return ingested_count
