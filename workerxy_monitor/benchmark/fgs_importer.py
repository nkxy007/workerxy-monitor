"""
WorkerXY Monitor — FGS (Fault Generator System) Optional Importer
Read-only bridge to import scenarios, runs, and evaluations from ~/.net-deepagent/db/fgs/fgs.db
into the benchmark database tables without modifying FGS data stores.
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
import aiosqlite

from workerxy_monitor.benchmark.models import (
    AcceptedSolution,
    BenchmarkTask,
    BenchmarkRun,
    BenchmarkEvaluation,
)
from workerxy_monitor.benchmark.database import BenchmarkDB, get_benchmark_db

logger = logging.getLogger("workerxy_monitor.benchmark.fgs_importer")

DEFAULT_FGS_DB_PATH = Path.home() / ".net-deepagent" / "db" / "fgs" / "fgs.db"


def _safe_json_loads(val: Optional[str], default: Any = None) -> Any:
    if not val:
        return default
    try:
        return json.loads(val)
    except Exception:
        return default


class FGSDataImporter:
    """
    Imports existing FGS fault scenarios, runs, and evaluations into the benchmark tables.
    """

    def __init__(
        self,
        benchmark_db: Optional[BenchmarkDB] = None,
        fgs_db_path: Optional[Path | str] = None,
    ) -> None:
        self.benchmark_db = benchmark_db or get_benchmark_db()
        self.fgs_db_path = Path(fgs_db_path) if fgs_db_path else DEFAULT_FGS_DB_PATH

    async def import_all(self) -> Dict[str, int]:
        """
        Execute full import of scenarios, runs, and evaluations from FGS DB.
        Returns record counts.
        """
        if not self.fgs_db_path.exists() or self.fgs_db_path.stat().st_size == 0:
            logger.info(f"FGS DB not found at {self.fgs_db_path}. Skipping import.")
            return {"scenarios_imported": 0, "runs_imported": 0, "evaluations_imported": 0}

        await self.benchmark_db.initialize()
        scenarios_count = await self._import_scenarios()
        runs_count = await self._import_runs()
        evals_count = await self._import_evaluations()

        logger.info(
            f"FGS Import Completed: {scenarios_count} scenarios, {runs_count} runs, {evals_count} evaluations imported."
        )
        return {
            "scenarios_imported": scenarios_count,
            "runs_imported": runs_count,
            "evaluations_imported": evals_count,
        }

    async def _import_scenarios(self) -> int:
        count = 0
        try:
            async with aiosqlite.connect(self.fgs_db_path) as conn:
                conn.row_factory = aiosqlite.Row
                async with conn.execute("SELECT * FROM fgs_scenarios") as cur:
                    rows = await cur.fetchall()
                    for r in rows:
                        d = dict(r)
                        scenario_id = d["scenario_id"]
                        raw_fix = _safe_json_loads(d.get("expected_fix"), [])
                        fix_cmds = raw_fix if isinstance(raw_fix, list) else [str(raw_fix)]

                        task = BenchmarkTask(
                            task_id=f"fgs-{scenario_id[:12]}",
                            title=f"FGS Scenario: {d.get('fault_type', 'Network Fault')} on {d.get('device', 'Device')}",
                            description=f"Imported from FGS Scenario {scenario_id}. Lab path: {d.get('lab_path', '')}",
                            fault_type=d.get("fault_type", "unknown"),
                            category="routing",
                            device=d.get("device", ""),
                            expected_symptoms=_safe_json_loads(d.get("expected_symptom"), []),
                            expected_root_cause=_safe_json_loads(d.get("expected_root_cause"), {}),
                            accepted_solutions=[
                                AcceptedSolution(
                                    fix_commands=[str(c) for c in fix_cmds],
                                    description="FGS Ground Truth Expected Fix",
                                    correctness_weight=1.0,
                                )
                            ],
                            severity=d.get("severity") or "medium",
                            difficulty=int(d.get("difficulty") or 2),
                            source="fgs_import",
                            fgs_scenario_id=scenario_id,
                            created_at=time.time(),
                        )
                        await self.benchmark_db.save_task(task)
                        count += 1
        except Exception as e:
            logger.warning(f"Failed to import FGS scenarios: {e}")
        return count

    async def _import_runs(self) -> int:
        count = 0
        try:
            async with aiosqlite.connect(self.fgs_db_path) as conn:
                conn.row_factory = aiosqlite.Row
                async with conn.execute("SELECT * FROM fgs_campaign_runs") as cur:
                    rows = await cur.fetchall()
                    for r in rows:
                        d = dict(r)
                        scenario_id = d.get("scenario_id", "")
                        task_id = f"fgs-{scenario_id[:12]}"
                        run_id = f"fgs_run_{d['run_id'][:12]}"

                        run = BenchmarkRun(
                            run_id=run_id,
                            task_id=task_id,
                            trace_id=d.get("session_id"),
                            agent_tag=d.get("agent_id") or "net-agent",
                            agent_output=d.get("noc_output"),
                            agent_confidence=float(d.get("noc_confidence") or 0.0),
                            tool_trace_json=d.get("noc_tool_trace"),
                            session_id=d.get("session_id"),
                            status="done",
                            started_at=time.time(),
                        )
                        await self.benchmark_db.save_run(run)
                        count += 1
        except Exception as e:
            logger.warning(f"Failed to import FGS runs: {e}")
        return count

    async def _import_evaluations(self) -> int:
        count = 0
        try:
            async with aiosqlite.connect(self.fgs_db_path) as conn:
                conn.row_factory = aiosqlite.Row
                async with conn.execute("SELECT * FROM fgs_evaluations") as cur:
                    rows = await cur.fetchall()
                    for r in rows:
                        d = dict(r)
                        scenario_id = d.get("scenario_id", "")
                        run_id = f"fgs_run_{d['run_id'][:12]}"
                        task_id = f"fgs-{scenario_id[:12]}"

                        eval_obj = BenchmarkEvaluation(
                            eval_id=f"fgs_eval_{d['eval_id'][:12]}",
                            run_id=run_id,
                            task_id=task_id,
                            evaluator_model=d.get("reviewer") or "llm-judge",
                            verdict=d.get("verdict") or "done",
                            overall_score=float(d.get("overall_score") or 0.0),
                            grade=d.get("grade") or "C",
                            detection_accuracy=float(d.get("dim_detection_accuracy") or 0.0),
                            root_cause_accuracy=float(d.get("dim_root_cause_accuracy") or 0.0),
                            repair_accuracy=float(d.get("dim_repair_accuracy") or 0.0),
                            time_score=0.8,
                            action_efficiency=float(d.get("dim_action_efficiency") or 0.0),
                            service_restoration=0.9,
                            blast_radius_penalty=float(d.get("dim_blast_radius") or 0.0),
                            confidence_calibration_penalty=float(d.get("dim_confidence_calibration") or 0.0),
                            reasoning=d.get("llm_judge_reasoning") or "",
                            timestamp=time.time(),
                        )
                        eval_obj.calculate_overall()
                        await self.benchmark_db.save_evaluation(eval_obj)
                        count += 1
        except Exception as e:
            logger.warning(f"Failed to import FGS evaluations: {e}")
        return count
