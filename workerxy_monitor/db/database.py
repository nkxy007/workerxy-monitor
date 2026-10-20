"""
WorkerXY Monitor — Trace Database Store (`workerxy_traces.db`)
Async SQLite wrapper managing persistent traces, spans, and evaluation scores.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
import aiosqlite

from workerxy_monitor.models.schema import (
    DataOrigin,
    EvaluationScore,
    Span,
    SpanKind,
    SpanStatus,
    Trace,
)
from workerxy_monitor.models.mission import Mission, MissionRun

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
        """Create and migrate the database without replacing existing records."""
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

                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version     INTEGER PRIMARY KEY,
                    applied_at  REAL NOT NULL,
                    description TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ingest_sources (
                    source_key       TEXT PRIMARY KEY,
                    source_type      TEXT NOT NULL,
                    source_path      TEXT,
                    access_mode      TEXT NOT NULL DEFAULT 'local_offline',
                    status           TEXT NOT NULL DEFAULT 'never_run',
                    last_started_at  REAL,
                    last_success_at  REAL,
                    last_error       TEXT,
                    records_seen     INTEGER NOT NULL DEFAULT 0,
                    records_upserted INTEGER NOT NULL DEFAULT 0,
                    metadata_json    TEXT
                );

                CREATE TABLE IF NOT EXISTS ingest_lineage (
                    source_key       TEXT NOT NULL,
                    record_kind      TEXT NOT NULL,
                    source_record_id TEXT NOT NULL,
                    content_hash     TEXT NOT NULL,
                    target_id        TEXT,
                    observed_at      REAL NOT NULL,
                    PRIMARY KEY (source_key, record_kind, source_record_id)
                );
                CREATE INDEX IF NOT EXISTS idx_ingest_lineage_target
                    ON ingest_lineage(target_id);

                CREATE TABLE IF NOT EXISTS missions (
                    mission_id             TEXT PRIMARY KEY,
                    session_id             TEXT NOT NULL UNIQUE,
                    title                  TEXT NOT NULL,
                    objective              TEXT NOT NULL DEFAULT '',
                    owner                  TEXT,
                    lifecycle              TEXT NOT NULL,
                    severity               TEXT NOT NULL DEFAULT 'none',
                    current_step           TEXT,
                    pending_action         TEXT,
                    started_at             REAL NOT NULL,
                    updated_at             REAL NOT NULL,
                    completed_at           REAL,
                    active_agent_count     INTEGER NOT NULL DEFAULT 0,
                    active_agents_json     TEXT NOT NULL DEFAULT '[]',
                    affected_resources_json TEXT NOT NULL DEFAULT '[]',
                    verification_status    TEXT NOT NULL DEFAULT 'unknown',
                    run_count              INTEGER NOT NULL DEFAULT 0,
                    trace_count            INTEGER NOT NULL DEFAULT 0,
                    total_spans            INTEGER NOT NULL DEFAULT 0,
                    total_tokens           INTEGER NOT NULL DEFAULT 0,
                    total_cost_usd         REAL NOT NULL DEFAULT 0.0,
                    error_count            INTEGER NOT NULL DEFAULT 0,
                    data_origin            TEXT NOT NULL DEFAULT 'derived',
                    completeness           REAL NOT NULL DEFAULT 1.0,
                    quality_flags_json     TEXT NOT NULL DEFAULT '[]',
                    metadata_json          TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_missions_attention
                    ON missions(lifecycle, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_missions_owner_updated
                    ON missions(owner, updated_at DESC);

                CREATE TABLE IF NOT EXISTS mission_runs (
                    run_id             TEXT PRIMARY KEY,
                    mission_id         TEXT NOT NULL,
                    trace_id           TEXT,
                    parent_run_id      TEXT,
                    kind               TEXT NOT NULL DEFAULT 'trace',
                    state              TEXT NOT NULL,
                    title              TEXT NOT NULL DEFAULT '',
                    agent              TEXT,
                    current_step       TEXT,
                    started_at         REAL NOT NULL,
                    updated_at         REAL NOT NULL,
                    completed_at       REAL,
                    total_spans        INTEGER NOT NULL DEFAULT 0,
                    total_tokens       INTEGER NOT NULL DEFAULT 0,
                    total_cost_usd     REAL NOT NULL DEFAULT 0.0,
                    error_count        INTEGER NOT NULL DEFAULT 0,
                    data_origin        TEXT NOT NULL DEFAULT 'derived',
                    completeness       REAL NOT NULL DEFAULT 1.0,
                    quality_flags_json TEXT NOT NULL DEFAULT '[]',
                    metadata_json      TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(mission_id) REFERENCES missions(mission_id)
                );
                CREATE INDEX IF NOT EXISTS idx_mission_runs_mission_started
                    ON mission_runs(mission_id, started_at ASC);

                CREATE TABLE IF NOT EXISTS projection_state (
                    name       TEXT PRIMARY KEY,
                    dirty      INTEGER NOT NULL DEFAULT 1,
                    updated_at REAL
                );
                INSERT OR IGNORE INTO projection_state(name, dirty)
                    VALUES ('missions', 1);

                CREATE TABLE IF NOT EXISTS telemetry_anomalies (
                    anomaly_type TEXT NOT NULL,
                    entity_type  TEXT NOT NULL,
                    entity_id    TEXT NOT NULL,
                    trace_id     TEXT,
                    details_json TEXT NOT NULL DEFAULT '{}',
                    observed_at  REAL NOT NULL,
                    PRIMARY KEY (anomaly_type, entity_type, entity_id)
                );
                CREATE INDEX IF NOT EXISTS idx_telemetry_anomalies_trace
                    ON telemetry_anomalies(trace_id);
            """)

            # Additive migrations preserve the existing trace UI and database.
            await self._ensure_column(conn, "traces", "run_id", "TEXT")
            await self._ensure_column(conn, "traces", "owner", "TEXT")
            await self._ensure_column(conn, "traces", "data_origin", "TEXT NOT NULL DEFAULT 'native'")
            await self._ensure_column(conn, "traces", "completeness", "REAL NOT NULL DEFAULT 1.0")
            await self._ensure_column(conn, "traces", "quality_flags_json", "TEXT NOT NULL DEFAULT '[]'")
            await self._ensure_column(conn, "traces", "source_ref", "TEXT")
            await conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(1, ?, ?)",
                (time.time(), "Telemetry provenance and mission projection tables"),
            )
            await conn.commit()
        logger.debug(f"[TraceDB] Initialized at {self.db_path}")

    @staticmethod
    async def _ensure_column(
        conn: aiosqlite.Connection, table: str, column: str, declaration: str
    ) -> None:
        async with conn.execute(f"PRAGMA table_info({table})") as cursor:
            columns = {row[1] for row in await cursor.fetchall()}
        if column not in columns:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    # ── Write Operations ──────────────────────────────────────────────────────

    async def save_trace(self, trace: Trace) -> None:
        """Upsert a Trace record."""
        trace.calculate_totals()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO traces
                    (trace_id, session_id, run_id, owner, task_input, task_output, source, status,
                     start_time, end_time, duration_seconds, total_spans, total_tokens,
                     total_cost_usd, error_count, data_origin, completeness,
                     quality_flags_json, source_ref)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trace_id) DO UPDATE SET
                    session_id=excluded.session_id,
                    run_id=COALESCE(excluded.run_id, traces.run_id),
                    owner=COALESCE(excluded.owner, traces.owner),
                    task_input=CASE WHEN excluded.task_input <> '' THEN excluded.task_input ELSE traces.task_input END,
                    task_output=excluded.task_output,
                    source=excluded.source,
                    status=excluded.status,
                    end_time=excluded.end_time,
                    duration_seconds=excluded.duration_seconds,
                    total_spans=excluded.total_spans,
                    total_tokens=excluded.total_tokens,
                    total_cost_usd=excluded.total_cost_usd,
                    error_count=excluded.error_count,
                    data_origin=excluded.data_origin,
                    completeness=excluded.completeness,
                    quality_flags_json=excluded.quality_flags_json,
                    source_ref=COALESCE(excluded.source_ref, traces.source_ref)
                """,
                (
                    trace.trace_id,
                    trace.session_id,
                    trace.run_id,
                    trace.owner,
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
                    trace.data_origin.value,
                    trace.completeness,
                    json.dumps(trace.quality_flags),
                    trace.source_ref,
                ),
            )
            await conn.execute(
                "UPDATE projection_state SET dirty=1 WHERE name='missions'"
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
            await conn.execute(
                "UPDATE projection_state SET dirty=1 WHERE name='missions'"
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
                    run_id=trace_data.get("run_id"),
                    owner=trace_data.get("owner"),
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
                    data_origin=trace_data.get("data_origin") or DataOrigin.NATIVE,
                    completeness=trace_data.get("completeness", 1.0),
                    quality_flags=_safe_json_loads(trace_data.get("quality_flags_json"), []),
                    source_ref=trace_data.get("source_ref"),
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

    async def set_session_tokens(
        self,
        session_id: str,
        model: str,
        agent_name: str = "main_agent",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
        calls_count: int = 1,
        timestamp: Optional[float] = None,
    ) -> None:
        """Set an imported aggregate absolutely so re-ingestion is idempotent."""
        if not session_id or not model:
            return
        prompt_tok = max(0, int(prompt_tokens or 0))
        completion_tok = max(0, int(completion_tokens or 0))
        total_tokens = prompt_tok + completion_tok
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO session_token_usage (
                    session_id, model, agent_name, prompt_tokens,
                    completion_tokens, total_tokens, cost_usd, calls_count, last_updated
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, model, agent_name) DO UPDATE SET
                    prompt_tokens=excluded.prompt_tokens,
                    completion_tokens=excluded.completion_tokens,
                    total_tokens=excluded.total_tokens,
                    cost_usd=excluded.cost_usd,
                    calls_count=excluded.calls_count,
                    last_updated=excluded.last_updated
                """,
                (
                    session_id,
                    model,
                    agent_name or "main_agent",
                    prompt_tok,
                    completion_tok,
                    total_tokens,
                    max(0.0, float(cost_usd or 0.0)),
                    max(0, int(calls_count or 0)),
                    timestamp if timestamp is not None else time.time(),
                ),
            )
            await conn.commit()

    async def lineage_changed(
        self,
        source_key: str,
        record_kind: str,
        source_record_id: str,
        content_hash: str,
    ) -> bool:
        """Return True when a source record is new or its content changed."""
        async with aiosqlite.connect(self.db_path) as conn:
            async with conn.execute(
                """SELECT content_hash FROM ingest_lineage
                   WHERE source_key=? AND record_kind=? AND source_record_id=?""",
                (source_key, record_kind, source_record_id),
            ) as cursor:
                row = await cursor.fetchone()
        return row is None or row[0] != content_hash

    async def record_lineage(
        self,
        source_key: str,
        record_kind: str,
        source_record_id: str,
        content_hash: str,
        target_id: Optional[str] = None,
    ) -> None:
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO ingest_lineage(
                    source_key, record_kind, source_record_id, content_hash,
                    target_id, observed_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_key, record_kind, source_record_id) DO UPDATE SET
                    content_hash=excluded.content_hash,
                    target_id=excluded.target_id,
                    observed_at=excluded.observed_at
                """,
                (
                    source_key,
                    record_kind,
                    source_record_id,
                    content_hash,
                    target_id,
                    time.time(),
                ),
            )
            await conn.commit()

    async def update_ingest_source(
        self,
        source_key: str,
        source_type: str,
        source_path: Optional[str],
        *,
        status: str,
        records_seen: int = 0,
        records_upserted: int = 0,
        error: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = time.time()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO ingest_sources(
                    source_key, source_type, source_path, status,
                    last_started_at, last_success_at, last_error,
                    records_seen, records_upserted, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_key) DO UPDATE SET
                    source_type=excluded.source_type,
                    source_path=excluded.source_path,
                    status=excluded.status,
                    last_started_at=CASE WHEN excluded.status='running'
                        THEN excluded.last_started_at ELSE ingest_sources.last_started_at END,
                    last_success_at=CASE WHEN excluded.status='ok'
                        THEN excluded.last_success_at ELSE ingest_sources.last_success_at END,
                    last_error=excluded.last_error,
                    records_seen=excluded.records_seen,
                    records_upserted=excluded.records_upserted,
                    metadata_json=excluded.metadata_json
                """,
                (
                    source_key,
                    source_type,
                    source_path,
                    status,
                    now,
                    now if status == "ok" else None,
                    error,
                    records_seen,
                    records_upserted,
                    json.dumps(metadata or {}, default=str),
                ),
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
                            run_id=t_dict.get("run_id"),
                            owner=t_dict.get("owner"),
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
                            data_origin=t_dict.get("data_origin") or DataOrigin.NATIVE,
                            completeness=t_dict.get("completeness", 1.0),
                            quality_flags=_safe_json_loads(t_dict.get("quality_flags_json"), []),
                            source_ref=t_dict.get("source_ref"),
                        )
                    )
                return results

    async def refresh_trace_quality(self, stale_after_seconds: int = 3600) -> Dict[str, int]:
        """Recompute non-destructive provenance and quality annotations."""
        now = time.time()
        updated = 0
        flagged = 0
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT t.*,
                       (SELECT COUNT(*) FROM spans s WHERE s.trace_id=t.trace_id) AS actual_spans,
                       (SELECT COUNT(*) FROM spans s
                          WHERE s.trace_id=t.trace_id AND s.parent_span_id IS NOT NULL
                            AND NOT EXISTS (
                                SELECT 1 FROM spans p
                                WHERE p.trace_id=t.trace_id AND p.span_id=s.parent_span_id
                            )) AS missing_parents
                FROM traces t
                """
            ) as cursor:
                rows = await cursor.fetchall()

            imported_sources = {
                "accuracy_db_import",
                "efficiency_db_import",
                "csv_logger_import",
                "session_file_import",
                "router_history_import",
                "workerxy_traces",
            }
            for row in rows:
                item = dict(row)
                flags: List[str] = []
                source = str(item.get("source") or "")
                origin = "imported" if source in imported_sources or source.endswith("_import") else "native"
                actual_spans = int(item.get("actual_spans") or 0)
                status = str(item.get("status") or "")
                if actual_spans == 0:
                    flags.append("no_spans")
                if status == "running" and float(item.get("start_time") or 0) < now - stale_after_seconds:
                    flags.append("stale_running")
                if int(item.get("total_tokens") or 0) > 0 and float(item.get("total_cost_usd") or 0) == 0.0:
                    flags.append("tokens_without_cost")
                if status in {"done", "error", "cancelled"} and item.get("end_time") is None:
                    flags.append("missing_terminal_time")
                if int(item.get("missing_parents") or 0) > 0:
                    flags.append("missing_parent_span")

                completeness = 1.0
                deductions = {
                    "no_spans": 0.35,
                    "stale_running": 0.25,
                    "tokens_without_cost": 0.10,
                    "missing_terminal_time": 0.15,
                    "missing_parent_span": 0.15,
                }
                for flag in flags:
                    completeness -= deductions.get(flag, 0.0)
                completeness = round(max(0.0, completeness), 3)
                await conn.execute(
                    """
                    UPDATE traces
                    SET data_origin=?, completeness=?, quality_flags_json=?, total_spans=?
                    WHERE trace_id=?
                    """,
                    (origin, completeness, json.dumps(flags), actual_spans, item["trace_id"]),
                )
                updated += 1
                flagged += bool(flags)
            # Orphans remain in the source span table for forensic inspection,
            # but are catalogued and naturally excluded from mission joins.
            await conn.execute(
                "DELETE FROM telemetry_anomalies WHERE anomaly_type IN ('orphan_span', 'missing_parent_span')"
            )
            await conn.execute(
                """
                INSERT INTO telemetry_anomalies(
                    anomaly_type, entity_type, entity_id, trace_id,
                    details_json, observed_at
                )
                SELECT 'orphan_span', 'span', s.span_id, s.trace_id,
                       json_object('name', s.name, 'reason', 'trace_not_found'), ?
                FROM spans s LEFT JOIN traces t ON t.trace_id=s.trace_id
                WHERE t.trace_id IS NULL
                """,
                (now,),
            )
            await conn.execute(
                """
                INSERT INTO telemetry_anomalies(
                    anomaly_type, entity_type, entity_id, trace_id,
                    details_json, observed_at
                )
                SELECT 'missing_parent_span', 'span', s.span_id, s.trace_id,
                       json_object('name', s.name, 'parent_span_id', s.parent_span_id), ?
                FROM spans s
                JOIN traces t ON t.trace_id=s.trace_id
                LEFT JOIN spans p ON p.trace_id=s.trace_id AND p.span_id=s.parent_span_id
                WHERE s.parent_span_id IS NOT NULL AND p.span_id IS NULL
                """,
                (now,),
            )
            await conn.execute(
                "UPDATE projection_state SET dirty=1 WHERE name='missions'"
            )
            await conn.commit()
        return {"updated": updated, "flagged": flagged}

    async def telemetry_health(self, stale_after_seconds: int = 3600) -> Dict[str, Any]:
        """Return explainable telemetry-quality and ingestion health metrics."""
        await self.refresh_trace_quality(stale_after_seconds=stale_after_seconds)
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN data_origin='native' THEN 1 ELSE 0 END) AS native_count,
                       SUM(CASE WHEN data_origin='imported' THEN 1 ELSE 0 END) AS imported_count,
                       SUM(CASE WHEN quality_flags_json LIKE '%stale_running%' THEN 1 ELSE 0 END) AS stale_running,
                       SUM(CASE WHEN quality_flags_json LIKE '%no_spans%' THEN 1 ELSE 0 END) AS no_spans,
                       SUM(CASE WHEN quality_flags_json LIKE '%tokens_without_cost%' THEN 1 ELSE 0 END) AS tokens_without_cost,
                       SUM(CASE WHEN quality_flags_json <> '[]' THEN 1 ELSE 0 END) AS flagged,
                       AVG(completeness) AS average_completeness
                FROM traces
                """
            ) as cursor:
                summary = dict(await cursor.fetchone())
            async with conn.execute(
                """SELECT COUNT(*) FROM spans s
                   LEFT JOIN traces t ON t.trace_id=s.trace_id
                   WHERE t.trace_id IS NULL"""
            ) as cursor:
                orphan_spans = int((await cursor.fetchone())[0])
            async with conn.execute(
                """SELECT COUNT(*) FROM (
                       SELECT lower(trim(task_input)) AS normalized_input
                       FROM traces
                       WHERE trim(COALESCE(task_input, '')) <> ''
                       GROUP BY normalized_input HAVING COUNT(*) > 1
                   )"""
            ) as cursor:
                duplicate_prompt_groups = int((await cursor.fetchone())[0])
            async with conn.execute(
                "SELECT anomaly_type, COUNT(*) AS count FROM telemetry_anomalies GROUP BY anomaly_type"
            ) as cursor:
                anomalies = {row["anomaly_type"]: row["count"] for row in await cursor.fetchall()}
            async with conn.execute(
                "SELECT * FROM ingest_sources ORDER BY COALESCE(last_started_at, 0) DESC"
            ) as cursor:
                sources = []
                for row in await cursor.fetchall():
                    item = dict(row)
                    item["metadata"] = _safe_json_loads_dict(item.pop("metadata_json", None))
                    sources.append(item)
        return {
            "access_mode": "local_offline",
            "security": {
                "authorization_enforced": False,
                "scope": "local_database",
                "warning": "Run on a trusted host; multi-user access must use WorkerXY's authorized telemetry boundary.",
            },
            "database": str(self.db_path),
            "stale_after_seconds": stale_after_seconds,
            "summary": {
                **{key: (value or 0) for key, value in summary.items()},
                "average_completeness": round(float(summary.get("average_completeness") or 0), 3),
                "orphan_spans": orphan_spans,
                "duplicate_prompt_groups": duplicate_prompt_groups,
            },
            "anomalies": anomalies,
            "sources": sources,
        }

    async def refresh_mission_projection(
        self, session_id: Optional[str] = None, stale_after_seconds: int = 3600
    ) -> Dict[str, int]:
        """Build deterministic mission/run projections from existing traces."""
        await self.refresh_trace_quality(stale_after_seconds=stale_after_seconds)
        now = time.time()
        params: List[Any] = []
        where = ""
        if session_id:
            where = " WHERE session_id=?"
            params.append(session_id)

        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                f"SELECT * FROM traces{where} ORDER BY session_id, start_time ASC", params
            ) as cursor:
                rows = [dict(row) for row in await cursor.fetchall()]

            grouped: Dict[str, List[Dict[str, Any]]] = {}
            for row in rows:
                key = str(row.get("session_id") or row["trace_id"])
                grouped.setdefault(key, []).append(row)

            run_count = 0
            for mission_id, traces in grouped.items():
                trace_ids = [item["trace_id"] for item in traces]
                placeholders = ",".join("?" for _ in trace_ids)
                async with conn.execute(
                    f"SELECT * FROM spans WHERE trace_id IN ({placeholders}) ORDER BY start_time ASC",
                    trace_ids,
                ) as cursor:
                    spans = [dict(row) for row in await cursor.fetchall()]
                spans_by_trace: Dict[str, List[Dict[str, Any]]] = {}
                for span in spans:
                    spans_by_trace.setdefault(span["trace_id"], []).append(span)

                latest = max(traces, key=lambda item: float(item.get("start_time") or 0))
                starts = [float(item.get("start_time") or 0) for item in traces]
                ends = [float(item["end_time"]) for item in traces if item.get("end_time") is not None]
                all_flags = sorted({
                    flag
                    for item in traces
                    for flag in _safe_json_loads(item.get("quality_flags_json"), [])
                })
                fresh_running = [
                    item for item in traces
                    if item.get("status") == "running"
                    and float(item.get("start_time") or 0) >= now - stale_after_seconds
                ]
                stale_running = any("stale_running" in _safe_json_loads(item.get("quality_flags_json"), []) for item in traces)
                latest_status = str(latest.get("status") or "")
                if fresh_running:
                    lifecycle = "active"
                elif stale_running and latest_status == "running":
                    lifecycle = "stale"
                elif latest_status == "error":
                    lifecycle = "failed"
                elif latest_status == "cancelled":
                    lifecycle = "interrupted"
                elif latest_status == "done":
                    lifecycle = "completed"
                else:
                    lifecycle = "idle"

                active_spans = [
                    span for span in spans
                    if lifecycle == "active" and span.get("status") == "running"
                ]
                active_agents = sorted({
                    str(span.get("agent_name") or span.get("name"))
                    for span in active_spans
                    if span.get("agent_name") or span.get("name")
                })[:20]
                latest_spans = spans_by_trace.get(latest["trace_id"], [])
                current_span = next(
                    (span for span in reversed(latest_spans) if span.get("status") == "running"),
                    latest_spans[-1] if latest_spans else None,
                )
                current_step = str(current_span.get("name")) if current_span else latest_status

                agents = [str(span.get("agent_name")) for span in spans if span.get("agent_name")]
                title = next(
                    (str(item.get("task_input") or "").strip() for item in traces if str(item.get("task_input") or "").strip()),
                    f"Mission {mission_id}",
                )
                owner = next((item.get("owner") for item in reversed(traces) if item.get("owner")), None)
                origins = {str(item.get("data_origin") or "native") for item in traces}
                origin = next(iter(origins)) if len(origins) == 1 else "derived"
                completeness = round(
                    sum(float(item.get("completeness") or 0) for item in traces) / len(traces), 3
                )
                severity = "none"
                severity_rank = {"none": 0, "info": 1, "low": 2, "medium": 3, "high": 4, "critical": 5}
                resources: set[str] = set()
                for span in spans:
                    metadata = _safe_json_loads_dict(span.get("metadata_json"))
                    raw_severity = str(metadata.get("severity") or "").lower()
                    if raw_severity in severity_rank and severity_rank[raw_severity] > severity_rank[severity]:
                        severity = raw_severity
                    for key in ("device", "device_name", "hostname", "host", "target", "resource", "service"):
                        value = metadata.get(key)
                        if isinstance(value, (str, int, float)) and str(value).strip():
                            resources.add(str(value).strip())

                total_spans = sum(int(item.get("total_spans") or 0) for item in traces)
                total_tokens = sum(int(item.get("total_tokens") or 0) for item in traces)
                total_cost = sum(float(item.get("total_cost_usd") or 0) for item in traces)
                errors = sum(int(item.get("error_count") or 0) for item in traces)
                verification_status = "verified" if any(
                    any(term in str(span.get("name") or "").lower() for term in ("verify", "validation", "health_check"))
                    and span.get("status") == "done"
                    for span in spans
                ) else "unknown"

                await conn.execute(
                    """
                    INSERT INTO missions(
                        mission_id, session_id, title, objective, owner, lifecycle,
                        severity, current_step, started_at, updated_at, completed_at,
                        active_agent_count, active_agents_json, affected_resources_json,
                        verification_status, run_count, trace_count, total_spans,
                        total_tokens, total_cost_usd, error_count, data_origin,
                        completeness, quality_flags_json, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(mission_id) DO UPDATE SET
                        title=excluded.title, objective=excluded.objective,
                        owner=excluded.owner, lifecycle=excluded.lifecycle,
                        severity=excluded.severity, current_step=excluded.current_step,
                        started_at=excluded.started_at, updated_at=excluded.updated_at,
                        completed_at=excluded.completed_at,
                        active_agent_count=excluded.active_agent_count,
                        active_agents_json=excluded.active_agents_json,
                        affected_resources_json=excluded.affected_resources_json,
                        verification_status=excluded.verification_status,
                        run_count=excluded.run_count, trace_count=excluded.trace_count,
                        total_spans=excluded.total_spans, total_tokens=excluded.total_tokens,
                        total_cost_usd=excluded.total_cost_usd, error_count=excluded.error_count,
                        data_origin=excluded.data_origin, completeness=excluded.completeness,
                        quality_flags_json=excluded.quality_flags_json,
                        metadata_json=excluded.metadata_json
                    """,
                    (
                        mission_id, mission_id, title[:240], title, owner, lifecycle,
                        severity, current_step, min(starts), max(starts + ends),
                        max(ends) if lifecycle in {"completed", "failed", "interrupted"} and ends else None,
                        len(active_agents), json.dumps(active_agents), json.dumps(sorted(resources)[:20]),
                        verification_status, len(traces), len(traces), total_spans,
                        total_tokens, total_cost, errors, origin, completeness,
                        json.dumps(all_flags), json.dumps({"agents": sorted(set(agents))[:50]}),
                    ),
                )

                for trace in traces:
                    trace_flags = _safe_json_loads(trace.get("quality_flags_json"), [])
                    trace_spans = spans_by_trace.get(trace["trace_id"], [])
                    agent = next(
                        (str(span.get("agent_name")) for span in trace_spans if span.get("agent_name")),
                        None,
                    )
                    run_id = str(trace.get("run_id") or trace["trace_id"])
                    await conn.execute(
                        """
                        INSERT INTO mission_runs(
                            run_id, mission_id, trace_id, kind, state, title, agent,
                            current_step, started_at, updated_at, completed_at,
                            total_spans, total_tokens, total_cost_usd, error_count,
                            data_origin, completeness, quality_flags_json, metadata_json
                        ) VALUES (?, ?, ?, 'trace', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(run_id) DO UPDATE SET
                            mission_id=excluded.mission_id, trace_id=excluded.trace_id,
                            state=excluded.state, title=excluded.title, agent=excluded.agent,
                            current_step=excluded.current_step, updated_at=excluded.updated_at,
                            completed_at=excluded.completed_at, total_spans=excluded.total_spans,
                            total_tokens=excluded.total_tokens, total_cost_usd=excluded.total_cost_usd,
                            error_count=excluded.error_count, data_origin=excluded.data_origin,
                            completeness=excluded.completeness,
                            quality_flags_json=excluded.quality_flags_json,
                            metadata_json=excluded.metadata_json
                        """,
                        (
                            run_id, mission_id, trace["trace_id"], trace.get("status") or "unknown",
                            str(trace.get("task_input") or "")[:240], agent,
                            (trace_spans[-1].get("name") if trace_spans else trace.get("status")),
                            trace.get("start_time") or 0,
                            trace.get("end_time") or trace.get("start_time") or 0,
                            trace.get("end_time"), trace.get("total_spans") or 0,
                            trace.get("total_tokens") or 0, trace.get("total_cost_usd") or 0,
                            trace.get("error_count") or 0, trace.get("data_origin") or "native",
                            trace.get("completeness") or 0, json.dumps(trace_flags),
                            json.dumps({"source": trace.get("source")}),
                        ),
                    )
                    run_count += 1
            if session_id is None:
                await conn.execute(
                    "UPDATE projection_state SET dirty=0, updated_at=? WHERE name='missions'",
                    (time.time(),),
                )
            await conn.commit()
        return {"missions": len(grouped), "runs": run_count}

    async def ensure_mission_projection(self, max_age_seconds: int = 60) -> None:
        """Refresh only when trace/span writes have marked the projection dirty."""
        async with aiosqlite.connect(self.db_path) as conn:
            async with conn.execute(
                "SELECT dirty, updated_at FROM projection_state WHERE name='missions'"
            ) as cursor:
                row = await cursor.fetchone()
            async with conn.execute("SELECT COUNT(*) FROM missions") as cursor:
                count = int((await cursor.fetchone())[0])
        expired = row is None or row[1] is None or float(row[1]) < time.time() - max_age_seconds
        if row is None or bool(row[0]) or count == 0 or expired:
            await self.refresh_mission_projection()

    @staticmethod
    def _mission_from_row(row: Dict[str, Any]) -> Mission:
        return Mission(
            mission_id=row["mission_id"], session_id=row["session_id"],
            title=row["title"], objective=row.get("objective") or "",
            owner=row.get("owner"), lifecycle=row["lifecycle"],
            severity=row.get("severity") or "none", current_step=row.get("current_step"),
            pending_action=row.get("pending_action"), started_at=row["started_at"],
            updated_at=row["updated_at"], completed_at=row.get("completed_at"),
            active_agent_count=row.get("active_agent_count") or 0,
            active_agents=_safe_json_loads(row.get("active_agents_json"), []),
            affected_resources=_safe_json_loads(row.get("affected_resources_json"), []),
            verification_status=row.get("verification_status") or "unknown",
            run_count=row.get("run_count") or 0, trace_count=row.get("trace_count") or 0,
            total_spans=row.get("total_spans") or 0, total_tokens=row.get("total_tokens") or 0,
            total_cost_usd=row.get("total_cost_usd") or 0,
            error_count=row.get("error_count") or 0,
            data_origin=row.get("data_origin") or DataOrigin.DERIVED,
            completeness=row.get("completeness", 1.0),
            quality_flags=_safe_json_loads(row.get("quality_flags_json"), []),
            metadata=_safe_json_loads_dict(row.get("metadata_json")),
        )

    @staticmethod
    def _mission_run_from_row(row: Dict[str, Any]) -> MissionRun:
        return MissionRun(
            run_id=row["run_id"], mission_id=row["mission_id"], trace_id=row.get("trace_id"),
            parent_run_id=row.get("parent_run_id"), kind=row.get("kind") or "trace",
            state=row.get("state") or "unknown", title=row.get("title") or "",
            agent=row.get("agent"), current_step=row.get("current_step"),
            started_at=row["started_at"], updated_at=row["updated_at"],
            completed_at=row.get("completed_at"), total_spans=row.get("total_spans") or 0,
            total_tokens=row.get("total_tokens") or 0,
            total_cost_usd=row.get("total_cost_usd") or 0,
            error_count=row.get("error_count") or 0,
            data_origin=row.get("data_origin") or DataOrigin.DERIVED,
            completeness=row.get("completeness", 1.0),
            quality_flags=_safe_json_loads(row.get("quality_flags_json"), []),
            metadata=_safe_json_loads_dict(row.get("metadata_json")),
        )

    async def list_missions(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        lifecycle: Optional[str] = None,
        owner: Optional[str] = None,
        source: Optional[str] = None,
        query: Optional[str] = None,
    ) -> List[Mission]:
        await self.ensure_mission_projection()
        clauses: List[str] = []
        params: List[Any] = []
        if lifecycle:
            clauses.append("m.lifecycle=?")
            params.append(lifecycle)
        if owner:
            clauses.append("m.owner=?")
            params.append(owner)
        if query:
            clauses.append("(m.title LIKE ? OR m.objective LIKE ? OR m.session_id LIKE ?)")
            term = f"%{query}%"
            params.extend([term, term, term])
        if source:
            clauses.append(
                "EXISTS (SELECT 1 FROM mission_runs r WHERE r.mission_id=m.mission_id "
                "AND json_extract(r.metadata_json, '$.source') LIKE ?)"
            )
            params.append(f"%{source}%")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        attention_order = (
            "CASE m.lifecycle WHEN 'needs_input' THEN 0 WHEN 'awaiting_approval' THEN 1 "
            "WHEN 'failed' THEN 2 WHEN 'active' THEN 3 WHEN 'stale' THEN 4 "
            "WHEN 'interrupted' THEN 5 ELSE 6 END"
        )
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                f"SELECT m.* FROM missions m{where} ORDER BY {attention_order}, m.updated_at DESC LIMIT ? OFFSET ?",
                (*params, max(1, min(int(limit), 500)), max(0, int(offset))),
            ) as cursor:
                return [self._mission_from_row(dict(row)) for row in await cursor.fetchall()]

    async def get_mission(self, mission_id: str) -> Optional[Mission]:
        await self.ensure_mission_projection()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                "SELECT * FROM missions WHERE mission_id=?", (mission_id,)
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                return None
            mission = self._mission_from_row(dict(row))
            async with conn.execute(
                "SELECT * FROM mission_runs WHERE mission_id=? ORDER BY started_at ASC",
                (mission_id,),
            ) as cursor:
                mission.runs = [self._mission_run_from_row(dict(item)) for item in await cursor.fetchall()]
            async with conn.execute(
                """SELECT trace_id, run_id, source, status, start_time, end_time,
                          total_spans, total_tokens, total_cost_usd, error_count,
                          data_origin, completeness, quality_flags_json, task_input,
                          task_output, source_ref
                   FROM traces WHERE session_id=? ORDER BY start_time ASC""",
                (mission_id,),
            ) as cursor:
                mission.traces = []
                for item in await cursor.fetchall():
                    trace = dict(item)
                    trace["quality_flags"] = _safe_json_loads(trace.pop("quality_flags_json", None), [])
                    mission.traces.append(trace)
            return mission

    async def mission_facets(self) -> Dict[str, Any]:
        await self.ensure_mission_projection()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT COUNT(*) FROM missions") as cursor:
                total = int((await cursor.fetchone())[0])
            async with conn.execute(
                "SELECT lifecycle, COUNT(*) AS count FROM missions GROUP BY lifecycle"
            ) as cursor:
                lifecycles = {row["lifecycle"]: row["count"] for row in await cursor.fetchall()}
            async with conn.execute(
                "SELECT COALESCE(owner, '') AS owner, COUNT(*) AS count FROM missions GROUP BY owner"
            ) as cursor:
                owners = {row["owner"] or "unattributed": row["count"] for row in await cursor.fetchall()}
            async with conn.execute(
                "SELECT severity, COUNT(*) AS count FROM missions GROUP BY severity"
            ) as cursor:
                severities = {row["severity"]: row["count"] for row in await cursor.fetchall()}
        return {"total": total, "lifecycles": lifecycles, "owners": owners, "severities": severities}


_instance: Optional[TraceDB] = None

def get_trace_db(db_path: Optional[Path] = None) -> TraceDB:
    global _instance
    if _instance is None or db_path is not None:
        _instance = TraceDB(db_path)
    return _instance
