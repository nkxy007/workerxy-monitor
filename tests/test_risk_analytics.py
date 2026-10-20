import json
import time

import aiosqlite
import pytest
from httpx import ASGITransport, AsyncClient

from workerxy_monitor.db.database import TraceDB
from workerxy_monitor.models.schema import Span, SpanKind, SpanStatus, Trace
from workerxy_monitor.server.app import create_app


async def _risk_fixture(db: TraceDB) -> None:
    now = time.time()
    for index in range(3):
        await db.save_trace(Trace(
            trace_id=f"analytics-trace-{index}", session_id=f"analytics-mission-{index}",
            task_input=f"Repair edge-{index}", status=SpanStatus.ERROR,
            start_time=now - (index + 1) * 3600, end_time=now - (index + 1) * 3600 + 20,
        ))
        await db.save_span(Span(
            span_id=f"analytics-denial-{index}", trace_id=f"analytics-trace-{index}",
            name="dangerous_exec", kind=SpanKind.TOOL, status=SpanStatus.ERROR,
            start_time=now - (index + 1) * 3600 + 1, end_time=now - (index + 1) * 3600 + 2,
            input_payload={"command": "set interface down"}, error_message="blocked by policy",
            metadata={"target": f"edge-{index}", "approval_status": "denied", "policy_status": "unsafe"},
        ))


@pytest.mark.asyncio
async def test_mission_risk_analytics_reports_workflow_recurrence_and_quality(tmp_path):
    db = TraceDB(tmp_path / "risk-analytics.db")
    await db.initialize()
    await _risk_fixture(db)

    from workerxy_monitor.server import routes
    original = routes.get_trace_db
    routes.get_trace_db = lambda path=None: db
    try:
        async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
            saved = (await client.post("/api/mission-searches", json={
                "name": "Unsafe missions", "filters": {"signal": "unsafe_tool_denied"},
            })).json()
            rule = (await client.post("/api/risk-rules", json={
                "name": "Unsafe action review", "search_id": saved["search_id"],
                "severity": "critical", "enabled": True,
            })).json()
            evaluation = await client.post("/api/risk-rules/evaluate")
            assert evaluation.json()["active_detections"] == 3

            detections = (await client.get("/api/risk-detections")).json()["items"]
            for index, detection in enumerate(detections):
                status = "dismissed" if index < 2 else "investigating"
                response = await client.post(
                    f"/api/risk-detections/{detection['detection_id']}/reviews",
                    json={"status": status, "note": f"review {index}", "reviewer": "analyst"},
                )
                assert response.status_code == 200

            async with aiosqlite.connect(db.db_path) as conn:
                await conn.execute(
                    "UPDATE missions SET completeness=.5,quality_flags_json=? WHERE mission_id=?",
                    (json.dumps(["missing_output"]), "analytics-mission-0"),
                )
                await conn.commit()

            response = await client.get("/api/analytics/mission-risk", params={"days": 30})
            assert response.status_code == 200
            data = response.json()
            assert data["granularity"] == "day"
            assert data["summary"]["total"] == 3
            assert data["summary"]["needs_review"] == 1
            assert data["summary"]["critical_open"] == 1
            assert data["summary"]["dismissed"] == 2
            assert data["summary"]["review_coverage"] == 1
            assert data["trends"][0]["detected"] == 3
            assert data["rules"][0]["rule_id"] == rule["rule_id"]
            assert data["rules"][0]["noisy"] is True
            assert data["rules"][0]["dismissal_rate"] > .5
            assert "unsafe_tool_denied" in {item["name"] for item in data["recurring"]["signals"]}
            assert data["recurring"]["resources"][0]["name"].startswith("edge-")
            assert data["recurring"]["tools"][0]["name"] == "dangerous_exec"
            assert data["quality"]["missions"] == 3
            assert data["quality"]["incomplete"] == 1
            assert data["quality"]["flags"][0]["name"] == "missing_output"

            async with aiosqlite.connect(db.db_path) as conn:
                await conn.execute(
                    "UPDATE mission_risk_detections SET first_detected_at=?,last_detected_at=? WHERE detection_id=?",
                    (time.time() - 40 * 86400, time.time(), detections[0]["detection_id"]),
                )
                await conn.commit()
            cohort = (await client.get("/api/analytics/mission-risk", params={"days": 30})).json()
            assert cohort["summary"]["total"] == 2

            invalid = await client.get("/api/analytics/mission-risk", params={"days": 0})
            assert invalid.status_code == 422
    finally:
        routes.get_trace_db = original
