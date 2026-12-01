"""FastAPI app: participant page plus a small JSON API.

The participant API never returns region, axis, level, direction or any
assignment role. Researcher views live in the CLI (``python -m ctrainer``). The results page
(``/results``) shows training progress only; baseline and checkpoint results
answer 423 Locked until ``unblind --confirm`` has been run.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Literal

import tempfile
import time

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from ctrainer import engine, results, store, sync
from ctrainer.protocol import Protocol

STATIC = Path(__file__).resolve().parent / "static"


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["practice", "registered"] = "practice"
    task: Literal["matching", "delayed", "speeded"] | None = None
    client_info: dict[str, Any] = Field(default_factory=dict)


class ResponseReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    response: int | dict[str, Any] | None = None
    rt_ms: float | None = Field(default=None, ge=0, le=600_000)
    durations_ms: dict[str, float] = Field(default_factory=dict)
    capture: dict[str, Any] = Field(default_factory=dict)
    focus_lost: bool = False
    frame_ms: float | None = None
    user_agent: str | None = Field(default=None, max_length=400)
    dpr: float | None = None


class SyncConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    folder: str | None = Field(default=None, max_length=1000)
    device: str | None = Field(default=None, max_length=40)


class ClientEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(max_length=40)
    detail: dict[str, Any] = Field(default_factory=dict)


def create_app(db_path: str | None = None, protocol_path: str | None = None, practice_region: str = "P1") -> FastAPI:
    db_path = db_path or os.environ.get("CTRAINER_DB", "experiment.db")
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

    # ---- multi-device sync (see ctrainer/sync.py). Failures never block a session.
    timers = {"in": 0.0, "out": 0.0}

    def sync_in(force: bool) -> list[dict]:
        if sync.sync_dir(conn) is None or (not force and time.monotonic() - timers["in"] < 20):
            return []
        timers["in"] = time.monotonic()
        try:
            return sync.import_folder(conn)
        except (OSError, sync.SyncError) as exc:
            store.set_meta(conn, "last_sync_error", f"{store.utc_now()} {exc}")
            return [{"ok": False, "error": str(exc)}]

    def sync_out(force: bool) -> None:
        if sync.sync_dir(conn) is None or (not force and time.monotonic() - timers["out"] < 120):
            return
        timers["out"] = time.monotonic()
        try:
            sync.write_snapshot(conn)
        except (OSError, sync.SyncError, sqlite3.Error) as exc:
            store.set_meta(conn, "last_sync_error", f"{store.utc_now()} {exc}")

    def sync_out_bg(force: bool) -> None:
        with lock:
            sync_out(force)

    @app.get("/api/sync")
    def sync_status():
        with lock:
            return {**sync.status(conn), "last_error": store.get_meta(conn, "last_sync_error")}

    @app.post("/api/sync/config")
    def sync_config(cfg: SyncConfig):
        with lock:
            try:
                sync.configure(conn, folder=cfg.folder, label=cfg.device)
            except sync.SyncError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            reports = sync_in(True)
            sync_out(True)
            return {**sync.status(conn), "reports": reports}

    @app.post("/api/sync/now")
    def sync_now():
        with lock:
            reports = sync_in(True)
            sync_out(True)
            return {**sync.status(conn), "reports": reports, "last_error": store.get_meta(conn, "last_sync_error")}

    @app.get("/api/sync/download")
    def sync_download(background: BackgroundTasks):
        tmpdir = tempfile.mkdtemp()
        with lock:
            name = sync.own_filename(conn)
            path = sync.write_snapshot_to(conn, Path(tmpdir) / name)
            store.log_event(conn, "data_downloaded", None)
        background.add_task(lambda: __import__("shutil").rmtree(tmpdir, ignore_errors=True))
        return FileResponse(path, filename=name, media_type="application/octet-stream")

    @app.post("/api/sync/upload")
    async def sync_upload(request: Request):
        body = await request.body()
        if not body or len(body) > 500_000_000:
            raise HTTPException(status_code=400, detail="empty or too large")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "upload.ctsync"
            p.write_bytes(body)
            with lock:
                report = sync.import_file(conn, p)
                sync_out(True)
        if not report.get("ok"):
            raise HTTPException(status_code=409, detail=report.get("error"))
        return report

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/today")
    def today():
        with lock:
            sync_in(False)
        return call(engine.today_state)

    @app.post("/api/session/start")
    def start(req: StartRequest):
        regions = [practice_region] if req.mode == "practice" and not req.task else None
        if req.mode == "registered":
            with lock:
                sync_in(True)  # another device may have run today's session or newer staircases
        sid = call(engine.start_session, mode=req.mode, region_ids=regions, client_info=req.client_info,
                   practice_task=req.task)
        if req.mode == "registered":
            with lock:
                sync_out(True)  # tell other devices a session is running today
        return {"session_id": sid, "background_rgb": engine.background_rgb(protocol)}

    @app.post("/api/session/{session_id}/pause")
    def pause(session_id: str):
        with lock:
            try:
                out = engine.pause_session(conn, session_id)
                sync_out(True)
                return out
            except engine.EngineError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/session/{session_id}/event")
    def client_event(session_id: str, ev: ClientEvent):
        with lock:
            try:
                return engine.log_client_event(conn, session_id, ev.kind, ev.detail)
            except engine.EngineError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/session/{session_id}/resume")
    def resume(session_id: str):
        return call(engine.resume_session, session_id)

    @app.get("/api/session/{session_id}/summary")
    def summary(session_id: str):
        return call(engine.session_summary, session_id)

    @app.post("/api/session/{session_id}/next")
    def next_trial(session_id: str, background: BackgroundTasks):
        spec = call(engine.next_trial, session_id)
        background.add_task(sync_out_bg, spec.get("type") in ("pause", "done"))
        return spec

    @app.post("/api/trial/{trial_id}/response")
    def respond(trial_id: str, report: ResponseReport):
        return call(engine.submit_response, trial_id, report.model_dump())

    @app.post("/api/session/{session_id}/end")
    def end(session_id: str):
        with lock:
            try:
                out = engine.end_session(conn, session_id)
                sync_out(True)
                return out
            except engine.EngineError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc

    # ---- results page. Training progress is open; measurements stay locked until unblinding.
    @app.get("/results")
    def results_page():
        return FileResponse(STATIC / "results.html")

    @app.get("/api/results/training")
    def results_training():
        with lock:
            return results.training_progress(conn, protocol)

    @app.get("/api/results/measurements")
    def results_measurements():
        with lock:
            try:
                return results.measurements(conn, protocol)
            except results.Locked as exc:
                raise HTTPException(status_code=423, detail=str(exc)) from exc

    @app.get("/static/vendor/plotly.min.js")
    def plotly_js():
        # Served from the installed plotly package so the page works offline.
        try:
            import plotly
        except ImportError as exc:
            raise HTTPException(status_code=404, detail="plotly is not installed") from exc
        path = Path(plotly.__file__).resolve().parent / "package_data" / "plotly.min.js"
        if not path.exists():
            raise HTTPException(status_code=404, detail="plotly.min.js not found")
        return FileResponse(path, media_type="text/javascript")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
