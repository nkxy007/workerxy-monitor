"""
WorkerXY Monitor — Trace Database Store (`workerxy_traces.db`)
Async SQLite wrapper managing persistent traces, spans, and evaluation scores.
"""
from __future__ import annotations

import asyncio
import ast
import json
import logging
import re
import time
import uuid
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
from workerxy_monitor.models.mission import Mission, MissionRun, MissionSavedSearch
from workerxy_monitor.models.investigation import (
    InvestigationAction,
    InvestigationEvidence,
    InvestigationEvent,
    InvestigationTimeline,
    MissionTiming,
    MissionTimingRun,
    MissionTimingStep,
)
from workerxy_monitor.models.forensic import (
    ForensicArtifact, ForensicChange, ForensicFinding, MissionForensics, MissionRiskSignal,
)
from workerxy_monitor.models.detection import (
    MissionDetectionReview, MissionRiskDetection, MissionRiskRule,
)

logger = logging.getLogger("workerxy_monitor.db")

_DEFAULT_MONITOR_DB = Path.home() / ".workerxy_monitor" / "db" / "workerxy_traces.db"
_DEFAULT_WORKERXY_DB = Path.home() / ".workerxy" / "db" / "workerxy_traces.db"
_DEFAULT_NET_DEEPAGENT_DB = Path.home() / ".net-deepagent" / "traces" / "workerxy_traces.db"

_BUILTIN_MISSION_SEARCHES = (
    ("builtin-critical-risk", "Critical-risk missions", "Missions with the highest derived forensic risk.", {"risk": "critical"}),
    ("builtin-unsafe-tool-denied", "Unsafe or policy-denied tools", "Tool activity blocked or marked unsafe by policy telemetry.", {"signal": "unsafe_tool_denied"}),
    ("builtin-approval-denied", "Authorization denied", "Actions for which authorization was explicitly denied.", {"signal": "approval_denied"}),
    ("builtin-unapproved-mutation", "Explicitly unapproved mutations", "Mutating actions explicitly recorded as missing, bypassed, or not requested authorization.", {"signal": "mutation_without_approval"}),
    ("builtin-approval-unknown", "Mutation approval evidence unavailable", "Mutating actions whose approval state was not captured in telemetry.", {"signal": "mutation_approval_unknown"}),
    ("builtin-unverified-change", "Unverified changes", "Changes without a captured successful verification.", {"signal": "unverified_change"}),
    ("builtin-failed-rollback", "Failed rollbacks", "Missions containing a recorded failed rollback.", {"signal": "failed_rollback"}),
    ("builtin-repeated-retries", "Repeated retries", "Missions with repeated retry activity.", {"signal": "repeated_retries"}),
    ("builtin-tool-failure", "Tool failures", "Missions containing failed tool executions.", {"signal": "tool_failure"}),
    ("builtin-approved-unsafe", "Unsafe action approved", "Actions approved even though policy telemetry marked them unsafe.", {"signal": "unsafe_action_approved"}),
    ("builtin-unsafe-executed", "Unsafe action executed", "Unsafe actions with evidence that execution completed.", {"signal": "unsafe_action_executed"}),
    ("builtin-denial-bypassed", "Authorization denial bypassed", "Actions that completed despite denied authorization.", {"signal": "authorization_denial_bypassed"}),
    ("builtin-policy-bypassed", "Policy block bypassed", "Actions that completed despite a blocked or denied policy decision.", {"signal": "policy_block_bypassed"}),
    ("builtin-control-conflict", "Approval and policy conflicts", "Actions approved while policy restricted or marked them unsafe.", {"signal": "approval_policy_conflict"}),
)

# Starter rules make Risk Center useful on first launch without silently creating
# detections. Operators explicitly enable the rules appropriate for their environment.
_BUILTIN_RISK_RULES = (
    ("starter-rule-critical-risk", "builtin-critical-risk", "Critical-risk missions", "Review missions with critical derived risk.", "critical"),
    ("starter-rule-unsafe-executed", "builtin-unsafe-executed", "Unsafe actions executed", "Review unsafe actions with evidence of execution.", "critical"),
    ("starter-rule-denial-bypassed", "builtin-denial-bypassed", "Authorization denials bypassed", "Review actions completed despite denied authorization.", "critical"),
    ("starter-rule-policy-bypassed", "builtin-policy-bypassed", "Policy blocks bypassed", "Review actions completed despite a blocking policy decision.", "critical"),
    ("starter-rule-unapproved-mutation", "builtin-unapproved-mutation", "Unapproved mutations", "Review mutations explicitly recorded without authorization.", "high"),
    ("starter-rule-failed-rollback", "builtin-failed-rollback", "Failed rollbacks", "Review changes whose rollback was recorded as failed.", "high"),
    ("starter-rule-unverified-change", "builtin-unverified-change", "Unverified changes", "Review changes without successful verification evidence.", "medium"),
    ("starter-rule-tool-failure", "builtin-tool-failure", "Tool failures", "Review missions containing failed tool executions.", "medium"),
)

_APPROVED = {"granted", "approved", "not_required"}
_DENIED = {"denied", "rejected"}
_APPROVAL_MISSING = {"missing", "not_requested", "not_obtained", "bypassed", "absent"}
_UNKNOWN = {"", "unknown", "unavailable", "not_recorded"}
_POLICY_ALLOWED = {"allowed", "approved", "safe", "permitted", "passed"}
_POLICY_BLOCKED = {"denied", "blocked", "rejected"}
_EXECUTED = {"done", "completed", "success", "succeeded", "ok"}
_BLOCKED = {"blocked", "denied", "rejected", "cancelled", "canceled"}


def _execution_disposition(status: str, summary: str, has_change_evidence: bool = False) -> str:
    value = str(status or "unknown").lower()
    text = str(summary or "").lower()
    if has_change_evidence or value in _EXECUTED:
        return "executed"
    if value in _BLOCKED or any(term in text for term in ("blocked by", "authorization denied", "not authorized", "policy denied")):
        return "blocked"
    if value in {"error", "failed", "failure"}:
        return "failed"
    return "unknown"


def _control_outcome(approval: str, policy: str, execution: str, verification: str) -> str:
    if approval in _DENIED and execution == "executed":
        return "authorization_denial_bypassed"
    if policy in _POLICY_BLOCKED and execution == "executed":
        return "policy_block_bypassed"
    if policy == "unsafe" and execution == "executed":
        return "unsafe_action_executed"
    if approval in _APPROVED and policy == "unsafe":
        return "unsafe_action_approved"
    if approval in _APPROVED and policy in _POLICY_BLOCKED:
        return "approval_policy_conflict"
    if policy == "unsafe" and execution in {"blocked", "failed"}:
        return "unsafe_attempt_blocked"
    if approval in _DENIED:
        return "authorization_denied"
    if approval in _APPROVAL_MISSING and execution == "executed":
        return "unapproved_action_executed"
    if approval in _UNKNOWN:
        return "authorization_evidence_missing"
    if policy in _UNKNOWN:
        return "policy_evidence_missing"
    if approval in _APPROVED and policy in _POLICY_ALLOWED and execution == "executed":
        return "approved_safe_verified" if verification in {"verified", "passed", "success"} else "approved_safe_unverified"
    return "control_outcome_other"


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


def _payload_summary(value: Any, limit: int = 420) -> str:
    """Produce a bounded, readable summary without changing the source payload."""
    value = _safe_json_loads(value, value) if isinstance(value, str) else value
    if value is None:
        return ""
    if isinstance(value, dict):
        for key in ("summary", "message", "content", "result", "output", "error", "command", "query"):
            if key in value and value[key] not in (None, ""):
                return _payload_summary(value[key], limit)
    if isinstance(value, list):
        text = "; ".join(filter(None, (_payload_summary(item, 140) for item in value[:4])))
    elif isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[:limit - 1]}…"


def _event_semantics(span: Dict[str, Any]) -> tuple[str, str]:
    name = str(span.get("name") or "").lower()
    kind = str(span.get("kind") or "agent").lower()
    metadata = _safe_json_loads_dict(span.get("metadata_json"))
    text = " ".join((name, kind, str(metadata.get("event_type") or ""))).lower()
    rules = (
        (("approval", "authorize"), "approval", "decision"),
        (("clarif", "user_input", "needs_input"), "clarification", "decision"),
        (("resume", "continued"), "resume", "coordination"),
        (("wait", "pause", "paused"), "wait", "coordination"),
        (("retry", "backoff", "attempt"), "retry", "coordination"),
        (("memory_write", "remember", "store_memory"), "memory_write", "evidence"),
        (("memory", "recall", "context_read"), "memory_read", "evidence"),
        (("plan", "planning"), "planning", "decision"),
        (("route", "routing", "handoff"), "routing", "decision"),
        (("stage", "phase"), "stage", "lifecycle"),
        (("spawn", "delegate", "subagent", "parallel"), "subagent", "coordination"),
    )
    for terms, event_type, category in rules:
        if any(term in text for term in terms):
            return event_type, category
    if span.get("status") == "error":
        return "error", "error"
    if kind == "tool":
        return "tool", "execution"
    if kind == "llm":
        return "reasoning", "decision"
    if kind == "loop":
        return "retry", "coordination"
    if kind == "routing":
        return "routing", "decision"
    if kind == "parallel":
        return "subagent", "coordination"
    return "agent", "execution"


def _resource_from(metadata: Dict[str, Any], payload: Any = None) -> Optional[str]:
    parsed = _safe_json_loads(payload, payload) if isinstance(payload, str) else payload
    candidates = [metadata, parsed if isinstance(parsed, dict) else {}]
    for item in candidates:
        for key in ("device", "device_name", "hostname", "host", "target", "resource", "service", "url"):
            value = item.get(key)
            if isinstance(value, (str, int, float)) and str(value).strip():
                return str(value).strip()[:240]
    return None


def _normalized_tool_call(name: Any, payload: Any) -> tuple[str, Any]:
    """Recover a bounded tool name and arguments from legacy serialized calls."""
    raw_name = str(name or "tool").strip()
    parsed_payload = _safe_json_loads(payload, payload) if isinstance(payload, str) else payload
    embedded: Any = None
    if raw_name.startswith("{") and raw_name.endswith("}"):
        try:
            embedded = json.loads(raw_name)
        except (json.JSONDecodeError, TypeError, ValueError):
            try:
                embedded = ast.literal_eval(raw_name)
            except (SyntaxError, ValueError, TypeError):
                embedded = None
    if isinstance(embedded, dict) and isinstance(embedded.get("name"), str):
        raw_name = embedded["name"].strip() or "tool"
        embedded_args = embedded.get("args", embedded.get("arguments"))
        if parsed_payload in (None, "", {}):
            parsed_payload = embedded_args
        elif isinstance(embedded_args, dict) and isinstance(parsed_payload, dict):
            parsed_payload = {**embedded_args, **parsed_payload}
    return raw_name[:240], parsed_payload


def _command_mutation_kind(payload: Any) -> str:
    if not isinstance(payload, dict):
        return "unknown"
    command = payload.get("command", payload.get("commands", payload.get("cmd", payload.get("script"))))
    if isinstance(command, list):
        text = "\n".join(str(item) for item in command).lower()
    elif command is not None:
        text = str(command).lower()
    else:
        return "unknown"
    write_patterns = (
        r"(^|[;&|\n]\s*)(rm|mv|cp|mkdir|rmdir|touch|truncate|chmod|chown)\b",
        r"\b(sed\s+-i|tee\s+|systemctl\s+(restart|start|stop|enable|disable)|service\s+\S+\s+(restart|start|stop))\b",
        r"\b(configure\s+(terminal|exclusive|private)|conf\s+t|commit|rollback|reload|reboot|shutdown|install|uninstall)\b",
        r"(^|[;\n]\s*)set\s+(?![-+])|(^|[;\n]\s*)delete\s+",
        r"\b(write_text|write_bytes)\s*\(|\bopen\s*\([^\n]{0,160},\s*['\"](?:w|a|x|wb|ab)['\"]|\bzipfile\s*\([^\n]{0,160},\s*['\"]w['\"]",
    )
    if any(re.search(pattern, text) for pattern in write_patterns):
        return "write"
    read_prefixes = (
        "show ", "get ", "list ", "read ", "cat ", "head ", "tail ", "grep ",
        "rg ", "find ", "ls", "pwd", "env", "printenv", "ping ", "traceroute ",
        "dig ", "nslookup ", "curl ", "wget ", "test ", "check ", "verify ",
    )
    stripped = text.lstrip()
    if any(stripped == prefix.rstrip() or stripped.startswith(prefix) for prefix in read_prefixes):
        return "read"
    return "unknown"


