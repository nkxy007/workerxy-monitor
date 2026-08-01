"""
Unit tests for WorkerXYTracer callback handler.
"""
import asyncio
import uuid
import pytest
from pathlib import Path
from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.collector.callback_handler import WorkerXYTracer


@pytest.mark.asyncio
async def test_tracer_callbacks(tmp_path: Path):
    db_path = tmp_path / "test_tracer.db"
    db = TraceDB(db_path)
    await db.initialize()

    tracer = WorkerXYTracer(session_id="sess_test", trace_id="trace_test", trace_db=db)

    run_id = uuid.uuid4()
    tracer.on_chain_start(
        serialized={"name": "MainAgent"},
        inputs={"input": "Check network interfaces"},
        run_id=run_id,
    )

    tool_run_id = uuid.uuid4()
    tracer.on_tool_start(
        serialized={"name": "net_get_interfaces"},
        input_str="eth0",
        run_id=tool_run_id,
        parent_run_id=run_id,
    )

    tracer.on_tool_end(
        output="eth0: UP",
        run_id=tool_run_id,
    )

    tracer.on_chain_end(
        outputs={"output": "Interface eth0 is UP"},
        run_id=run_id,
    )

    await asyncio.sleep(0.2)

    fetched = await db.get_trace("trace_test")
    assert fetched is not None
    assert fetched.session_id == "sess_test"
    assert len(fetched.spans) == 2
    assert fetched.spans[0].name == "MainAgent"
    assert fetched.spans[1].name == "net_get_interfaces"
