"""Intake: store a reading, score it against the forecast, and open or extend work orders."""

import sqlite3
import threading
from datetime import datetime, timedelta

import pandas as pd

from .model import HISTORY_HOURS, MIN_RUN, Forecaster, features, is_high

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
  building TEXT, ts TEXT, kwh REAL, temp REAL, forecast REAL, lo REAL, hi REAL, high INTEGER DEFAULT 0,
  PRIMARY KEY (building, ts));
CREATE TABLE IF NOT EXISTS work_orders (
  id INTEGER PRIMARY KEY, building TEXT, started TEXT, last_high TEXT,
  excess_kwh REAL, peak_ratio REAL, status TEXT DEFAULT 'open');
"""
TRANSITIONS = {"ack": ({"open"}, "acknowledged"), "close": ({"open", "acknowledged"}, "closed")}
MERGE_GAP = timedelta(hours=24)


class Rejected(ValueError):
    """The request is well formed but not acceptable in the current state."""


class Service:
    def __init__(self, model: Forecaster, buildings: dict[str, dict], db_path: str = ":memory:"):
        """`buildings` maps id -> {use, scale, lo, hi, sigma}."""
        self.model, self.buildings = model, buildings
        self.lock = threading.Lock()
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def _rows(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, args)]

    def reset(self) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM readings")
            self.db.execute("DELETE FROM work_orders")

    def seed(self, building: str, energy: pd.Series, temp: pd.Series) -> None:
        """Load unscored history so the first live reading has its lags."""
        with self.lock, self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO readings (building, ts, kwh, temp) VALUES (?, ?, ?, ?)",
                [
                    (
                        building,
                        ts.isoformat(),
                        None if pd.isna(v) else float(v),
                        None if pd.isna(t) else float(t),
                    )
                    for ts, v, t in zip(energy.index, energy, temp, strict=True)
                ],
            )

    def _score(self, building: str, ts: datetime, temp: float | None) -> tuple[float, float, float] | None:
        cal = self.buildings[building]
        since = (ts - timedelta(hours=HISTORY_HOURS)).isoformat()
        past = self._rows(
            "SELECT ts, kwh FROM readings WHERE building=? AND ts>=? AND ts<?",
            building,
            since,
            ts.isoformat(),
        )
        if len(past) < 24 * 7:
            return None  # not enough history to forecast honestly
        index = pd.date_range(end=ts, periods=HISTORY_HOURS, freq="h")
        y = pd.Series({pd.Timestamp(r["ts"]): r["kwh"] for r in past}, dtype=float).reindex(index)
        temps = pd.Series(float("nan") if temp is None else temp, index=index)
        x = features(y / cal["scale"], temps, cal["use"]).iloc[[-1]]
        p = float(self.model.predict(x)[0])
        return tuple(max(p + off, 0.0) * cal["scale"] for off in (0.0, cal["lo"], cal["hi"]))

    def ingest(self, building: str, ts: datetime, kwh: float, temp: float | None = None) -> dict:
        if building not in self.buildings:
            raise KeyError(building)
        ts = ts.replace(minute=0, second=0, microsecond=0, tzinfo=None)
        cal = self.buildings[building]
        with self.lock, self.db:
            latest = self._rows("SELECT MAX(ts) AS ts FROM readings WHERE building=?", building)[0]["ts"]
            if latest and ts.isoformat() <= latest:
                raise Rejected(f"reading must be newer than {latest}")
            scored = self._score(building, ts, temp)
            forecast, lo, hi = scored or (None, None, None)
            high = bool(scored and is_high((kwh - forecast) / cal["scale"], cal, self.model.threshold))
            self.db.execute(
                "INSERT INTO readings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (building, ts.isoformat(), kwh, temp, forecast, lo, hi, int(high)),
            )
            order = self._work_order(building, ts) if high else None
        return {"forecast": forecast, "lo": lo, "hi": hi, "high": high, "work_order": order}

    def _work_order(self, building: str, ts: datetime) -> int | None:
        since = (ts - timedelta(hours=MIN_RUN - 1)).isoformat()
        run = self._rows(
            "SELECT ts, kwh, forecast FROM readings WHERE building=? AND ts>=? AND high=1 ORDER BY ts",
            building,
            since,
        )
        if len(run) < MIN_RUN:
            return None
        existing = self._rows(
            "SELECT * FROM work_orders WHERE building=? AND status!='closed' AND last_high>=?",
            building,
            (ts - MERGE_GAP).isoformat(),
        )
        # Count only hours not already booked on an order for this building.
        booked = self._rows("SELECT MAX(last_high) AS t FROM work_orders WHERE building=?", building)[0]["t"]
        new = [r for r in run if not booked or r["ts"] > booked]
        excess = sum(r["kwh"] - r["forecast"] for r in new)
        peak = max(r["kwh"] / max(r["forecast"], 1e-9) for r in run)
        if existing:
            order = existing[-1]
            self.db.execute(
                "UPDATE work_orders SET last_high=?, excess_kwh=excess_kwh+?, peak_ratio=MAX(peak_ratio, ?)"
                " WHERE id=?",
                (ts.isoformat(), excess, peak, order["id"]),
            )
            return order["id"]
        if not new:
            return None
        return self.db.execute(
            "INSERT INTO work_orders (building, started, last_high, excess_kwh, peak_ratio)"
            " VALUES (?, ?, ?, ?, ?)",
            (building, new[0]["ts"], ts.isoformat(), excess, peak),
        ).lastrowid

    def transition(self, order_id: int, action: str) -> dict:
        allowed, target = TRANSITIONS[action]
        with self.lock, self.db:
            rows = self._rows("SELECT * FROM work_orders WHERE id=?", order_id)
            if not rows:
                raise KeyError(order_id)
            if rows[0]["status"] not in allowed:
                raise Rejected(f"cannot {action} a work order that is {rows[0]['status']}")
            self.db.execute("UPDATE work_orders SET status=? WHERE id=?", (target, order_id))
        return {**rows[0], "status": target}

    def work_orders(self) -> list[dict]:
        with self.lock:
            return self._rows(
                "SELECT * FROM work_orders ORDER BY status='closed', last_high DESC, id DESC LIMIT 200"
            )

    def series(self, building: str, hours: int, end: str | None = None) -> list[dict]:
        if building not in self.buildings:
            raise KeyError(building)
        with self.lock:
            rows = self._rows(
                "SELECT ts, kwh, forecast, lo, hi, high FROM readings WHERE building=? AND ts<=?"
                " ORDER BY ts DESC LIMIT ?",
                building,
                end or "9999",
                hours,
            )
        return rows[::-1]

    def recent(self, hours: int) -> dict[str, dict]:
        """Last `hours` up to the newest reading, per building, for the wall's sparklines."""
        with self.lock:
            now = self._rows("SELECT MAX(ts) AS ts FROM readings")[0]["ts"]
            if not now:
                return {}
            since = (datetime.fromisoformat(now) - timedelta(hours=hours)).isoformat()
            out = {}
            for b in self.buildings:
                rows = self._rows(
                    "SELECT kwh, hi, high FROM readings WHERE building=? AND ts>? ORDER BY ts", b, since
                )
                out[b] = {
                    "kwh": [r["kwh"] for r in rows],
                    "hi": [r["hi"] for r in rows],
                    "high": bool(rows and rows[-1]["high"]),
                }
        return out

    def summary(self) -> dict:
        with self.lock:
            now = self._rows("SELECT MAX(ts) AS ts FROM readings")[0]["ts"]
            counts = self._rows(
                "SELECT building, COUNT(*) AS n FROM work_orders WHERE status!='closed' GROUP BY building"
            )
        open_by = {c["building"]: c["n"] for c in counts}
        return {
            "now": now,
            "buildings": [
                {"id": b, "use": c["use"], "open_orders": open_by.get(b, 0)}
                for b, c in self.buildings.items()
            ],
        }
