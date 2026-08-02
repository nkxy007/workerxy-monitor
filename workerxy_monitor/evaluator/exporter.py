"""
WorkerXY Monitor — JSONL Dataset Exporter
Exports recorded real task execution traces into JSONL format for LLM fine-tuning,
RAG benchmarking, or dataset analysis.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from workerxy_monitor.db.database import TraceDB, get_trace_db
from workerxy_monitor.models.schema import Trace

logger = logging.getLogger("workerxy_monitor.exporter")


class JSONLExporter:
    """Exports execution traces into formatted JSONL dataset files."""

    def __init__(self, trace_db: Optional[TraceDB] = None) -> None:
        self.db = trace_db or get_trace_db()

    async def export_traces(
        self,
        output_path: Path | str,
        limit: int = 100,
        source_filter: Optional[str] = None,
    ) -> int:
        """Fetch traces from TraceDB and format into a .jsonl file."""
        await self.db.initialize()
        out_file = Path(output_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)

        traces = await self.db.list_traces(limit=limit)
        if source_filter:
            traces = [t for t in traces if source_filter.lower() in t.source.lower()]

        count = 0
        with open(out_file, "w", encoding="utf-8") as f:
            for summary_t in traces:
                full_trace = await self.db.get_trace(summary_t.trace_id)
                if not full_trace:
                    continue

                record = self._format_trace_record(full_trace)
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                count += 1

        logger.info(f"Exported {count} traces to {out_file}")
        return count

    @staticmethod
    def _format_trace_record(trace: Trace) -> Dict[str, Any]:
        """Convert a Trace instance into standard messages + evaluations JSON schema."""
        messages: List[Dict[str, Any]] = [
            {"role": "user", "content": trace.task_input or ""}
        ]

        # Extract span steps as intermediate tool/assistant messages
        sorted_spans = sorted(trace.spans, key=lambda s: s.start_time)
        for span in sorted_spans:
            kind_str = span.kind.value if hasattr(span.kind, "value") else str(span.kind)

            if kind_str == "tool":
                messages.append({
                    "role": "tool",
                    "name": span.name,
                    "arguments": span.input_payload,
                    "content": span.output_payload or span.error_message or "",
                })
            else:
                if span.output_payload:
                    messages.append({
                        "role": "assistant",
                        "name": span.agent_name or span.name,
                        "model": span.model,
                        "content": span.output_payload,
                    })

        if trace.task_output and not any(m.get("content") == trace.task_output for m in messages):
            messages.append({"role": "assistant", "content": trace.task_output})

        eval_summary = {ev.metric_name: ev.score for ev in trace.evaluations}

        return {
            "trace_id": trace.trace_id,
            "session_id": trace.session_id,
            "source": trace.source,
            "status": trace.status.value if hasattr(trace.status, "value") else str(trace.status),
            "start_time": trace.start_time,
            "duration_seconds": trace.duration_seconds,
            "total_tokens": trace.total_tokens,
            "total_cost_usd": trace.total_cost_usd,
            "messages": messages,
            "evaluations": eval_summary,
        }
