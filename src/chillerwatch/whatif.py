"""Every setting of the alert rule, scored on the test quarter, for the live demo's "try the rule" panel.

Uses the same injection, alert and matching functions as `train`, with the seed behind the published
results, so the stored setting reproduces metrics.json.
"""

import numpy as np
import pandas as pd

from .model import Forecaster, band, features, is_high, runs
from .train import TEST_START, inject, score_events

SEED = 2  # the test-quarter injections behind metrics.json
THRESHOLDS = [0.0, 1.0, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0, 8.0]
MIN_RUNS = [1, 2, 3, 4, 5, 6, 7, 8]


def sweep(energy: pd.DataFrame, temp: pd.DataFrame, use: pd.Series, model: Forecaster) -> dict:
    """Alerts and caught faults for each (threshold, hours) pair. Hours are counted from `start`.

    faults: [building, first hour, hours, percent added, kWh added]
    alerts: [building, first hour, hours, estimated excess kWh (actual - forecast), overlaps a fault]
    ahead:  per fault, the added kWh in hours after the first matching alert fired, or -1 if missed
    """
    rng = np.random.default_rng(SEED)
    cases, faults = [], []
    before = TEST_START - pd.Timedelta("1h")
    for i, b in enumerate(energy):
        cal = model.building(b, energy[b].loc[:before], temp[b].loc[:before], use[b])
        y = energy[b] / cal["scale"]
        period = y.loc[TEST_START:]
        dirty_period, events = inject(period, rng)
        dirty = y.copy()
        dirty.loc[period.index] = dirty_period
        residual = dirty_period - model.predict(features(dirty, temp[b], use[b]).loc[period.index])
        added = np.nan_to_num((dirty_period - period).to_numpy()) * cal["scale"]
        excess = np.nan_to_num(residual.to_numpy()) * cal["scale"]
        cases.append((i, residual.to_numpy(), band(cal, period.index), events, added, excess))
        faults += [
            [i, s, e - s, round((f - 1) * 100), round(float(added[s:e].sum()), 1)] for s, e, f in events
        ]

    results = []
    for k in THRESHOLDS:
        flags = [is_high(residual, limits, k) for _, residual, limits, *_ in cases]
        for n in MIN_RUNS:
            alerts, ahead = [], []
            for (i, _, _, events, added, excess), high in zip(cases, flags, strict=True):
                found = runs(high, n)
                for a in found:
                    matched = score_events([a], events)["detected"] > 0
                    alerts.append(
                        [i, a[0], a[1] - a[0], round(float(excess[a[0] : a[1]].sum()), 1), int(matched)]
                    )
                for s, e, _ in events:
                    # The alert fires on the n-th high hour; only what comes after could still be avoided.
                    first = next((a for a, b in found if a < e and s < b), None)
                    rest = None if first is None else added[max(s, first + n) : e].sum()
                    ahead.append(-1 if rest is None else round(float(rest), 1))
            results.append({"threshold": k, "min_run": n, "alerts": alerts, "ahead": ahead})

    return {
        "start": TEST_START.isoformat(),
        "hours": int((energy.index >= TEST_START).sum()),
        "thresholds": THRESHOLDS,
        "min_runs": MIN_RUNS,
        "default": [model.threshold, model.min_run],
        "buildings": list(energy.columns),
        "faults": faults,
        "results": results,
    }
