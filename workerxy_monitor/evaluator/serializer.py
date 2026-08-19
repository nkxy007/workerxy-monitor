"""
WorkerXY Monitor — Trace Transcript Serializer
Flattens complex nested trace graph trees into a clean, linear, human-readable
conversation page (Human: / AI: / Tool: / SubAgent:) for LLM Judge evaluation.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
from workerxy_monitor.models.schema import Trace, Span, SpanKind


class TraceTranscriptSerializer:
    """Serializes execution traces into flat, readable dialogue transcripts."""

    @staticmethod
    def serialize(trace: Trace) -> str:
        lines: List[str] = []
        lines.append("==================================================")
        lines.append(f"TRACE ID: {trace.trace_id}")
        lines.append(f"SESSION ID: {trace.session_id}")
        lines.append(f"SOURCE: {trace.source}")
        lines.append("==================================================\n")

        lines.append(f"Human: {trace.task_input or '(No prompt content)'}\n")

        # Group and order spans chronologically
        spans = sorted(trace.spans, key=lambda s: s.start_time)
        
        # Build hierarchy tree map
        span_map = {s.span_id: s for s in spans}
        children_map: Dict[str, List[Span]] = {}
        root_spans: List[Span] = []

        for span in spans:
            if span.parent_span_id and span.parent_span_id in span_map:
                children_map.setdefault(span.parent_span_id, []).append(span)
            else:
                root_spans.append(span)

        def _format_payload(payload: Any) -> str:
            if payload is None:
                return "-"
            if isinstance(payload, (dict, list)):
                return json.dumps(payload, indent=2)
            if isinstance(payload, str):
                s = payload.strip()
                if (s.startswith("{") and s.endswith("}")) or (s.startswith("[") and s.endswith("]")):
                    try:
                        parsed = json.loads(s)
                        return json.dumps(parsed, indent=2)
                    except Exception:
                        pass
                if "content=" in s:
                    import re
                    m = re.search(r"content=(?:'|\")(.*?)(?:'|\")", s, re.DOTALL)
                    if m:
                        try:
                            return m.group(1).encode().decode("unicode_escape", errors="ignore")
                        except Exception:
                            return m.group(1)
                return payload
            return str(payload)

        def _render_span(span: Span, depth: int = 0) -> None:
            indent = "  " * depth
            kind = span.kind.value if hasattr(span.kind, "value") else str(span.kind)

            if kind == "tool":
                lines.append(f"{indent}Tool [{span.name}]:")
                lines.append(f"{indent}  Input: {_format_payload(span.input_payload)}")
                if span.output_payload:
                    lines.append(f"{indent}  Output: {_format_payload(span.output_payload)}")
                if span.error_message:
                    lines.append(f"{indent}  Error: {span.error_message}")
                lines.append("")
            elif kind in ("agent", "chain", "llm"):
                name_tag = span.agent_name or span.name
                model_tag = f" ({span.model})" if span.model else ""
                
                if depth > 0:
                    lines.append(f"{indent}SubAgent [{name_tag}]{model_tag}:")
                else:
                    lines.append(f"{indent}AI [{name_tag}]{model_tag}:")

                if span.input_payload and span.input_payload != trace.task_input:
                    lines.append(f"{indent}  Input: {_format_payload(span.input_payload)}")
                if span.output_payload:
                    lines.append(f"{indent}  Thought/Response: {_format_payload(span.output_payload)}")
                if span.error_message:
                    lines.append(f"{indent}  Error: {span.error_message}")
                lines.append("")

            # Render child spans recursively
            children = children_map.get(span.span_id, [])
            for child in children:
                _render_span(child, depth + 1)

        for root in root_spans:
            _render_span(root, depth=0)

        if trace.task_output:
            lines.append("--------------------------------------------------")
            lines.append(f"AI (Final Answer): {trace.task_output}")
            lines.append("--------------------------------------------------")

        return "\n".join(lines)
