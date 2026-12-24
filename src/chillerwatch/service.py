"""Intake: store a reading, score it against the forecast, and open or extend work orders."""

import sqlite3
import threading
from collections import Counter, OrderedDict
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from .model import HISTORY_HOURS, Forecaster, band, features, is_high, slot

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
  building TEXT, ts TEXT, kwh REAL, temp REAL, forecast REAL, lo REAL, hi REAL, high INTEGER DEFAULT 0,
  PRIMARY KEY (building, ts));
CREATE INDEX IF NOT EXISTS readings_ts ON readings (ts);
CREATE TABLE IF NOT EXISTS work_orders (
  id INTEGER PRIMARY KEY, building TEXT, started TEXT, last_high TEXT,
  excess_kwh REAL, peak_ratio REAL, status TEXT DEFAULT 'open');
"""
TRANSITIONS = {
    "ack": ({"open"}, "acknowledged"),
    "close": ({"open", "acknowledged", "cleared"}, "closed"),
}
MERGE_GAP = timedelta(hours=24)
CLEAR_AFTER = timedelta(hours=72)  # the wall's window: an order nobody took up stops counting after this
MAX_SESSIONS = 200  # visitors whose clicks are remembered, least recently seen dropped first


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
        # visitor -> {order id: (status they set, last_high at that moment)}
        self.views: OrderedDict[str, dict[int, tuple[str, str]]] = OrderedDict()
        self.posted: set[str] = set()  # buildings with readings from the API since the last reset

    def _rows(self, sql: str, *args) -> list[dict]:
        return [dict(r) for r in self.db.execute(sql, args)]

    def reset(self) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM readings")
            self.db.execute("DELETE FROM work_orders")
            self.views.clear()  # order ids start again
            self.posted.clear()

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
        return self._bands(cal, x)[0]

    def batch_scores(self, building: str, energy: pd.Series, temp: pd.Series) -> dict[datetime, tuple]:
        """The same numbers as `_score`, for a whole series of stored readings in one model call."""
        cal = self.buildings[building]
        x = features(energy / cal["scale"], temp, cal["use"])
        return dict(zip(x.index.to_pydatetime(), self._bands(cal, x), strict=True))

    def _bands(self, cal: dict, x: pd.DataFrame) -> list[tuple[float, float, float]]:
        """(forecast, band bottom, band top) in kWh for each row of features."""
        p, limits = self.model.predict(x), band(cal, x.index)
        columns = [np.maximum(p + off, 0.0) * cal["scale"] for off in (0.0, limits["lo"], limits["hi"])]
        return list(zip(*(c.tolist() for c in columns), strict=True))

    def ingest(
        self,
        building: str,
        ts: datetime,
        kwh: float,
        temp: float | None = None,
        scored: tuple[float, float, float] | None = None,
    ) -> dict:
        if building not in self.buildings:
            raise KeyError(building)
        ts = ts.replace(minute=0, second=0, microsecond=0, tzinfo=None)
        cal = self.buildings[building]
        with self.lock, self.db:
            latest = self._rows("SELECT MAX(ts) AS ts FROM readings WHERE building=?", building)[0]["ts"]
            if latest and ts.isoformat() <= latest:
                raise Rejected(f"reading must be newer than {latest}")
            scored = scored or self._score(building, ts, temp)
            forecast, lo, hi = scored or (None, None, None)
            limits = {k: cal[k][slot(ts)] for k in ("hi", "sigma")}
            high = bool(scored and is_high((kwh - forecast) / cal["scale"], limits, self.model.threshold))
            self.db.execute(
                "INSERT INTO readings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (building, ts.isoformat(), kwh, temp, forecast, lo, hi, int(high)),
            )
            order = self._work_order(building, ts) if high else None
            self.db.execute(
                "UPDATE work_orders SET status='cleared' WHERE building=? AND status='open' AND last_high<?",
                (building, (ts - CLEAR_AFTER).isoformat()),
            )
        return {"forecast": forecast, "lo": lo, "hi": hi, "high": high, "work_order": order}

    def _work_order(self, building: str, ts: datetime) -> int | None:
        since = (ts - timedelta(hours=self.model.min_run - 1)).isoformat()
        run = self._rows(
            "SELECT ts, kwh, forecast FROM readings WHERE building=? AND ts>=? AND high=1 ORDER BY ts",
            building,
            since,
        )
        if len(run) < self.model.min_run:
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

    def _view(self, session: str | None) -> dict[int, tuple[str, str]]:
        """One visitor's own order statuses. Call with the lock held."""
        if session is None or session not in self.views:
            return {}
        self.views.move_to_end(session)
        return self.views[session]

    @staticmethod
    def _status(view: dict, order: dict) -> str:
        status, seen = view.get(order["id"], (order["status"], order["last_high"]))
        # "Closed" covers the hours the visitor saw: new high hours on the same order show it again.
        return order["status"] if status == "closed" and seen != order["last_high"] else status

    def transition(self, order_id: int, action: str, session: str | None = None) -> dict:
        """With a `session`, the change is visible to that visitor only and the database is not touched."""
        allowed, target = TRANSITIONS[action]
        with self.lock, self.db:
            rows = self._rows("SELECT * FROM work_orders WHERE id=?", order_id)
            if not rows:
                raise KeyError(order_id)
            status = self._status(self._view(session), rows[0])
            if status not in allowed:
                raise Rejected(f"cannot {action} a work order that is {status}")
            if session is None:
                self.db.execute("UPDATE work_orders SET status=? WHERE id=?", (target, order_id))
            else:
                self.views.setdefault(session, {})[order_id] = (target, rows[0]["last_high"])
                self.views.move_to_end(session)
                while len(self.views) > MAX_SESSIONS:
                    self.views.popitem(last=False)
        return {**rows[0], "status": target}

    def work_orders(self, session: str | None = None) -> list[dict]:
        with self.lock:
            rows = self._rows("SELECT * FROM work_orders ORDER BY last_high DESC, id DESC")
            view = self._view(session)
            for r in rows:
                r["status"] = self._status(view, r)
        done = ("cleared", "closed")
        return sorted(rows, key=lambda r: done.index(r["status"]) + 1 if r["status"] in done else 0)[:200]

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
            out = {b: {"kwh": [], "hi": [], "high": False} for b in self.buildings}
            for r in self.db.execute(
                "SELECT building, kwh, hi, high FROM readings WHERE ts>? ORDER BY ts", (since,)
            ):
                if (tile := out.get(r["building"])) is not None:
                    # One decimal is finer than a sparkline pixel, and halves the compressed size.
                    tile["kwh"].append(None if r["kwh"] is None else round(r["kwh"], 1))
                    tile["hi"].append(None if r["hi"] is None else round(r["hi"], 1))
                    tile["high"] = bool(r["high"])
        return out

    def summary(self, session: str | None = None) -> dict:
        with self.lock:
            now = self._rows("SELECT MAX(ts) AS ts FROM readings")[0]["ts"]
        counts = Counter(
            o["building"] for o in self.work_orders(session) if o["status"] in ("open", "acknowledged")
        )
        return {
            "now": now,
            "buildings": [
                {"id": b, "use": c["use"], "open_orders": counts[b]} for b, c in self.buildings.items()
            ],
        }
