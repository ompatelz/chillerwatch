"""Recompute the figures in docs/evaluation.md that metrics.json does not hold: the previous rule, ten-seed
averages, how long buildings keep an open order, and the calibration-quarter F1.

Run `uv run chillerwatch fetch` first, then `uv run python scripts/reproduce_readme.py`.

The "previous rule" is the one at commit 8548c2e: one band per building, 3 robust sigmas, 3 hours in a row,
and orders that stay open until someone closes them. The forecasting model was the same.
"""

import argparse
import json
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from chillerwatch import service as service_module
from chillerwatch.app import REPLAY_START, SEED_DAYS
from chillerwatch.data import load
from chillerwatch.model import ARTIFACT_DIR, Forecaster, calibrate, features
from chillerwatch.service import Service
from chillerwatch.train import (
    CAL_START,
    TEST_START,
    VALIDATION_SEEDS,
    evaluate_detection,
    median_baseline,
)

ROOT = Path(__file__).resolve().parents[1]
TEN_SEEDS = list(range(10))


def one_band(residual: pd.Series) -> dict:
    """The previous calibration (one band for all hours), in today's 48-slot shape."""
    r = residual.dropna().to_numpy()
    sigma = max(1.4826 * float(np.median(np.abs(r - np.median(r)))), 0.02)
    lo, hi = np.quantile(r, [0.05, 0.95])
    return {"lo": [float(lo)] * 48, "hi": [float(hi)] * 48, "sigma": [sigma] * 48}


def detection(energy, temp, use, model) -> tuple[dict, dict]:
    """Return ({name: scores}, previous-rule calibrations)."""
    current, previous, simple = {}, {}, {}
    cal_end = TEST_START - pd.Timedelta("1h")
    for b in energy:
        cal = model.meta["buildings"][b]
        y = energy[b] / cal["scale"]
        residual = y - model.predict(features(y, temp[b], use[b]))
        previous[b] = {"scale": cal["scale"], **one_band(residual.loc[CAL_START:cal_end])}
        current[b] = (y, temp[b], use[b], cal)
        past = y - median_baseline(features(y, temp[b], use[b]))
        simple[b] = (y, temp[b], use[b], calibrate(past.loc[CAL_START:cal_end]))
    old = {b: (*current[b][:3], previous[b]) for b in energy}

    now = (model.threshold, model.min_run)

    def score(series, rule, seeds, start=TEST_START, end=None, predict=model.predict):
        return evaluate_detection(series, predict, [rule], start, end, seeds)[0]

    stored = json.loads((ARTIFACT_DIR / "metrics.json").read_text())["detection_on_synthetic_injections"]
    median = stored["median_of_past_loads"]
    median_rule = (median["threshold_sigma"], median["min_hours"])

    return {
        "current rule, published injections": score(current, now, [2]),
        "previous rule, published injections": score(old, (3.0, 3), [2]),
        "current rule, ten seeds": score(current, now, TEN_SEEDS),
        "previous rule, ten seeds": score(old, (3.0, 3), TEN_SEEDS),
        "median of past loads, ten seeds": score(simple, median_rule, TEN_SEEDS, predict=median_baseline),
        "current rule, calibration quarter": score(current, now, VALIDATION_SEEDS, CAL_START, cal_end),
    }, previous


def open_share(energy, temp, use, model, calibrations, min_run, clear_after) -> float:
    """Share of test-quarter building-hours with an order nobody has closed or that was not cleared."""
    buildings = {b: {"use": use[b], **calibrations[b]} for b in energy}
    keep = model.min_run, service_module.CLEAR_AFTER
    model.min_run, service_module.CLEAR_AFTER = min_run, clear_after
    try:
        service = Service(model, buildings)
        history = slice(REPLAY_START - timedelta(days=SEED_DAYS), REPLAY_START - pd.Timedelta("1h"))
        hours = energy.loc[REPLAY_START:].index
        scores = {}
        for b in energy:
            service.seed(b, energy[b].loc[history], temp[b].loc[history])
            span = slice(history.start, None)
            scores[b] = service.batch_scores(b, energy[b].loc[span], temp[b].loc[span])
        open_hours = 0
        for ts in hours:
            at = ts.to_pydatetime()
            for b in energy:
                kwh, t = energy.at[ts, b], temp.at[ts, b]
                if not pd.isna(kwh):
                    service.ingest(b, at, float(kwh), None if pd.isna(t) else float(t), scores[b][at])
            # An order is cleared when its own building reports, as in the live replay.
            open_hours += len({o["building"] for o in service.work_orders() if o["status"] == "open"})
        return open_hours / (len(hours) * len(buildings))
    finally:
        model.min_run, service_module.CLEAR_AFTER = keep


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    if not (args.data / "energy.csv").exists():
        raise SystemExit("no real data: run `uv run chillerwatch fetch` first")
    energy, temp, info = load(args.data)
    model = Forecaster.load()

    scores, previous = detection(energy, temp, info.use, model)
    for name, s in scores.items():
        by_size = ", ".join(f"{k} {v:.0%}" for k, v in s["recall_by_increase"].items())
        print(
            f"{name}: recall {s['recall']:.0%}, precision {s['precision']:.0%}, F1 {s['f1']:.2f}, "
            f"unmatched/building-week {s['unmatched_alerts_per_building_week']:.2f} ({by_size})"
        )

    print("share of test-quarter building-hours with an open order (no injections, no clicks):")
    never = timedelta(days=36500)
    today = {b: model.meta["buildings"][b] for b in energy}
    for name, cal, min_run, clear_after in [
        ("previous rule, never cleared", previous, 3, never),
        ("current rule, never cleared", today, model.min_run, never),
        ("previous rule, cleared after 72 h", previous, 3, service_module.CLEAR_AFTER),
        ("current rule, cleared after 72 h", today, model.min_run, service_module.CLEAR_AFTER),
    ]:
        print(f"  {name}: {open_share(energy, temp, info.use, model, cal, min_run, clear_after):.0%}")


if __name__ == "__main__":
    main()
