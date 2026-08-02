"""
Unit tests for WorkerXY Monitor Analytics and Benchmarks API endpoints.
"""
import pytest
from fastapi.testclient import TestClient
from workerxy_monitor.server.app import create_app


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


def test_grouped_tasks_analytics_endpoint(client):
    res = client.get("/api/analytics/grouped-tasks")
    assert res.status_code == 200
    data = res.json()
    assert "groups" in data
    assert isinstance(data["groups"], list)


def test_model_performance_analytics_endpoint(client):
    res = client.get("/api/analytics/model-performance")
    assert res.status_code == 200
    data = res.json()
    assert "leaderboard" in data
    assert isinstance(data["leaderboard"], list)
