"""
Unit tests for FGSDataImporter:
Graceful handling of missing FGS database, mock FGS DB scenario/run/eval import.
"""
import pytest
import tempfile
import aiosqlite
import json
from pathlib import Path

from workerxy_monitor.benchmark.database import BenchmarkDB
from workerxy_monitor.benchmark.fgs_importer import FGSDataImporter


@pytest.mark.asyncio
async def test_fgs_importer_missing_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        bench_db = BenchmarkDB(Path(tmpdir) / "bench.db")
        non_existent_fgs = Path(tmpdir) / "no_fgs.db"
        importer = FGSDataImporter(benchmark_db=bench_db, fgs_db_path=non_existent_fgs)
        res = await importer.import_all()
        assert res["scenarios_imported"] == 0
        assert res["runs_imported"] == 0
        assert res["evaluations_imported"] == 0


@pytest.mark.asyncio
async def test_fgs_importer_with_mock_db():
    with tempfile.TemporaryDirectory() as tmpdir:
        bench_db = BenchmarkDB(Path(tmpdir) / "bench.db")
        fgs_path = Path(tmpdir) / "mock_fgs.db"

        # Create mock FGS database
        async with aiosqlite.connect(fgs_path) as conn:
            await conn.executescript("""
                CREATE TABLE fgs_scenarios (
                    scenario_id TEXT PRIMARY KEY,
                    campaign_id TEXT,
                    lab_path TEXT,
                    fault_id TEXT,
                    device TEXT,
                    fault_type TEXT,
                    severity TEXT,
                    difficulty INTEGER,
                    expected_symptom TEXT,
                    expected_root_cause TEXT,
                    expected_fix TEXT
                );

                CREATE TABLE fgs_campaign_runs (
                    run_id TEXT PRIMARY KEY,
                    campaign_id TEXT,
                    scenario_id TEXT,
                    session_id TEXT,
                    agent_id TEXT,
                    noc_output TEXT,
                    noc_tool_trace TEXT,
                    noc_confidence REAL
                );

                CREATE TABLE fgs_evaluations (
                    eval_id TEXT PRIMARY KEY,
                    run_id TEXT,
                    scenario_id TEXT,
                    reviewer TEXT,
                    verdict TEXT,
                    overall_score REAL,
                    dim_detection_accuracy REAL,
                    dim_root_cause_accuracy REAL,
                    dim_repair_accuracy REAL,
                    dim_action_efficiency REAL,
                    dim_blast_radius REAL,
                    dim_confidence_calibration REAL,
                    llm_judge_reasoning TEXT,
                    grade TEXT
                );
            """)

            await conn.execute(
                """
                INSERT INTO fgs_scenarios (
                    scenario_id, campaign_id, lab_path, fault_id, device,
                    fault_type, severity, difficulty, expected_symptom,
                    expected_root_cause, expected_fix
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "scen-uuid-1234",
                    "camp-1",
                    "/opt/unetlab/labs/test.unl",
                    "F1",
                    "R1",
                    "ospf_neighbor_down",
                    "high",
                    2,
                    json.dumps(["ospf_down"]),
                    json.dumps({"detail": "hello timer mismatch"}),
                    json.dumps(["interface Gi0/1", "ip ospf hello-interval 10"]),
                ),
            )

            await conn.execute(
                """
                INSERT INTO fgs_campaign_runs (
                    run_id, campaign_id, scenario_id, session_id, agent_id,
                    noc_output, noc_tool_trace, noc_confidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "run-uuid-5678",
                    "camp-1",
                    "scen-uuid-1234",
                    "sess-1",
                    "noc-deepagent",
                    "Fixed OSPF hello timer",
                    json.dumps([{"cmd": "show ip ospf"}]),
                    0.95,
                ),
            )

            await conn.execute(
                """
                INSERT INTO fgs_evaluations (
                    eval_id, run_id, scenario_id, reviewer, verdict, overall_score,
                    dim_detection_accuracy, dim_root_cause_accuracy, dim_repair_accuracy,
                    dim_action_efficiency, dim_blast_radius, dim_confidence_calibration,
                    llm_judge_reasoning, grade
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "eval-uuid-9999",
                    "run-uuid-5678",
                    "scen-uuid-1234",
                    "gpt-5.6-sol",
                    "success",
                    0.92,
                    0.95,
                    0.90,
                    0.90,
                    0.85,
                    0.0,
                    0.0,
                    "Accurate fix",
                    "A",
                ),
            )
            await conn.commit()

        importer = FGSDataImporter(benchmark_db=bench_db, fgs_db_path=fgs_path)
        counts = await importer.import_all()

        assert counts["scenarios_imported"] == 1
        assert counts["runs_imported"] == 1
        assert counts["evaluations_imported"] == 1

        imported_task = await bench_db.get_task("fgs-scen-uuid-12")
        assert imported_task is not None
        assert imported_task.fault_type == "ospf_neighbor_down"
        assert imported_task.source == "fgs_import"
