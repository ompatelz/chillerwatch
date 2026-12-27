import importlib.util
import time
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from chillerwatch import app as app_module
from chillerwatch import check as checker
from chillerwatch import service as service_module
from chillerwatch import whatif
from chillerwatch.app import create_app
from chillerwatch.data import synthetic
from chillerwatch.model import Forecaster, band, calibrate, features, is_high, runs, slot, slots
from chillerwatch.service import Service
from chillerwatch.train import TEST_START, evaluate_detection, inject, median_baseline, score_events


def test_features_never_look_closer_than_24_hours():
    index = pd.date_range("2017-01-01", periods=800, freq="h")
    y = pd.Series(np.arange(800.0), index=index)
    temp = pd.Series(10.0, index=index)
    changed = y.copy()
    changed.iloc[-24:] = 1e6
    pd.testing.assert_series_equal(
        features(y, temp, "Office").iloc[-1], features(changed, temp, "Office").iloc[-1]
    )


def test_median_baseline_is_the_median_of_loads_at_least_24_hours_old():
    index = pd.date_range("2017-01-01", periods=800, freq="h")
    y = pd.Series(np.arange(800.0), index=index)
    last = median_baseline(features(y, pd.Series(10.0, index=index), "Office"))[-1]
    # lag24 775, lag168 631, lag336 463, median of the four weekly lags 379
    assert last == (463 + 631) / 2


def test_runs_needs_enough_consecutive_hours():
    flags = np.array([1, 1, 0, 1, 1, 1, 0, 1, 1, 1, 1], dtype=bool)
    assert runs(flags, 3) == [(3, 6), (7, 11)]


def test_high_needs_both_band_and_sigma():
    cal = {"hi": 0.1, "sigma": 0.1}
    assert not is_high(0.2, cal, 3)
    assert is_high(0.4, cal, 3)


def test_band_follows_hour_of_day_and_weekend():
    index = pd.date_range("2017-07-01", periods=24 * 91, freq="h")
    noisy_nights = np.where(index.hour < 6, 1.0, 0.1)
    residual = pd.Series(np.random.default_rng(0).normal(0, noisy_nights), index=index)
    cal = calibrate(residual)
    at = band(cal, pd.DatetimeIndex(["2017-07-03 03:00", "2017-07-03 12:00", "2017-07-01 03:00"]))
    assert len(cal["hi"]) == 48 and at["hi"][0] > at["hi"][1]
    assert at["hi"][2] == cal["hi"][27]  # 1 July 2017 was a Saturday


def test_single_slot_matches_vectorised():
    index = pd.date_range("2017-07-01", periods=24 * 8, freq="h")
    assert [slot(t) for t in index.to_pydatetime()] == slots(index).tolist()


def test_static_demo_is_recorded_from_the_backend(tmp_path):
    path = Path(__file__).parents[1] / "scripts" / "build_demo.py"
    spec = importlib.util.spec_from_file_location("build_demo", path)
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)

    shot = demo.record(tmp_path, hours=24 * 14, warmup=24)  # no data there: synthetic buildings
    energy, _, _ = synthetic()
    building = energy.columns[0]
    column = shot["series"][building]
    assert len(column["kwh"]) == demo.LEAD + 24 * 14
    assert column["kwh"][demo.LEAD] == round(float(energy[building]["2017-10-01 00:00"]), 1)
    assert column["forecast"][demo.LEAD] is not None and column["forecast"][demo.LEAD - 1] is None
    assert shot["changes"] and {o["status"] for _, o in shot["changes"]} <= {"open", "cleared"}

    html = demo.page()
    assert "Content-Security-Policy" in html and "Static demo" in html
    assert 'src="/' not in html and 'href="/' not in html
    assert 'href="check.html"' in html

    energy, temp, info = synthetic()
    demo.check_page(tmp_path, energy, temp, info.use)
    assert checker.parse((tmp_path / "sample.csv").read_text())[0].kwh.notna().all()
    script = (tmp_path / "check.js").read_text(encoding="utf-8")
    for name in (
        "__init__.py",
        "data.py",
        "model.py",
        "check.py",
        "artifacts/model.txt",
        "artifacts/meta.json",
    ):
        assert f'"{name}"' in script and (tmp_path / "py" / name).exists(), name


def test_injection_and_scoring():
    y = pd.Series(1.0, index=pd.date_range("2017-01-01", periods=1000, freq="h"))
    dirty, events = inject(y, np.random.default_rng(0))
    assert len(events) == 4 and dirty.sum() > y.sum() and y.sum() == 1000
    scores = score_events([events[0][:2]], events)
    assert (scores["detected"], scores["alerts"], scores["true_alerts"]) == (1, 1, 1)


ME = {"X-Session": "visitor-one"}


@pytest.fixture
def client(tmp_path):
    # tmp_path holds no data, so the app runs on synthetic buildings.
    with TestClient(create_app(tmp_path, replay=False), headers=ME) as c:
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