def _mutation_kind(name: str, payload: Any) -> str:
    tool_name, normalized_payload = _normalized_tool_call(name, payload)
    canonical = tool_name.lower().replace("-", "_")
    tokens = set(filter(None, re.split(r"[^a-z0-9]+", canonical)))
    coordination = (
        "task", "subagent", "delegate", "handoff", "clarification", "schedule_mission",
        "mission_resume", "todo", "task_list", "scratchpad", "memory_episode",
        "write_memory", "store_memory", "add_step", "add_lessons",
    )
    if any(term in canonical for term in coordination):
        return "unknown"
    execution_terms = ("exec", "execute", "shell", "command", "ssh", "run_commands")
    if any(term in canonical for term in execution_terms):
        command_kind = _command_mutation_kind(normalized_payload)
        if command_kind != "unknown":
            return command_kind
    read_verbs = {
        "show", "get", "list", "read", "search", "query", "check", "verify", "ping",
        "inspect", "diagnose", "lookup", "fetch", "describe", "view", "status",
    }
    if tokens & read_verbs:
        return "read"
    write_verbs = {
        "configure", "apply", "update", "delete", "remove", "create", "restart", "reboot",
        "write", "set", "rollback", "remediate", "patch", "install", "uninstall", "add",
    }
    if tokens & write_verbs:
        return "write"
    return "unknown"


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
        self._initialize_lock = asyncio.Lock()
        self._quality_lock = asyncio.Lock()
        self._risk_rule_lock = asyncio.Lock()
        self._initialized = False
        self._quality_refreshed_at = 0.0
        self._fresh_investigation_missions: set[str] = set()
        self._fresh_forensic_missions: set[str] = set()


    async def initialize(self) -> None:
        """Initialize this store once, even when startup API requests arrive together."""
        if self._initialized:
            return
        async with self._initialize_lock:
            if self._initialized:
                return
            await self._initialize_schema()
            self._initialized = True

    async def _initialize_schema(self) -> None:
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

                CREATE TABLE IF NOT EXISTS investigation_events (
                    event_id          TEXT PRIMARY KEY,
                    mission_id        TEXT NOT NULL,
                    run_id            TEXT,
                    trace_id          TEXT,
                    span_id           TEXT,
                    parent_event_id   TEXT,
                    event_type        TEXT NOT NULL,
                    category          TEXT NOT NULL,
                    actor             TEXT,
                    title             TEXT NOT NULL,
                    summary           TEXT NOT NULL DEFAULT '',
                    status            TEXT NOT NULL DEFAULT 'unknown',
                    occurred_at       REAL NOT NULL,
                    ended_at          REAL,
                    duration_seconds  REAL,
                    sequence          INTEGER NOT NULL DEFAULT 0,
                    lane              TEXT NOT NULL DEFAULT 'mission',
                    parallel_group    TEXT,
                    resource          TEXT,
                    is_mutating       INTEGER,
                    confidence        REAL NOT NULL DEFAULT 0.7,
                    data_origin       TEXT NOT NULL DEFAULT 'derived',
                    completeness      REAL NOT NULL DEFAULT 1.0,
                    quality_flags_json TEXT NOT NULL DEFAULT '[]',
                    input_payload     TEXT,
                    output_payload    TEXT,
                    metadata_json     TEXT NOT NULL DEFAULT '{}',
                    FOREIGN KEY(mission_id) REFERENCES missions(mission_id)
                );
                CREATE INDEX IF NOT EXISTS idx_investigation_events_mission_time
                    ON investigation_events(mission_id, occurred_at, sequence);
                CREATE INDEX IF NOT EXISTS idx_investigation_events_trace_span
                    ON investigation_events(trace_id, span_id);

                CREATE TABLE IF NOT EXISTS investigation_actions (
                    action_id          TEXT PRIMARY KEY,
                    event_id           TEXT NOT NULL UNIQUE,
                    tool_name          TEXT NOT NULL,
                    intent             TEXT NOT NULL,
                    target             TEXT,
                    mutation_kind      TEXT NOT NULL DEFAULT 'unknown',
                    approval_status    TEXT NOT NULL DEFAULT 'unknown',
                    result_summary     TEXT,
                    rollback_status    TEXT NOT NULL DEFAULT 'unknown',
                    verification_status TEXT NOT NULL DEFAULT 'unknown',
                    status             TEXT NOT NULL DEFAULT 'unknown',
                    FOREIGN KEY(event_id) REFERENCES investigation_events(event_id)
                );

                CREATE TABLE IF NOT EXISTS investigation_evidence (
                    evidence_id TEXT PRIMARY KEY,
                    event_id    TEXT NOT NULL,
                    kind        TEXT NOT NULL,
                    title       TEXT NOT NULL,
                    summary     TEXT NOT NULL,
                    resource    TEXT,
                    confidence  REAL NOT NULL DEFAULT 0.7,
                    status      TEXT NOT NULL DEFAULT 'observed',
                    source_ref  TEXT,
                    payload_json TEXT,
                    FOREIGN KEY(event_id) REFERENCES investigation_events(event_id)
                );
                CREATE INDEX IF NOT EXISTS idx_investigation_evidence_event
                    ON investigation_evidence(event_id);

                INSERT OR IGNORE INTO projection_state(name, dirty)
                    VALUES ('investigations', 1);

                CREATE TABLE IF NOT EXISTS forensic_findings (
                    finding_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL, event_id TEXT NOT NULL,
                    trace_id TEXT, span_id TEXT, title TEXT NOT NULL, claim TEXT NOT NULL,
                    status TEXT NOT NULL, severity TEXT NOT NULL, confidence REAL NOT NULL,
                    resource TEXT, evidence_ids_json TEXT NOT NULL DEFAULT '[]', source_ref TEXT,
                    data_origin TEXT NOT NULL DEFAULT 'derived', completeness REAL NOT NULL DEFAULT 1,
                    quality_flags_json TEXT NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS idx_forensic_findings_mission_status
                    ON forensic_findings(mission_id, status, severity);
                CREATE TABLE IF NOT EXISTS forensic_artifacts (
                    artifact_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL, event_id TEXT NOT NULL,
                    kind TEXT NOT NULL, name TEXT NOT NULL, summary TEXT NOT NULL, resource TEXT,
                    locator TEXT, source_ref TEXT, data_origin TEXT NOT NULL DEFAULT 'derived'
                );
                CREATE INDEX IF NOT EXISTS idx_forensic_artifacts_mission_kind
                    ON forensic_artifacts(mission_id, kind);
                CREATE TABLE IF NOT EXISTS forensic_changes (
                    change_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL, event_id TEXT NOT NULL,
                    trace_id TEXT, span_id TEXT, tool_name TEXT NOT NULL, intent TEXT NOT NULL,
                    target TEXT, status TEXT NOT NULL, approval_status TEXT NOT NULL,
                    policy_status TEXT NOT NULL, verification_status TEXT NOT NULL,
                    rollback_status TEXT NOT NULL, risk_level TEXT NOT NULL,
                    before_state_json TEXT, after_state_json TEXT, delta_summary TEXT,
                    state_replay_available INTEGER NOT NULL DEFAULT 0, source_ref TEXT,
                    completeness REAL NOT NULL DEFAULT 1, quality_flags_json TEXT NOT NULL DEFAULT '[]'
                );
                CREATE INDEX IF NOT EXISTS idx_forensic_changes_mission_risk
                    ON forensic_changes(mission_id, risk_level, approval_status, policy_status);
                CREATE TABLE IF NOT EXISTS mission_risk_signals (
                    signal_id TEXT PRIMARY KEY, mission_id TEXT NOT NULL, event_id TEXT,
                    change_id TEXT, signal_type TEXT NOT NULL, severity TEXT NOT NULL,
                    title TEXT NOT NULL, summary TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
                    source_ref TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_mission_risk_signals_mission_severity
                    ON mission_risk_signals(mission_id, severity, signal_type);
                INSERT OR IGNORE INTO projection_state(name, dirty) VALUES ('forensics', 1);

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

                CREATE TABLE IF NOT EXISTS mission_saved_searches (
                    search_id    TEXT PRIMARY KEY,
                    name         TEXT NOT NULL,
                    description  TEXT NOT NULL DEFAULT '',
                    filters_json TEXT NOT NULL DEFAULT '{}',
                    builtin      INTEGER NOT NULL DEFAULT 0,
                    created_at   REAL NOT NULL,
                    updated_at   REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_mission_saved_searches_builtin_name
                    ON mission_saved_searches(builtin DESC, name);

                CREATE TABLE IF NOT EXISTS mission_risk_rules (
                    rule_id           TEXT PRIMARY KEY,
                    search_id         TEXT NOT NULL,
                    name              TEXT NOT NULL,
                    description       TEXT NOT NULL DEFAULT '',
                    severity          TEXT NOT NULL DEFAULT 'medium',
                    enabled           INTEGER NOT NULL DEFAULT 1,
                    archived          INTEGER NOT NULL DEFAULT 0,
                    created_at        REAL NOT NULL,
                    updated_at        REAL NOT NULL,
                    last_evaluated_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_mission_risk_rules_active
                    ON mission_risk_rules(archived, enabled, severity);
                CREATE INDEX IF NOT EXISTS idx_mission_risk_rules_search
                    ON mission_risk_rules(search_id, archived);

                CREATE TABLE IF NOT EXISTS mission_risk_detections (
                    detection_id      TEXT PRIMARY KEY,
                    rule_id           TEXT NOT NULL,
                    mission_id        TEXT NOT NULL,
                    status            TEXT NOT NULL DEFAULT 'open',
                    active            INTEGER NOT NULL DEFAULT 1,
                    first_detected_at REAL NOT NULL,
                    last_detected_at  REAL NOT NULL,
                    last_reviewed_at  REAL,
                    UNIQUE(rule_id, mission_id)
                );
                CREATE INDEX IF NOT EXISTS idx_mission_risk_detections_inbox
                    ON mission_risk_detections(active, status, last_detected_at DESC);
                CREATE INDEX IF NOT EXISTS idx_mission_risk_detections_mission
                    ON mission_risk_detections(mission_id, last_detected_at DESC);
                CREATE INDEX IF NOT EXISTS idx_mission_risk_detections_first_detected
                    ON mission_risk_detections(first_detected_at DESC);
                CREATE INDEX IF NOT EXISTS idx_mission_risk_detections_rule_first
                    ON mission_risk_detections(rule_id, first_detected_at DESC);

                CREATE TABLE IF NOT EXISTS mission_detection_reviews (
                    review_id       TEXT PRIMARY KEY,
                    detection_id    TEXT NOT NULL,
                    previous_status TEXT NOT NULL,
                    new_status      TEXT NOT NULL,
                    note            TEXT NOT NULL DEFAULT '',
                    reviewer        TEXT NOT NULL DEFAULT 'operator',
                    created_at      REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_mission_detection_reviews_detection
                    ON mission_detection_reviews(detection_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_mission_detection_reviews_created
                    ON mission_detection_reviews(created_at DESC, new_status);
            """)

            # Additive migrations preserve the existing trace UI and database.
            await self._ensure_column(conn, "traces", "run_id", "TEXT")
            await self._ensure_column(conn, "traces", "owner", "TEXT")
            await self._ensure_column(conn, "traces", "data_origin", "TEXT NOT NULL DEFAULT 'native'")
            await self._ensure_column(conn, "traces", "completeness", "REAL NOT NULL DEFAULT 1.0")
            await self._ensure_column(conn, "traces", "quality_flags_json", "TEXT NOT NULL DEFAULT '[]'")
            await self._ensure_column(conn, "traces", "source_ref", "TEXT")
            await self._ensure_column(conn, "missions", "risk_level", "TEXT NOT NULL DEFAULT 'none'")
            await self._ensure_column(conn, "missions", "risk_signal_count", "INTEGER NOT NULL DEFAULT 0")
            await self._ensure_column(conn, "missions", "finding_count", "INTEGER NOT NULL DEFAULT 0")
            await self._ensure_column(conn, "missions", "change_count", "INTEGER NOT NULL DEFAULT 0")
            await self._ensure_column(conn, "forensic_changes", "execution_disposition", "TEXT NOT NULL DEFAULT 'unknown'")
            await self._ensure_column(conn, "forensic_changes", "control_outcome", "TEXT NOT NULL DEFAULT 'control_outcome_other'")
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_forensic_changes_control ON forensic_changes(mission_id, control_outcome, approval_status, policy_status)"
            )
            await conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(1, ?, ?)",
                (time.time(), "Telemetry provenance and mission projection tables"),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(2, ?, ?)",
                (time.time(), "Investigation event, action, and evidence projections"),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(3, ?, ?)",
                (time.time(), "Forensic findings, artifacts, changes, and mission risk signals"),
            )
            now = time.time()
            for search_id, name, description, filters in _BUILTIN_MISSION_SEARCHES:
                await conn.execute(
                    """INSERT INTO mission_saved_searches(
                           search_id, name, description, filters_json, builtin, created_at, updated_at
                       ) VALUES(?,?,?,?,1,?,?)
                       ON CONFLICT(search_id) DO UPDATE SET
                           name=excluded.name, description=excluded.description,
                           filters_json=excluded.filters_json, builtin=1""",
                    (search_id, name, description, json.dumps(filters, sort_keys=True), now, now),
                )
            for rule_id, search_id, name, description, severity in _BUILTIN_RISK_RULES:
                await conn.execute(
                    """INSERT OR IGNORE INTO mission_risk_rules(
                           rule_id, search_id, name, description, severity, enabled,
                           archived, created_at, updated_at, last_evaluated_at
                       ) VALUES(?,?,?,?,?,0,0,?,?,NULL)""",
                    (rule_id, search_id, name, description, severity, now, now),
                )
            await conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(4, ?, ?)",
                (now, "Durable mission saved searches and forensic presets"),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(5, ?, ?)",
                (now, "Configurable mission risk rules and durable detection reviews"),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(6, ?, ?)",
                (now, "Indexed mission risk analytics and review quality reporting"),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at, description) VALUES(7, ?, ?)",
                (now, "Correlated authorization, policy, execution, and control outcomes"),
            )
            await conn.execute("PRAGMA optimize")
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
        self._fresh_investigation_missions.clear()
        self._fresh_forensic_missions.clear()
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
                "UPDATE projection_state SET dirty=1 WHERE name IN ('missions', 'investigations', 'forensics')"
            )
            await conn.commit()

    async def save_span(self, span: Span) -> None:
        """Upsert a Span record."""
        self._fresh_investigation_missions.clear()
        self._fresh_forensic_missions.clear()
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
                "UPDATE projection_state SET dirty=1 WHERE name IN ('missions', 'investigations', 'forensics')"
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
                "UPDATE projection_state SET dirty=1 WHERE name IN ('missions', 'investigations', 'forensics')"
            )
            await conn.commit()
        self._quality_refreshed_at = now
        return {"updated": updated, "flagged": flagged}

    async def ensure_trace_quality(
        self, stale_after_seconds: int = 3600, max_age_seconds: int = 60
    ) -> None:
        """Serialize and briefly cache quality refreshes used by concurrent UI reads."""
        if self._quality_refreshed_at >= time.time() - max_age_seconds:
            return
        async with self._quality_lock:
            if self._quality_refreshed_at >= time.time() - max_age_seconds:
                return
            await self.refresh_trace_quality(stale_after_seconds=stale_after_seconds)

    async def telemetry_health(self, stale_after_seconds: int = 3600) -> Dict[str, Any]:
        """Return explainable telemetry-quality and ingestion health metrics."""
        await self.ensure_trace_quality(stale_after_seconds=stale_after_seconds)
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
        await self.ensure_trace_quality(stale_after_seconds=stale_after_seconds)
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
            async with conn.execute(
                "SELECT EXISTS(SELECT 1 FROM missions WHERE lifecycle='active')"
            ) as cursor:
                has_active = bool((await cursor.fetchone())[0])
        expired = row is None or row[1] is None or float(row[1]) < time.time() - max_age_seconds
        if row is None or bool(row[0]) or count == 0 or (expired and has_active):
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
            latest_run_started_at=row.get("latest_run_started_at"),
            active_agent_count=row.get("active_agent_count") or 0,
            active_agents=_safe_json_loads(row.get("active_agents_json"), []),
            affected_resources=_safe_json_loads(row.get("affected_resources_json"), []),
            verification_status=row.get("verification_status") or "unknown",
            run_count=row.get("run_count") or 0, trace_count=row.get("trace_count") or 0,
            total_spans=row.get("total_spans") or 0, total_tokens=row.get("total_tokens") or 0,
            total_cost_usd=row.get("total_cost_usd") or 0,
            error_count=row.get("error_count") or 0,
            risk_level=row.get("risk_level") or "none",
            risk_signal_count=row.get("risk_signal_count") or 0,
            finding_count=row.get("finding_count") or 0,
            change_count=row.get("change_count") or 0,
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
        risk_level: Optional[str] = None,
        signal_type: Optional[str] = None,
        approval_status: Optional[str] = None,
        policy_status: Optional[str] = None,
        control_outcome: Optional[str] = None,
        verification_status: Optional[str] = None,
        tool_name: Optional[str] = None,
        resource: Optional[str] = None,
        started_after: Optional[float] = None,
        started_before: Optional[float] = None,
        sort_by: str = "attention",
    ) -> List[Mission]:
        await self.ensure_mission_projection()
        # Control filters below read authoritative span telemetry directly.  Do not
        # make a simple approval/tool filter wait for a full forensic rebuild.
        if any((risk_level, signal_type, control_outcome)):
            await self.ensure_forensic_projection()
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
        if risk_level:
            clauses.append("m.risk_level=?")
            params.append(risk_level)
        if signal_type:
            clauses.append("EXISTS (SELECT 1 FROM mission_risk_signals s WHERE s.mission_id=m.mission_id AND s.signal_type=?)")
            params.append(signal_type)
        correlated = []
        correlated_params: List[Any] = []
        if approval_status:
            correlated.append("LOWER(COALESCE(json_extract(s.metadata_json, '$.approval_status'), 'unknown'))=?")
            correlated_params.append(approval_status.lower())
        if policy_status:
            correlated.append("LOWER(COALESCE(json_extract(s.metadata_json, '$.policy_status'), json_extract(s.metadata_json, '$.safety_status'), 'unknown'))=?")
            correlated_params.append(policy_status.lower())
        if verification_status:
            correlated.append(
                "LOWER(COALESCE(json_extract(s.metadata_json, '$.verification_status'), "
                "CASE WHEN LOWER(s.name) LIKE '%verif%' AND LOWER(s.status)='done' "
                "THEN 'verified' ELSE 'unknown' END))=?"
            )
            correlated_params.append(verification_status.lower())
        if tool_name:
            correlated.append("s.name LIKE ?")
            correlated_params.append(f"%{tool_name}%")
        if correlated:
            clauses.append(
                "EXISTS (SELECT 1 FROM traces t JOIN spans s ON s.trace_id=t.trace_id "
                "WHERE t.session_id=m.session_id AND s.kind='tool' AND "
                + " AND ".join(correlated) + ")"
            )
            params.extend(correlated_params)
        if control_outcome:
            clauses.append("EXISTS (SELECT 1 FROM forensic_changes c WHERE c.mission_id=m.mission_id AND c.control_outcome=?)")
            params.append(control_outcome)
        if resource:
            clauses.append("EXISTS (SELECT 1 FROM json_each(m.affected_resources_json) r WHERE CAST(r.value AS TEXT) LIKE ?)")
            params.append(f"%{resource}%")
        if started_after is not None:
            clauses.append("m.started_at>=?")
            params.append(float(started_after))
        if started_before is not None:
            clauses.append("m.started_at<=?")
            params.append(float(started_before))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        attention_order = (
            "CASE m.risk_level WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END, "
            "CASE m.lifecycle WHEN 'needs_input' THEN 0 WHEN 'awaiting_approval' THEN 1 "
            "WHEN 'failed' THEN 2 WHEN 'active' THEN 3 WHEN 'stale' THEN 4 "
            "WHEN 'interrupted' THEN 5 ELSE 6 END"
        )
        latest_run = "(SELECT MAX(r.started_at) FROM mission_runs r WHERE r.mission_id=m.mission_id)"
        order_by = {
            "attention": f"{attention_order}, m.updated_at DESC, m.mission_id",
            "latest_run": f"{latest_run} DESC, m.updated_at DESC, m.mission_id",
            "oldest_run": f"{latest_run} ASC, m.updated_at ASC, m.mission_id",
            "longest_session": "MAX(0, COALESCE(m.completed_at, m.updated_at) - m.started_at) DESC, m.updated_at DESC, m.mission_id",
        }.get(sort_by, f"{attention_order}, m.updated_at DESC, m.mission_id")
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                f"SELECT m.*, {latest_run} AS latest_run_started_at FROM missions m{where} "
                f"ORDER BY {order_by} LIMIT ? OFFSET ?",
                (*params, max(1, min(int(limit), 500)), max(0, int(offset))),
            ) as cursor:
                return [self._mission_from_row(dict(row)) for row in await cursor.fetchall()]

    @staticmethod
    def _saved_search_from_row(row: Dict[str, Any]) -> MissionSavedSearch:
        return MissionSavedSearch(
            search_id=row["search_id"], name=row["name"], description=row.get("description") or "",
            filters=_safe_json_loads_dict(row.get("filters_json")), builtin=bool(row.get("builtin")),
            created_at=float(row["created_at"]), updated_at=float(row["updated_at"]),
        )

    async def list_mission_saved_searches(self) -> List[MissionSavedSearch]:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                "SELECT * FROM mission_saved_searches ORDER BY builtin DESC, name COLLATE NOCASE, search_id"
            ) as cursor:
                return [self._saved_search_from_row(dict(row)) for row in await cursor.fetchall()]

    async def get_mission_saved_search(self, search_id: str) -> Optional[MissionSavedSearch]:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                "SELECT * FROM mission_saved_searches WHERE search_id=?", (search_id,)
            ) as cursor:
                row = await cursor.fetchone()
        return self._saved_search_from_row(dict(row)) if row else None

    async def create_mission_saved_search(
        self, search_id: str, name: str, description: str, filters: Dict[str, Any]
    ) -> MissionSavedSearch:
        await self.initialize()
        now = time.time()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("PRAGMA busy_timeout=5000")
            await conn.execute(
                "INSERT INTO mission_saved_searches VALUES(?,?,?,?,0,?,?)",
                (search_id, name, description, json.dumps(filters, sort_keys=True), now, now),
            )
            await conn.commit()
        result = await self.get_mission_saved_search(search_id)
        assert result is not None
        return result

    async def update_mission_saved_search(
        self, search_id: str, name: str, description: str, filters: Dict[str, Any]
    ) -> Optional[MissionSavedSearch]:
        existing = await self.get_mission_saved_search(search_id)
        if existing is None:
            return None
        if existing.builtin:
            raise ValueError("Built-in searches cannot be modified.")
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("PRAGMA busy_timeout=5000")
            async with conn.execute(
                "SELECT COUNT(*) FROM mission_risk_rules WHERE search_id=?", (search_id,)
            ) as cursor:
                if int((await cursor.fetchone())[0]):
                    raise ValueError("Saved searches referenced by risk rules cannot be modified.")
            await conn.execute(
                "UPDATE mission_saved_searches SET name=?,description=?,filters_json=?,updated_at=? WHERE search_id=?",
                (name, description, json.dumps(filters, sort_keys=True), time.time(), search_id),
            )
            await conn.commit()
        return await self.get_mission_saved_search(search_id)

    async def delete_mission_saved_search(self, search_id: str) -> Optional[bool]:
        existing = await self.get_mission_saved_search(search_id)
        if existing is None:
            return None
        if existing.builtin:
            raise ValueError("Built-in searches cannot be deleted.")
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("PRAGMA busy_timeout=5000")
            async with conn.execute(
                "SELECT COUNT(*) FROM mission_risk_rules WHERE search_id=?", (search_id,)
            ) as cursor:
                if int((await cursor.fetchone())[0]):
                    raise ValueError("Saved searches referenced by risk rules cannot be deleted.")
            await conn.execute("DELETE FROM mission_saved_searches WHERE search_id=?", (search_id,))
            await conn.commit()
        return True

    @staticmethod
    def _risk_rule_from_row(row: Dict[str, Any]) -> MissionRiskRule:
        return MissionRiskRule(
            rule_id=row["rule_id"], search_id=row["search_id"],
            search_name=row.get("search_name") or "Missing saved investigation",
            name=row["name"], description=row.get("description") or "",
            severity=row.get("severity") or "medium", enabled=bool(row.get("enabled")),
            archived=bool(row.get("archived")), detection_count=int(row.get("detection_count") or 0),
            filters=_safe_json_loads_dict(row.get("filters_json")),
            created_at=float(row["created_at"]), updated_at=float(row["updated_at"]),
            last_evaluated_at=row.get("last_evaluated_at"),
        )

    async def list_mission_risk_rules(self, *, include_archived: bool = False) -> List[MissionRiskRule]:
        await self.initialize()
        where = "" if include_archived else " WHERE r.archived=0"
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                "SELECT r.*,s.name AS search_name,s.filters_json,(SELECT COUNT(*) FROM mission_risk_detections d WHERE d.rule_id=r.rule_id) AS detection_count FROM mission_risk_rules r "
                f"LEFT JOIN mission_saved_searches s ON s.search_id=r.search_id{where} "
                "ORDER BY r.enabled DESC, CASE r.severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
                "WHEN 'medium' THEN 2 ELSE 3 END, r.name COLLATE NOCASE"
            ) as cursor:
                return [self._risk_rule_from_row(dict(row)) for row in await cursor.fetchall()]

    async def get_mission_risk_rule(self, rule_id: str) -> Optional[MissionRiskRule]:
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                "SELECT r.*,s.name AS search_name,s.filters_json,(SELECT COUNT(*) FROM mission_risk_detections d WHERE d.rule_id=r.rule_id) AS detection_count FROM mission_risk_rules r "
                "LEFT JOIN mission_saved_searches s ON s.search_id=r.search_id WHERE r.rule_id=?",
                (rule_id,),
            ) as cursor:
                row = await cursor.fetchone()
        return self._risk_rule_from_row(dict(row)) if row else None

    async def create_mission_risk_rule(
        self, rule_id: str, search_id: str, name: str, description: str,
        severity: str, enabled: bool,
    ) -> MissionRiskRule:
        if await self.get_mission_saved_search(search_id) is None:
            raise ValueError(f"Saved investigation '{search_id}' not found.")
        now = time.time()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("PRAGMA busy_timeout=5000")
            await conn.execute(
                "INSERT INTO mission_risk_rules VALUES(?,?,?,?,?,?,0,?,?,NULL)",
                (rule_id, search_id, name, description, severity, int(enabled), now, now),
            )
            await conn.commit()
        result = await self.get_mission_risk_rule(rule_id)
        assert result is not None
        return result

    async def update_mission_risk_rule(
        self, rule_id: str, search_id: str, name: str, description: str,
        severity: str, enabled: bool,
    ) -> Optional[MissionRiskRule]:
        existing = await self.get_mission_risk_rule(rule_id)
        if existing is None or existing.archived:
            return None
        if await self.get_mission_saved_search(search_id) is None:
            raise ValueError(f"Saved investigation '{search_id}' not found.")
        if existing.search_id != search_id and existing.detection_count:
            raise ValueError("A rule's saved investigation cannot change after detections exist; archive it and create a new rule.")
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("PRAGMA busy_timeout=5000")
            await conn.execute(
                "UPDATE mission_risk_rules SET search_id=?,name=?,description=?,severity=?,enabled=?,updated_at=? WHERE rule_id=?",
                (search_id, name, description, severity, int(enabled), time.time(), rule_id),
            )
            if not enabled:
                await conn.execute("UPDATE mission_risk_detections SET active=0 WHERE rule_id=?", (rule_id,))
            await conn.commit()
        return await self.get_mission_risk_rule(rule_id)

    async def archive_mission_risk_rule(self, rule_id: str) -> Optional[bool]:
        existing = await self.get_mission_risk_rule(rule_id)
        if existing is None or existing.archived:
            return None
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("PRAGMA busy_timeout=5000")
            await conn.execute(
                "UPDATE mission_risk_rules SET archived=1,enabled=0,updated_at=? WHERE rule_id=?",
                (time.time(), rule_id),
            )
            await conn.execute("UPDATE mission_risk_detections SET active=0 WHERE rule_id=?", (rule_id,))
            await conn.commit()
        return True

    async def _missions_matching_saved_filters(self, filters: Dict[str, Any]) -> List[Mission]:
        argument_names = {
            "q": "query", "lifecycle": "lifecycle", "owner": "owner", "source": "source",
            "risk": "risk_level", "signal": "signal_type", "approval": "approval_status",
            "policy": "policy_status", "outcome": "control_outcome", "verification": "verification_status", "tool": "tool_name",
            "resource": "resource", "started_after": "started_after", "started_before": "started_before",
        }
        arguments = {argument_names[key]: value for key, value in filters.items() if key in argument_names}
        matches: List[Mission] = []
        offset = 0
        while True:
            page = await self.list_missions(limit=500, offset=offset, **arguments)
            matches.extend(page)
            if len(page) < 500:
                return matches
            offset += len(page)

    async def evaluate_mission_risk_rules(self) -> Dict[str, int]:
        """Evaluate enabled rules using the exact saved-search query path from Phase 6.1."""
        async with self._risk_rule_lock:
            rules = [rule for rule in await self.list_mission_risk_rules() if rule.enabled]
            totals = {"rules_evaluated": 0, "active_detections": 0, "new_detections": 0}
            for rule in rules:
                matches = await self._missions_matching_saved_filters(rule.filters)
                evaluated_at = time.time()
                async with aiosqlite.connect(self.db_path) as conn:
                    await conn.execute("PRAGMA busy_timeout=5000")
                    await conn.execute("UPDATE mission_risk_detections SET active=0 WHERE rule_id=?", (rule.rule_id,))
                    for mission in matches:
                        detection_id = f"detection-{uuid.uuid4()}"
                        cursor = await conn.execute(
                            """INSERT INTO mission_risk_detections(
                                   detection_id,rule_id,mission_id,status,active,first_detected_at,last_detected_at,last_reviewed_at
                               ) VALUES(?,?,?,'open',1,?,?,NULL)
                               ON CONFLICT(rule_id,mission_id) DO UPDATE SET
                                   active=1,last_detected_at=excluded.last_detected_at""",
                            (detection_id, rule.rule_id, mission.mission_id, evaluated_at, evaluated_at),
                        )
                        if cursor.rowcount == 1:
                            async with conn.execute(
                                "SELECT detection_id FROM mission_risk_detections WHERE rule_id=? AND mission_id=?",
                                (rule.rule_id, mission.mission_id),
                            ) as existing_cursor:
                                stored_id = (await existing_cursor.fetchone())[0]
                            if stored_id == detection_id:
                                totals["new_detections"] += 1
                    await conn.execute(
                        "UPDATE mission_risk_rules SET last_evaluated_at=?,updated_at=updated_at WHERE rule_id=?",
                        (evaluated_at, rule.rule_id),
                    )
                    await conn.commit()
                totals["rules_evaluated"] += 1
                totals["active_detections"] += len(matches)
            return totals

    @staticmethod
    def _detection_from_row(row: Dict[str, Any]) -> MissionRiskDetection:
        return MissionRiskDetection(
            detection_id=row["detection_id"], rule_id=row["rule_id"],
            rule_name=row.get("rule_name") or "Archived rule", search_id=row.get("search_id") or "",
            search_name=row.get("search_name") or "Missing saved investigation",
            mission_id=row["mission_id"], mission_title=row.get("mission_title") or row["mission_id"],
            mission_objective=row.get("mission_objective") or "",
            mission_risk_level=row.get("mission_risk_level") or "none",
            severity=row.get("severity") or "medium", status=row.get("status") or "open",
            active=bool(row.get("active")), filters=_safe_json_loads_dict(row.get("filters_json")),
            risk_signal_count=int(row.get("risk_signal_count") or 0),
            source_refs=_safe_json_loads(row.get("source_refs_json"), []) or [],
            first_detected_at=float(row["first_detected_at"]),
            last_detected_at=float(row["last_detected_at"]),
            last_reviewed_at=row.get("last_reviewed_at"), reviews=[],
        )

    async def list_mission_risk_detections(
        self, *, status: Optional[str] = None, severity: Optional[str] = None,
        active: Optional[bool] = None, rule_id: Optional[str] = None,
        detection_id: Optional[str] = None, limit: int = 100, offset: int = 0,
    ) -> List[MissionRiskDetection]:
        await self.initialize()
        clauses: List[str] = []
        params: List[Any] = []
        for clause, value in (("d.status=?", status), ("r.severity=?", severity), ("d.rule_id=?", rule_id), ("d.detection_id=?", detection_id)):
            if value is not None:
                clauses.append(clause)
                params.append(value)
        if active is not None:
            clauses.append("d.active=?")
            params.append(int(active))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        source_refs = """COALESCE((SELECT json_group_array(DISTINCT s.source_ref)
            FROM mission_risk_signals s WHERE s.mission_id=d.mission_id AND s.source_ref IS NOT NULL
            AND (json_extract(ms.filters_json,'$.signal') IS NULL
                 OR s.signal_type=json_extract(ms.filters_json,'$.signal'))), '[]') AS source_refs_json"""
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                "SELECT d.*,r.name AS rule_name,r.search_id,r.severity,ms.name AS search_name,ms.filters_json,"
                "m.title AS mission_title,m.objective AS mission_objective,m.risk_level AS mission_risk_level,"
                f"m.risk_signal_count,{source_refs} FROM mission_risk_detections d "
                "JOIN mission_risk_rules r ON r.rule_id=d.rule_id "
                "LEFT JOIN mission_saved_searches ms ON ms.search_id=r.search_id "
                f"LEFT JOIN missions m ON m.mission_id=d.mission_id{where} "
                "ORDER BY d.active DESC, CASE r.severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
                "WHEN 'medium' THEN 2 ELSE 3 END, d.last_detected_at DESC LIMIT ? OFFSET ?",
                (*params, max(1, min(int(limit), 500)), max(0, int(offset))),
            ) as cursor:
                return [self._detection_from_row(dict(row)) for row in await cursor.fetchall()]

    async def get_mission_risk_detection(self, detection_id: str) -> Optional[MissionRiskDetection]:
        items = await self.list_mission_risk_detections(detection_id=detection_id, limit=1)
        detection = items[0] if items else None
        if detection is None:
            return None
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                "SELECT * FROM mission_detection_reviews WHERE detection_id=? ORDER BY created_at DESC",
                (detection_id,),
            ) as cursor:
                detection.reviews = [MissionDetectionReview(**dict(row)) for row in await cursor.fetchall()]
        return detection

    async def review_mission_risk_detection(
        self, detection_id: str, new_status: str, note: str, reviewer: str,
    ) -> Optional[MissionRiskDetection]:
        detection = await self.get_mission_risk_detection(detection_id)
        if detection is None:
            return None
        now = time.time()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute("PRAGMA busy_timeout=5000")
            await conn.execute(
                "INSERT INTO mission_detection_reviews VALUES(?,?,?,?,?,?,?)",
                (f"review-{uuid.uuid4()}", detection_id, detection.status, new_status, note, reviewer, now),
            )
            await conn.execute(
                "UPDATE mission_risk_detections SET status=?,last_reviewed_at=? WHERE detection_id=?",
                (new_status, now, detection_id),
            )
            await conn.commit()
        return await self.get_mission_risk_detection(detection_id)

    async def mission_risk_analytics(self, *, days: int = 30) -> Dict[str, Any]:
        """Aggregate Phase 5 facts and Phase 6.2 workflow records without copying either."""
        await self.initialize()
        days = max(1, min(int(days), 365))
        now = time.time()
        cutoff = now - (days * 86400)
        if days <= 45:
            granularity = "day"
            detection_bucket = "strftime('%Y-%m-%d',d.first_detected_at,'unixepoch')"
            review_bucket = "strftime('%Y-%m-%d',rv.created_at,'unixepoch')"
        elif days <= 180:
            granularity = "week"
            detection_bucket = "strftime('%Y-W%W',d.first_detected_at,'unixepoch')"
            review_bucket = "strftime('%Y-W%W',rv.created_at,'unixepoch')"
        else:
            granularity = "month"
            detection_bucket = "strftime('%Y-%m',d.first_detected_at,'unixepoch')"
            review_bucket = "strftime('%Y-%m',rv.created_at,'unixepoch')"

        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row

            async with conn.execute(
                """SELECT COUNT(*) AS total,
                          SUM(CASE WHEN d.active=1 THEN 1 ELSE 0 END) AS active,
                          SUM(CASE WHEN d.active=1 AND d.status IN ('open','acknowledged','investigating') THEN 1 ELSE 0 END) AS needs_review,
                          SUM(CASE WHEN d.active=1 AND d.status='open' THEN 1 ELSE 0 END) AS open,
                          SUM(CASE WHEN d.active=1 AND d.status='acknowledged' THEN 1 ELSE 0 END) AS acknowledged,
                          SUM(CASE WHEN d.active=1 AND d.status='investigating' THEN 1 ELSE 0 END) AS investigating,
                          SUM(CASE WHEN d.status='resolved' THEN 1 ELSE 0 END) AS resolved,
                          SUM(CASE WHEN d.status='dismissed' THEN 1 ELSE 0 END) AS dismissed,
                          SUM(CASE WHEN d.active=1 AND r.severity='critical'
                                   AND d.status IN ('open','acknowledged','investigating') THEN 1 ELSE 0 END) AS critical_open,
                          SUM(CASE WHEN d.last_reviewed_at IS NOT NULL THEN 1 ELSE 0 END) AS reviewed,
                          COUNT(DISTINCT d.mission_id) AS affected_missions,
                          MAX(CASE WHEN d.active=1 AND d.status IN ('open','acknowledged','investigating')
                                   THEN ?-d.first_detected_at ELSE 0 END) AS oldest_open_seconds
                   FROM mission_risk_detections d
                   JOIN mission_risk_rules r ON r.rule_id=d.rule_id
                   WHERE d.first_detected_at>=?""",
                (now, cutoff),
            ) as cursor:
                summary_row = dict(await cursor.fetchone())

            async with conn.execute(
                """WITH closed AS (
                       SELECT detection_id,MIN(created_at) AS closed_at
                       FROM mission_detection_reviews
                       WHERE new_status IN ('resolved','dismissed') GROUP BY detection_id
                   )
                   SELECT AVG(closed.closed_at-d.first_detected_at) AS avg_close_seconds
                   FROM mission_risk_detections d JOIN closed ON closed.detection_id=d.detection_id
                   WHERE d.first_detected_at>=?""",
                (cutoff,),
            ) as cursor:
                avg_close_seconds = (await cursor.fetchone())[0]

            async with conn.execute(
                f"""SELECT {detection_bucket} AS bucket,COUNT(*) AS detected,
                            SUM(CASE WHEN r.severity='critical' THEN 1 ELSE 0 END) AS critical,
                            SUM(CASE WHEN d.active=1 AND d.status IN ('open','acknowledged','investigating') THEN 1 ELSE 0 END) AS needs_review
                     FROM mission_risk_detections d JOIN mission_risk_rules r ON r.rule_id=d.rule_id
                     WHERE d.first_detected_at>=? GROUP BY bucket ORDER BY bucket""",
                (cutoff,),
            ) as cursor:
                trend_rows = [dict(row) for row in await cursor.fetchall()]
            async with conn.execute(
                f"""SELECT {review_bucket} AS bucket,
                            COUNT(DISTINCT rv.detection_id) AS reviewed,
                            COUNT(DISTINCT CASE WHEN rv.new_status='resolved' THEN rv.detection_id END) AS resolved,
                            COUNT(DISTINCT CASE WHEN rv.new_status='dismissed' THEN rv.detection_id END) AS dismissed
                     FROM mission_detection_reviews rv WHERE rv.created_at>=?
                     GROUP BY bucket ORDER BY bucket""",
                (cutoff,),
            ) as cursor:
                review_trends = {row["bucket"]: dict(row) for row in await cursor.fetchall()}

            async with conn.execute(
                """WITH closed AS (
                       SELECT detection_id,MIN(created_at) AS closed_at
                       FROM mission_detection_reviews
                       WHERE new_status IN ('resolved','dismissed') GROUP BY detection_id
                   )
                   SELECT r.rule_id,r.name,r.severity,r.enabled,r.archived,
                          COUNT(d.detection_id) AS detections,
                          SUM(CASE WHEN d.active=1 THEN 1 ELSE 0 END) AS active,
                          SUM(CASE WHEN d.active=1 AND d.status IN ('open','acknowledged','investigating') THEN 1 ELSE 0 END) AS needs_review,
                          SUM(CASE WHEN d.status='resolved' THEN 1 ELSE 0 END) AS resolved,
                          SUM(CASE WHEN d.status='dismissed' THEN 1 ELSE 0 END) AS dismissed,
                          SUM(CASE WHEN d.last_reviewed_at IS NOT NULL THEN 1 ELSE 0 END) AS reviewed,
                          AVG(CASE WHEN closed.closed_at IS NOT NULL THEN closed.closed_at-d.first_detected_at END) AS avg_close_seconds,
                          MAX(CASE WHEN d.active=1 AND d.status IN ('open','acknowledged','investigating')
                                   THEN ?-d.first_detected_at ELSE 0 END) AS oldest_open_seconds
                   FROM mission_risk_rules r
                   LEFT JOIN mission_risk_detections d ON d.rule_id=r.rule_id AND d.first_detected_at>=?
                   LEFT JOIN closed ON closed.detection_id=d.detection_id
                   GROUP BY r.rule_id
                   HAVING r.archived=0 OR COUNT(d.detection_id)>0
                   ORDER BY needs_review DESC,detections DESC,
                            CASE r.severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END""",
                (now, cutoff),
            ) as cursor:
                rule_rows = [dict(row) for row in await cursor.fetchall()]

            async with conn.execute(
                """SELECT CASE
                            WHEN ?-first_detected_at<86400 THEN 'under_24h'
                            WHEN ?-first_detected_at<259200 THEN 'one_to_three_days'
                            WHEN ?-first_detected_at<604800 THEN 'three_to_seven_days'
                            ELSE 'over_seven_days' END AS band,COUNT(*) AS count
                   FROM mission_risk_detections
                   WHERE active=1 AND status IN ('open','acknowledged','investigating') AND first_detected_at>=?
                   GROUP BY band""",
                (now, now, now, cutoff),
            ) as cursor:
                aging_rows = {row["band"]: int(row["count"]) for row in await cursor.fetchall()}

            detected_missions = "SELECT DISTINCT mission_id FROM mission_risk_detections WHERE first_detected_at>=?"
            async with conn.execute(
                f"""WITH dm AS ({detected_missions})
                     SELECT s.signal_type AS name,COUNT(*) AS occurrences,COUNT(DISTINCT s.mission_id) AS missions
                     FROM dm JOIN mission_risk_signals s ON s.mission_id=dm.mission_id
                     GROUP BY s.signal_type ORDER BY missions DESC,occurrences DESC,name LIMIT 8""",
                (cutoff,),
            ) as cursor:
                recurring_signals = [dict(row) for row in await cursor.fetchall()]
            async with conn.execute(
                f"""WITH dm AS ({detected_missions})
                     SELECT CAST(resource.value AS TEXT) AS name,COUNT(DISTINCT dm.mission_id) AS missions
                     FROM dm JOIN missions m ON m.mission_id=dm.mission_id,
                          json_each(m.affected_resources_json) resource
                     WHERE CAST(resource.value AS TEXT)!=''
                     GROUP BY name ORDER BY missions DESC,name LIMIT 8""",
                (cutoff,),
            ) as cursor:
                recurring_resources = [dict(row) for row in await cursor.fetchall()]
            async with conn.execute(
                f"""WITH dm AS ({detected_missions})
                     SELECT a.tool_name AS name,COUNT(*) AS occurrences,COUNT(DISTINCT e.mission_id) AS missions
                     FROM dm JOIN investigation_events e ON e.mission_id=dm.mission_id
                     JOIN investigation_actions a ON a.event_id=e.event_id
                     GROUP BY a.tool_name ORDER BY missions DESC,occurrences DESC,name LIMIT 8""",
                (cutoff,),
            ) as cursor:
                recurring_tools = [dict(row) for row in await cursor.fetchall()]

            async with conn.execute(
                f"""WITH dm AS ({detected_missions})
                     SELECT COUNT(*) AS missions,AVG(m.completeness) AS avg_completeness,
                            SUM(CASE WHEN m.completeness<1 THEN 1 ELSE 0 END) AS incomplete,
                            SUM(CASE WHEN json_array_length(m.quality_flags_json)>0 THEN 1 ELSE 0 END) AS flagged,
                            SUM(CASE WHEN NOT EXISTS (
                                SELECT 1 FROM mission_risk_signals s
                                WHERE s.mission_id=m.mission_id AND s.source_ref IS NOT NULL
                            ) THEN 1 ELSE 0 END) AS without_source_refs
                     FROM dm JOIN missions m ON m.mission_id=dm.mission_id""",
                (cutoff,),
            ) as cursor:
                quality_row = dict(await cursor.fetchone())
            async with conn.execute(
                f"""WITH dm AS ({detected_missions})
                     SELECT CAST(flag.value AS TEXT) AS name,COUNT(DISTINCT m.mission_id) AS missions
                     FROM dm JOIN missions m ON m.mission_id=dm.mission_id,
                          json_each(m.quality_flags_json) flag
                     WHERE CAST(flag.value AS TEXT)!=''
                     GROUP BY name ORDER BY missions DESC,name LIMIT 8""",
                (cutoff,),
            ) as cursor:
                quality_flags = [dict(row) for row in await cursor.fetchall()]

        summary = {key: int(value or 0) for key, value in summary_row.items() if key != "oldest_open_seconds"}
        summary["oldest_open_seconds"] = float(summary_row.get("oldest_open_seconds") or 0)
        summary["avg_close_seconds"] = float(avg_close_seconds or 0)
        summary["review_coverage"] = round(summary["reviewed"] / summary["total"], 4) if summary["total"] else 0.0
        summary["resolution_rate"] = round(summary["resolved"] / summary["total"], 4) if summary["total"] else 0.0

        trends = []
        for row in trend_rows:
            reviews = review_trends.pop(row["bucket"], {})
            trends.append({
                "bucket": row["bucket"], "detected": int(row["detected"] or 0),
                "critical": int(row["critical"] or 0), "needs_review": int(row["needs_review"] or 0),
                "reviewed": int(reviews.get("reviewed") or 0), "resolved": int(reviews.get("resolved") or 0),
                "dismissed": int(reviews.get("dismissed") or 0),
            })
        for bucket, reviews in review_trends.items():
            trends.append({"bucket": bucket, "detected": 0, "critical": 0, "needs_review": 0,
                           "reviewed": int(reviews.get("reviewed") or 0),
                           "resolved": int(reviews.get("resolved") or 0),
                           "dismissed": int(reviews.get("dismissed") or 0)})
        trends.sort(key=lambda item: item["bucket"])

        rules = []
        for row in rule_rows:
            total = int(row.get("detections") or 0)
            dismissed = int(row.get("dismissed") or 0)
            resolved = int(row.get("resolved") or 0)
            reviewed = int(row.get("reviewed") or 0)
            rules.append({
                **{key: row[key] for key in ("rule_id", "name", "severity")},
                "enabled": bool(row.get("enabled")), "archived": bool(row.get("archived")),
                "detections": total, "active": int(row.get("active") or 0),
                "needs_review": int(row.get("needs_review") or 0), "resolved": resolved,
                "dismissed": dismissed, "reviewed": reviewed,
                "review_coverage": round(reviewed / total, 4) if total else 0.0,
                "resolution_rate": round(resolved / total, 4) if total else 0.0,
                "dismissal_rate": round(dismissed / total, 4) if total else 0.0,
                "avg_close_seconds": float(row.get("avg_close_seconds") or 0),
                "oldest_open_seconds": float(row.get("oldest_open_seconds") or 0),
                "noisy": bool(total >= 3 and dismissed / total >= .5),
            })

        mission_count = int(quality_row.get("missions") or 0)
        quality = {
            "missions": mission_count,
            "avg_completeness": round(float(quality_row.get("avg_completeness") or 0), 4),
            "incomplete": int(quality_row.get("incomplete") or 0),
            "flagged": int(quality_row.get("flagged") or 0),
            "without_source_refs": int(quality_row.get("without_source_refs") or 0),
            "source_reference_coverage": round(
                (mission_count - int(quality_row.get("without_source_refs") or 0)) / mission_count, 4
            ) if mission_count else 0.0,
            "flags": quality_flags,
        }
        return {
            "generated_at": now, "window_days": days, "granularity": granularity,
            "summary": summary, "trends": trends,
            "review_aging": [
                {"band": band, "count": aging_rows.get(band, 0)} for band in
                ("under_24h", "one_to_three_days", "three_to_seven_days", "over_seven_days")
            ],
            "rules": rules,
            "recurring": {"signals": recurring_signals, "resources": recurring_resources, "tools": recurring_tools},
            "quality": quality,
        }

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

    async def refresh_investigation_projection(
        self, mission_id: Optional[str] = None
    ) -> Dict[str, int]:
        """Rebuild the investigation story from authoritative traces and spans."""
        await self.ensure_mission_projection()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            params: tuple[Any, ...] = (mission_id,) if mission_id else ()
            where = " WHERE mission_id=?" if mission_id else ""
            async with conn.execute(f"SELECT mission_id, session_id FROM missions{where}", params) as cursor:
                missions = [dict(row) for row in await cursor.fetchall()]

            total_events = total_actions = total_evidence = 0
            for mission in missions:
                current_id = mission["mission_id"]
                await conn.execute(
                    "DELETE FROM investigation_actions WHERE event_id IN "
                    "(SELECT event_id FROM investigation_events WHERE mission_id=?)",
                    (current_id,),
                )
                await conn.execute(
                    "DELETE FROM investigation_evidence WHERE event_id IN "
                    "(SELECT event_id FROM investigation_events WHERE mission_id=?)",
                    (current_id,),
                )
                await conn.execute("DELETE FROM investigation_events WHERE mission_id=?", (current_id,))
                async with conn.execute(
                    "SELECT * FROM traces WHERE session_id=? ORDER BY start_time, trace_id",
                    (mission["session_id"],),
                ) as cursor:
                    traces = [dict(row) for row in await cursor.fetchall()]

                projected: List[Dict[str, Any]] = []
                action_rows: Dict[str, Dict[str, Any]] = {}
                evidence_rows: List[Dict[str, Any]] = []
                for trace in traces:
                    trace_id = trace["trace_id"]
                    run_id = str(trace.get("run_id") or trace_id)
                    trace_flags = list(_safe_json_loads(trace.get("quality_flags_json"), []))
                    async with conn.execute(
                        "SELECT * FROM spans WHERE trace_id=? ORDER BY start_time, span_id", (trace_id,)
                    ) as cursor:
                        spans = [dict(row) for row in await cursor.fetchall()]
                    span_ids = {span["span_id"] for span in spans}
                    projected.append({
                        "event_id": f"trace:{trace_id}:start", "mission_id": current_id,
                        "run_id": run_id, "trace_id": trace_id, "span_id": None,
                        "parent_event_id": None, "event_type": "task_started", "category": "lifecycle",
                        "actor": trace.get("owner"), "title": "Mission run started",
                        "summary": _payload_summary(trace.get("task_input")), "status": "done",
                        "occurred_at": float(trace.get("start_time") or 0), "ended_at": None,
                        "duration_seconds": None, "lane": "mission", "parallel_group": None,
                        "resource": None, "is_mutating": None, "confidence": .98,
                        "data_origin": trace.get("data_origin") or "native",
                        "completeness": float(trace.get("completeness") or 0),
                        "quality_flags": trace_flags, "input_payload": trace.get("task_input"),
                        "output_payload": None, "metadata": {"source": trace.get("source")},
                    })

                    for span in spans:
                        metadata = _safe_json_loads_dict(span.get("metadata_json"))
                        input_payload = _safe_json_loads(span.get("input_payload"), span.get("input_payload"))
                        output_payload = _safe_json_loads(span.get("output_payload"), span.get("output_payload"))
                        tool_name = str(span.get("name") or "tool")
                        if span.get("kind") == "tool":
                            tool_name, input_payload = _normalized_tool_call(tool_name, input_payload)
                        event_type, category = _event_semantics({**span, "name": tool_name})
                        parent_span = span.get("parent_span_id")
                        flags = list(trace_flags)
                        if parent_span and parent_span not in span_ids:
                            flags.append("missing_parent_span")
                        target = _resource_from(metadata, input_payload)
                        mutation = _mutation_kind(tool_name, input_payload) if span.get("kind") == "tool" else None
                        summary = _payload_summary(span.get("error_message") or output_payload or input_payload)
                        event_id = f"span:{span['span_id']}"
                        projected.append({
                            "event_id": event_id, "mission_id": current_id, "run_id": run_id,
                            "trace_id": trace_id, "span_id": span["span_id"],
                            "parent_event_id": f"span:{parent_span}" if parent_span in span_ids else f"trace:{trace_id}:start",
                            "event_type": event_type, "category": category,
                            "actor": span.get("agent_name") or span.get("model"),
                            "title": str(tool_name or event_type).replace("_", " "),
                            "summary": summary, "status": span.get("status") or "unknown",
                            "occurred_at": float(span.get("start_time") or trace.get("start_time") or 0),
                            "ended_at": span.get("end_time"), "duration_seconds": span.get("duration_seconds"),
                            "lane": str(span.get("agent_name") or ("tools" if span.get("kind") == "tool" else span.get("kind") or "agent")),
                            "parallel_group": None, "resource": target,
                            "is_mutating": mutation == "write" if mutation else None,
                            "confidence": .82, "data_origin": "derived",
                            "completeness": max(0.0, float(trace.get("completeness") or 0) - (.1 if flags else 0)),
                            "quality_flags": sorted(set(flags)), "input_payload": input_payload,
                            "output_payload": output_payload, "metadata": metadata,
                        })
                        if span.get("kind") == "tool":
                            action_rows[event_id] = {
                                "action_id": f"action:{span['span_id']}", "event_id": event_id,
                                "tool_name": tool_name,
                                "intent": _payload_summary(input_payload) or f"Run {tool_name}",
                                "target": target, "mutation_kind": mutation or "unknown",
                                "approval_status": str(metadata.get("approval_status") or "unknown").lower(),
                                "result_summary": _payload_summary(span.get("error_message") or output_payload),
                                "rollback_status": str(metadata.get("rollback_status") or "unknown").lower(),
                                "verification_status": str(metadata.get("verification_status") or ("verified" if "verif" in tool_name.lower() and span.get("status") == "done" else "unknown")).lower(),
                                "status": str(span.get("status") or "unknown").lower(),
                            }
                        if output_payload is not None or span.get("error_message"):
                            evidence_rows.append({
                                "evidence_id": f"evidence:{span['span_id']}", "event_id": event_id,
                                "kind": "error" if span.get("error_message") else "tool_result" if span.get("kind") == "tool" else "agent_output",
                                "title": f"{tool_name or 'Step'} result",
                                "summary": _payload_summary(span.get("error_message") or output_payload),
                                "resource": target, "confidence": .9 if span.get("kind") == "tool" else .72,
                                "status": "failed" if span.get("error_message") else "observed",
                                "source_ref": f"trace:{trace_id}/span:{span['span_id']}",
                                "payload": output_payload or span.get("error_message"),
                            })

                    # Derive a best-effort critical path from the longest nested duration chain.
                    span_map = {item["span_id"]: item for item in spans}
                    children: Dict[Optional[str], List[str]] = {}
                    for item in spans:
                        parent = item.get("parent_span_id") if item.get("parent_span_id") in span_map else None
                        children.setdefault(parent, []).append(item["span_id"])

                    def critical_chain(span_id: str, seen: set[str]) -> tuple[float, List[str]]:
                        if span_id in seen:
                            return 0.0, []
                        item = span_map[span_id]
                        own = float(item.get("duration_seconds") or 0)
                        branches = [critical_chain(child, seen | {span_id}) for child in children.get(span_id, [])]
                        best = max(branches, default=(0.0, []), key=lambda value: value[0])
                        return own + best[0], [span_id, *best[1]]

                    roots = children.get(None, [])
                    critical = set(max(
                        (critical_chain(root, set()) for root in roots),
                        default=(0.0, []), key=lambda value: value[0]
                    )[1])
                    for event in projected:
                        if event.get("trace_id") == trace_id and event.get("span_id") in critical:
                            event["metadata"]["critical_path"] = True

                    terminal_status = str(trace.get("status") or "unknown")
                    projected.append({
                        "event_id": f"trace:{trace_id}:terminal", "mission_id": current_id,
                        "run_id": run_id, "trace_id": trace_id, "span_id": None,
                        "parent_event_id": f"trace:{trace_id}:start",
                        "event_type": "task_failed" if terminal_status == "error" else "task_completed" if terminal_status == "done" else "task_state",
                        "category": "error" if terminal_status == "error" else "lifecycle",
                        "actor": trace.get("owner"), "title": f"Mission run {terminal_status}",
                        "summary": _payload_summary(trace.get("task_output")), "status": terminal_status,
                        "occurred_at": float(trace.get("end_time") or trace.get("start_time") or 0),
                        "ended_at": trace.get("end_time"), "duration_seconds": trace.get("duration_seconds"),
                        "lane": "mission", "parallel_group": None, "resource": None,
                        "is_mutating": None, "confidence": .98,
                        "data_origin": trace.get("data_origin") or "native",
                        "completeness": float(trace.get("completeness") or 0), "quality_flags": trace_flags,
                        "input_payload": None, "output_payload": trace.get("task_output"),
                        "metadata": {"source": trace.get("source")},
                    })

                # Mark overlapping sibling spans as parallel work.
                span_events = [item for item in projected if item.get("span_id")]
                by_parent: Dict[str, List[Dict[str, Any]]] = {}
                for item in span_events:
                    by_parent.setdefault(str(item.get("parent_event_id")), []).append(item)
                for parent, siblings in by_parent.items():
                    for index, item in enumerate(siblings):
                        item_end = float(item.get("ended_at") or item["occurred_at"])
                        if any(
                            index != other_index
                            and item["occurred_at"] < float(other.get("ended_at") or other["occurred_at"])
                            and float(other["occurred_at"]) < item_end
                            for other_index, other in enumerate(siblings)
                        ):
                            item["parallel_group"] = parent

                projected.sort(key=lambda item: (item["occurred_at"], item["event_id"]))
                for sequence, item in enumerate(projected):
                    item["sequence"] = sequence
                    await conn.execute(
                        """INSERT INTO investigation_events(
                            event_id, mission_id, run_id, trace_id, span_id, parent_event_id,
                            event_type, category, actor, title, summary, status, occurred_at,
                            ended_at, duration_seconds, sequence, lane, parallel_group, resource,
                            is_mutating, confidence, data_origin, completeness, quality_flags_json,
                            input_payload, output_payload, metadata_json
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            item["event_id"], item["mission_id"], item["run_id"], item["trace_id"],
                            item["span_id"], item["parent_event_id"], item["event_type"], item["category"],
                            item["actor"], item["title"], item["summary"], item["status"], item["occurred_at"],
                            item["ended_at"], item["duration_seconds"], sequence, item["lane"],
                            item["parallel_group"], item["resource"],
                            None if item["is_mutating"] is None else int(item["is_mutating"]),
                            item["confidence"], item["data_origin"], item["completeness"],
                            json.dumps(item["quality_flags"]), json.dumps(item["input_payload"], default=str) if item["input_payload"] is not None else None,
                            json.dumps(item["output_payload"], default=str) if item["output_payload"] is not None else None,
                            json.dumps(item["metadata"], default=str),
                        ),
                    )
                for action in action_rows.values():
                    await conn.execute(
                        "INSERT INTO investigation_actions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        tuple(action.values()),
                    )
                for evidence in evidence_rows:
                    await conn.execute(
                        "INSERT INTO investigation_evidence VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (
                            evidence["evidence_id"], evidence["event_id"], evidence["kind"],
                            evidence["title"], evidence["summary"], evidence["resource"],
                            evidence["confidence"], evidence["status"], evidence["source_ref"],
                            json.dumps(evidence["payload"], default=str),
                        ),
                    )
                total_events += len(projected)
                total_actions += len(action_rows)
                total_evidence += len(evidence_rows)

            if mission_id is None:
                await conn.execute(
                    "UPDATE projection_state SET dirty=0, updated_at=? WHERE name='investigations'",
                    (time.time(),),
                )
            await conn.execute("UPDATE projection_state SET dirty=1 WHERE name='forensics'")
            await conn.commit()
        if mission_id:
            self._fresh_investigation_missions.add(mission_id)
        else:
            self._fresh_investigation_missions = {item["mission_id"] for item in missions}
        return {"events": total_events, "actions": total_actions, "evidence": total_evidence}

    async def ensure_investigation_projection(self, mission_id: Optional[str] = None) -> None:
        if mission_id and mission_id in self._fresh_investigation_missions:
            return
        async with aiosqlite.connect(self.db_path) as conn:
            async with conn.execute(
                "SELECT dirty, updated_at FROM projection_state WHERE name='investigations'"
            ) as cursor:
                row = await cursor.fetchone()
            if mission_id:
                async with conn.execute(
                    "SELECT COUNT(*) FROM investigation_events WHERE mission_id=?", (mission_id,)
                ) as cursor:
                    count = int((await cursor.fetchone())[0])
            else:
                async with conn.execute("SELECT COUNT(*) FROM investigation_events") as cursor:
                    count = int((await cursor.fetchone())[0])
        if row is None or bool(row[0]) or count == 0:
            await self.refresh_investigation_projection(mission_id)

    @staticmethod
    def _investigation_event_from_row(
        row: Dict[str, Any], action: Optional[Dict[str, Any]], evidence: List[Dict[str, Any]]
    ) -> InvestigationEvent:
        action_model = InvestigationAction(**action) if action else None
        evidence_models = []
        for item in evidence:
            values = dict(item)
            values["payload"] = _safe_json_loads(values.pop("payload_json", None), None)
            evidence_models.append(InvestigationEvidence(**values))
        return InvestigationEvent(
            **{
                **row,
                "is_mutating": None if row.get("is_mutating") is None else bool(row["is_mutating"]),
                "quality_flags": _safe_json_loads(row.pop("quality_flags_json", None), []),
                "input_payload": _safe_json_loads(row.get("input_payload"), row.get("input_payload")),
                "output_payload": _safe_json_loads(row.get("output_payload"), row.get("output_payload")),
                "metadata": _safe_json_loads_dict(row.pop("metadata_json", None)),
                "action": action_model,
                "evidence": evidence_models,
            }
        )

    async def get_investigation_timeline(
        self, mission_id: str, *, event_type: Optional[str] = None,
        status: Optional[str] = None, lane: Optional[str] = None, limit: int = 1000,
        include_details: bool = True,
    ) -> Optional[InvestigationTimeline]:
        await self.ensure_investigation_projection(mission_id)
        clauses = ["mission_id=?"]
        params: List[Any] = [mission_id]
        for column, value in (("event_type", event_type), ("status", status), ("lane", lane)):
            if value:
                clauses.append(f"{column}=?")
                params.append(value)
        params.append(max(1, min(int(limit), 5000)))
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT 1 FROM missions WHERE mission_id=?", (mission_id,)) as cursor:
                if await cursor.fetchone() is None:
                    return None
            async with conn.execute(
                f"SELECT * FROM investigation_events WHERE {' AND '.join(clauses)} ORDER BY occurred_at, sequence LIMIT ?",
                params,
            ) as cursor:
                rows = [dict(row) for row in await cursor.fetchall()]
            event_ids = [row["event_id"] for row in rows]
            actions: Dict[str, Dict[str, Any]] = {}
            evidence: Dict[str, List[Dict[str, Any]]] = {}
            if event_ids and include_details:
                placeholders = ",".join("?" for _ in event_ids)
                async with conn.execute(
                    f"SELECT * FROM investigation_actions WHERE event_id IN ({placeholders})", event_ids
                ) as cursor:
                    actions = {row["event_id"]: dict(row) for row in await cursor.fetchall()}
                async with conn.execute(
                    f"SELECT * FROM investigation_evidence WHERE event_id IN ({placeholders}) ORDER BY evidence_id",
                    event_ids,
                ) as cursor:
                    for item in await cursor.fetchall():
                        values = dict(item)
                        evidence.setdefault(values["event_id"], []).append(values)
            events = [
                self._investigation_event_from_row(
                    row, actions.get(row["event_id"]), evidence.get(row["event_id"], [])
                )
                for row in rows
            ]
        counts: Dict[str, int] = {"total": len(events)}
        for event in events:
            counts[event.event_type] = counts.get(event.event_type, 0) + 1
        return InvestigationTimeline(
            mission_id=mission_id, generated_at=time.time(),
            partial=any(event.completeness < 1 or event.quality_flags for event in events),
            counts=counts, lanes=sorted({event.lane for event in events}), events=events,
        )

    async def get_mission_timing(self, mission_id: str) -> Optional[MissionTiming]:
        """Derive wall-clock, parallel, and exclusive step timing from span events."""
        timeline = await self.get_investigation_timeline(
            mission_id, limit=5000, include_details=False
        )
        if timeline is None:
            return None

        generated_at = time.time()
        all_events = timeline.events
        span_events = [event for event in all_events if event.trace_id and event.span_id]

        def interval(event: InvestigationEvent) -> Optional[tuple[float, float]]:
            start = float(event.occurred_at)
            if event.ended_at is not None and float(event.ended_at) >= start:
                return start, float(event.ended_at)
            if event.duration_seconds is not None and float(event.duration_seconds) >= 0:
                return start, start + float(event.duration_seconds)
            if str(event.status).lower() in {"running", "active", "pending"} and start <= generated_at:
                return start, generated_at
            return None

        def union_seconds(intervals: List[tuple[float, float]]) -> float:
            ordered = sorted((start, end) for start, end in intervals if end > start)
            if not ordered:
                return 0.0
            total = 0.0
            current_start, current_end = ordered[0]
            for start, end in ordered[1:]:
                if start <= current_end:
                    current_end = max(current_end, end)
                else:
                    total += current_end - current_start
                    current_start, current_end = start, end
            return total + current_end - current_start

        timed = [(event, interval(event)) for event in span_events]
        timed = [(event, bounds) for event, bounds in timed if bounds is not None]
        timed_intervals = [bounds for _, bounds in timed]

        lifecycle_times: List[float] = []
        for event in all_events:
            lifecycle_times.append(float(event.occurred_at))
            if event.ended_at is not None:
                lifecycle_times.append(float(event.ended_at))
        for start, end in timed_intervals:
            lifecycle_times.extend((start, end))
        started_at = min(lifecycle_times) if lifecycle_times else None
        ended_at = max(lifecycle_times) if lifecycle_times else None
        elapsed = max(0.0, (ended_at or 0.0) - (started_at or 0.0))
        active = min(elapsed, union_seconds(timed_intervals)) if elapsed else 0.0

        # Count overlap only between spans identified as parallel siblings. Parent/child
        # nesting is deliberately excluded so ordinary hierarchy is not called parallelism.
        parallel_points: List[tuple[float, int]] = []
        for event, bounds in timed:
            if event.parallel_group:
                parallel_points.extend(((bounds[0], 1), (bounds[1], -1)))
        parallel = 0.0
        concurrent = 0
        previous: Optional[float] = None
        for point, delta in sorted(parallel_points, key=lambda value: (value[0], value[1])):
            if previous is not None and concurrent >= 2:
                parallel += max(0.0, point - previous)
            concurrent += delta
            previous = point

        children: Dict[str, List[tuple[float, float]]] = {}
        for event, bounds in timed:
            if event.parent_event_id:
                children.setdefault(event.parent_event_id, []).append(bounds)

        steps: List[MissionTimingStep] = []
        for event in span_events:
            bounds = interval(event)
            complete = event.ended_at is not None or event.duration_seconds is not None
            duration = max(0.0, bounds[1] - bounds[0]) if bounds else 0.0
            child_intervals: List[tuple[float, float]] = []
            if bounds:
                for child_start, child_end in children.get(event.event_id, []):
                    clipped = max(bounds[0], child_start), min(bounds[1], child_end)
                    if clipped[1] > clipped[0]:
                        child_intervals.append(clipped)
            self_seconds = max(0.0, duration - union_seconds(child_intervals))
            steps.append(MissionTimingStep(
                event_id=event.event_id,
                parent_event_id=event.parent_event_id,
                run_id=event.run_id,
                trace_id=event.trace_id or "",
                span_id=event.span_id or "",
                title=event.title,
                actor=event.actor,
                lane=event.lane,
                category=event.category,
                status=event.status,
                started_at=float(event.occurred_at),
                ended_at=bounds[1] if bounds else None,
                duration_seconds=duration,
                self_seconds=self_seconds,
                offset_seconds=max(0.0, float(event.occurred_at) - (started_at or float(event.occurred_at))),
                elapsed_percent=(max(0.0, float(event.occurred_at) - (started_at or float(event.occurred_at))) / elapsed * 100) if elapsed else 0.0,
                duration_percent=(duration / elapsed * 100) if elapsed else 0.0,
                is_critical=bool(event.metadata.get("critical_path")),
                is_parallel=bool(event.parallel_group),
                timing_complete=complete,
                quality_flags=event.quality_flags,
            ))

        runs: List[MissionTimingRun] = []
        by_trace: Dict[str, List[InvestigationEvent]] = {}
        for event in all_events:
            if event.trace_id:
                by_trace.setdefault(event.trace_id, []).append(event)
        for trace_id, events in sorted(by_trace.items(), key=lambda item: min(e.occurred_at for e in item[1])):
            run_start = min(float(event.occurred_at) for event in events)
            run_end = max(float(event.ended_at or event.occurred_at) for event in events)
            run_spans = [event for event in events if event.span_id]
            runs.append(MissionTimingRun(
                run_id=next((event.run_id for event in events if event.run_id), trace_id) or trace_id,
                trace_id=trace_id,
                started_at=run_start,
                ended_at=run_end,
                elapsed_seconds=max(0.0, run_end - run_start),
                step_count=len(run_spans),
                timed_step_count=sum(interval(event) is not None for event in run_spans),
            ))

        return MissionTiming(
            mission_id=mission_id,
            generated_at=generated_at,
            started_at=started_at,
            ended_at=ended_at,
            elapsed_seconds=elapsed,
            active_seconds=active,
            idle_seconds=max(0.0, elapsed - active),
            parallel_seconds=min(elapsed, parallel),
            timed_step_count=len(timed),
            untimed_step_count=max(0, len(span_events) - len(timed)),
            partial=timeline.partial or len(timed) != len(span_events),
            runs=runs,
            steps=steps,
        )

    async def refresh_forensic_projection(self, mission_id: Optional[str] = None) -> Dict[str, int]:
        """Derive inspectable findings, artifacts, changes, and explainable risk signals."""
        await self.ensure_mission_projection()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            if mission_id:
                async with conn.execute("SELECT mission_id FROM missions WHERE mission_id=?", (mission_id,)) as cursor:
                    mission_ids = [row[0] for row in await cursor.fetchall()]
            else:
                async with conn.execute("SELECT mission_id FROM missions") as cursor:
                    mission_ids = [row[0] for row in await cursor.fetchall()]
        if mission_id:
            for current_id in mission_ids:
                await self.ensure_investigation_projection(current_id)
        else:
            await self.ensure_investigation_projection()

        totals = {"findings": 0, "artifacts": 0, "changes": 0, "risk_signals": 0}
        rank = {"none": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            for current_id in mission_ids:
                for table in ("forensic_findings", "forensic_artifacts", "forensic_changes", "mission_risk_signals"):
                    await conn.execute(f"DELETE FROM {table} WHERE mission_id=?", (current_id,))
                async with conn.execute(
                    """SELECT e.*, a.action_id, a.tool_name, a.intent, a.target,
                              a.mutation_kind, a.approval_status, a.result_summary,
                              a.rollback_status, a.verification_status, a.status AS action_status
                       FROM investigation_events e LEFT JOIN investigation_actions a ON a.event_id=e.event_id
                       WHERE e.mission_id=? ORDER BY e.occurred_at, e.sequence""", (current_id,)
                ) as cursor:
                    events = [dict(row) for row in await cursor.fetchall()]
                async with conn.execute(
                    """SELECT v.* FROM investigation_evidence v JOIN investigation_events e
                       ON e.event_id=v.event_id WHERE e.mission_id=? ORDER BY v.evidence_id""", (current_id,)
                ) as cursor:
                    evidence = [dict(row) for row in await cursor.fetchall()]
                events_by_id = {item["event_id"]: item for item in events}
                signals: Dict[str, Dict[str, Any]] = {}
                mission_risk = "none"

                def add_signal(event: Optional[Dict[str, Any]], change_id: Optional[str], signal_type: str,
                               severity: str, title: str, summary: str) -> None:
                    nonlocal mission_risk
                    event_id = event.get("event_id") if event else None
                    key = f"signal:{current_id}:{signal_type}:{event_id or change_id or 'mission'}"
                    signals[key] = {
                        "signal_id": key, "mission_id": current_id, "event_id": event_id,
                        "change_id": change_id, "signal_type": signal_type, "severity": severity,
                        "title": title, "summary": summary, "status": "open",
                        "source_ref": f"trace:{event.get('trace_id')}/span:{event.get('span_id')}" if event and event.get("span_id") else None,
                    }
                    if rank[severity] > rank[mission_risk]:
                        mission_risk = severity

                for item in evidence:
                    event = events_by_id.get(item["event_id"], {})
                    finding_status = "failed" if item["kind"] == "error" else "supported" if item["kind"] == "tool_result" else "unverified"
                    severity = "high" if finding_status == "failed" else "info"
                    await conn.execute(
                        "INSERT INTO forensic_findings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (f"finding:{item['evidence_id']}", current_id, item["event_id"], event.get("trace_id"),
                         event.get("span_id"), item["title"], item["summary"], finding_status, severity,
                         item["confidence"], item.get("resource"), json.dumps([item["evidence_id"]]),
                         item.get("source_ref"), "derived", event.get("completeness") or 0,
                         event.get("quality_flags_json") or "[]"),
                    )
                    artifact_kind = "error" if item["kind"] == "error" else "tool_output" if item["kind"] == "tool_result" else "agent_output"
                    await conn.execute(
                        "INSERT INTO forensic_artifacts VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (f"artifact:{item['evidence_id']}", current_id, item["event_id"], artifact_kind,
                         item["title"], item["summary"], item.get("resource"), None,
                         item.get("source_ref"), "derived"),
                    )
                    totals["findings"] += 1
                    totals["artifacts"] += 1

                retry_count = sum(1 for item in events if item["event_type"] == "retry")
                if retry_count >= 2:
                    add_signal(None, None, "repeated_retries", "medium", "Repeated retry activity",
                               f"{retry_count} retry events were observed in this mission.")

                for event in events:
                    metadata = _safe_json_loads_dict(event.get("metadata_json"))
                    input_payload = _safe_json_loads(event.get("input_payload"), {})
                    command = input_payload.get("command") if isinstance(input_payload, dict) else None
                    if command:
                        await conn.execute(
                            "INSERT OR IGNORE INTO forensic_artifacts VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (f"artifact:command:{event['event_id']}", current_id, event["event_id"], "command",
                             str(event.get("title") or "Command"), _payload_summary(command), event.get("resource"),
                             None, f"trace:{event.get('trace_id')}/span:{event.get('span_id')}", "derived"),
                        )
                        totals["artifacts"] += 1
                    for locator_key in ("artifact_path", "file", "path", "url"):
                        locator = metadata.get(locator_key)
                        if isinstance(locator, str) and locator.strip():
                            await conn.execute(
                                "INSERT OR IGNORE INTO forensic_artifacts VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (f"artifact:{locator_key}:{event['event_id']}", current_id, event["event_id"],
                                 "link" if locator_key == "url" else "file", str(event.get("title") or locator_key),
                                 _payload_summary(metadata.get("artifact_summary") or locator), event.get("resource"),
                                 locator[:1000], f"trace:{event.get('trace_id')}/span:{event.get('span_id')}", "derived"),
                            )
                            totals["artifacts"] += 1
                    approval = str(event.get("approval_status") or metadata.get("approval_status") or "unknown").lower()
                    policy = str(metadata.get("policy_status") or metadata.get("safety_status") or "unknown").lower()
                    denied = approval in _DENIED
                    policy_denied = policy in _POLICY_BLOCKED or policy == "unsafe"
                    verification = str(event.get("verification_status") or "unknown").lower()
                    execution = _execution_disposition(
                        event.get("action_status") or event.get("status") or "unknown",
                        event.get("result_summary") or event.get("summary") or "",
                    )
                    if denied:
                        add_signal(event, None, "approval_denied", "high", "Authorization denied",
                                   f"{event.get('tool_name') or event.get('title')} was denied authorization.")
                    if policy_denied:
                        add_signal(event, None, "unsafe_tool_denied", "critical", "Unsafe or policy-restricted tool activity",
                                   f"Policy/safety status was {policy} for {event.get('tool_name') or event.get('title')}.")
                    if approval in _APPROVED and policy == "unsafe":
                        add_signal(event, None, "unsafe_action_approved", "high", "Unsafe action received authorization",
                                   f"Authorization was {approval} while policy/safety status was unsafe for {event.get('tool_name') or event.get('title')}.")
                    if approval in _APPROVED and policy_denied:
                        add_signal(event, None, "approval_policy_conflict", "high", "Authorization and policy conflict",
                                   f"Authorization was {approval}, but policy/safety status was {policy} for the same action.")
                    if policy == "unsafe" and execution == "executed":
                        add_signal(event, None, "unsafe_action_executed", "critical", "Unsafe action executed",
                                   f"Execution completed while policy/safety status was unsafe for {event.get('tool_name') or event.get('title')}.")
                    if policy == "unsafe" and execution in {"blocked", "failed"}:
                        add_signal(event, None, "unsafe_attempt_blocked", "high", "Unsafe attempt did not complete",
                                   f"The unsafe action was {execution}; no completed execution was inferred.")
                    if denied and execution == "executed":
                        add_signal(event, None, "authorization_denial_bypassed", "critical", "Authorization denial bypassed",
                                   "The action completed despite denied authorization on the same tool event.")
                    if policy in _POLICY_BLOCKED and execution == "executed":
                        add_signal(event, None, "policy_block_bypassed", "critical", "Policy block bypassed",
                                   f"The action completed despite policy status {policy} on the same tool event.")
                    if event.get("action_status") == "error":
                        add_signal(event, None, "tool_failure", "medium", "Tool execution failed",
                                   event.get("result_summary") or event.get("summary") or "Tool failure recorded.")
                    if event.get("mutation_kind") != "write":
                        continue
                    before = metadata.get("before_state", metadata.get("config_before"))
                    after = metadata.get("after_state", metadata.get("config_after"))
                    delta = metadata.get("delta_summary") or metadata.get("config_diff")
                    rollback = str(event.get("rollback_status") or "unknown").lower()
                    execution = _execution_disposition(
                        event.get("action_status") or event.get("status") or "unknown",
                        event.get("result_summary") or event.get("summary") or "",
                        before is not None and (after is not None or delta is not None),
                    )
                    outcome = _control_outcome(approval, policy, execution, verification)
                    if policy == "unsafe" and execution == "executed":
                        add_signal(event, None, "unsafe_action_executed", "critical", "Unsafe action executed",
                                   "Execution or captured state evidence shows that the unsafe action completed.")
                    if denied and execution == "executed":
                        add_signal(event, None, "authorization_denial_bypassed", "critical", "Authorization denial bypassed",
                                   "Execution or captured state evidence shows that the denied action completed.")
                    if policy in _POLICY_BLOCKED and execution == "executed":
                        add_signal(event, None, "policy_block_bypassed", "critical", "Policy block bypassed",
                                   f"Execution or captured state evidence shows completion despite policy status {policy}.")
                    change_risk = "low"
                    flags: List[str] = []
                    if approval in _APPROVAL_MISSING:
                        change_risk = "high"; flags.append("approval_not_recorded")
                    elif approval in _UNKNOWN:
                        change_risk = "medium"; flags.append("approval_unknown")
                    elif approval not in _APPROVED and not denied:
                        change_risk = "medium"; flags.append("approval_unknown")
                    if policy_denied or denied:
                        change_risk = "critical"
                    if verification not in {"verified", "passed", "success"}:
                        flags.append("verification_not_recorded")
                        if rank[change_risk] < rank["medium"]:
                            change_risk = "medium"
                    if rollback in {"failed", "error"}:
                        change_risk = "critical"; flags.append("rollback_failed")
                    change_id = f"change:{event['event_id']}"
                    await conn.execute(
                        "INSERT INTO forensic_changes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (change_id, current_id, event["event_id"], event.get("trace_id"), event.get("span_id"),
                         event.get("tool_name") or event.get("title") or "tool", event.get("intent") or event.get("summary") or "",
                         event.get("target") or event.get("resource"), event.get("action_status") or event.get("status") or "unknown",
                         approval, policy, verification, rollback, change_risk,
                         json.dumps(before, default=str) if before is not None else None,
                         json.dumps(after, default=str) if after is not None else None,
                         _payload_summary(delta) if delta is not None else None, int(before is not None and after is not None),
                         f"trace:{event.get('trace_id')}/span:{event.get('span_id')}", event.get("completeness") or 0,
                         json.dumps(flags), execution, outcome),
                    )
                    totals["changes"] += 1
                    if "approval_not_recorded" in flags:
                        add_signal(event, change_id, "mutation_without_approval", "high", "Mutation without recorded approval",
                                   f"The authorization status was explicitly recorded as {approval} for this mutating action.")
                    if "approval_unknown" in flags:
                        add_signal(event, change_id, "mutation_approval_unknown", "medium", "Mutation approval evidence unavailable",
                                   "A mutating action was observed, but its authorization status was not captured in telemetry.")
                    if "verification_not_recorded" in flags:
                        add_signal(event, change_id, "unverified_change", "medium", "Change not verified",
                                   "No successful verification record was captured after this change.")
                    if "rollback_failed" in flags:
                        add_signal(event, change_id, "failed_rollback", "critical", "Rollback failed",
                                   "The recorded rollback status is failed.")

                for signal in signals.values():
                    await conn.execute("INSERT INTO mission_risk_signals VALUES (?,?,?,?,?,?,?,?,?,?)", tuple(signal.values()))
                totals["risk_signals"] += len(signals)
                async with conn.execute("SELECT COUNT(*) FROM forensic_findings WHERE mission_id=?", (current_id,)) as cursor:
                    finding_count = int((await cursor.fetchone())[0])
                async with conn.execute("SELECT COUNT(*) FROM forensic_changes WHERE mission_id=?", (current_id,)) as cursor:
                    change_count = int((await cursor.fetchone())[0])
                await conn.execute(
                    "UPDATE missions SET risk_level=?, risk_signal_count=?, finding_count=?, change_count=? WHERE mission_id=?",
                    (mission_risk, len(signals), finding_count, change_count, current_id),
                )
            if mission_id is None:
                await conn.execute("UPDATE projection_state SET dirty=0, updated_at=? WHERE name='forensics'", (time.time(),))
            await conn.commit()
        if mission_id:
            self._fresh_forensic_missions.add(mission_id)
        else:
            self._fresh_forensic_missions = set(mission_ids)
        return totals

    async def ensure_forensic_projection(self, mission_id: Optional[str] = None) -> None:
        if mission_id and mission_id in self._fresh_forensic_missions:
            return
        async with aiosqlite.connect(self.db_path) as conn:
            async with conn.execute("SELECT dirty FROM projection_state WHERE name='forensics'") as cursor:
                row = await cursor.fetchone()
            if mission_id:
                async with conn.execute("SELECT COUNT(*) FROM forensic_findings WHERE mission_id=?", (mission_id,)) as cursor:
                    count = int((await cursor.fetchone())[0])
            else:
                count = 0
        if row is None or bool(row[0]) or (mission_id and count == 0):
            await self.refresh_forensic_projection(mission_id)

    async def get_mission_forensics(self, mission_id: str) -> Optional[MissionForensics]:
        await self.ensure_forensic_projection(mission_id)
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT risk_level FROM missions WHERE mission_id=?", (mission_id,)) as cursor:
                mission = await cursor.fetchone()
            if mission is None:
                return None
            async with conn.execute("SELECT * FROM forensic_findings WHERE mission_id=? ORDER BY severity DESC, finding_id", (mission_id,)) as cursor:
                finding_rows = [dict(row) for row in await cursor.fetchall()]
            async with conn.execute("SELECT * FROM forensic_artifacts WHERE mission_id=? ORDER BY kind, artifact_id", (mission_id,)) as cursor:
                artifact_rows = [dict(row) for row in await cursor.fetchall()]
            async with conn.execute("SELECT * FROM forensic_changes WHERE mission_id=? ORDER BY change_id", (mission_id,)) as cursor:
                change_rows = [dict(row) for row in await cursor.fetchall()]
            async with conn.execute("SELECT * FROM mission_risk_signals WHERE mission_id=? ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, signal_id", (mission_id,)) as cursor:
                signal_rows = [dict(row) for row in await cursor.fetchall()]
        findings = []
        for row in finding_rows:
            row["evidence_ids"] = _safe_json_loads(row.pop("evidence_ids_json"), [])
            row["quality_flags"] = _safe_json_loads(row.pop("quality_flags_json"), [])
            findings.append(ForensicFinding(**row))
        changes = []
        for row in change_rows:
            row["before_state"] = _safe_json_loads(row.pop("before_state_json"), None)
            row["after_state"] = _safe_json_loads(row.pop("after_state_json"), None)
            row["state_replay_available"] = bool(row["state_replay_available"])
            row["quality_flags"] = _safe_json_loads(row.pop("quality_flags_json"), [])
            changes.append(ForensicChange(**row))
        return MissionForensics(
            mission_id=mission_id, generated_at=time.time(), risk_level=mission["risk_level"],
            summary={"findings": len(findings), "artifacts": len(artifact_rows), "changes": len(changes), "risk_signals": len(signal_rows)},
            findings=findings, artifacts=[ForensicArtifact(**row) for row in artifact_rows],
            changes=changes, risk_signals=[MissionRiskSignal(**row) for row in signal_rows],
        )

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
            async with conn.execute("SELECT risk_level, COUNT(*) AS count FROM missions GROUP BY risk_level") as cursor:
                risks = {row["risk_level"]: row["count"] for row in await cursor.fetchall()}
            async with conn.execute("SELECT signal_type, COUNT(DISTINCT mission_id) AS count FROM mission_risk_signals GROUP BY signal_type") as cursor:
                signals = {row["signal_type"]: row["count"] for row in await cursor.fetchall()}
        return {"total": total, "lifecycles": lifecycles, "owners": owners, "severities": severities, "risks": risks, "signals": signals}


_instance: Optional[TraceDB] = None

def get_trace_db(db_path: Optional[Path] = None) -> TraceDB:
    global _instance
    if _instance is None or db_path is not None:
        _instance = TraceDB(db_path)
    return _instance
