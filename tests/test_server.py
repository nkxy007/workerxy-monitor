"""
Unit tests for FastAPI server and static SPA routes.
"""
import pytest
from fastapi.testclient import TestClient
from workerxy_monitor.server.app import create_app


def test_server_routes():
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