def open_order(client):
    energy, _, _ = synthetic()
    building = energy.columns[0]
    for ts in pd.date_range("2017-10-01", periods=4, freq="h"):
        post(client, building, ts, float(energy[building][ts]) * 3)
    return building, client.get("/api/work-orders").json()[0]["id"]


def test_demo_clicks_stay_with_the_visitor_who_made_them(client):
    _, order = open_order(client)
    other = {"X-Session": "visitor-two"}
    assert client.post(f"/api/work-orders/{order}/close").json()["status"] == "closed"
    assert client.get("/api/work-orders").json()[0]["status"] == "closed"
    assert client.get("/api/work-orders", headers=other).json()[0]["status"] == "open"
    assert [b["open_orders"] for b in client.get("/api/status", headers=other).json()["buildings"]][0] == 1
    assert client.post(f"/api/work-orders/{order}/ack", headers={"X-Session": ""}).status_code == 400
    assert client.post(f"/api/work-orders/{order}/ack", headers={"X-Session": "a b"}).status_code == 422


def test_new_high_hours_reopen_an_order_the_visitor_closed(client):
    building, order = open_order(client)
    client.post(f"/api/work-orders/{order}/close")
    energy, _, _ = synthetic()
    ts = pd.Timestamp("2017-10-01 04:00")
    post(client, building, ts, float(energy[building][ts]) * 3)
    [shown] = client.get("/api/work-orders").json()
    assert shown["id"] == order and shown["status"] == "open"
    assert client.post(f"/api/work-orders/{order}/close").json()["status"] == "closed"


def test_shared_database_actions_need_the_custom_header(tmp_path):
    with TestClient(create_app(tmp_path, db_path=str(tmp_path / "cw.db"), replay=False), headers=ME) as c:
        _, order = open_order(c)
        del c.headers["X-Session"]  # what a cross-site form post looks like
        assert c.post(f"/api/work-orders/{order}/ack").status_code == 400
        assert c.post(f"/api/work-orders/{order}/ack", headers=ME).status_code == 200


def test_number_of_remembered_visitors_is_bounded(client, monkeypatch):
    monkeypatch.setattr(service_module, "MAX_SESSIONS", 3)
    _, order = open_order(client)
    for i in range(5):
        client.post(f"/api/work-orders/{order}/ack", headers={"X-Session": f"visitor-{i:03}"})
    assert list(client.app.state.service.views) == ["visitor-002", "visitor-003", "visitor-004"]


def test_untouched_order_is_cleared_after_three_quiet_days(client):
    building, _ = open_order(client)
    energy, _, _ = synthetic()
    later = pd.Timestamp("2017-10-04 12:00")
    post(client, building, later, float(energy[building][later]))
    assert client.get("/api/work-orders").json()[0]["status"] == "cleared"


def test_precomputed_forecasts_equal_the_live_ones(client):
    service = client.app.state.service
    energy, temp, _ = synthetic()
    building = energy.columns[0]
    history = slice("2017-09-02", None)
    batch = service.batch_scores(building, energy[building].loc[history], temp[building].loc[history])
    for ts in pd.date_range("2017-10-01", periods=30, freq="h"):
        kwh, t = float(energy[building][ts]), float(temp[building][ts])
        live = service.ingest(building, ts.to_pydatetime(), kwh, t)
        assert batch[ts.to_pydatetime()] == pytest.approx((live["forecast"], live["lo"], live["hi"]))


def test_security_headers(client):
    for path in ("/", "/api/status", "/static/app.js"):
        headers = client.get(path).headers
        assert headers["content-security-policy"].startswith("default-src 'self'")
        assert "unsafe" not in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
    assert "cdn.jsdelivr.net" in client.get("/docs").headers["content-security-policy"]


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
    assert client.get("/api/portfolio").headers["content-encoding"] == "gzip"


def test_whatif_panel_matches_the_evaluation_code():
    energy, temp, info = synthetic()
    model = Forecaster.load()
    data = whatif.sweep(energy, temp, info.use, model)
    [stored] = [r for r in data["results"] if [r["threshold"], r["min_run"]] == data["default"]]

    series = {}
    before = slice(None, "2017-09-30 23:00")
    for b in energy:
        cal = model.building(b, energy[b].loc[before], temp[b].loc[before], info.use[b])
        series[b] = (energy[b] / cal["scale"], temp[b], info.use[b], cal)
    [expected] = evaluate_detection(series, model.predict, [data["default"]], TEST_START, None, [whatif.SEED])

    caught = [v for v in stored["ahead"] if v >= 0]
    assert len(data["faults"]) == expected["events"]
    assert len(caught) / expected["events"] == expected["recall"] > 0
    assert sum(a[4] for a in stored["alerts"]) / len(stored["alerts"]) == expected["precision"]
    # What is still ahead at the alert can never exceed what the fault added.
    assert all(v <= f[4] for v, f in zip(stored["ahead"], data["faults"], strict=True))


