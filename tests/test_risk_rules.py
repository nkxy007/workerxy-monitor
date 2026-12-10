import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.models.schema import Span, SpanKind, SpanStatus, Trace
from workerxy_monitor.server.app import create_app


async def _unsafe_mission(db: TraceDB) -> None:
    await db.initialize()
    await db.save_trace(Trace(
        trace_id="rule-trace", session_id="rule-mission", task_input="Repair edge-9",
        status=SpanStatus.ERROR, start_time=10, end_time=20,
    ))
    await db.save_span(Span(
        span_id="rule-denial", trace_id="rule-trace", name="dangerous_exec",
        kind=SpanKind.TOOL, status=SpanStatus.ERROR, start_time=11, end_time=12,
        input_payload={"target": "edge-9", "command": "set interface down"},
        error_message="blocked by policy",
        metadata={"approval_status": "denied", "policy_status": "unsafe"},
    ))


@pytest.mark.asyncio
async def test_risk_rule_migration_uses_indexed_durable_review_tables(tmp_path):
    path = tmp_path / "risk-rule-schema.db"
    db = TraceDB(path)
    await db.initialize()

    with sqlite3.connect(path) as conn:
        assert {row[0] for row in conn.execute("SELECT version FROM schema_migrations")} == {1, 2, 3, 4, 5, 6, 7}
        starter_rules = conn.execute(
            "SELECT rule_id,enabled,archived FROM mission_risk_rules WHERE rule_id LIKE 'starter-rule-%'"
        ).fetchall()
        detection_plan = " ".join(str(value) for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM mission_risk_detections "
            "WHERE active=1 AND status='open' ORDER BY last_detected_at DESC"
        ) for value in row)
        review_plan = " ".join(str(value) for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM mission_detection_reviews "
            "WHERE detection_id='example' ORDER BY created_at DESC"
        ) for value in row)
        trend_plan = " ".join(str(value) for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM mission_risk_detections "
            "WHERE first_detected_at>=0 ORDER BY first_detected_at DESC"
        ) for value in row)
    assert "idx_mission_risk_detections_inbox" in detection_plan
    assert "idx_mission_detection_reviews_detection" in review_plan
    assert "idx_mission_risk_detections_first_detected" in trend_plan
    assert len(starter_rules) == 8
    assert all(enabled == 0 and archived == 0 for _, enabled, archived in starter_rules)

    # Re-initialization must not undo operator choices on starter rules.
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE mission_risk_rules SET enabled=1 WHERE rule_id='starter-rule-critical-risk'")
        conn.execute("UPDATE mission_risk_rules SET archived=1 WHERE rule_id='starter-rule-tool-failure'")
    await TraceDB(path).initialize()
    with sqlite3.connect(path) as conn:
        assert conn.execute(
            "SELECT enabled FROM mission_risk_rules WHERE rule_id='starter-rule-critical-risk'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT archived FROM mission_risk_rules WHERE rule_id='starter-rule-tool-failure'"
        ).fetchone()[0] == 1


@pytest.mark.asyncio
async def test_rules_reuse_saved_searches_and_reviews_survive_projection_rebuild(tmp_path):
    db = TraceDB(tmp_path / "risk-rule-api.db")
    await _unsafe_mission(db)

    from workerxy_monitor.server import routes
    original = routes.get_trace_db
    routes.get_trace_db = lambda path=None: db
    try:
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
            saved_response = await client.post("/api/mission-searches", json={
                "name": "Unsafe edge actions", "filters": {"signal": "unsafe_tool_denied"},
            })
            assert saved_response.status_code == 201
            saved = saved_response.json()

            rule_response = await client.post("/api/risk-rules", json={
                "name": "Escalate unsafe edge actions", "description": "Operator review required.",
                "search_id": saved["search_id"], "severity": "critical", "enabled": True,
            })
            assert rule_response.status_code == 201
            rule = rule_response.json()
            assert rule["filters"] == saved["filters"]

            protected = await client.delete(f"/api/mission-searches/{saved['search_id']}")
            assert protected.status_code == 409

            evaluated = await client.post("/api/risk-rules/evaluate")
            assert evaluated.status_code == 200
            assert evaluated.json()["active_detections"] == 1, evaluated.json()
            assert evaluated.json()["new_detections"] == 1

            immutable_search = await client.put(f"/api/mission-searches/{saved['search_id']}", json={
                "name": "Changed unsafe edge actions", "filters": {"signal": "tool_failure"},
            })
            assert immutable_search.status_code == 409
            immutable_rule = await client.put(f"/api/risk-rules/{rule['rule_id']}", json={
                "name": rule["name"], "description": rule["description"],
                "search_id": "builtin-tool-failure", "severity": "critical", "enabled": True,
            })
            assert immutable_rule.status_code == 422

            inbox = await client.get("/api/risk-detections", params={"active": True, "severity": "critical"})
            assert inbox.status_code == 200
            detection = inbox.json()["items"][0]
            assert detection["mission_id"] == "rule-mission"
            assert detection["search_id"] == saved["search_id"]
            assert detection["filters"] == saved["filters"]
            assert detection["source_refs"]

            reviewed = await client.post(
                f"/api/risk-detections/{detection['detection_id']}/reviews",
                json={"status": "investigating", "note": "Assigned to the network team.", "reviewer": "alice"},
            )
            assert reviewed.status_code == 200
            assert reviewed.json()["status"] == "investigating"
            assert reviewed.json()["reviews"][0]["note"] == "Assigned to the network team."

            rebuilt = await client.post("/api/missions/refresh")
            assert rebuilt.status_code == 200
            assert rebuilt.json()["active_detections"] == 1
            detail = await client.get(f"/api/risk-detections/{detection['detection_id']}")
            assert detail.json()["status"] == "investigating"
            assert len(detail.json()["reviews"]) == 1

            disabled = await client.put(f"/api/risk-rules/{rule['rule_id']}", json={
                "name": rule["name"], "description": rule["description"],
                "search_id": saved["search_id"], "severity": "critical", "enabled": False,
            })
            assert disabled.status_code == 200
            inactive = await client.get("/api/risk-detections", params={"active": False})
            assert inactive.json()["items"][0]["status"] == "investigating"

            archived = await client.delete(f"/api/risk-rules/{rule['rule_id']}")
            assert archived.status_code == 204
            remaining = (await client.get("/api/risk-rules")).json()["items"]
            assert all(item["rule_id"] != rule["rule_id"] for item in remaining)
            assert len(remaining) == 8
            assert all(item["enabled"] is False for item in remaining)

            missing_search = await client.post("/api/risk-rules", json={
                "name": "Broken", "search_id": "missing", "severity": "high",
            })
            assert missing_search.status_code == 422
    finally:
        routes.get_trace_db = original
