"""
Unit tests for WorkerXY Monitor Per-Task Model Breakdown API endpoint.
"""
import pytest
from fastapi.testclient import TestClient
from workerxy_monitor.server.app import create_app


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


def test_task_models_analytics_endpoint(client):
    res = client.get("/api/analytics/task-models?prompt=check%20availability%20of%20www.google.com")
    assert res.status_code == 200
    data = res.json()
    assert "task_input" in data
    assert "model_breakdown" in data
    assert isinstance(data["model_breakdown"], list)
