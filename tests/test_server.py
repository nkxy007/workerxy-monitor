"""
Unit tests for FastAPI server and static SPA routes.
"""
import httpx
import pytest
from fastapi.testclient import TestClient
from workerxy_monitor.server.app import create_app

def test_server_routes(monkeypatch):
    app = create_app()
    client = TestClient(app)

    # Test root endpoint returns HTML
    res_root = client.get("/")
    assert res_root.status_code == 200
    assert "<!DOCTYPE html>" in res_root.text

    # Test health check API endpoint
    res_health = client.get("/api/health")
    assert res_health.status_code == 200
    assert res_health.json()["status"] == "ok"

    # Test stats API endpoint
    res_stats = client.get("/api/stats")
    assert res_stats.status_code == 200
    assert "total_traces" in res_stats.json()

    # Test benchmark tasks listing
    res_bench_tasks = client.get("/api/benchmarks/tasks")
    assert res_bench_tasks.status_code == 200
    tasks_data = res_bench_tasks.json()["tasks"]
    assert len(tasks_data) >= 18

    # Test single task retrieval
    res_task = client.get(f"/api/benchmarks/tasks/{tasks_data[0]['task_id']}")
    assert res_task.status_code == 200
    assert res_task.json()["task_id"] == tasks_data[0]["task_id"]

    # Test benchmark suites listing
    res_suites = client.get("/api/benchmarks/suites")
    assert res_suites.status_code == 200
    assert len(res_suites.json()["suites"]) >= 8

    # Test benchmark dashboard stats
    res_dash = client.get("/api/benchmarks/stats/dashboard")
    assert res_dash.status_code == 200
    assert "total_benchmark_tasks" in res_dash.json()

    # Test export endpoints
    res_export_md = client.get("/api/benchmarks/export/markdown")
    assert res_export_md.status_code == 200
    assert "Network Agent Benchmark & Evaluation Report" in res_export_md.text

    res_export_json = client.get("/api/benchmarks/export/json")
    assert res_export_json.status_code == 200
    assert "metadata" in res_export_json.json()

    res_export_csv = client.get("/api/benchmarks/export/csv")
    assert res_export_csv.status_code == 200
    assert "run_id,task_id" in res_export_csv.text

    # Test EVE-NG host setting GET
    res_eveng_get = client.get("/api/settings/eveng-host")
    assert res_eveng_get.status_code == 200
    data_eveng = res_eveng_get.json()
    assert "eveng_host" in data_eveng
    assert "source" in data_eveng

    # Test EVE-NG host setting POST invalid URL
    res_eveng_invalid = client.post("/api/settings/eveng-host", json={"eveng_host": "ftp://bad-url"})
    assert res_eveng_invalid.status_code == 400

    # Test EVE-NG host setting POST valid URL
    res_eveng_post = client.post("/api/settings/eveng-host", json={"eveng_host": "http://192.168.1.100:8001"})
    assert res_eveng_post.status_code == 200
    assert res_eveng_post.json()["status"] == "saved"
    assert res_eveng_post.json()["eveng_host"] == "http://192.168.1.100:8001"

    # Test EVE-NG connection handling without depending on a live lab host.
    async def eveng_status(_client, url):
        assert url == "http://192.168.81.136:8202/api/studio/status"
        return httpx.Response(
            200,
            json={"version": "test", "mock_mode": True, "online": True},
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", eveng_status)

    # Test EVE-NG connection endpoint and trailing-slash normalization.
    res_test = client.post("/api/settings/eveng-test", json={"eveng_host": "http://192.168.81.136:8202/"})
    assert res_test.status_code == 200
    test_json = res_test.json()
    assert test_json["ok"] is True
    assert test_json["target_host"] == "http://192.168.81.136:8202"
    assert "version" in test_json
