"""
WorkerXY Monitor — Real-time Execution Callback Handler (`WorkerXYTracer`)
Intercepts LangChain / LangGraph & custom python harness events during agent execution
and writes spans & traces to `workerxy_traces.db`.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Dict, List, Optional
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from workerxy_monitor.db.database import TraceDB, get_trace_db
from workerxy_monitor.models.schema import Trace, Span, SpanKind, SpanStatus

logger = logging.getLogger("workerxy_monitor.tracer")


class WorkerXYTracer(BaseCallbackHandler):
    """
    LangChain & LangGraph callback handler that streams real task execution spans
    (Agents, Subagents, MCP Tools, LLM calls) into workerxy_traces.db.
    """

    def __init__(
        self,
        session_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        trace_db: Optional[TraceDB] = None,
    ) -> None:
        super().__init__()
        self.session_id = session_id or str(uuid.uuid4())
        self.trace_id = trace_id or str(uuid.uuid4())
        self.db = trace_db or get_trace_db()
        self._active_spans: Dict[str, Span] = {}
        self._root_trace: Optional[Trace] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def _get_loop(self) -> asyncio.AbstractEventLoop:
        try:
            return asyncio.get_running_loop()
        except RuntimeError:
            if self._loop is None or self._loop.is_closed():
                self._loop = asyncio.new_event_loop()
            return self._loop

    def _sync_write(self, coro) -> None:
        """Helper to run async DB write safely from sync callbacks."""
        try:
            loop = self._get_loop()
            if loop.is_running():
                loop.create_task(coro)
            else:
                loop.run_until_complete(coro)
        except Exception as e:
            logger.warning(f"[WorkerXYTracer] Write error: {e}")

    # ── Chain / Agent Callbacks ───────────────────────────────────────────────

    def on_chain_start(
        self,
        serialized: Dict[str, Any],
        inputs: Dict[str, Any],
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        name = (metadata or {}).get("langgraph_node") or serialized.get("name") or "AgentChain"
        run_str = str(run_id)
        parent_str = str(parent_run_id) if parent_run_id else None

        # Initialize root trace on first chain start
        if self._root_trace is None:
            input_text = str(inputs.get("messages") or inputs.get("input") or inputs)
            self._root_trace = Trace(
                trace_id=self.trace_id,
                session_id=self.session_id,
                task_input=input_text[:2000],
                source="workerxy_tracer",
                status=SpanStatus.RUNNING,
            )
            self._sync_write(self.db.save_trace(self._root_trace))

        span = Span(
            span_id=run_str,
            trace_id=self.trace_id,
            parent_span_id=parent_str,
            name=name,
            kind=SpanKind.AGENT if "subagent" in name.lower() or parent_str is None else SpanKind.CHAIN,
            agent_name=name,
            status=SpanStatus.RUNNING,
            start_time=time.time(),
            input_payload=inputs,
            metadata=metadata or {},
        )
        self._active_spans[run_str] = span
        self._sync_write(self.db.save_span(span))

    def on_chain_end(
        self,
        outputs: Dict[str, Any],
        *,
        run_id: uuid.UUID,
        **kwargs: Any,
    ) -> None:
        run_str = str(run_id)
        span = self._active_spans.get(run_str)
        if span:
            span.finish(status=SpanStatus.DONE, output_payload=outputs)
            self._sync_write(self.db.save_span(span))
            
            # If root span ended, update root trace status
            if self._root_trace and span.parent_span_id is None:
                self._root_trace.status = SpanStatus.DONE
                self._root_trace.end_time = time.time()
                self._root_trace.task_output = str(outputs)[:4000]
                self._sync_write(self.db.save_trace(self._root_trace))

    def on_chain_error(
        self,
        error: BaseException,
        *,
        run_id: uuid.UUID,
        **kwargs: Any,
    ) -> None:
        run_str = str(run_id)
        span = self._active_spans.get(run_str)
        if span:
            span.finish(status=SpanStatus.ERROR, error_message=str(error))
            self._sync_write(self.db.save_span(span))
            
            if self._root_trace and span.parent_span_id is None:
                self._root_trace.status = SpanStatus.ERROR
                self._root_trace.end_time = time.time()
                self._root_trace.task_output = f"Error: {error}"
                self._sync_write(self.db.save_trace(self._root_trace))

    # ── LLM Callbacks ─────────────────────────────────────────────────────────

    def on_llm_start(
        self,
        serialized: Dict[str, Any],
        prompts: List[str],
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        metadata: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        run_str = str(run_id)
        parent_str = str(parent_run_id) if parent_run_id else None
        model_name = (serialized.get("kwargs") or {}).get("model_name") or serialized.get("name") or "llm"

        span = Span(
            span_id=run_str,
            trace_id=self.trace_id,
            parent_span_id=parent_str,
            name=f"LLM Call ({model_name})",
            kind=SpanKind.LLM,
            model=model_name,
            status=SpanStatus.RUNNING,
            start_time=time.time(),
            input_payload=prompts,
            metadata=metadata or {},
        )
        self._active_spans[run_str] = span
        self._sync_write(self.db.save_span(span))

    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: uuid.UUID,
        **kwargs: Any,
    ) -> None:
        run_str = str(run_id)
        span = self._active_spans.get(run_str)
        if span:
            # Extract token usage if present
            if response.llm_output and "token_usage" in response.llm_output:
                tu = response.llm_output["token_usage"]
                span.prompt_tokens = tu.get("prompt_tokens", 0)
                span.completion_tokens = tu.get("completion_tokens", 0)
                span.total_tokens = tu.get("total_tokens", span.prompt_tokens + span.completion_tokens)

            gen_text = ""
            if response.generations and len(response.generations) > 0:
                gen_text = "\n".join([g.text for g in response.generations[0] if hasattr(g, "text")])

            span.finish(status=SpanStatus.DONE, output_payload=gen_text)
            self._sync_write(self.db.save_span(span))

    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: uuid.UUID,
        **kwargs: Any,
    ) -> None:
        run_str = str(run_id)
        span = self._active_spans.get(run_str)
        if span:
            span.finish(status=SpanStatus.ERROR, error_message=str(error))
            self._sync_write(self.db.save_span(span))

    # ── Tool Callbacks ────────────────────────────────────────────────────────

    def on_tool_start(
        self,
        serialized: Dict[str, Any],
        input_str: str,
        *,
        run_id: uuid.UUID,
        parent_run_id: Optional[uuid.UUID] = None,
        metadata: Optional[Dict[str, Any]] = None,
        inputs: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        tool_name = serialized.get("name") or "tool"
        run_str = str(run_id)
        parent_str = str(parent_run_id) if parent_run_id else None

        span = Span(
            span_id=run_str,
            trace_id=self.trace_id,
            parent_span_id=parent_str,
            name=tool_name,
            kind=SpanKind.TOOL,
            status=SpanStatus.RUNNING,
            start_time=time.time(),
            input_payload=inputs or input_str,
            metadata=metadata or {},
        )
        self._active_spans[run_str] = span
        self._sync_write(self.db.save_span(span))

    def on_tool_end(
        self,
        output: Any,
        *,
        run_id: uuid.UUID,
        **kwargs: Any,
    ) -> None:
        run_str = str(run_id)
        span = self._active_spans.get(run_str)
        if span:
            span.finish(status=SpanStatus.DONE, output_payload=str(output))
            self._sync_write(self.db.save_span(span))

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: uuid.UUID,
        **kwargs: Any,
    ) -> None:
        run_str = str(run_id)
        span = self._active_spans.get(run_str)
        if span:
            span.finish(status=SpanStatus.ERROR, error_message=str(error))
            self._sync_write(self.db.save_span(span))
