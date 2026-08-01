"""
WorkerXY Monitor — FastAPI App Factory
Configures API routes and static SPA file hosting.
"""
from __future__ import annotations

import os
from pathlib import Path
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

from workerxy_monitor.server.routes import router as api_router


def create_app() -> FastAPI:
    """Create and configure the WorkerXY Monitor FastAPI server."""
    static_dir = Path(__file__).resolve().parent / "static"

    app = FastAPI(
        title="WorkerXY Monitor Server",
        description="Enterprise Agent Tracing, Time-Travel Replay, Observability, and LLM Evaluation Server",
        version="0.1.0",
    )

    # Include REST API endpoints
    app.include_router(api_router)

    # Root route for UI Single Page Application
    @app.get("/", include_in_schema=False)
    async def root():
        index_file = static_dir / "index.html"
        if index_file.exists():
            return FileResponse(str(index_file), media_type="text/html")
        return {"message": "WorkerXY Monitor API is running. UI static files not found."}

    # Mount static directory if it exists
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    return app
