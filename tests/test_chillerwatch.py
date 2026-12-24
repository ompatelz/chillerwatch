import time

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from chillerwatch import app as app_module
from chillerwatch.app import create_app
from chillerwatch.data import synthetic
from chillerwatch.model import features, is_high, runs
from chillerwatch.service import Service
from chillerwatch.train import inject, score_events


def test_features_never_look_closer_than_24_hours():
    index = pd.date_range("2017-01-01", periods=800, freq="h")
    y = pd.Series(np.arange(800.0), index=index)
    temp = pd.Series(10.0, index=index)
    changed = y.copy()
    changed.iloc[-24:] = 1e6
    pd.testing.assert_series_equal(
        features(y, temp, "Office").iloc[-1], features(changed, temp, "Office").iloc[-1]
    )


def test_runs_needs_three_consecutive_hours():
    flags = np.array([1, 1, 0, 1, 1, 1, 0, 1, 1, 1, 1], dtype=bool)
    assert runs(flags) == [(3, 6), (7, 11)]


def test_high_needs_both_band_and_sigma():
    cal = {"hi": 0.1, "sigma": 0.1}
    assert not is_high(0.2, cal, 3)
    assert is_high(0.4, cal, 3)


def test_injection_and_scoring():
    y = pd.Series(1.0, index=pd.date_range("2017-01-01", periods=1000, freq="h"))
    dirty, events = inject(y, np.random.default_rng(0))
    assert len(events) == 4 and dirty.sum() > y.sum() and y.sum() == 1000
    scores = score_events([events[0][:2]], events)
    assert (scores["detected"], scores["alerts"], scores["true_alerts"]) == (1, 1, 1)


@pytest.fixture
def client(tmp_path):
    # tmp_path holds no data, so the app runs on synthetic buildings.
    with TestClient(create_app(tmp_path, replay=False)) as c:
        yield c


def post(client, building, ts, kwh):
    return client.post(
        "/api/readings",
        json={"building_id": building, "timestamp": ts.isoformat(), "kwh": kwh, "air_temp": 15},
    )


def test_spike_opens_one_work_order_and_lifecycle(client):
    energy, _, _ = synthetic()
    building = energy.columns[0]
    hours = pd.date_range("2017-10-01", periods=8, freq="h")
    for ts in hours:
        r = post(client, building, ts, float(energy[building][ts]) * 3)
        assert r.status_code == 201, r.text
    [order] = client.get("/api/work-orders").json()
    assert order["status"] == "open" and order["excess_kwh"] > 0 and order["peak_ratio"] > 2
    assert order["started"] == hours[0].isoformat()

    url = f"/api/work-orders/{order['id']}"
    assert client.post(f"{url}/ack").json()["status"] == "acknowledged"
    assert client.post(f"{url}/ack").status_code == 409
    assert client.post(f"{url}/close").json()["status"] == "closed"
    assert client.post(f"{url}/close").status_code == 409
    assert client.post("/api/work-orders/999/ack").status_code == 404
    assert client.post(f"/api/work-orders/{10**30}/ack").status_code == 422

    chart = client.get(f"/api/readings/{building}", params={"hours": 8}).json()
    assert len(chart) == 8 and all(p["high"] for p in chart)


def test_normal_use_raises_nothing(client):
    energy, _, _ = synthetic()
    building = energy.columns[0]
    for ts in pd.date_range("2017-10-02", periods=24, freq="h"):
        assert post(client, building, ts, float(energy[building][ts])).status_code == 201
    assert client.get("/api/work-orders").json() == []


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"kwh": -1}, 422),
        ({"kwh": "nan"}, 422),
        ({"air_temp": 500}, 422),
        ({"building_id": "nope"}, 404),
        ({"timestamp": "0001-01-01T00:00:00"}, 422),
    ],
)
def test_intake_validation(client, change, status):
    body = {"building_id": synthetic()[0].columns[0], "timestamp": "2017-10-01T00:00:00", "kwh": 5} | change
    assert client.post("/api/readings", json=body).status_code == status


def test_old_reading_rejected(client):
    building = synthetic()[0].columns[0]
    assert post(client, building, pd.Timestamp("2017-09-30 23:00"), 5).status_code == 409


def test_api_key_guards_intake(tmp_path, monkeypatch):
    monkeypatch.setenv("API_KEY", "test-only")
    with TestClient(create_app(tmp_path, replay=False)) as c:
        body = {"building_id": synthetic()[0].columns[0], "timestamp": "2017-10-01T00:00:00", "kwh": 5}
        assert c.post("/api/readings", json=body).status_code == 401
        assert c.post("/api/readings", json=body, headers={"X-API-Key": "test-only"}).status_code == 201
        assert c.get("/").status_code == 200


@pytest.mark.parametrize("number", ["NaN", "Infinity", "1e400"])
def test_non_finite_number_is_a_422_not_a_crash(client, number):
    body = f'{{"building_id":"x","timestamp":"2017-10-01T00:00:00","kwh":{number}}}'
    r = client.post("/api/readings", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 422


def test_large_or_unsized_body_rejected(client):
    assert client.post("/api/readings", content=b"x" * 5000).status_code == 413
    assert client.post("/api/readings", content=iter([b"x"])).status_code == 413


@pytest.mark.parametrize(("in_memory", "expected"), [(True, True), (False, False)])
def test_finished_replay_restarts_only_in_memory(tmp_path, monkeypatch, in_memory, expected):
    energy, temp, info = synthetic()
    short = slice(None, "2017-10-01 01:00")
    monkeypatch.setattr(app_module, "synthetic", lambda: (energy.loc[short], temp.loc[short], info))
    monkeypatch.setenv("REPLAY_SECONDS_PER_HOUR", "0.01")
    monkeypatch.setenv("REPLAY_WARMUP_HOURS", "0")
    resets = []
    real_reset = Service.reset
    monkeypatch.setattr(Service, "reset", lambda self: (resets.append(1), real_reset(self)))
    db = ":memory:" if in_memory else str(tmp_path / "cw.db")
    with TestClient(create_app(tmp_path, db_path=db, replay=True)):
        deadline = time.monotonic() + 3
        while len(resets) < 2 and time.monotonic() < deadline:  # the first reset is the initial load
            time.sleep(0.02)
    assert (len(resets) >= 2) is expected


def test_metrics_served_for_results_card(client):
    assert client.get("/api/metrics").json()["buildings"] == 36


def test_portfolio_and_static_assets(client):
    energy, _, _ = synthetic()
    building = energy.columns[0]
    post(client, building, pd.Timestamp("2017-10-01"), 12.5)
    wall = client.get("/api/portfolio").json()
    assert set(wall) == set(energy.columns)
    assert len(wall[building]["kwh"]) == 72 and wall[building]["kwh"][-1] == 12.5
    for name in ("app.js", "app.css", "fonts/barlow-latin-400-normal.woff2", "fonts/OFL.txt"):
        assert client.get(f"/static/{name}").status_code == 200, name
