"""Day-ahead consumption forecast, residual calibration and the anomaly rule."""

import json
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from .data import USES

ARTIFACT_DIR = Path(__file__).parent / "artifacts"
MIN_RUN = 3  # consecutive high hours before a work order is raised
HISTORY_HOURS = 24 * 28 + 1  # longest lag used by features()


def features(y: pd.Series, temp: pd.Series, use: str) -> pd.DataFrame:
    """Features for hourly, scaled consumption. Only uses values at least 24 h old (day-ahead forecast)."""
    idx = y.index
    weekly = pd.concat([y.shift(168 * k) for k in range(1, 5)], axis=1)
    return pd.DataFrame(
        {
            "hour": idx.hour,
            "dow": idx.day_of_week,
            "month": idx.month,
            "temp": temp.to_numpy(),
            "lag24": y.shift(24),
            "lag168": y.shift(168),
            "lag336": y.shift(336),
            "median4w": weekly.median(axis=1),
            "day_mean": y.shift(24).rolling(24, min_periods=12).mean(),
            "use": USES.index(use) if use in USES else -1,
        },
        index=idx,
    )


def calibrate(residual: pd.Series) -> dict:
    """Band offsets and robust spread of scaled residuals (actual - forecast)."""
    r = residual.dropna().to_numpy()
    sigma = 1.4826 * float(np.median(np.abs(r - np.median(r))))
    lo, hi = np.quantile(r, [0.05, 0.95])
    return {"lo": float(lo), "hi": float(hi), "sigma": max(sigma, 0.02)}


def is_high(residual, cal: dict, k: float):
    """An hour is unusual if it is above the 90% band AND more than k robust sigmas above forecast."""
    return (residual > cal["hi"]) & (residual > k * cal["sigma"])


def runs(flags: np.ndarray, min_run: int = MIN_RUN) -> list[tuple[int, int]]:
    """[start, end) spans where flags are true for at least min_run hours."""
    edges = np.flatnonzero(np.diff(np.concatenate(([0], np.asarray(flags, dtype=int), [0]))))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2], strict=True) if b - a >= min_run]


class Forecaster:
    """Trained booster plus per-building scale and calibration."""

    def __init__(self, booster: lgb.Booster, meta: dict):
        self.booster, self.meta = booster, meta
        self.threshold: float = meta["threshold"]

    @classmethod
    def load(cls, directory: Path = ARTIFACT_DIR) -> "Forecaster":
        meta = json.loads((directory / "meta.json").read_text())
        return cls(lgb.Booster(model_file=str(directory / "model.txt")), meta)

    def predict(self, x: pd.DataFrame) -> np.ndarray:
        return self.booster.predict(x, num_threads=1)

    def building(self, name: str, y: pd.Series, temp: pd.Series, use: str) -> dict:
        """Stored calibration, or one derived from `y` for a building the model never saw."""
        if name in self.meta["buildings"]:
            return self.meta["buildings"][name]
        scale = float(y.mean())
        x = features(y / scale, temp, use).iloc[24 * 29 :]
        residual = (y / scale).loc[x.index] - self.predict(x)
        return {"scale": scale, **calibrate(residual)}
