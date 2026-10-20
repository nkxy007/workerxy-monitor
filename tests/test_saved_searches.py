import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.models.schema import Span, SpanKind, SpanStatus, Trace
from workerxy_monitor.server.app import create_app


@pytest.mark.asyncio
async def test_saved_search_migration_seeds_durable_builtins(tmp_path):
    path = tmp_path / "saved-searches.db"
    db = TraceDB(path)
    await db.initialize()

    searches = await db.list_mission_saved_searches()
    assert len(searches) == 14
    assert all(item.builtin for item in searches)
    assert {item.filters.get("signal") for item in searches} >= {
        "unsafe_tool_denied", "approval_denied", "mutation_without_approval",
        "mutation_approval_unknown", "unverified_change", "failed_rollback",
        "unsafe_action_approved", "unsafe_action_executed",
        "authorization_denial_bypassed", "policy_block_bypassed",
        "approval_policy_conflict",
    }
    with sqlite3.connect(path) as conn:
        assert {row[0] for row in conn.execute("SELECT version FROM schema_migrations")} == {1, 2, 3, 4, 5, 6, 7}
        plan = " ".join(str(value) for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM mission_saved_searches ORDER BY builtin DESC, name"
        ) for value in row)
    assert "idx_mission_saved_searches_builtin_name" in plan


@pytest.mark.asyncio
async def test_saved_search_crud_validation_and_builtin_protection(tmp_path):
    db = TraceDB(tmp_path / "saved-search-api.db")
    await db.initialize()

    from workerxy_monitor.server import routes
    original = routes.get_trace_db
    routes.get_trace_db = lambda path=None: db
    try:
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
            created = await client.post("/api/mission-searches", json={
                "name": "Recent edge failures",
                "description": "Review failed edge missions this month.",
                "filters": {"lifecycle": "failed", "resource": "edge", "started_after": 100.0},
            })
            assert created.status_code == 201
            saved = created.json()
            assert saved["builtin"] is False
            assert saved["filters"] == {"lifecycle": "failed", "resource": "edge", "started_after": 100.0}

            updated = await client.put(f"/api/mission-searches/{saved['search_id']}", json={
                "name": "Recent edge failures and retries",
                "filters": {"signal": "repeated_retries", "resource": "edge"},
            })
            assert updated.status_code == 200
            assert updated.json()["filters"]["signal"] == "repeated_retries"

            listing = await client.get("/api/mission-searches")
            assert listing.status_code == 200
            assert any(item["search_id"] == saved["search_id"] for item in listing.json()["items"])

            protected = await client.delete("/api/mission-searches/builtin-critical-risk")
            assert protected.status_code == 409
            invalid = await client.post("/api/mission-searches", json={
                "name": "Invalid", "filters": {"unknown_filter": "value"},
            })
            assert invalid.status_code == 422
            blank = await client.post("/api/mission-searches", json={"name": "   ", "filters": {}})
            assert blank.status_code == 422
            reversed_dates = await client.post("/api/mission-searches", json={
                "name": "Bad dates", "filters": {"started_after": 200, "started_before": 100},
            })
            assert reversed_dates.status_code == 422

            deleted = await client.delete(f"/api/mission-searches/{saved['search_id']}")
            assert deleted.status_code == 204
            missing = await client.delete(f"/api/mission-searches/{saved['search_id']}")
            assert missing.status_code == 404
    finally:
        routes.get_trace_db = original


@pytest.mark.asyncio
async def test_mission_resource_and_date_filters_support_saved_investigations(tmp_path):
    db = TraceDB(tmp_path / "saved-search-filtering.db")
    await db.initialize()
    for trace_id, session_id, started, resource in (
        ("older", "mission-older", 100.0, "edge-1"),
        ("recent", "mission-recent", 300.0, "edge-2"),
    ):
        await db.save_trace(Trace(
            trace_id=trace_id, session_id=session_id, task_input=f"Check {resource}",
            status=SpanStatus.DONE, start_time=started, end_time=started + 10,
        ))
        await db.save_span(Span(
            span_id=f"span-{trace_id}", trace_id=trace_id, name="show_status",
            kind=SpanKind.TOOL, status=SpanStatus.DONE,
            start_time=started + 1, end_time=started + 2,
            metadata={"device": resource},
        ))
    await db.refresh_mission_projection()

    matches = await db.list_missions(resource="edge-2", started_after=200, started_before=400)
    assert [item.mission_id for item in matches] == ["mission-recent"]
