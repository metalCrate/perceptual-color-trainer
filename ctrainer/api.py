"""FastAPI app: participant page plus a small JSON API.

The participant API never returns region, axis, level, direction or any
assignment role. Researcher views live in the CLI (``python -m ctrainer``).
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from ctrainer import engine, store
from ctrainer.protocol import Protocol

STATIC = Path(__file__).resolve().parent / "static"


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_info: dict[str, Any] = Field(default_factory=dict)


class ResponseReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    response: int | None = None
    rt_ms: float | None = Field(default=None, ge=0, le=600_000)
    durations_ms: dict[str, float] = Field(default_factory=dict)
    capture: dict[str, Any] = Field(default_factory=dict)
    focus_lost: bool = False
    frame_ms: float | None = None
    user_agent: str | None = Field(default=None, max_length=400)
    dpr: float | None = None


def create_app(db_path: str | None = None, protocol_path: str | None = None, practice_region: str = "P1") -> FastAPI:
    db_path = db_path or os.environ.get("CTRAINER_DB", "practice.db")
    protocol = Protocol.load(protocol_path) if protocol_path else Protocol.load()
    conn = store.connect(db_path, create=True)
    lock = threading.Lock()
    if practice_region not in protocol.raw["practice_regions"]:
        raise ValueError("the participant page may only start practice regions")

    app = FastAPI(title="Color discrimination trainer")
    app.state.conn = conn
    app.state.protocol = protocol

    def call(fn, *args, **kwargs):
        with lock:
            try:
                return fn(conn, protocol, *args, **kwargs)
            except engine.EngineError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.post("/api/practice/start")
    def start(req: StartRequest):
        sid = call(engine.start_session, mode="practice", region_ids=[practice_region], client_info=req.client_info)
        return {"session_id": sid, "background_rgb": engine.background_rgb(protocol)}

    @app.post("/api/session/{session_id}/next")
    def next_trial(session_id: str):
        return call(engine.next_trial, session_id)

    @app.post("/api/trial/{trial_id}/response")
    def respond(trial_id: str, report: ResponseReport):
        return call(engine.submit_response, trial_id, report.model_dump())

    @app.post("/api/session/{session_id}/end")
    def end(session_id: str):
        with lock:
            try:
                return engine.end_session(conn, session_id)
            except engine.EngineError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
