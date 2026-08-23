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

_SEARCH_DIRS = [
    Path.home() / ".workerxy",
    Path.home() / ".net-deepagent",
    Path.home() / ".net_deepagent",
    Path.home() / ".net-deepagent" / "traces",
    Path.home() / ".net-deepagent" / "db" / "monitorability",
    Path.home() / ".net_deepagent" / "sessions",
    Path.home() / ".workerxy_monitor",
    Path.cwd(),
]


class HistoricalDataIngestor:
    """Ingests historical real task execution traces from WorkerXY local data stores into workerxy_traces.db."""

    def __init__(self, trace_db: TraceDB, base_dir: Optional[Path] = None) -> None:
        self.trace_db = trace_db
        if base_dir:
            self.base_dirs = [Path(base_dir)]
        else:
            self.base_dirs = _SEARCH_DIRS

    def _find_file(self, relative_path: str) -> Optional[Path]:
        for d in self.base_dirs:
            p = d / relative_path
            if p.exists():
                return p
        return None

    def _find_glob(self, pattern: str) -> List[Path]:
        matches = []
        for d in self.base_dirs:
            if d.exists():
                matches.extend(d.glob(pattern))
        return matches

    async def ingest_all(self) -> Dict[str, int]:
        """Run all data extractors and return counts of ingested records."""
        await self.trace_db.initialize()
        results = {
            "workerxy_traces": await self.ingest_workerxy_traces_db(),
            "accuracy_tasks": await self.ingest_accuracy_db(),
            "efficiency_events": await self.ingest_efficiency_db(),
            "router_decisions": await self.ingest_router_db(),
            "session_files": await self.ingest_session_files(),
            "tool_csv_rows": await self.ingest_tool_calls_csv(),
        }
        logger.info(f"Ingestion complete: {results}")
        return results

    async def ingest_workerxy_traces_db(self) -> int:
        """Extract traces and spans directly from external workerxy_traces.db instances."""
        db_files = self._find_glob("db/workerxy_traces.db") + self._find_glob("**/workerxy_traces.db")
        target_path = self.trace_db.db_path.resolve() if hasattr(self.trace_db.db_path, "resolve") else Path(self.trace_db.db_path)
        external_files = [f for f in set(db_files) if f.exists() and f.resolve() != target_path]

        if not external_files:
            return 0

        ingested_count = 0
        for ext_file in external_files:
            try:
                async with aiosqlite.connect(ext_file) as conn:
                    conn.row_factory = aiosqlite.Row
                    async with conn.execute("SELECT * FROM traces") as cursor:
                        t_rows = await cursor.fetchall()
                        for t_row in t_rows:
                            td = dict(t_row)
                            trace_id = td["trace_id"]
                            status_val = td.get("status", "done")
                            status = SpanStatus(status_val) if status_val in SpanStatus._value2member_map_ else SpanStatus.DONE

                            trace = Trace(
                                trace_id=trace_id,
                                session_id=td.get("session_id") or trace_id,
                                task_input=td.get("task_input") or "",
                                task_output=td.get("task_output"),
                                source=td.get("source") or "workerxy_traces",
                                status=status,
                                start_time=td.get("start_time", 0.0),
                                end_time=td.get("end_time"),
                                duration_seconds=td.get("duration_seconds"),
                                total_spans=td.get("total_spans", 0),
                                total_tokens=td.get("total_tokens", 0),
                                total_cost_usd=td.get("total_cost_usd", 0.0),
                                error_count=td.get("error_count", 0),
                            )
                            await self.trace_db.save_trace(trace)
                            ingested_count += 1

                    async with conn.execute("SELECT * FROM spans") as cursor:
                        s_rows = await cursor.fetchall()
                        for s_row in s_rows:
                            sd = dict(s_row)
                            raw_kind = sd.get("kind", "agent")
                            kind = SpanKind(raw_kind) if raw_kind in SpanKind._value2member_map_ else SpanKind.AGENT

                            raw_status = sd.get("status", "done")
                            status = SpanStatus(raw_status) if raw_status in SpanStatus._value2member_map_ else SpanStatus.DONE

                            meta_json = sd.get("metadata_json")
                            metadata = {}
                            if meta_json:
                                try:
                                    metadata = json.loads(meta_json) if isinstance(meta_json, str) else meta_json
                                except Exception:
                                    metadata = {}

                            inp = sd.get("input_payload")
                            if inp and isinstance(inp, str):
                                try:
                                    inp = json.loads(inp)
                                except Exception:
                                    pass

                            out = sd.get("output_payload")
                            if out and isinstance(out, str):
                                try:
                                    out = json.loads(out)
                                except Exception:
                                    pass

                            span = Span(
                                span_id=sd["span_id"],
                                trace_id=sd["trace_id"],
                                parent_span_id=sd.get("parent_span_id"),
                                name=sd.get("name") or sd["span_id"],
                                kind=kind,
                                agent_name=sd.get("agent_name"),
                                model=sd.get("model"),
                                status=status,
                                start_time=sd.get("start_time", 0.0),
                                end_time=sd.get("end_time"),
                                duration_seconds=sd.get("duration_seconds"),
                                prompt_tokens=sd.get("prompt_tokens", 0),
                                completion_tokens=sd.get("completion_tokens", 0),
                                total_tokens=sd.get("total_tokens", 0),
                                cost_usd=sd.get("cost_usd", 0.0),
                                input_payload=inp,
                                output_payload=out,
                                error_message=sd.get("error_message"),
                                metadata=metadata,
                            )
                            await self.trace_db.save_span(span)

                    # Ingest session_token_usage table if available
                    try:
                        async with conn.execute("SELECT * FROM session_token_usage") as cursor:
                            stu_rows = await cursor.fetchall()
                            for stu in stu_rows:
                                s_dict = dict(stu)
                                await self.trace_db.record_session_tokens(
                                    session_id=s_dict["session_id"],
                                    model=s_dict["model"],
                                    agent_name=s_dict.get("agent_name", "main_agent"),
                                    prompt_tokens=s_dict.get("prompt_tokens", 0),
                                    completion_tokens=s_dict.get("completion_tokens", 0),
                                    cost_usd=s_dict.get("cost_usd", 0.0),
                                    timestamp=s_dict.get("last_updated"),
                                )
                    except Exception:
                        pass
            except Exception as e:
                logger.warning(f"Error reading external trace DB {ext_file}: {e}")

        return ingested_count


    async def ingest_accuracy_db(self) -> int:
        """Extract real task records and human/auto reviews from accuracy_reviews.db."""
        db_path = self._find_file("db/monitorability/accuracy_reviews.db")
        if not db_path:
            return 0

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
                            tools_list = json.loads(raw_tools) if isinstance(raw_tools, str) else raw_tools
                            if isinstance(tools_list, list):
                                for idx, tool_item in enumerate(tools_list):
                                    t_name = "tool"
                                    t_inp = None
                                    t_out = None

                                    if isinstance(tool_item, dict):
                                        t_name = tool_item.get("name") or tool_item.get("tool") or tool_item.get("tool_name") or "tool"
                                        t_inp = tool_item.get("args") or tool_item.get("input") or tool_item.get("arguments")
                                        t_out = tool_item.get("output") or tool_item.get("result") or tool_item.get("response")
                                    elif isinstance(tool_item, str):
                                        if tool_item.strip().startswith("{") and tool_item.strip().endswith("}"):
                                            try:
                                                parsed_t = json.loads(tool_item)
                                                if isinstance(parsed_t, dict):
                                                    t_name = parsed_t.get("name") or parsed_t.get("tool") or "tool"
                                                    t_inp = parsed_t.get("args") or parsed_t.get("input")
                                                    t_out = parsed_t.get("output") or parsed_t.get("result")
                                            except Exception:
                                                t_name = tool_item
                                        else:
                                            t_name = tool_item

                                    t_span = Span(
                                        span_id=f"tool_{task_id}_{idx}",
                                        trace_id=task_id,
                                        parent_span_id=span.span_id,
                                        name=str(t_name),
                                        kind=SpanKind.TOOL,
                                        status=SpanStatus.DONE,
                                        start_time=start_time + (idx * 0.1),
                                        end_time=start_time + (idx * 0.1) + 0.1,
                                        input_payload=t_inp,
                                        output_payload=t_out,
                                    )
                                    trace.spans.append(t_span)
                        except Exception:
                            pass

                    existing_trace = await self.trace_db.get_trace(task_id)
                    if existing_trace:
                        trace.total_tokens = existing_trace.total_tokens
                        trace.total_cost_usd = existing_trace.total_cost_usd
                        if existing_trace.spans and not trace.spans:
                            trace.spans = existing_trace.spans
                    else:
                        # Link session tokens if available for this session
                        session_summary = await self.trace_db.get_session_token_summary(session_id)
                        if session_summary and session_summary.get("total_tokens", 0) > 0:
                            trace.total_tokens = session_summary["total_tokens"]
                            trace.total_cost_usd = session_summary["estimated_cost_usd"]
                            if trace.spans:
                                trace.spans[0].prompt_tokens = session_summary["prompt_tokens"]
                                trace.spans[0].completion_tokens = session_summary["completion_tokens"]
                                trace.spans[0].total_tokens = session_summary["total_tokens"]
                                trace.spans[0].cost_usd = session_summary["estimated_cost_usd"]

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
        db_path = self._find_file("db/monitorability/efficiency.db")
        if not db_path:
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
                            # Link session tokens if available
                            session_summary = await self.trace_db.get_session_token_summary(existing_trace.session_id)
                            if session_summary and session_summary.get("total_tokens", 0) > 0:
                                existing_trace.total_tokens = session_summary["total_tokens"]
                                existing_trace.total_cost_usd = session_summary["estimated_cost_usd"]
                        else:
                            existing_trace.duration_seconds = e_dict.get("duration_seconds", existing_trace.duration_seconds)
                        await self.trace_db.save_trace(existing_trace)
                        ingested_count += 1
            except Exception as e:
                logger.warning(f"Error ingesting efficiency_db: {e}")

        return ingested_count

    async def ingest_router_db(self) -> int:
        """Extract routing decisions from router_history.db."""
        db_path = self._find_file("router_history.db")
        if not db_path:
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
        """Parse saved session JSON and metadata.json files and create trace objects with token/cost breakdowns."""
        session_files = self._find_glob("sessions/**/*.json") + self._find_glob(".sessions/**/*.json") + self._find_glob(".net_deepagent/sessions/**/*.json")
        if not session_files:
            return 0

        ingested_count = 0
        for sess_file in session_files:
            if sess_file.name == "metadata.json":
                try:
                    with open(sess_file, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                    if isinstance(meta, dict) and "session_id" in meta:
                        session_id = meta["session_id"]
                        token_usage = meta.get("token_usage", {})
                        if isinstance(token_usage, dict):
                            tot_tokens = token_usage.get("total_tokens", 0)
                            cost_usd = token_usage.get("estimated_cost_usd", 0.0)
                            by_agent = token_usage.get("by_agent", {})
                            if isinstance(by_agent, dict):
                                for agent_name, agent_data in by_agent.items():
                                    if isinstance(agent_data, dict):
                                        await self.trace_db.record_session_tokens(
                                            session_id=session_id,
                                            model=agent_data.get("model", "unknown-model"),
                                            agent_name=agent_name,
                                            prompt_tokens=agent_data.get("prompt_tokens", 0),
                                            completion_tokens=agent_data.get("completion_tokens", 0),
                                            cost_usd=agent_data.get("cost_usd", 0.0),
                                        )
                            trace_id = f"sess_{session_id}"
                            existing = await self.trace_db.get_trace(trace_id)
                            if existing:
                                existing.total_tokens = tot_tokens
                                existing.total_cost_usd = cost_usd
                                await self.trace_db.save_trace(existing)
                except Exception as e:
                    logger.debug(f"Failed to parse metadata file {sess_file}: {e}")
                continue

            try:
                with open(sess_file, "r", encoding="utf-8") as f:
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
                trace_id = f"sess_{session_id}"
                
                # Check for metadata.json in same dir
                meta_path = sess_file.parent / "metadata.json"
                tot_tokens = 0
                tot_cost = 0.0
                if meta_path.exists():
                    try:
                        with open(meta_path, "r", encoding="utf-8") as mf:
                            mdata = json.load(mf)
                            t_use = mdata.get("token_usage", {})
                            if isinstance(t_use, dict):
                                tot_tokens = t_use.get("total_tokens", 0)
                                tot_cost = t_use.get("estimated_cost_usd", 0.0)
                    except Exception:
                        pass

                trace = Trace(
                    trace_id=trace_id,
                    session_id=session_id,
                    task_input=first_input or f"Session {session_id}",
                    task_output=last_output,
                    source="session_file_import",
                    status=SpanStatus.DONE,
                    start_time=stat.st_ctime,
                    end_time=stat.st_mtime,
                    duration_seconds=max(0.0, stat.st_mtime - stat.st_ctime),
                    total_tokens=tot_tokens,
                    total_cost_usd=tot_cost,
                )
                await self.trace_db.save_trace(trace)
                ingested_count += 1
            except Exception as e:
                logger.debug(f"Failed to parse session file {sess_file}: {e}")

        return ingested_count

    async def ingest_tool_calls_csv(self) -> int:
        """Parse tool_calls_logger.csv and append tool spans to traces."""
        csv_path = self._find_file("tool_calls_logger.csv")
        if not csv_path:
            return 0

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
