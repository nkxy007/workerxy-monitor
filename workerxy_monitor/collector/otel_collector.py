"""
WorkerXY Monitor — Generic Telemetry Event Collector
Ingests generic OpenTelemetry / EventBus trace dictionaries for non-LangChain harnesses.
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Dict, Optional

from workerxy_monitor.db.database import TraceDB, get_trace_db
from workerxy_monitor.models.schema import Trace, Span, SpanKind, SpanStatus

logger = logging.getLogger("workerxy_monitor.otel")


class OTELCollector:
    """Ingests raw telemetry payloads from network/infrastructure agent harnesses."""

    def __init__(self, trace_db: Optional[TraceDB] = None) -> None:
        self.db = trace_db or get_trace_db()

    async def ingest_event(self, event: Dict[str, Any]) -> Span:
        """Ingest a single telemetry span dict into workerxy_traces.db."""
        trace_id = event.get("trace_id") or str(uuid.uuid4())
        span_id = event.get("span_id") or str(uuid.uuid4())
        session_id = event.get("session_id") or trace_id

        # Fetch or initialize root Trace
        trace = await self.db.get_trace(trace_id)
        if not trace:
            trace = Trace(
                trace_id=trace_id,
                session_id=session_id,
                task_input=event.get("task_input") or event.get("name") or "Harness Event",
                source=event.get("source") or "otel_collector",
                status=SpanStatus.RUNNING,
                start_time=event.get("start_time") or time.time(),
            )
            await self.db.save_trace(trace)

        status_str = event.get("status", "done").lower()
        status = SpanStatus.ERROR if status_str in ("error", "failed") else SpanStatus.DONE

        span = Span(
            span_id=span_id,
            trace_id=trace_id,
            parent_span_id=event.get("parent_span_id"),
            name=event.get("name") or "harness_span",
            kind=SpanKind(event.get("kind", "agent")),
            agent_name=event.get("agent_name"),
            model=event.get("model"),
            status=status,
            start_time=event.get("start_time") or time.time(),
            end_time=event.get("end_time") or time.time(),
            prompt_tokens=event.get("prompt_tokens", 0),
            completion_tokens=event.get("completion_tokens", 0),
            total_tokens=event.get("total_tokens", 0),
            cost_usd=event.get("cost_usd", 0.0),
            input_payload=event.get("input_payload"),
            output_payload=event.get("output_payload"),
            error_message=event.get("error_message"),
            metadata=event.get("metadata") or {},
        )
        span.duration_seconds = max(0.0, span.end_time - span.start_time)
        
        await self.db.save_span(span)
        logger.debug(f"[OTELCollector] Ingested span {span_id} for trace {trace_id}")
        return span
