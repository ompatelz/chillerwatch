"""Train on a time split, compare with two simple baselines, and evaluate detection on injected anomalies."""

import json
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from .data import load
from .model import ARTIFACT_DIR, Forecaster, band, calibrate, features, is_high, runs

CAL_START, TEST_START = pd.Timestamp("2017-07-01"), pd.Timestamp("2017-10-01")
THRESHOLDS = [2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0]
MIN_RUNS = [2, 3, 4, 5]
VALIDATION_SEEDS = [1, 11, 21]  # several sets of injected events, so the choice is less down to luck
PARAMS = {
    "objective": "huber",
    "alpha": 0.1,
    "learning_rate": 0.05,
    "num_leaves": 63,
    "min_data_in_leaf": 200,
    "feature_fraction": 0.9,
    "seed": 42,
    "deterministic": True,
    "verbosity": -1,
}


def inject(y: pd.Series, rng: np.random.Generator) -> tuple[pd.Series, list[tuple[int, int, float]]]:
    """Add SYNTHETIC excess-use events (one per 10 days) to a real series. Returns (series, events)."""
    out, events = y.copy(), []
    for window in range(0, len(y) - 240 + 1, 240):
        start = window + int(rng.integers(0, 200))
        end = start + int(rng.integers(4, 25))
        factor = float(rng.choice([1.2, 1.4, 1.7]))
        out.iloc[start:end] *= factor
        events.append((start, end, factor))
    return out, events


def _overlap(a: tuple[int, int], b: tuple) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def score_events(alerts: list, events: list) -> dict:
    hit = [e for e in events if any(_overlap(a, e) for a in alerts)]
    return {
        "events": len(events),
        "detected": len(hit),
        "alerts": len(alerts),
        "true_alerts": sum(any(_overlap(a, e) for e in events) for a in alerts),
        "by_size": {f: sum(e[2] == f for e in hit) for f in (1.2, 1.4, 1.7)},
        "events_by_size": {f: sum(e[2] == f for e in events) for f in (1.2, 1.4, 1.7)},
    }


def _totals(parts: list[dict], weeks: float) -> dict:
    s = {k: sum(p[k] for p in parts) for k in ("events", "detected", "alerts", "true_alerts")}
    recall = s["detected"] / s["events"]
    precision = s["true_alerts"] / s["alerts"] if s["alerts"] else 0.0
    return {
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
        "unmatched_alerts_per_building_week": (s["alerts"] - s["true_alerts"]) / weeks,
        "recall_by_increase": {
            f"+{round((f - 1) * 100)}%": sum(p["by_size"][f] for p in parts)
            / max(sum(p["events_by_size"][f] for p in parts), 1)
            for f in (1.2, 1.4, 1.7)
        },
        "events": s["events"],
    }


def evaluate_detection(series: dict, predict, rules: list, start, end, seeds: list[int]) -> list[dict]:
    """Score each (threshold, min_run) rule on the same injected events.

    `series` maps building -> (scaled y, temp, use, calibration). Features see the injected values too.
    """
    parts, hours = [[] for _ in rules], 0
    for seed in seeds:
        rng = np.random.default_rng(seed)
        for y, temp, use, cal in series.values():
            period = y.loc[start:end]
            dirty_period, events = inject(period, rng)
            dirty = y.copy()
            dirty.loc[period.index] = dirty_period
            x = features(dirty, temp, use).loc[period.index]
            residual = (dirty_period - predict(x)).to_numpy()
            limits = band(cal, period.index)
            for found, (threshold, min_run) in zip(parts, rules, strict=True):
                alerts = runs(is_high(residual, limits, threshold), min_run)
                found.append(score_events(alerts, events))
            hours += len(period)
    return [_totals(found, hours / 168) for found in parts]


def median_baseline(x: pd.DataFrame) -> np.ndarray:
    """Forecast without a model: the median of the past loads LightGBM is also given."""
    return x[["lag24", "lag168", "lag336", "median4w"]].median(axis=1).to_numpy()


def _errors(actual: pd.Series, pred: pd.Series) -> tuple[float, float]:
    """(MAE, RMSE) as percent of the building's mean, since `actual` is scaled by its training mean."""
    e = (actual - pred).dropna()
    return 100 * float(e.abs().mean()), 100 * float(np.sqrt((e**2).mean()))


