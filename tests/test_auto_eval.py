"""
Unit tests for WorkerXY Monitor Auto-Evaluation service and API routes.
"""
import pytest
from fastapi.testclient import TestClient
from workerxy_monitor.server.app import create_app
from workerxy_monitor.models.schema import Trace, SpanStatus


@pytest.fixture
def client():
    app = create_app()
    return TestClient(app)


def test_evaluator_models_endpoint(client):
    res = client.get("/api/evaluations/models")
    assert res.status_code == 200
    data = res.json()
    assert "models" in data
    model_ids = [m["id"] for m in data["models"]]
    assert "gpt-5.6-sol" in model_ids
    assert "claude-5-sonnet" in model_ids
    assert "gemini-3.6-flash" in model_ids


def test_run_evaluation_api(client):
    res = client.post("/api/evaluations/run", json={"trace_id": "task-456", "model_id": "gpt-5.6-sol"})
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "completed"
    assert data["trace_id"] == "task-456"
    assert len(data["evaluations"]) == 5