def test_open_order_share_falls_when_old_orders_are_cleared(monkeypatch):
    path = Path(__file__).parents[1] / "scripts" / "reproduce_readme.py"
    spec = importlib.util.spec_from_file_location("reproduce_readme", path)
    repro = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(repro)

    energy, temp, info = synthetic()
    energy, temp = energy.loc[:"2017-10-21", energy.columns[:2]], temp.loc[:"2017-10-21", energy.columns[:2]]
    model = Forecaster.load()
    before = slice(None, "2017-09-30 23:00")
    cals = {b: model.building(b, energy[b].loc[before], temp[b].loc[before], info.use[b]) for b in energy}
    share = [
        repro.open_share(energy, temp, info.use, model, cals, model.min_run, timedelta(hours=h))
        for h in (72, 10**5)
    ]
    assert 0 < share[0] < share[1] <= 1
    assert model.min_run == model.meta["min_run"]
    assert service_module.CLEAR_AFTER.days == 3


def meter_csv(energy, temp) -> str:
    frame = pd.DataFrame({"kwh": energy, "air_temp": temp})
    return frame.to_csv(index_label="timestamp", date_format="%Y-%m-%d %H:%M")


def test_check_flags_a_fault_in_an_uploaded_file_and_learns_only_from_before_it():
    energy, temp, _ = synthetic()  # made-up buildings, six months, spikes every 13 days
    y, t = energy.iloc[:, 0].copy(), temp.iloc[:, 0]
    y.iloc[-200:-190] *= 2
    model = Forecaster.load()
    result = checker.check(meter_csv(y, t), "Office", model)
    fault = y.index[-200]
    [hit] = [a for a in result["alerts"] if a["start"] <= fault.isoformat() <= a["end"]]
    assert hit["excess_kwh"] == pytest.approx(hit["used_kwh"] - hit["forecast_kwh"]) and hit["excess_kwh"] > 0
    assert len(result["series"]["kwh"]) == 24 * checker.CHECK_DAYS

    start = pd.Timestamp(result["from"])
    changed = y.copy()
    changed.loc[start:] *= 5
    frames = [checker.parse(meter_csv(v, t))[0] for v in (y, changed)]
    first, second = (checker.calibration(model, f, "Office", start) for f in frames)
    assert first == second


def test_check_refuses_files_it_cannot_judge_honestly():
    model = Forecaster.load()
    energy, temp, _ = synthetic()
    y, t = energy.iloc[:, 0], temp.iloc[:, 0]
    gaps = y.copy()
    gaps.iloc[-500:] = np.nan
    for text, message in [
        (meter_csv(y[-24 * 100 :], t[-24 * 100 :]), "too short"),
        (meter_csv(gaps, t), "missing hours"),
        ("time,power\n1,2\n", "must name the columns"),
        ("timestamp,kwh\n03/04/2025 14:00,5\n", "line 2: timestamps"),
        ("timestamp,kwh\n2025-03-04 14:15,5\n", "on the hour"),
        ("timestamp,kwh\n2025-13-04 14:00,5\n", "not a real date"),
        ('timestamp,kwh\n2025-03-04 14:00,"1,5"\n', "not a number"),
        ("timestamp,kwh\n2025-03-04 14:00,inf\n", "not a number"),
        ("timestamp,kwh\n2025-03-04 14:00,1e308\n", "not a number"),
        ("timestamp,kwh\n", "no readings"),
    ]:
        with pytest.raises(ValueError, match=message):
            checker.check(text, "Office", model)


def test_check_parse_reports_what_it_changed():
    text = "Timestamp,kWh\n2025-03-04 14:00,0\n2025-03-04 14:00,7\n2025-03-04 16:00,3\n"
    frame, notes = checker.parse(text)
    assert len(frame) == 3 and frame.kwh.isna().sum() == 2 and frame.kwh.iloc[-1] == 3
    assert len(notes) == 3


def test_check_accepts_trailing_commas_but_not_extra_values():
    rows = "2025-03-04 14:00,5,\n2025-03-04 15:00,6,\n"
    frame, _ = checker.parse("timestamp,kwh\n" + rows)
    assert frame.kwh.tolist() == [5, 6]
    with pytest.raises(ValueError, match="more values"):
        checker.parse("timestamp,kwh\n2025-03-04 14:00,12,5\n")
    # A large file with no line breaks used to take minutes in the delimiter sniffer.
    with pytest.raises(ValueError, match="does not read as a CSV"):
        checker.parse("a" * 3_000_000)


def test_unseen_evaluation_runs_on_buildings_outside_the_model(tmp_path):
    path = Path(__file__).parents[1] / "scripts" / "evaluate_unseen.py"
    spec = importlib.util.spec_from_file_location("evaluate_unseen", path)
    unseen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(unseen)

    energy, temp, info = synthetic()
    energy.iloc[:, :2].to_csv(tmp_path / "energy.csv", index_label="timestamp")
    info.iloc[:2].to_csv(tmp_path / "buildings.csv")
    temp.iloc[:, :1].set_axis(["synthetic"], axis=1).rename_axis(columns="site_id").stack().rename(
        "airTemperature"
    ).reset_index().to_csv(tmp_path / "weather.csv", index=False)
    result = unseen.evaluate(tmp_path, Forecaster.load())
    assert result["buildings"] == 2 and result["model"]["events"] > 0
