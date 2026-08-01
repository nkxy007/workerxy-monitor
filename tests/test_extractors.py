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
