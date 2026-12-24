"""HTTP API, live replay and the dashboard."""

import asyncio
import contextlib
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

import pandas as pd
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from .data import load, synthetic
from .model import ARTIFACT_DIR, Forecaster
from .service import Rejected, Service

STATIC = Path(__file__).parent / "static"
REPLAY_START = pd.Timestamp("2017-10-01")  # first hour of the test period: unseen by training
SEED_DAYS = 29
MAX_BODY = 4096  # a reading is about 150 bytes
log = logging.getLogger("chillerwatch")


class Reading(BaseModel):
    building_id: str = Field(max_length=100)
    timestamp: datetime = Field(description="local building time, hourly")
    kwh: float = Field(ge=0, le=1e7, allow_inf_nan=False)
    air_temp: float | None = Field(default=None, ge=-90, le=60, allow_inf_nan=False)

    @field_validator("timestamp")
    @classmethod
    def plausible_year(cls, v: datetime) -> datetime:
        if not 2000 <= v.year < 2100:
            raise ValueError("year must be between 2000 and 2099")
        return v


def build(data_dir: Path, db_path: str, model: Forecaster):
    real = (data_dir / "energy.csv").exists()
    energy, temp, info = load(data_dir) if real else synthetic()
    before = REPLAY_START - pd.Timedelta("1h")
    buildings = {
        b: {
            "use": info.use[b],
            **model.building(b, energy[b].loc[:before], temp[b].loc[:before], info.use[b]),
        }
        for b in energy
    }
    service = Service(model, buildings, db_path)
    history = slice(REPLAY_START - timedelta(days=SEED_DAYS), before)

    def restart():
        """Drop readings and work orders and load the history again."""
        service.reset()
        for b in energy:
            service.seed(b, energy[b].loc[history], temp[b].loc[history])

    restart()
    source = "Building Data Genome Project 2 (real meters, replayed)" if real else "SYNTHETIC demo data"
    return service, restart, energy.loc[REPLAY_START:], temp.loc[REPLAY_START:], source


def replay_hour(service: Service, ts: pd.Timestamp, energy: pd.Series, temp: pd.Series) -> None:
    for b, kwh in energy.dropna().items():
        t = temp[b]
        # Rejected: already ingested (restart on an existing database, or posted by a client).
        with contextlib.suppress(Rejected):
            service.ingest(b, ts.to_pydatetime(), float(kwh), None if pd.isna(t) else float(t))


def create_app(
    data_dir: Path = Path("data"), db_path: str | None = None, replay: bool | None = None
) -> FastAPI:
    db_path = db_path or os.getenv("DB_PATH", ":memory:")
    replay = os.getenv("REPLAY", "1") == "1" if replay is None else replay
    seconds = float(os.getenv("REPLAY_SECONDS_PER_HOUR", "1.0"))
    warmup = int(os.getenv("REPLAY_WARMUP_HOURS", "168"))
    api_key = os.getenv("API_KEY", "")
    service, restart, energy, temp, source = build(data_dir, db_path, Forecaster.load())

    async def run_replay():
        while True:
            for i, ts in enumerate(energy.index):
                try:
                    await asyncio.to_thread(replay_hour, service, ts, energy.loc[ts], temp.loc[ts])
                except Exception:
                    log.exception("replay failed at %s", ts)
                await asyncio.sleep(0 if i < warmup else seconds)
            # Start over, so visitors' acknowledge/close clicks do not last. Never wipe a database file.
            if db_path != ":memory:":
                return
            await asyncio.to_thread(restart)

    @asynccontextmanager
    async def lifespan(_app):
        task = asyncio.create_task(run_replay()) if replay else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="ChillerWatch", version="0.1.0", lifespan=lifespan)
    app.state.service = service
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        # The body is read into memory before the API key is checked, so cap it here.
        headers = request.headers
        if "transfer-encoding" in headers or int(headers.get("content-length", 0)) > MAX_BODY:
            return JSONResponse({"detail": "request body too large or unsized"}, status_code=413)
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    def invalid(_req, exc):
        # The default handler echoes the input, and crashes on NaN or Infinity.
        errors = [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    def check_key(x_api_key: Annotated[str, Header()] = ""):
        if api_key and not secrets.compare_digest(x_api_key.encode(), api_key.encode()):
            raise HTTPException(401, "missing or wrong X-API-Key")

    @app.exception_handler(Rejected)
    def rejected(_req, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(KeyError)
    def unknown(_req, exc):
        return JSONResponse({"detail": f"not found: {exc.args[0]}"}, status_code=404)

    @app.get("/")
    def dashboard():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/metrics")
    def metrics():
        return FileResponse(ARTIFACT_DIR / "metrics.json")

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/api/status")
    def status():
        return {"source": source, "replaying": replay, **service.summary()}

    @app.post("/api/readings", status_code=201, dependencies=[Depends(check_key)])
    def post_reading(r: Reading):
        return service.ingest(r.building_id, r.timestamp, r.kwh, r.air_temp)

    @app.get("/api/readings/{building_id:path}")
    def readings(
        building_id: str,
        hours: Annotated[int, Query(ge=1, le=1000)] = 168,
        end: datetime | None = None,
    ):
        return service.series(building_id, hours, end.replace(tzinfo=None).isoformat() if end else None)

    @app.get("/api/portfolio")
    def portfolio():
        return service.recent(72)

    @app.get("/api/work-orders")
    def work_orders():
        return service.work_orders()

    @app.post("/api/work-orders/{order_id}/{action}")
    def act(order_id: Annotated[int, Field(ge=1, le=2**31)], action: Literal["ack", "close"]):
        return service.transition(order_id, action)

    return app
