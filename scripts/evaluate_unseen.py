"""How the published model does on buildings it was not trained on, set up as `check` sets up a new file.

    uv run python -c "from chillerwatch.data import *; fetch(Path('data/unseen'), 150)"
    uv run python scripts/evaluate_unseen.py

Writes artifacts/unseen.json.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from chillerwatch.check import calibration
from chillerwatch.data import load
from chillerwatch.model import ARTIFACT_DIR, Forecaster, calibrate, features
from chillerwatch.train import TEST_START, evaluate_detection, median_baseline

ROOT = Path(__file__).resolve().parents[1]


def evaluate(data_dir: Path, model: Forecaster, use_temp: bool = True) -> dict:
    energy, temp, info = load(data_dir)
    if not use_temp:
        temp = temp * np.nan
    series, naive_series, median_series, errors, skipped = {}, {}, {}, [], 0
    for b in energy:
        if b in model.meta["buildings"]:
            continue
        frame = pd.DataFrame({"kwh": energy[b], "temp": temp[b]})
        try:
            cal = calibration(model, frame, info.use[b], TEST_START)
        except ValueError:
            skipped += 1
            continue
        y = frame.kwh / cal["scale"]
        x = features(y, frame.temp, info.use[b])
        history = x.loc[TEST_START - pd.Timedelta("91D") : TEST_START - pd.Timedelta("1h")]
        series[b] = (y, frame.temp, info.use[b], cal)
        naive_cal = calibrate(y.loc[history.index] - history.lag168)
        naive_series[b] = (y, frame.temp, info.use[b], naive_cal)
        median_cal = calibrate(y.loc[history.index] - median_baseline(history))
        median_series[b] = (y, frame.temp, info.use[b], median_cal)
        test = x.loc[TEST_START:]
        both = y.loc[test.index].notna() & test.lag168.notna()
        actual = y.loc[test.index][both]
        errors.append(
            [
                100 * np.abs(actual - model.predict(test[both])).mean(),
                100 * np.abs(actual - test.lag168[both]).mean(),
                100 * np.nanmean(np.abs(actual - median_baseline(test[both]))),
            ]
        )

    def detection(predict, data, rule) -> dict:
        [s] = evaluate_detection(data, predict, [rule], TEST_START, None, seeds=[2])
        return {k: s[k] for k in ("recall", "precision", "unmatched_alerts_per_building_week", "events")}

    table = np.array(errors)
    published = (model.threshold, model.min_run)
    # Each baseline's own best rule on the calibration quarter, from metrics.json.
    stored = json.loads((ARTIFACT_DIR / "metrics.json").read_text())["detection_on_synthetic_injections"]
    rules = {k: (v["threshold_sigma"], v["min_hours"]) for k, v in stored.items()}
    return {
        "buildings": len(table),
        "skipped_too_many_gaps": skipped,
        "test": f"2017-10-01 to {energy.index[-1].date()}",
        "mae_pct_median": float(np.median(table[:, 0])),
        "naive_mae_pct_median": float(np.median(table[:, 1])),
        "buildings_where_model_beats_naive_mae": int((table[:, 0] < table[:, 1]).sum()),
        "model": detection(model.predict, series, published),
        "seasonal_naive": detection(
            lambda x: x.lag168.to_numpy(),
            naive_series,
            rules["seasonal_naive"],
        ),
        "median_mae_pct_median": float(np.median(table[:, 2])),
        "median_of_past_loads": detection(median_baseline, median_series, rules["median_of_past_loads"]),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data" / "unseen")
    args = parser.parse_args()
    model = Forecaster.load()
    result = evaluate(args.data, model)
    result["without_temperature"] = evaluate(args.data, model, use_temp=False)
    out = ARTIFACT_DIR / "unseen.json"
    out.write_text(json.dumps(result, indent=2) + "\n", newline="\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