def train(data_dir: Path, out: Path = ARTIFACT_DIR) -> dict:
    energy, temp, buildings = load(data_dir)
    scaled, xs, ys = {}, [], []
    for b in energy:
        scale = float(energy[b].loc[: CAL_START - pd.Timedelta("1h")].mean())
        y, use = energy[b] / scale, buildings.use[b]
        x = features(y, temp[b], use)
        scaled[b] = (y, temp[b], use, scale, x)
        fit = (x.index < CAL_START) & (x.index >= x.index[0] + pd.Timedelta("29D")) & y.notna().to_numpy()
        xs.append(x[fit])
        ys.append(y[fit])
    booster = lgb.train(PARAMS, lgb.Dataset(pd.concat(xs), pd.concat(ys), categorical_feature=["use"]), 300)
    model = Forecaster(booster, {"threshold": 0.0, "min_run": 0, "buildings": {}})

    cal_end, rows = TEST_START - pd.Timedelta("1h"), []
    model_series, naive_series, median_series = {}, {}, {}
    for b, (y, t, use, scale, x) in scaled.items():
        pred = pd.Series(model.predict(x), index=x.index)
        cal = calibrate((y - pred).loc[CAL_START:cal_end])
        model.meta["buildings"][b] = {"scale": scale, **cal}
        model_series[b] = (y, t, use, cal)
        naive_series[b] = (y, t, use, calibrate((y - x.lag168).loc[CAL_START:cal_end]))
        simple = pd.Series(median_baseline(x), index=x.index)
        median_series[b] = (y, t, use, calibrate((y - simple).loc[CAL_START:cal_end]))
        test = y.loc[TEST_START:].dropna()
        test = test[x.lag168.loc[test.index].notna()]  # score both forecasts on identical hours
        limits = band(cal, test.index)
        inside = (test - pred.loc[test.index]).between(limits["lo"], limits["hi"])
        others = [*_errors(test, x.lag168.loc[test.index]), *_errors(test, simple.loc[test.index])]
        rows.append([*_errors(test, pred.loc[test.index]), *others, inside.mean()])

    def best_rule(predict, series) -> tuple[float, int]:
        rules = [(k, n) for k in THRESHOLDS for n in MIN_RUNS]
        scores = evaluate_detection(series, predict, rules, CAL_START, cal_end, VALIDATION_SEEDS)
        return max(zip(rules, scores, strict=True), key=lambda pair: pair[1]["f1"])[0]

    def naive(x):
        return x.lag168.to_numpy()

    def on_test(predict, series, rule) -> dict:
        [scores] = evaluate_detection(series, predict, [rule], TEST_START, None, seeds=[2])
        return {"threshold_sigma": rule[0], "min_hours": rule[1], **scores}

    rule = best_rule(model.predict, model_series)
    model.threshold, model.min_run = model.meta["threshold"], model.meta["min_run"] = rule

    table = np.array(rows)
    med = np.median(table, axis=0)
    metrics = {
        "buildings": len(rows),
        "train": f"{energy.index[0].date()} to 2017-06-30",
        "calibration": "2017-07-01 to 2017-09-30",
        "test": f"2017-10-01 to {energy.index[-1].date()}",
        "forecast_median_over_buildings": {
            "model": {"mae_pct": med[0], "cvrmse_pct": med[1]},
            "seasonal_naive": {"mae_pct": med[2], "cvrmse_pct": med[3]},
            "median_of_past_loads": {"mae_pct": med[4], "cvrmse_pct": med[5]},
        },
        "buildings_where_model_beats_naive_mae": int((table[:, 0] < table[:, 2]).sum()),
        "buildings_where_model_beats_median_mae": int((table[:, 0] < table[:, 4]).sum()),
        "band_90_test_coverage": float(table[:, 6].mean()),
        "band_90_test_coverage_lowest_building": float(table[:, 6].min()),
        "buildings_with_band_coverage_below_80": int((table[:, 6] < 0.8).sum()),
        "detection_on_synthetic_injections": {
            "model": on_test(model.predict, model_series, rule),
            "seasonal_naive": on_test(naive, naive_series, best_rule(naive, naive_series)),
            "median_of_past_loads": on_test(
                median_baseline, median_series, best_rule(median_baseline, median_series)
            ),
        },
    }
    out.mkdir(parents=True, exist_ok=True)
    booster.save_model(str(out / "model.txt"))
    (out / "meta.json").write_text(json.dumps(model.meta, indent=1) + "\n", newline="\n")
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", newline="\n")
    print(json.dumps(metrics, indent=2))
    return metrics
