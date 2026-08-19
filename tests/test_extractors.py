"""
Unit tests for historical data extractors.
"""
import pytest
from pathlib import Path
from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.db.extractors import HistoricalDataIngestor


@pytest.mark.asyncio
async def test_historical_ingestor_empty(tmp_path: Path):
    db_path = tmp_path / "test_traces.db"
    db = TraceDB(db_path)
    await db.initialize()

    ingestor = HistoricalDataIngestor(db, base_dir=tmp_path / "empty_dir")
    res = await ingestor.ingest_all()

    assert res["accuracy_tasks"] == 0
    assert res["efficiency_events"] == 0
    assert res["router_decisions"] == 0
    assert res["session_files"] == 0
    assert res["tool_csv_rows"] == 0


@pytest.mark.asyncio
async def test_ingest_accuracy_db_tool_outputs(tmp_path: Path):
    import aiosqlite
    import json

    base_dir = tmp_path / "mock_workerxy"
    db_dir = base_dir / "db" / "monitorability"
    db_dir.mkdir(parents=True, exist_ok=True)
    acc_db_path = db_dir / "accuracy_reviews.db"

    async with aiosqlite.connect(acc_db_path) as conn:
        await conn.execute("""
            CREATE TABLE tasks (
                task_id TEXT PRIMARY KEY,
                session_id TEXT,
                timestamp TEXT,
                task_input TEXT,
                agent_output TEXT,
                tool_outputs TEXT,
                confidence REAL,
                severity TEXT,
                agent_id TEXT,
                llm_model TEXT,
                username TEXT,
                role TEXT
            )
        """)
        tool_json = json.dumps([
            {"name": "ping_tool", "args": {"host": "1.1.1.1"}, "output": "1.1.1.1 is alive"}
        ])
        await conn.execute("""
            INSERT INTO tasks VALUES (
                'task-acc-1', 'sess-1', '2026-08-19T00:00:00Z',
                'ping 1.1.1.1', 'Host is reachable', ?,
                0.95, 'normal', 'net-agent', 'gpt-4o', 'admin', 'eng'
            )
        """, (tool_json,))
        await conn.commit()

    dest_db = TraceDB(tmp_path / "dest_traces.db")
    await dest_db.initialize()

    ingestor = HistoricalDataIngestor(dest_db, base_dir=base_dir)
    count = await ingestor.ingest_accuracy_db()
    assert count == 1

    trace = await dest_db.get_trace("task-acc-1")
    assert trace is not None
    assert len(trace.spans) == 2  # 1 root agent span + 1 tool span
    tool_span = next(s for s in trace.spans if s.kind.value == "tool")
    assert tool_span.name == "ping_tool"
    assert tool_span.input_payload == {"host": "1.1.1.1"}
    assert tool_span.output_payload == "1.1.1.1 is alive"

