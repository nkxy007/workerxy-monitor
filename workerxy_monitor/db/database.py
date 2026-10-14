"""
WorkerXY Monitor — Trace Database Store (`workerxy_traces.db`)
Async SQLite wrapper managing persistent traces, spans, and evaluation scores.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional
import aiosqlite

from workerxy_monitor.models.schema import Trace, Span, EvaluationScore, SpanKind, SpanStatus

logger = logging.getLogger("workerxy_monitor.db")

_DEFAULT_MONITOR_DB = Path.home() / ".workerxy_monitor" / "db" / "workerxy_traces.db"
_DEFAULT_WORKERXY_DB = Path.home() / ".workerxy" / "db" / "workerxy_traces.db"
_DEFAULT_NET_DEEPAGENT_DB = Path.home() / ".net-deepagent" / "traces" / "workerxy_traces.db"


def _safe_json_loads(val: Optional[str], default: Any = None) -> Any:
    if val is None or val == "":
        return default
    if not isinstance(val, str):
        return val
    try:
        return json.loads(val)
    except (json.JSONDecodeError, TypeError, ValueError):
        return val


def _safe_json_loads_dict(val: Optional[str]) -> Dict[str, Any]:
    if not val:
        return {}
    if isinstance(val, dict):
        return val
    try:
        res = json.loads(val)
        if isinstance(res, dict):
            return res
        return {"raw": res}
    except (json.JSONDecodeError, TypeError, ValueError):
        return {"raw": val}


def resolve_default_db_path() -> Path:
    if _DEFAULT_NET_DEEPAGENT_DB.exists() and _DEFAULT_NET_DEEPAGENT_DB.stat().st_size > 0:
        return _DEFAULT_NET_DEEPAGENT_DB
    if _DEFAULT_MONITOR_DB.exists() and _DEFAULT_MONITOR_DB.stat().st_size > 0:
        return _DEFAULT_MONITOR_DB
    if _DEFAULT_WORKERXY_DB.exists() and _DEFAULT_WORKERXY_DB.stat().st_size > 0:
        return _DEFAULT_WORKERXY_DB
    return _DEFAULT_MONITOR_DB


class TraceDB:
    """Async SQLite interface for saving and querying agent execution traces."""

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self.db_path = Path(db_path) if db_path else resolve_default_db_path()


    async def initialize(self) -> None:
        """Create database directory and table schemas if not already created."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.executescript("""
                CREATE TABLE IF NOT EXISTS traces (
                    trace_id         TEXT PRIMARY KEY,
                    session_id       TEXT NOT NULL,
                    task_input       TEXT,
                    task_output      TEXT,
                    source           TEXT DEFAULT 'workerxy',
                    status           TEXT NOT NULL,
                    start_time       REAL NOT NULL,
                    end_time         REAL,
                    duration_seconds REAL,
                    total_spans      INTEGER DEFAULT 0,
                    total_tokens     INTEGER DEFAULT 0,
                    total_cost_usd   REAL DEFAULT 0.0,
                    error_count      INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS spans (
                    span_id           TEXT PRIMARY KEY,
                    trace_id          TEXT NOT NULL,
                    parent_span_id    TEXT,
                    name              TEXT NOT NULL,
                    kind              TEXT NOT NULL,
                    agent_name        TEXT,
                    model             TEXT,
                    status            TEXT NOT NULL,
                    start_time        REAL NOT NULL,
                    end_time          REAL,
                    duration_seconds  REAL,
                    prompt_tokens     INTEGER DEFAULT 0,
                    completion_tokens INTEGER DEFAULT 0,
                    total_tokens      INTEGER DEFAULT 0,
                    cost_usd          REAL DEFAULT 0.0,
                    input_payload     TEXT,
                    output_payload    TEXT,
                    error_message     TEXT,
                    metadata_json     TEXT,
                    FOREIGN KEY(trace_id) REFERENCES traces(trace_id)
                );

                CREATE TABLE IF NOT EXISTS evaluations (
                    score_id        TEXT PRIMARY KEY,
                    trace_id        TEXT NOT NULL,
                    span_id         TEXT,
                    metric_name     TEXT NOT NULL,
                    score           REAL NOT NULL,
                    evaluator_name  TEXT DEFAULT 'llm-judge',
                    evaluator_model TEXT,
                    rationale       TEXT,
                    timestamp       REAL NOT NULL,
                    metadata_json   TEXT,
                    FOREIGN KEY(trace_id) REFERENCES traces(trace_id)
                );

                CREATE TABLE IF NOT EXISTS session_token_usage (
                    session_id          TEXT NOT NULL,
                    model               TEXT NOT NULL,
                    agent_name          TEXT NOT NULL DEFAULT 'main_agent',
                    prompt_tokens       INTEGER DEFAULT 0,
                    completion_tokens   INTEGER DEFAULT 0,
                    total_tokens        INTEGER DEFAULT 0,
                    cost_usd            REAL DEFAULT 0.0,
                    calls_count         INTEGER DEFAULT 0,
                    last_updated        REAL NOT NULL,
                    PRIMARY KEY (session_id, model, agent_name)
                );
                CREATE INDEX IF NOT EXISTS idx_session_token_usage_session ON session_token_usage(session_id);
            """)
            await conn.commit()
        logger.debug(f"[TraceDB] Initialized at {self.db_path}")

    # ── Write Operations ──────────────────────────────────────────────────────

    async def save_trace(self, trace: Trace) -> None:
        """Upsert a Trace record."""
        trace.calculate_totals()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO traces
                    (trace_id, session_id, task_input, task_output, source, status,
                     start_time, end_time, duration_seconds, total_spans, total_tokens,
                     total_cost_usd, error_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trace_id) DO UPDATE SET
                    task_output=excluded.task_output,
                    status=excluded.status,
                    end_time=excluded.end_time,
                    duration_seconds=excluded.duration_seconds,
                    total_spans=excluded.total_spans,
                    total_tokens=excluded.total_tokens,
                    total_cost_usd=excluded.total_cost_usd,
                    error_count=excluded.error_count
                """,
                (
                    trace.trace_id,
                    trace.session_id,
                    trace.task_input,
                    trace.task_output,
                    trace.source,
                    trace.status.value,
                    trace.start_time,
                    trace.end_time,
                    trace.duration_seconds,
                    trace.total_spans,
                    trace.total_tokens,
                    trace.total_cost_usd,
                    trace.error_count,
                ),
            )
            await conn.commit()

    async def save_span(self, span: Span) -> None:
        """Upsert a Span record."""
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO spans
                    (span_id, trace_id, parent_span_id, name, kind, agent_name, model,
                     status, start_time, end_time, duration_seconds, prompt_tokens,
                     completion_tokens, total_tokens, cost_usd, input_payload,
                     output_payload, error_message, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(span_id) DO UPDATE SET
                    status=excluded.status,
                    end_time=excluded.end_time,
                    duration_seconds=excluded.duration_seconds,
                    prompt_tokens=excluded.prompt_tokens,
                    completion_tokens=excluded.completion_tokens,
                    total_tokens=excluded.total_tokens,
                    cost_usd=excluded.cost_usd,
                    output_payload=excluded.output_payload,
                    error_message=excluded.error_message,
                    metadata_json=excluded.metadata_json
                """,
                (
                    span.span_id,
                    span.trace_id,
                    span.parent_span_id,
                    span.name,
                    span.kind.value,
                    span.agent_name,
                    span.model,
                    span.status.value,
                    span.start_time,
                    span.end_time,
                    span.duration_seconds,
                    span.prompt_tokens,
                    span.completion_tokens,
                    span.total_tokens,
                    span.cost_usd,
                    json.dumps(span.input_payload, default=str) if span.input_payload is not None else None,
                    json.dumps(span.output_payload, default=str) if span.output_payload is not None else None,
                    span.error_message,
                    json.dumps(span.metadata, default=str) if span.metadata else None,
                ),
            )
            await conn.commit()

    async def save_evaluation(self, eval_score: EvaluationScore) -> None:
        """Insert an EvaluationScore record."""
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO evaluations
                    (score_id, trace_id, span_id, metric_name, score, evaluator_name,
                     evaluator_model, rationale, timestamp, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(score_id) DO UPDATE SET
                    score=excluded.score,
                    rationale=excluded.rationale,
                    metadata_json=excluded.metadata_json
                """,
                (
                    eval_score.score_id,
                    eval_score.trace_id,
                    eval_score.span_id,
                    eval_score.metric_name,
                    eval_score.score,
                    eval_score.evaluator_name,
                    eval_score.evaluator_model,
                    eval_score.rationale,
                    eval_score.timestamp,
                    json.dumps(eval_score.metadata, default=str) if eval_score.metadata else None,
                ),
            )
            await conn.commit()

    # ── Read Operations ───────────────────────────────────────────────────────

    async def get_trace(self, trace_id: str) -> Optional[Trace]:
        """Fetch a full Trace by trace_id including all spans and evaluation scores."""
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM traces WHERE trace_id = ?", (trace_id,)) as cursor:
                row = await cursor.fetchone()
                if not row:
                    return None

                trace_data = dict(row)
                trace = Trace(
                    trace_id=trace_data["trace_id"],
                    session_id=trace_data["session_id"],
                    task_input=trace_data["task_input"] or "",
                    task_output=trace_data["task_output"],
                    source=trace_data["source"],
                    status=SpanStatus(trace_data["status"]),
                    start_time=trace_data["start_time"],
                    end_time=trace_data["end_time"],
                    duration_seconds=trace_data["duration_seconds"],
                    total_spans=trace_data["total_spans"],
                    total_tokens=trace_data["total_tokens"],
                    total_cost_usd=trace_data["total_cost_usd"],
                    error_count=trace_data["error_count"],
                )

            # Fetch Spans
            async with conn.execute("SELECT * FROM spans WHERE trace_id = ? ORDER BY start_time ASC", (trace_id,)) as cursor:
                span_rows = await cursor.fetchall()
                for s_row in span_rows:
                    s_dict = dict(s_row)
                    span = Span(
                        span_id=s_dict["span_id"],
                        trace_id=s_dict["trace_id"],
                        parent_span_id=s_dict["parent_span_id"],
                        name=s_dict["name"],
                        kind=SpanKind(s_dict["kind"]) if s_dict["kind"] in SpanKind._value2member_map_ else SpanKind.AGENT,
                        agent_name=s_dict["agent_name"],
                        model=s_dict["model"],
                        status=SpanStatus(s_dict["status"]),
                        start_time=s_dict["start_time"],
                        end_time=s_dict["end_time"],
                        duration_seconds=s_dict["duration_seconds"],
                        prompt_tokens=s_dict["prompt_tokens"],
                        completion_tokens=s_dict["completion_tokens"],
                        total_tokens=s_dict["total_tokens"],
                        cost_usd=s_dict["cost_usd"],
                        input_payload=_safe_json_loads(s_dict["input_payload"]),
                        output_payload=_safe_json_loads(s_dict["output_payload"]),
                        error_message=s_dict["error_message"],
                        metadata=_safe_json_loads_dict(s_dict["metadata_json"]),
                    )
                    trace.spans.append(span)

            # Fetch Evaluations
            async with conn.execute("SELECT * FROM evaluations WHERE trace_id = ?", (trace_id,)) as cursor:
                eval_rows = await cursor.fetchall()
                for e_row in eval_rows:
                    e_dict = dict(e_row)
                    score = EvaluationScore(
                        score_id=e_dict["score_id"],
                        trace_id=e_dict["trace_id"],
                        span_id=e_dict["span_id"],
                        metric_name=e_dict["metric_name"],
                        score=e_dict["score"],
                        evaluator_name=e_dict["evaluator_name"],
                        evaluator_model=e_dict["evaluator_model"],
                        rationale=e_dict["rationale"] or "",
                        timestamp=e_dict["timestamp"],
                        metadata=_safe_json_loads_dict(e_dict["metadata_json"]),
                    )
                    trace.evaluations.append(score)

            trace.calculate_totals()

            # Build subagent and model token breakdown from spans
            by_agent: Dict[str, Dict[str, Any]] = {}
            by_model: Dict[str, Dict[str, Any]] = {}
            for s in trace.spans:
                ag = s.agent_name or s.name or "main_agent"
                m = s.model or "unknown"
                if s.total_tokens > 0 or s.cost_usd > 0:
                    if ag not in by_agent:
                        by_agent[ag] = {
                            "agent_name": ag,
                            "model": m,
                            "prompt_tokens": 0,
                            "completion_tokens": 0,
                            "total_tokens": 0,
                            "cost_usd": 0.0,
                            "calls_count": 0,
                        }
                    by_agent[ag]["prompt_tokens"] += s.prompt_tokens
                    by_agent[ag]["completion_tokens"] += s.completion_tokens
                    by_agent[ag]["total_tokens"] += s.total_tokens
                    by_agent[ag]["cost_usd"] = round(by_agent[ag]["cost_usd"] + s.cost_usd, 6)
                    by_agent[ag]["calls_count"] += 1
                    if m != "unknown":
                        by_agent[ag]["model"] = m

                    if m not in by_model:
                        by_model[m] = {
                            "model": m,
                            "prompt_tokens": 0,
                            "completion_tokens": 0,
                            "total_tokens": 0,
                            "cost_usd": 0.0,
                            "calls_count": 0,
                        }
                    by_model[m]["prompt_tokens"] += s.prompt_tokens
                    by_model[m]["completion_tokens"] += s.completion_tokens
                    by_model[m]["total_tokens"] += s.total_tokens
                    by_model[m]["cost_usd"] = round(by_model[m]["cost_usd"] + s.cost_usd, 6)
                    by_model[m]["calls_count"] += 1

            # Augment from session_token_usage if spans didn't have full breakdown
            if not by_agent and trace.session_id:
                sess_summary = await self.get_session_token_summary(trace.session_id)
                if sess_summary and sess_summary.get("total_tokens", 0) > 0:
                    by_agent = sess_summary.get("by_agent", {})
                    by_model = sess_summary.get("by_model", {})
                    if trace.total_tokens == 0:
                        trace.prompt_tokens = sess_summary.get("prompt_tokens", 0)
                        trace.completion_tokens = sess_summary.get("completion_tokens", 0)
                        trace.total_tokens = sess_summary.get("total_tokens", 0)
                        trace.total_cost_usd = sess_summary.get("estimated_cost_usd", 0.0)

            trace.token_breakdown = {
                "prompt_tokens": trace.prompt_tokens,
                "completion_tokens": trace.completion_tokens,
                "total_tokens": trace.total_tokens,
                "total_cost_usd": trace.total_cost_usd,
                "by_agent": by_agent,
                "by_model": by_model,
            }

            return trace

    async def record_session_tokens(
        self,
        session_id: str,
        model: str,
        agent_name: str = "main_agent",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
        timestamp: Optional[float] = None,
    ) -> None:
        """Record or accumulate session token metrics in session_token_usage table."""
        if not session_id or not model:
            return
        import time
        t = timestamp if timestamp is not None else time.time()
        total_tokens = max(0, prompt_tokens) + max(0, completion_tokens)
        prompt_tok = max(0, prompt_tokens)
        comp_tok = max(0, completion_tokens)
        cost = max(0.0, cost_usd)
        agent = agent_name or "main_agent"

        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO session_token_usage (
                    session_id, model, agent_name, prompt_tokens,
                    completion_tokens, total_tokens, cost_usd, calls_count, last_updated
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(session_id, model, agent_name) DO UPDATE SET
                    prompt_tokens     = session_token_usage.prompt_tokens + excluded.prompt_tokens,
                    completion_tokens = session_token_usage.completion_tokens + excluded.completion_tokens,
                    total_tokens      = session_token_usage.total_tokens + excluded.total_tokens,
                    cost_usd          = session_token_usage.cost_usd + excluded.cost_usd,
                    calls_count       = session_token_usage.calls_count + 1,
                    last_updated      = excluded.last_updated
                """,
                (session_id, model, agent, prompt_tok, comp_tok, total_tokens, cost, t),
            )
            await conn.commit()

    async def get_session_token_summary(self, session_id: str) -> Dict[str, Any]:
        """Return aggregated token and cost breakdown for a session."""
        if not self.db_path.exists():
            return {
                "session_id": session_id,
                "total_tokens": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "estimated_cost_usd": 0.0,
                "by_model": {},
                "by_agent": {},
            }
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT model, agent_name, prompt_tokens, completion_tokens, total_tokens, cost_usd, calls_count
                FROM session_token_usage
                WHERE session_id = ?
                """,
                (session_id,),
            ) as cursor:
                rows = await cursor.fetchall()

            total_tokens = 0
            prompt_tokens = 0
            completion_tokens = 0
            total_cost_usd = 0.0
            by_model: Dict[str, Dict[str, Any]] = {}
            by_agent: Dict[str, Dict[str, Any]] = {}

            for r in rows:
                m = r["model"]
                a = r["agent_name"]
                p = r["prompt_tokens"]
                c = r["completion_tokens"]
                tot = r["total_tokens"]
                cost = r["cost_usd"]
                calls = r["calls_count"]

                total_tokens += tot
                prompt_tokens += p
                completion_tokens += c
                total_cost_usd += cost

                if m not in by_model:
                    by_model[m] = {
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "estimated_cost_usd": 0.0,
                        "calls_count": 0,
                    }
                by_model[m]["prompt_tokens"] += p
                by_model[m]["completion_tokens"] += c
                by_model[m]["total_tokens"] += tot
                by_model[m]["estimated_cost_usd"] = round(by_model[m]["estimated_cost_usd"] + cost, 6)
                by_model[m]["calls_count"] += calls

                if a not in by_agent:
                    by_agent[a] = {
                        "model": m,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "cost_usd": 0.0,
                        "calls_count": 0,
                    }
                by_agent[a]["prompt_tokens"] += p
                by_agent[a]["completion_tokens"] += c
                by_agent[a]["total_tokens"] += tot
                by_agent[a]["cost_usd"] = round(by_agent[a]["cost_usd"] + cost, 6)
                by_agent[a]["calls_count"] += calls

            return {
                "session_id": session_id,
                "total_tokens": total_tokens,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "estimated_cost_usd": round(total_cost_usd, 6),
                "by_model": by_model,
                "by_agent": by_agent,
            }

    async def list_traces(
        self,
        limit: int = 50,
        offset: int = 0,
        source: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[Trace]:
        """List summary Trace records ordered by start_time descending with optional SQL filtering."""
        query = "SELECT * FROM traces"
        params: List[Any] = []
        conditions: List[str] = []

        if source:
            conditions.append("source LIKE ?")
            params.append(f"%{source}%")
        if status:
            conditions.append("status = ?")
            params.append(status.lower())

        if conditions:
            query += " WHERE " + " AND ".join(conditions)

        query += " ORDER BY start_time DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, tuple(params)) as cursor:
                rows = await cursor.fetchall()
                results = []
                for row in rows:
                    t_dict = dict(row)
                    results.append(
                        Trace(
                            trace_id=t_dict["trace_id"],
                            session_id=t_dict["session_id"],
                            task_input=t_dict["task_input"] or "",
                            task_output=t_dict["task_output"],
                            source=t_dict["source"],
                            status=SpanStatus(t_dict["status"]),
                            start_time=t_dict["start_time"],
                            end_time=t_dict["end_time"],
                            duration_seconds=t_dict["duration_seconds"],
                            total_spans=t_dict["total_spans"],
                            total_tokens=t_dict["total_tokens"],
                            total_cost_usd=t_dict["total_cost_usd"],
                            error_count=t_dict["error_count"],
                        )
                    )
                return results


_instance: Optional[TraceDB] = None

def get_trace_db(db_path: Optional[Path] = None) -> TraceDB:
    global _instance
    if _instance is None or db_path is not None:
        _instance = TraceDB(db_path)
    return _instance
