"""Train on a time split, compare with seasonal-naive, and evaluate detection on injected anomalies."""

import json
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from .data import load
from .model import ARTIFACT_DIR, Forecaster, calibrate, features, is_high, runs

CAL_START, TEST_START = pd.Timestamp("2017-07-01"), pd.Timestamp("2017-10-01")
THRESHOLDS = [2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0]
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


def evaluate_detection(series: dict, predict, threshold: float, start, end, seed: int) -> dict:
    """`series` maps building -> (scaled y, temp, use, calibration). Features see the injected values too."""
    rng = np.random.default_rng(seed)
    parts, hours = [], 0
    for y, temp, use, cal in series.values():
        period = y.loc[start:end]
        dirty_period, events = inject(period, rng)
        dirty = y.copy()
        dirty.loc[period.index] = dirty_period
        x = features(dirty, temp, use).loc[period.index]
        residual = dirty_period - predict(x)
        alerts = runs(is_high(residual, cal, threshold).to_numpy())
        parts.append(score_events(alerts, events))
        hours += len(period)
    return _totals(parts, hours / 168)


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
    model = Forecaster(booster, {"threshold": 0.0, "buildings": {}})

    cal_end, rows = TEST_START - pd.Timedelta("1h"), []
    model_series, naive_series = {}, {}
    for b, (y, t, use, scale, x) in scaled.items():
        pred = pd.Series(model.predict(x), index=x.index)
        cal = calibrate((y - pred).loc[CAL_START:cal_end])
        model.meta["buildings"][b] = {"scale": scale, **cal}
        model_series[b] = (y, t, use, cal)
        naive_series[b] = (y, t, use, calibrate((y - x.lag168).loc[CAL_START:cal_end]))
        test = y.loc[TEST_START:].dropna()
        test = test[x.lag168.loc[test.index].notna()]  # score both forecasts on identical hours
        inside = (test - pred.loc[test.index]).between(cal["lo"], cal["hi"])
        rows.append(
            [*_errors(test, pred.loc[test.index]), *_errors(test, x.lag168.loc[test.index]), inside.mean()]
        )

    def best_threshold(predict, series):
        scores = {
            k: evaluate_detection(series, predict, k, CAL_START, cal_end, seed=1)["f1"] for k in THRESHOLDS
        }
        return max(scores, key=scores.get)

    def naive(x):
        return x.lag168.to_numpy()

    model.threshold = model.meta["threshold"] = best_threshold(model.predict, model_series)
    naive_k = best_threshold(naive, naive_series)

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
        },
        "buildings_where_model_beats_naive_mae": int((table[:, 0] < table[:, 2]).sum()),
        "band_90_test_coverage": float(table[:, 4].mean()),
        "detection_on_synthetic_injections": {
            "model": {
                "threshold_sigma": model.threshold,
                **evaluate_detection(model_series, model.predict, model.threshold, TEST_START, None, seed=2),
            },
            "seasonal_naive": {
                "threshold_sigma": naive_k,
                **evaluate_detection(naive_series, naive, naive_k, TEST_START, None, seed=2),
            },
        },
    }
    out.mkdir(parents=True, exist_ok=True)
    booster.save_model(str(out / "model.txt"))
    (out / "meta.json").write_text(json.dumps(model.meta, indent=1) + "\n", newline="\n")
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", newline="\n")
    print(json.dumps(metrics, indent=2))
    return metrics
