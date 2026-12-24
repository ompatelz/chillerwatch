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
from fastapi.middleware.gzip import GZipMiddleware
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
HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; object-src 'none'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Strict-Transport-Security": "max-age=31536000",
}
DOCS_HEADERS = HEADERS | {
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline' cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' cdn.jsdelivr.net; img-src 'self' data: fastapi.tiangolo.com; "
    "frame-ancestors 'none'"
}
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

    def forecasts(hours: pd.DatetimeIndex) -> dict:
        """Forecasts for these replay hours in one model call per building, so warm-up takes seconds."""
        span = slice(hours[0] - timedelta(days=SEED_DAYS), hours[-1])
        return {b: service.batch_scores(b, energy[b].loc[span], temp[b].loc[span]) for b in energy}

    source = "Building Data Genome Project 2 (real meters, replayed)" if real else "SYNTHETIC demo data"
    return service, restart, energy.loc[REPLAY_START:], temp.loc[REPLAY_START:], forecasts, source


def replay_hour(service: Service, ts: pd.Timestamp, energy: pd.Series, temp: pd.Series, scores: dict) -> None:
    for b, kwh in energy.dropna().items():
        t = temp[b]
        # Rejected: already ingested (restart on an existing database, or posted by a client).
        with contextlib.suppress(Rejected):
            at = ts.to_pydatetime()
            # A POSTed reading changes this building's history, so its stored forecasts no longer apply.
            scored = None if b in service.posted else scores.get(b, {}).get(at)
            service.ingest(b, at, float(kwh), None if pd.isna(t) else float(t), scored)


def create_app(
    data_dir: Path = Path("data"), db_path: str | None = None, replay: bool | None = None
) -> FastAPI:
    db_path = db_path or os.getenv("DB_PATH", ":memory:")
    replay = os.getenv("REPLAY", "1") == "1" if replay is None else replay
    seconds = float(os.getenv("REPLAY_SECONDS_PER_HOUR", "1.0"))
    warmup = int(os.getenv("REPLAY_WARMUP_HOURS", "168"))
    api_key = os.getenv("API_KEY", "")
    # The in-memory database is the public demo: each browser gets its own acknowledge/close state.
    demo = db_path == ":memory:"
    service, restart, energy, temp, forecasts, source = build(data_dir, db_path, Forecaster.load())

    async def run_replay():
        scores = {}  # an hour without a stored forecast is scored one reading at a time
        while True:
            for i, ts in enumerate(energy.index):
                try:
                    if i in (0, warmup):  # the warm-up hours first, so the dashboard fills at once
                        hours = energy.index[i : warmup if i < warmup else None]
                        scores = await asyncio.to_thread(forecasts, hours)
                    await asyncio.to_thread(replay_hour, service, ts, energy.loc[ts], temp.loc[ts], scores)
                except Exception:
                    log.exception("replay failed at %s", ts)
                await asyncio.sleep(0 if i < warmup else seconds)
            # Start over, so visitors' acknowledge/close clicks do not last. Never wipe a database file.
            if not demo:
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
    # The dashboard polls every 2 s; the portfolio alone is about 65 kB uncompressed.
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        # The body is read into memory before the API key is checked, so cap it here.
        headers = request.headers
        if "transfer-encoding" in headers or int(headers.get("content-length", 0)) > MAX_BODY:
            return JSONResponse({"detail": "request body too large or unsized"}, status_code=413)
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        # FastAPI's /docs page loads Swagger UI from a CDN with an inline script.
        docs = request.url.path in ("/docs", "/redoc")
        response.headers.update(DOCS_HEADERS if docs else HEADERS)
        return response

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

    def visitor(x_session: Annotated[str, Header(pattern=r"^([A-Za-z0-9-]{8,64})?$")] = ""):
        return (x_session or None) if demo else None

    Visitor = Annotated[str | None, Depends(visitor)]

    @app.get("/api/status")
    def status(session: Visitor):
        return {"source": source, "replaying": replay, "private_clicks": demo, **service.summary(session)}

    @app.post("/api/readings", status_code=201, dependencies=[Depends(check_key)])
    def post_reading(r: Reading):
        result = service.ingest(r.building_id, r.timestamp, r.kwh, r.air_temp)
        service.posted.add(r.building_id)
        return result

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
    def work_orders(session: Visitor):
        return service.work_orders(session)

    @app.post("/api/work-orders/{order_id}/{action}")
    def act(
        order_id: Annotated[int, Field(ge=1, le=2**31)],
        action: Literal["ack", "close"],
        session: Visitor,
        x_session: Annotated[str, Header()] = "",
    ):
        # Required even with a shared database: another website cannot add a custom header to a
        # cross-site POST without a CORS preflight, which this app does not grant.
        if not x_session or (demo and not session):
            raise HTTPException(400, "send an X-Session header (8-64 letters, digits or dashes)")
        return service.transition(order_id, action, session)

    return app
