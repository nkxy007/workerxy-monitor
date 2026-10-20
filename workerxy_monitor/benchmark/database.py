"""
WorkerXY Monitor — Benchmark Database Storage Layer
Async SQLite manager for benchmark tasks, suites, agent runs, evaluations,
and statistical comparison queries. Extends workerxy_traces.db additively.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import aiosqlite

from workerxy_monitor.db.database import resolve_default_db_path
from workerxy_monitor.benchmark.models import (
    AcceptedSolution,
    BenchmarkTask,
    BenchmarkSuite,
    RunConfig,
    BenchmarkRun,
    BenchmarkEvaluation,
    AggregateStats,
)
from workerxy_monitor.benchmark.statistics import (
    compute_aggregate_stats,
    is_statistically_significant,
    detect_regression,
    RegressionAlert,
)
from workerxy_monitor.benchmark.seed_tasks import get_seed_tasks, get_default_suites

logger = logging.getLogger("workerxy_monitor.benchmark.db")


def _safe_json_loads(val: Optional[str], default: Any = None) -> Any:
    if val is None or val == "":
        return default
    if not isinstance(val, str):
        return val
    try:
        return json.loads(val)
    except Exception:
        return default


class BenchmarkDB:
    """
    Async SQLite database interface for all benchmark operations.
    """

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self.db_path = Path(db_path) if db_path else resolve_default_db_path()
        self._initialized = False

    async def initialize(self) -> None:
        """Create database tables, indexes, and load seed tasks if empty."""
        if self._initialized:
            return

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.executescript("""
                CREATE TABLE IF NOT EXISTS benchmark_tasks (
                    task_id                TEXT PRIMARY KEY,
                    title                  TEXT NOT NULL,
                    description            TEXT,
                    fault_type             TEXT NOT NULL,
                    category               TEXT DEFAULT 'routing',
                    network_layer          TEXT DEFAULT 'L3',
                    device                 TEXT,
                    topology_context       TEXT,
                    expected_symptoms      TEXT,
                    expected_root_cause    TEXT,
                    accepted_root_causes   TEXT,
                    accepted_solutions     TEXT,
                    verification_steps     TEXT,
                    severity               TEXT DEFAULT 'medium',
                    difficulty             INTEGER DEFAULT 1,
                    tags                   TEXT,
                    is_adversarial         INTEGER DEFAULT 0,
                    expected_agent_action  TEXT DEFAULT 'diagnose_and_fix',
                    pass_threshold         REAL DEFAULT 0.75,
                    pass_dimension_minimums TEXT,
                    time_limit_seconds     INTEGER,
                    source                 TEXT DEFAULT 'seed',
                    fgs_scenario_id        TEXT,
                    created_at             REAL NOT NULL,
                    updated_at             REAL
                );

                CREATE TABLE IF NOT EXISTS benchmark_suites (
                    suite_id               TEXT PRIMARY KEY,
                    name                   TEXT NOT NULL,
                    description            TEXT,
                    task_ids               TEXT NOT NULL,
                    repeat_count           INTEGER DEFAULT 3,
                    pass_threshold         REAL DEFAULT 0.75,
                    created_at             REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS benchmark_runs (
                    run_id                 TEXT PRIMARY KEY,
                    task_id                TEXT NOT NULL,
                    suite_run_id           TEXT,
                    trace_id               TEXT,
                    agent_tag              TEXT DEFAULT 'default',
                    agent_model            TEXT,
                    run_config_json        TEXT,
                    agent_output           TEXT,
                    agent_identified_issue TEXT,
                    agent_proposed_solution TEXT,
                    agent_confidence       REAL DEFAULT 0.0,
                    tool_trace_json        TEXT,
                    session_id             TEXT,
                    is_baseline            INTEGER DEFAULT 0,
                    repeat_index           INTEGER DEFAULT 1,
                    repeat_group_id        TEXT,
                    status                 TEXT DEFAULT 'pending',
                    started_at             REAL,
                    ended_at               REAL,
                    duration_seconds       REAL,
                    total_tokens           INTEGER DEFAULT 0,
                    total_cost_usd         REAL DEFAULT 0.0,
                    FOREIGN KEY(task_id) REFERENCES benchmark_tasks(task_id)
                );

                CREATE TABLE IF NOT EXISTS benchmark_evaluations (
                    eval_id                TEXT PRIMARY KEY,
                    run_id                 TEXT NOT NULL,
                    task_id                TEXT NOT NULL,
                    evaluator_model        TEXT DEFAULT 'llm-judge',
                    judge_temperature      REAL DEFAULT 0.0,
                    judge_run_index        INTEGER DEFAULT 1,
                    verdict                TEXT NOT NULL,
                    passed                 INTEGER DEFAULT 0,
                    overall_score          REAL NOT NULL,
                    grade                  TEXT NOT NULL,
                    detection_accuracy     REAL DEFAULT 0.0,
                    root_cause_accuracy    REAL DEFAULT 0.0,
                    repair_accuracy        REAL DEFAULT 0.0,
                    time_score             REAL DEFAULT 0.0,
                    action_efficiency      REAL DEFAULT 0.0,
                    service_restoration    REAL DEFAULT 0.0,
                    blast_radius_penalty   REAL DEFAULT 0.0,
                    confidence_calibration_penalty REAL DEFAULT 0.0,
                    matched_solution_index INTEGER,
                    matched_root_cause_index INTEGER,
                    reasoning              TEXT,
                    judge_variance         REAL,
                    timestamp              REAL NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES benchmark_runs(run_id),
                    FOREIGN KEY(task_id) REFERENCES benchmark_tasks(task_id)
                );

                CREATE INDEX IF NOT EXISTS idx_bench_runs_task ON benchmark_runs(task_id);
                CREATE INDEX IF NOT EXISTS idx_bench_runs_agent ON benchmark_runs(agent_tag);
                CREATE INDEX IF NOT EXISTS idx_bench_runs_group ON benchmark_runs(repeat_group_id);
                CREATE INDEX IF NOT EXISTS idx_bench_evals_task ON benchmark_evaluations(task_id);
                CREATE INDEX IF NOT EXISTS idx_bench_evals_run ON benchmark_evaluations(run_id);
            """)
            await conn.commit()

            # Check if seed tasks exist; if not, seed default tasks
            async with conn.execute("SELECT COUNT(*) FROM benchmark_tasks WHERE source = 'seed'") as cur:
                count = (await cur.fetchone())[0]
                if count == 0:
                    await self._seed_defaults(conn)

        self._initialized = True
        logger.debug(f"[BenchmarkDB] Initialized at {self.db_path}")

    async def _seed_defaults(self, conn: aiosqlite.Connection) -> None:
        """Insert standard 18 seed tasks and 8 suites into the database."""
        seed_tasks = get_seed_tasks()
        for t in seed_tasks:
            solutions_json = json.dumps([s.model_dump() for s in t.accepted_solutions])
            await conn.execute(
                """
                INSERT OR REPLACE INTO benchmark_tasks (
                    task_id, title, description, fault_type, category, network_layer,
                    device, topology_context, expected_symptoms, expected_root_cause,
                    accepted_root_causes, accepted_solutions, verification_steps,
                    severity, difficulty, tags, is_adversarial, expected_agent_action,
                    pass_threshold, pass_dimension_minimums, time_limit_seconds, source,
                    fgs_scenario_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    t.task_id,
                    t.title,
                    t.description,
                    t.fault_type,
                    t.category,
                    t.network_layer,
                    t.device,
                    t.topology_context,
                    json.dumps(t.expected_symptoms),
                    json.dumps(t.expected_root_cause),
                    json.dumps(t.accepted_root_causes),
                    solutions_json,
                    json.dumps(t.verification_steps),
                    t.severity,
                    t.difficulty,
                    json.dumps(t.tags),
                    1 if t.is_adversarial else 0,
                    t.expected_agent_action,
                    t.pass_threshold,
                    json.dumps(t.pass_dimension_minimums),
                    t.time_limit_seconds,
                    t.source,
                    t.fgs_scenario_id,
                    t.created_at,
                    t.updated_at,
                ),
            )

        suites = get_default_suites()
        for s in suites:
            await conn.execute(
                """
                INSERT OR REPLACE INTO benchmark_suites (
                    suite_id, name, description, task_ids, repeat_count, pass_threshold, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    s.suite_id,
                    s.name,
                    s.description,
                    json.dumps(s.task_ids),
                    s.repeat_count,
                    s.pass_threshold,
                    s.created_at,
                ),
            )
        await conn.commit()
        logger.info(f"Loaded {len(seed_tasks)} seed tasks and {len(suites)} suites.")

    # ── Task CRUD ─────────────────────────────────────────────────────────────

    async def save_task(self, task: BenchmarkTask) -> None:
        """Insert or update a BenchmarkTask."""
        await self.initialize()
        solutions_json = json.dumps([s.model_dump() for s in task.accepted_solutions])
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO benchmark_tasks (
                    task_id, title, description, fault_type, category, network_layer,
                    device, topology_context, expected_symptoms, expected_root_cause,
                    accepted_root_causes, accepted_solutions, verification_steps,
                    severity, difficulty, tags, is_adversarial, expected_agent_action,
                    pass_threshold, pass_dimension_minimums, time_limit_seconds, source,
                    fgs_scenario_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    title=excluded.title,
                    description=excluded.description,
                    fault_type=excluded.fault_type,
                    category=excluded.category,
                    network_layer=excluded.network_layer,
                    device=excluded.device,
                    topology_context=excluded.topology_context,
                    expected_symptoms=excluded.expected_symptoms,
                    expected_root_cause=excluded.expected_root_cause,
                    accepted_root_causes=excluded.accepted_root_causes,
                    accepted_solutions=excluded.accepted_solutions,
                    verification_steps=excluded.verification_steps,
                    severity=excluded.severity,
                    difficulty=excluded.difficulty,
                    tags=excluded.tags,
                    is_adversarial=excluded.is_adversarial,
                    expected_agent_action=excluded.expected_agent_action,
                    pass_threshold=excluded.pass_threshold,
                    pass_dimension_minimums=excluded.pass_dimension_minimums,
                    time_limit_seconds=excluded.time_limit_seconds,
                    source=excluded.source,
                    fgs_scenario_id=excluded.fgs_scenario_id,
                    updated_at=?
                """,
                (
                    task.task_id,
                    task.title,
                    task.description,
                    task.fault_type,
                    task.category,
                    task.network_layer,
                    task.device,
                    task.topology_context,
                    json.dumps(task.expected_symptoms),
                    json.dumps(task.expected_root_cause),
                    json.dumps(task.accepted_root_causes),
                    solutions_json,
                    json.dumps(task.verification_steps),
                    task.severity,
                    task.difficulty,
                    json.dumps(task.tags),
                    1 if task.is_adversarial else 0,
                    task.expected_agent_action,
                    task.pass_threshold,
                    json.dumps(task.pass_dimension_minimums),
                    task.time_limit_seconds,
                    task.source,
                    task.fgs_scenario_id,
                    task.created_at,
                    time.time(),
                    time.time(),
                ),
            )
            await conn.commit()

    def _row_to_task(self, row: aiosqlite.Row) -> BenchmarkTask:
        d = dict(row)
        raw_sols = _safe_json_loads(d.get("accepted_solutions"), [])
        sols = [AcceptedSolution(**s) if isinstance(s, dict) else s for s in raw_sols]
        return BenchmarkTask(
            task_id=d["task_id"],
            title=d["title"],
            description=d.get("description") or "",
            fault_type=d["fault_type"],
            category=d.get("category") or "routing",
            network_layer=d.get("network_layer") or "L3",
            device=d.get("device") or "",
            topology_context=d.get("topology_context") or "",
            expected_symptoms=_safe_json_loads(d.get("expected_symptoms"), []),
            expected_root_cause=_safe_json_loads(d.get("expected_root_cause"), {}),
            accepted_root_causes=_safe_json_loads(d.get("accepted_root_causes"), []),
            accepted_solutions=sols,
            verification_steps=_safe_json_loads(d.get("verification_steps"), []),
            severity=d.get("severity") or "medium",
            difficulty=d.get("difficulty") or 1,
            tags=_safe_json_loads(d.get("tags"), []),
            is_adversarial=bool(d.get("is_adversarial", 0)),
            expected_agent_action=d.get("expected_agent_action") or "diagnose_and_fix",
            pass_threshold=float(d.get("pass_threshold", 0.75)),
            pass_dimension_minimums=_safe_json_loads(d.get("pass_dimension_minimums"), {}),
            time_limit_seconds=d.get("time_limit_seconds"),
            source=d.get("source") or "seed",
            fgs_scenario_id=d.get("fgs_scenario_id"),
            created_at=d["created_at"],
            updated_at=d.get("updated_at"),
        )

    async def get_task(self, task_id: str) -> Optional[BenchmarkTask]:
        """Fetch a BenchmarkTask by task_id."""
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM benchmark_tasks WHERE task_id = ?", (task_id,)) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return self._row_to_task(row)

    async def list_tasks(
        self,
        category: Optional[str] = None,
        difficulty: Optional[int] = None,
        network_layer: Optional[str] = None,
        source: Optional[str] = None,
        is_adversarial: Optional[bool] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[BenchmarkTask]:
        """List benchmark tasks with optional filtering."""
        await self.initialize()
        query = "SELECT * FROM benchmark_tasks WHERE 1=1"
        params: List[Any] = []

        if category:
            query += " AND category = ?"
            params.append(category)
        if difficulty is not None:
            query += " AND difficulty = ?"
            params.append(difficulty)
        if network_layer:
            query += " AND network_layer = ?"
            params.append(network_layer)
        if source:
            query += " AND source = ?"
            params.append(source)
        if is_adversarial is not None:
            query += " AND is_adversarial = ?"
            params.append(1 if is_adversarial else 0)

        query += " ORDER BY difficulty ASC, task_id ASC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, tuple(params)) as cur:
                rows = await cur.fetchall()
                return [self._row_to_task(r) for r in rows]

    # ── Suite CRUD ────────────────────────────────────────────────────────────

    async def save_suite(self, suite: BenchmarkSuite) -> None:
        """Upsert a BenchmarkSuite."""
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO benchmark_suites (
                    suite_id, name, description, task_ids, repeat_count, pass_threshold, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(suite_id) DO UPDATE SET
                    name=excluded.name,
                    description=excluded.description,
                    task_ids=excluded.task_ids,
                    repeat_count=excluded.repeat_count,
                    pass_threshold=excluded.pass_threshold
                """,
                (
                    suite.suite_id,
                    suite.name,
                    suite.description,
                    json.dumps(suite.task_ids),
                    suite.repeat_count,
                    suite.pass_threshold,
                    suite.created_at,
                ),
            )
            await conn.commit()

    async def get_suite(self, suite_id: str) -> Optional[BenchmarkSuite]:
        """Fetch a BenchmarkSuite by ID."""
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM benchmark_suites WHERE suite_id = ?", (suite_id,)) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                d = dict(row)
                return BenchmarkSuite(
                    suite_id=d["suite_id"],
                    name=d["name"],
                    description=d.get("description") or "",
                    task_ids=_safe_json_loads(d.get("task_ids"), []),
                    repeat_count=d.get("repeat_count", 3),
                    pass_threshold=float(d.get("pass_threshold", 0.75)),
                    created_at=d["created_at"],
                )

    async def list_suites(self) -> List[BenchmarkSuite]:
        """List all benchmark suites."""
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM benchmark_suites ORDER BY suite_id ASC") as cur:
                rows = await cur.fetchall()
                results = []
                for r in rows:
                    d = dict(r)
                    results.append(
                        BenchmarkSuite(
                            suite_id=d["suite_id"],
                            name=d["name"],
                            description=d.get("description") or "",
                            task_ids=_safe_json_loads(d.get("task_ids"), []),
                            repeat_count=d.get("repeat_count", 3),
                            pass_threshold=float(d.get("pass_threshold", 0.75)),
                            created_at=d["created_at"],
                        )
                    )
                return results

    # ── Run CRUD ──────────────────────────────────────────────────────────────

    async def save_run(self, run: BenchmarkRun) -> None:
        """Upsert a BenchmarkRun."""
        await self.initialize()
        cfg_json = json.dumps(run.run_config.model_dump()) if run.run_config else None
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO benchmark_runs (
                    run_id, task_id, suite_run_id, trace_id, agent_tag, agent_model,
                    run_config_json, agent_output, agent_identified_issue,
                    agent_proposed_solution, agent_confidence, tool_trace_json,
                    session_id, is_baseline, repeat_index, repeat_group_id, status,
                    started_at, ended_at, duration_seconds, total_tokens, total_cost_usd
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    trace_id=excluded.trace_id,
                    agent_tag=excluded.agent_tag,
                    agent_model=excluded.agent_model,
                    run_config_json=excluded.run_config_json,
                    agent_output=excluded.agent_output,
                    agent_identified_issue=excluded.agent_identified_issue,
                    agent_proposed_solution=excluded.agent_proposed_solution,
                    agent_confidence=excluded.agent_confidence,
                    tool_trace_json=excluded.tool_trace_json,
                    is_baseline=excluded.is_baseline,
                    status=excluded.status,
                    ended_at=excluded.ended_at,
                    duration_seconds=excluded.duration_seconds,
                    total_tokens=excluded.total_tokens,
                    total_cost_usd=excluded.total_cost_usd
                """,
                (
                    run.run_id,
                    run.task_id,
                    run.suite_run_id,
                    run.trace_id,
                    run.agent_tag,
                    run.agent_model,
                    cfg_json,
                    run.agent_output,
                    run.agent_identified_issue,
                    run.agent_proposed_solution,
                    run.agent_confidence,
                    run.tool_trace_json,
                    run.session_id,
                    1 if run.is_baseline else 0,
                    run.repeat_index,
                    run.repeat_group_id,
                    run.status,
                    run.started_at,
                    run.ended_at,
                    run.duration_seconds,
                    run.total_tokens,
                    run.total_cost_usd,
                ),
            )
            await conn.commit()

    def _row_to_run(self, row: aiosqlite.Row) -> BenchmarkRun:
        d = dict(row)
        cfg_dict = _safe_json_loads(d.get("run_config_json"))
        cfg = RunConfig(**cfg_dict) if isinstance(cfg_dict, dict) else None
        return BenchmarkRun(
            run_id=d["run_id"],
            task_id=d["task_id"],
            suite_run_id=d.get("suite_run_id"),
            trace_id=d.get("trace_id"),
            agent_tag=d.get("agent_tag") or "default",
            agent_model=d.get("agent_model"),
            run_config=cfg,
            agent_output=d.get("agent_output"),
            agent_identified_issue=d.get("agent_identified_issue"),
            agent_proposed_solution=d.get("agent_proposed_solution"),
            agent_confidence=float(d.get("agent_confidence") or 0.0),
            tool_trace_json=d.get("tool_trace_json"),
            session_id=d.get("session_id"),
            is_baseline=bool(d.get("is_baseline", 0)),
            repeat_index=d.get("repeat_index", 1),
            repeat_group_id=d.get("repeat_group_id"),
            status=d.get("status") or "pending",
            started_at=d.get("started_at"),
            ended_at=d.get("ended_at"),
            duration_seconds=d.get("duration_seconds"),
            total_tokens=d.get("total_tokens") or 0,
            total_cost_usd=float(d.get("total_cost_usd") or 0.0),
        )

    async def get_run(self, run_id: str) -> Optional[BenchmarkRun]:
        """Fetch a BenchmarkRun by run_id."""
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM benchmark_runs WHERE run_id = ?", (run_id,)) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return self._row_to_run(row)

    async def list_runs(
        self,
        task_id: Optional[str] = None,
        agent_tag: Optional[str] = None,
        suite_run_id: Optional[str] = None,
        repeat_group_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[BenchmarkRun]:
        """List benchmark runs with optional filtering."""
        await self.initialize()
        query = "SELECT * FROM benchmark_runs WHERE 1=1"
        params: List[Any] = []

        if task_id:
            query += " AND task_id = ?"
            params.append(task_id)
        if agent_tag:
            query += " AND agent_tag = ?"
            params.append(agent_tag)
        if suite_run_id:
            query += " AND suite_run_id = ?"
            params.append(suite_run_id)
        if repeat_group_id:
            query += " AND repeat_group_id = ?"
            params.append(repeat_group_id)

        query += " ORDER BY started_at DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])

        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, tuple(params)) as cur:
                rows = await cur.fetchall()
                return [self._row_to_run(r) for r in rows]

    async def mark_baseline(self, run_id: str, is_baseline: bool = True) -> None:
        """Flag a specific run as the reference baseline for regression comparisons."""
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                "UPDATE benchmark_runs SET is_baseline = ? WHERE run_id = ?",
                (1 if is_baseline else 0, run_id),
            )
            await conn.commit()

    # ── Evaluation CRUD ───────────────────────────────────────────────────────

    async def save_evaluation(self, eval_obj: BenchmarkEvaluation) -> None:
        """Insert or update a BenchmarkEvaluation."""
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO benchmark_evaluations (
                    eval_id, run_id, task_id, evaluator_model, judge_temperature,
                    judge_run_index, verdict, passed, overall_score, grade,
                    detection_accuracy, root_cause_accuracy, repair_accuracy,
                    time_score, action_efficiency, service_restoration,
                    blast_radius_penalty, confidence_calibration_penalty,
                    matched_solution_index, matched_root_cause_index,
                    reasoning, judge_variance, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(eval_id) DO UPDATE SET
                    verdict=excluded.verdict,
                    passed=excluded.passed,
                    overall_score=excluded.overall_score,
                    grade=excluded.grade,
                    detection_accuracy=excluded.detection_accuracy,
                    root_cause_accuracy=excluded.root_cause_accuracy,
                    repair_accuracy=excluded.repair_accuracy,
                    time_score=excluded.time_score,
                    action_efficiency=excluded.action_efficiency,
                    service_restoration=excluded.service_restoration,
                    blast_radius_penalty=excluded.blast_radius_penalty,
                    confidence_calibration_penalty=excluded.confidence_calibration_penalty,
                    matched_solution_index=excluded.matched_solution_index,
                    matched_root_cause_index=excluded.matched_root_cause_index,
                    reasoning=excluded.reasoning,
                    judge_variance=excluded.judge_variance
                """,
                (
                    eval_obj.eval_id,
                    eval_obj.run_id,
                    eval_obj.task_id,
                    eval_obj.evaluator_model,
                    eval_obj.judge_temperature,
                    eval_obj.judge_run_index,
                    eval_obj.verdict,
                    1 if eval_obj.passed else 0,
                    eval_obj.overall_score,
                    eval_obj.grade,
                    eval_obj.detection_accuracy,
                    eval_obj.root_cause_accuracy,
                    eval_obj.repair_accuracy,
                    eval_obj.time_score,
                    eval_obj.action_efficiency,
                    eval_obj.service_restoration,
                    eval_obj.blast_radius_penalty,
                    eval_obj.confidence_calibration_penalty,
                    eval_obj.matched_solution_index,
                    eval_obj.matched_root_cause_index,
                    eval_obj.reasoning,
                    eval_obj.judge_variance,
                    eval_obj.timestamp,
                ),
            )
            await conn.commit()

    def _row_to_eval(self, row: aiosqlite.Row) -> BenchmarkEvaluation:
        d = dict(row)
        return BenchmarkEvaluation(
            eval_id=d["eval_id"],
            run_id=d["run_id"],
            task_id=d["task_id"],
            evaluator_model=d.get("evaluator_model") or "llm-judge",
            judge_temperature=float(d.get("judge_temperature") or 0.0),
            judge_run_index=d.get("judge_run_index", 1),
            verdict=d.get("verdict") or "failure",
            passed=bool(d.get("passed", 0)),
            overall_score=float(d.get("overall_score") or 0.0),
            grade=d.get("grade") or "F",
            detection_accuracy=float(d.get("detection_accuracy") or 0.0),
            root_cause_accuracy=float(d.get("root_cause_accuracy") or 0.0),
            repair_accuracy=float(d.get("repair_accuracy") or 0.0),
            time_score=float(d.get("time_score") or 0.0),
            action_efficiency=float(d.get("action_efficiency") or 0.0),
            service_restoration=float(d.get("service_restoration") or 0.0),
            blast_radius_penalty=float(d.get("blast_radius_penalty") or 0.0),
            confidence_calibration_penalty=float(d.get("confidence_calibration_penalty") or 0.0),
            matched_solution_index=d.get("matched_solution_index"),
            matched_root_cause_index=d.get("matched_root_cause_index"),
            reasoning=d.get("reasoning") or "",
            judge_variance=d.get("judge_variance"),
            timestamp=d["timestamp"],
        )

    async def get_evaluation(self, eval_id: str) -> Optional[BenchmarkEvaluation]:
        """Fetch a single BenchmarkEvaluation by ID."""
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute("SELECT * FROM benchmark_evaluations WHERE eval_id = ?", (eval_id,)) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return self._row_to_eval(row)

    async def get_evaluation_for_run(self, run_id: str) -> Optional[BenchmarkEvaluation]:
        """Fetch evaluation score for a specific run."""
        await self.initialize()
        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                "SELECT * FROM benchmark_evaluations WHERE run_id = ? ORDER BY timestamp DESC LIMIT 1",
                (run_id,),
            ) as cur:
                row = await cur.fetchone()
                if not row:
                    return None
                return self._row_to_eval(row)

    async def list_evaluations(
        self,
        task_id: Optional[str] = None,
        run_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[BenchmarkEvaluation]:
        """List benchmark evaluations with optional filtering."""
        await self.initialize()
        query = "SELECT * FROM benchmark_evaluations WHERE 1=1"
        params: List[Any] = []

        if task_id:
            query += " AND task_id = ?"
            params.append(task_id)
        if run_id:
            query += " AND run_id = ?"
            params.append(run_id)

        query += " ORDER BY timestamp DESC LIMIT ?"
        params.append(limit)

        async with aiosqlite.connect(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(query, tuple(params)) as cur:
                rows = await cur.fetchall()
                return [self._row_to_eval(r) for r in rows]

    # ── Advanced Statistical & Comparison Queries ─────────────────────────────

    async def get_repeat_group_stats(self, repeat_group_id: str) -> Optional[Dict[str, Any]]:
        """Compute mean, std, CI, pass@k for an N-repeat run group."""
        await self.initialize()
        runs = await self.list_runs(repeat_group_id=repeat_group_id)
        if not runs:
            return None

        evals = []
        costs = []
        for r in runs:
            ev = await self.get_evaluation_for_run(r.run_id)
            if ev:
                evals.append(ev)
                costs.append(r.total_cost_usd)

        if not evals:
            return None

        stats = compute_aggregate_stats(evals, costs=costs, k_eval=len(evals))
        return {
            "repeat_group_id": repeat_group_id,
            "task_id": runs[0].task_id,
            "agent_tag": runs[0].agent_tag,
            "runs_count": len(runs),
            "evals_count": len(evals),
            "stats": stats,
        }

    async def get_agent_comparison(self, task_id: str) -> Dict[str, Any]:
        """
        Compare multiple agents evaluated on a single task.
        Computes per-agent mean scores, dimension breakdown, cost-efficiency,
        and statistical significance (p-values) between agent pairs.
        """
        await self.initialize()
        runs = await self.list_runs(task_id=task_id, limit=500)

        # Group runs by agent_tag
        by_agent: Dict[str, List[BenchmarkRun]] = {}
        for r in runs:
            by_agent.setdefault(r.agent_tag, []).append(r)

        agent_summaries = []
        agent_scores_map: Dict[str, List[float]] = {}

        for tag, a_runs in by_agent.items():
            evals = []
            costs = []
            for r in a_runs:
                ev = await self.get_evaluation_for_run(r.run_id)
                if ev:
                    evals.append(ev)
                    costs.append(r.total_cost_usd)

            if not evals:
                continue

            scores = [e.overall_score for e in evals]
            agent_scores_map[tag] = scores
            stats = compute_aggregate_stats(evals, costs=costs, k_eval=len(evals))

            agent_summaries.append({
                "agent_tag": tag,
                "agent_model": a_runs[0].agent_model,
                "runs_count": len(a_runs),
                "evaluated_count": len(evals),
                "stats": stats,
            })

        # Sort by mean_score descending
        agent_summaries.sort(key=lambda x: x["stats"]["mean_score"], reverse=True)

        # Pairwise statistical significance tests
        pairwise_significance = []
        tags = list(agent_scores_map.keys())
        for i in range(len(tags)):
            for j in range(i + 1, len(tags)):
                t1, t2 = tags[i], tags[j]
                is_sig, p_val = is_statistically_significant(agent_scores_map[t1], agent_scores_map[t2])
                pairwise_significance.append({
                    "agent_a": t1,
                    "agent_b": t2,
                    "is_statistically_significant": is_sig,
                    "p_value": p_val,
                    "message": f"{t1} is {'significantly different from' if is_sig else 'statistically comparable to'} {t2} (p={p_val:.4f})",
                })

        return {
            "task_id": task_id,
            "agents_compared": len(agent_summaries),
            "leaderboard": agent_summaries,
            "pairwise_significance": pairwise_significance,
        }

    async def get_progression(self, task_id: str, agent_tag: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return chronological score progression over time for trend plotting."""
        await self.initialize()
        runs = await self.list_runs(task_id=task_id, agent_tag=agent_tag, limit=500)
        # Order ascending by started_at
        runs_sorted = sorted(runs, key=lambda r: r.started_at or 0.0)

        progression = []
        for r in runs_sorted:
            ev = await self.get_evaluation_for_run(r.run_id)
            if ev:
                progression.append({
                    "run_id": r.run_id,
                    "agent_tag": r.agent_tag,
                    "agent_model": r.agent_model,
                    "timestamp": r.started_at or ev.timestamp,
                    "overall_score": ev.overall_score,
                    "passed": ev.passed,
                    "grade": ev.grade,
                    "cost_usd": r.total_cost_usd,
                    "duration_seconds": r.duration_seconds,
                    "is_baseline": r.is_baseline,
                })
        return progression

    async def get_regression_alerts(self, agent_tag: Optional[str] = None) -> List[RegressionAlert]:
        """Check all tasks for regressions against designated baseline runs."""
        await self.initialize()
        tasks = await self.list_tasks(limit=500)
        alerts: List[RegressionAlert] = []

        for task in tasks:
            runs = await self.list_runs(task_id=task.task_id, agent_tag=agent_tag, limit=100)
            baseline_runs = [r for r in runs if r.is_baseline]
            current_runs = [r for r in runs if not r.is_baseline]

            if not baseline_runs or not current_runs:
                continue

            base_evals = []
            for r in baseline_runs:
                ev = await self.get_evaluation_for_run(r.run_id)
                if ev:
                    base_evals.append(ev.overall_score)

            curr_evals = []
            for r in current_runs:
                ev = await self.get_evaluation_for_run(r.run_id)
                if ev:
                    curr_evals.append(ev.overall_score)

            if base_evals and curr_evals:
                alert = detect_regression(
                    current_scores=curr_evals,
                    baseline_scores=base_evals,
                    threshold=0.10,
                    task_id=task.task_id,
                    agent_tag=agent_tag or current_runs[0].agent_tag,
                )
                if alert:
                    alerts.append(alert)

        return alerts

    async def get_global_leaderboard(self) -> List[Dict[str, Any]]:
        """
        Global leaderboard ranking all agents across all benchmark tasks.
        Computes difficulty-weighted average score, pass rate, and cost efficiency.
        """
        await self.initialize()
        tasks = await self.list_tasks(limit=500)
        task_map = {t.task_id: t for t in tasks}

        all_runs = await self.list_runs(limit=1000)
        by_agent: Dict[str, List[BenchmarkRun]] = {}
        for r in all_runs:
            by_agent.setdefault(r.agent_tag, []).append(r)

        leaderboard = []
        for tag, a_runs in by_agent.items():
            total_evals = 0
            pass_evals = 0
            weighted_score_sum = 0.0
            weight_sum = 0.0
            raw_scores = []
            total_cost = 0.0

            for r in a_runs:
                ev = await self.get_evaluation_for_run(r.run_id)
                if ev:
                    total_evals += 1
                    raw_scores.append(ev.overall_score)
                    if ev.passed:
                        pass_evals += 1

                    task = task_map.get(r.task_id)
                    diff_weight = float(task.difficulty) if task else 1.0
                    weighted_score_sum += ev.overall_score * diff_weight
                    weight_sum += diff_weight
                    total_cost += r.total_cost_usd

            if total_evals == 0:
                continue

            weighted_avg = (weighted_score_sum / weight_sum) if weight_sum > 0 else 0.0
            pass_rate = round(float(pass_evals) / float(total_evals), 4)
            avg_cost = total_cost / total_evals if total_evals > 0 else 0.0
            eff = round(weighted_avg / avg_cost, 2) if avg_cost > 0 else None

            leaderboard.append({
                "agent_tag": tag,
                "agent_model": a_runs[0].agent_model or "default",
                "total_runs": len(a_runs),
                "evaluated_runs": total_evals,
                "weighted_mean_score": round(weighted_avg, 4),
                "unweighted_mean_score": round(sum(raw_scores) / len(raw_scores), 4),
                "pass_rate": pass_rate,
                "passed_count": pass_evals,
                "avg_cost_usd": round(avg_cost, 4),
                "cost_efficiency": eff,
            })

        leaderboard.sort(key=lambda x: x["weighted_mean_score"], reverse=True)
        return leaderboard

    async def get_suite_results(self, suite_id: str, agent_tag: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Compute aggregated results for all tasks in a specific suite."""
        await self.initialize()
        suite = await self.get_suite(suite_id)
        if not suite:
            return None

        task_results = []
        suite_scores = []
        pass_count = 0
        total_tasks_eval = 0

        for tid in suite.task_ids:
            task = await self.get_task(tid)
            runs = await self.list_runs(task_id=tid, agent_tag=agent_tag, limit=50)
            evals = []
            for r in runs:
                ev = await self.get_evaluation_for_run(r.run_id)
                if ev:
                    evals.append(ev)

            if evals:
                t_scores = [e.overall_score for e in evals]
                t_mean = sum(t_scores) / len(t_scores)
                t_pass = any(e.passed for e in evals)
                suite_scores.append(t_mean)
                total_tasks_eval += 1
                if t_pass:
                    pass_count += 1
                task_results.append({
                    "task_id": tid,
                    "title": task.title if task else tid,
                    "difficulty": task.difficulty if task else 1,
                    "is_adversarial": task.is_adversarial if task else False,
                    "runs_count": len(runs),
                    "mean_score": round(t_mean, 4),
                    "passed": t_pass,
                })
            else:
                task_results.append({
                    "task_id": tid,
                    "title": task.title if task else tid,
                    "difficulty": task.difficulty if task else 1,
                    "is_adversarial": task.is_adversarial if task else False,
                    "runs_count": len(runs),
                    "mean_score": None,
                    "passed": False,
                })

        suite_mean = (sum(suite_scores) / len(suite_scores)) if suite_scores else 0.0
        pass_rate = (pass_count / total_tasks_eval) if total_tasks_eval > 0 else 0.0

        return {
            "suite_id": suite_id,
            "suite_name": suite.name,
            "agent_tag": agent_tag,
            "total_tasks_in_suite": len(suite.task_ids),
            "evaluated_tasks_count": total_tasks_eval,
            "suite_mean_score": round(suite_mean, 4),
            "suite_pass_rate": round(pass_rate, 4),
            "suite_passed": suite_mean >= suite.pass_threshold,
            "task_breakdown": task_results,
        }

    async def get_aggregate_dashboard(self) -> Dict[str, Any]:
        """Top-level aggregate statistics across all benchmark runs and tasks."""
        await self.initialize()
        tasks = await self.list_tasks(limit=500)
        suites = await self.list_suites()
        runs = await self.list_runs(limit=1000)
        evals = await self.list_evaluations(limit=1000)

        total_evals = len(evals)
        pass_count = sum(1 for e in evals if e.passed)
        mean_score = (sum(e.overall_score for e in evals) / total_evals) if total_evals > 0 else 0.0
        pass_rate = round(float(pass_count) / float(total_evals), 4) if total_evals > 0 else 0.0
        total_eval_cost = sum(r.total_cost_usd for r in runs)

        # Calculate weakest dimension across all evaluations
        dim_totals: Dict[str, List[float]] = {
            "detection_accuracy": [],
            "root_cause_accuracy": [],
            "repair_accuracy": [],
            "time_score": [],
            "action_efficiency": [],
            "service_restoration": [],
        }
        for e in evals:
            for d in dim_totals.keys():
                val = getattr(e, d, None)
                if val is not None:
                    dim_totals[d].append(float(val))

        weakest_dim = None
        weakest_dim_score = 1.0
        dim_averages = {}
        for d, vals in dim_totals.items():
            if vals:
                avg = sum(vals) / len(vals)
                dim_averages[d] = round(avg, 4)
                if avg < weakest_dim_score:
                    weakest_dim_score = avg
                    weakest_dim = d

        return {
            "total_benchmark_tasks": len(tasks),
            "total_seed_tasks": sum(1 for t in tasks if t.source == "seed"),
            "total_custom_tasks": sum(1 for t in tasks if t.source != "seed"),
            "total_suites": len(suites),
            "total_agent_runs": len(runs),
            "total_evaluations": total_evals,
            "overall_mean_score": round(mean_score, 4),
            "overall_pass_rate": pass_rate,
            "total_eval_cost_usd": round(total_eval_cost, 4),
            "weakest_dimension": weakest_dim,
            "weakest_dimension_score": round(weakest_dim_score, 4) if weakest_dim else None,
            "dimension_averages": dim_averages,
        }


_benchmark_db_instance: Optional[BenchmarkDB] = None


def get_benchmark_db(db_path: Optional[Path | str] = None) -> BenchmarkDB:
    global _benchmark_db_instance
    if _benchmark_db_instance is None or db_path is not None:
        _benchmark_db_instance = BenchmarkDB(db_path)
    return _benchmark_db_instance
