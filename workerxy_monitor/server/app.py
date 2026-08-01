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

_STATIC_DIR = Path(__file__).parent / "static"


def create_app() -> FastAPI:
    """Create and configure the WorkerXY Monitor FastAPI server."""
    app = FastAPI(
        title="WorkerXY Monitor Server",
        description="Enterprise Agent Tracing, Time-Travel Replay, Observability, and LLM Evaluation Server",
        version="0.1.0",
    )

    # Include REST API endpoints
    app.include_router(api_router)

    # Mount static assets if directory exists
    if _STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        async def root():
            return FileResponse(str(_STATIC_DIR / "index.html"))

    return app
