"""Run the published forecast and alert rule on a meter file the model has never seen.

The live demo's "check your file" page runs this module in the visitor's browser.
"""

import io

import numpy as np
import pandas as pd

from .data import USES
from .model import Forecaster, band, features, is_high, runs

CHECK_DAYS = 30  # the newest days of the file, searched for alerts
WARMUP_DAYS = 29  # the longest lag features() looks back
CAL_DAYS, MIN_CAL_DAYS = 91, 56  # the published bands were fitted on one quarter
MIN_PRESENT = 0.8  # share of hours that must hold a reading
MAX_ROWS = 100_000  # over eleven years of hours


def parse(text: str) -> tuple[pd.DataFrame, list[str]]:
    """CSV text -> (hourly frame with `kwh` and `temp`, notes on what was changed). ValueError if unusable."""
    # Chosen from the header: pandas' sniffer takes minutes on a large file with no line breaks.
    header = text.lstrip().split("\n", 1)[0].split("\r", 1)[0]
    sep = max(",;\t|", key=header.count)

    def read(**options) -> pd.DataFrame:
        try:
            return pd.read_csv(
                io.StringIO(text), dtype=str, sep=sep, engine="python", nrows=MAX_ROWS + 1, **options
            )
        except Exception as err:
            raise ValueError(f"this does not read as a CSV file ({err})") from None

    raw = read()
    if not isinstance(raw.index, pd.RangeIndex):
        # Longer rows than the header: pandas has shifted the columns. Trailing delimiters are harmless.
        if raw.iloc[:, -raw.index.nlevels :].fillna("").ne("").any(axis=None):
            raise ValueError(
                "the rows have more values than the header names (use a point for decimals, not a comma)"
            )
        raw = read(index_col=False)
    if len(raw) > MAX_ROWS:
        raise ValueError(f"more than {MAX_ROWS:,} rows")
    columns = {str(c).strip().lower(): c for c in raw.columns}
    if "timestamp" not in columns or "kwh" not in columns:
        raise ValueError(
            "the first line must name the columns `timestamp` and `kwh` (`air_temp` is optional)"
        )

    def numbers(name: str) -> np.ndarray:
        text = raw[columns[name]].str.strip()
        blank = text.isna() | text.str.lower().isin(["", "nan", "null"])
        values = pd.to_numeric(text.mask(blank), errors="coerce")
        bad = ~blank & ~(np.abs(values.to_numpy(dtype=float)) <= 1e9)  # also catches inf and nan
        if bad.any():
            line = int(np.argmax(bad)) + 2
            raise ValueError(
                f"line {line}: `{name}` is not a usable number (use a point for decimals, no units)"
            )
        return values.to_numpy(dtype=float)

    stamps = raw[columns["timestamp"]].str.strip()
    # Year first only: 03/04/2025 means two different days depending on who wrote it.
    iso = stamps.str.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:00(:00)?", na=False)
    if not iso.all():
        line = int(np.argmin(iso.to_numpy())) + 2
        raise ValueError(
            f"line {line}: timestamps must be on the hour, local time, written like 2025-03-04 14:00"
        )
    index = pd.DatetimeIndex(pd.to_datetime(stamps, format="ISO8601", errors="coerce"))
    if index.isna().any():
        raise ValueError(f"line {int(np.argmax(index.isna())) + 2}: not a real date")

    temp = numbers("air_temp") if "air_temp" in columns else np.full(len(raw), np.nan)
    frame = pd.DataFrame({"kwh": numbers("kwh"), "temp": temp}, index=index)
    notes = []
    repeated = frame.index.duplicated()
    if repeated.any():
        notes.append(f"{repeated.sum()} repeated timestamps (clock changes?): the first of each was kept.")
        frame = frame[~repeated]
    frame = frame.sort_index()
    if len(frame) and (frame.index[-1] - frame.index[0]).days > MAX_ROWS // 24:
        raise ValueError("the dates span more than eleven years")
    if (frame.kwh <= 0).any():
        # The model was trained with these treated as missing.
        notes.append(f"{(frame.kwh <= 0).sum()} readings of zero or less were treated as missing.")
        frame.loc[frame.kwh <= 0, "kwh"] = np.nan
    if "air_temp" not in columns:
        notes.append("No `air_temp` column: the forecast ran without outdoor temperature.")
    elif frame.temp.isna().any():
        notes.append(f"Hours in the file with no outdoor temperature: {frame.temp.isna().sum()}.")
    return frame.asfreq("h") if len(frame) else frame, notes


def calibration(model: Forecaster, frame: pd.DataFrame, use: str, start: pd.Timestamp) -> dict:
    """Scale and band for an unseen building, from the hours before `start` only."""
    first = start - pd.Timedelta(days=WARMUP_DAYS + CAL_DAYS)
    history = frame.loc[first : start - pd.Timedelta("1h")]
    scored = history.kwh.iloc[24 * WARMUP_DAYS :]
    if len(scored) < 24 * MIN_CAL_DAYS:
        need = WARMUP_DAYS + MIN_CAL_DAYS + CHECK_DAYS
        raise ValueError(f"too short: at least {need} days of hourly readings are needed")
    if history.kwh.notna().mean() < MIN_PRESENT or scored.notna().mean() < MIN_PRESENT:
        raise ValueError("too many missing hours before the last 30 days to learn what is normal")
    # An empty name is never a trained building, so this derives the calibration from the history.
    return model.building("", history.kwh, history.temp, use)


def check(text: str, use: str, model: Forecaster) -> dict:
    """Alerts in the last CHECK_DAYS days of a meter file, with the figures needed to judge them."""
    if use not in USES and use != "Other":
        raise ValueError("unknown building type")
    frame, notes = parse(text)
    if frame.empty:
        raise ValueError("the file has no readings")
    start = frame.index[-1] - pd.Timedelta(days=CHECK_DAYS) + pd.Timedelta("1h")
    cal = calibration(model, frame, use, start)
    period = frame.index[frame.index >= start]
    if frame.kwh.loc[period].notna().mean() < MIN_PRESENT:
        raise ValueError("too many missing hours in the last 30 days")

    y = frame.kwh / cal["scale"]
    x = features(y, frame.temp, use).loc[period]
    actual, predicted = y.loc[period], pd.Series(model.predict(x), index=period)
    limits = band(cal, period)
    residual = (actual - predicted).to_numpy()
    high = is_high(residual, limits, model.threshold)
    kwh, forecast = frame.kwh.loc[period].to_numpy(), np.maximum(predicted.to_numpy(), 0) * cal["scale"]
    top = np.maximum(predicted.to_numpy() + limits["hi"], 0) * cal["scale"]

    alerts = [
        {
            "start": period[a].isoformat(),
            "end": period[b - 1].isoformat(),
            "hours": b - a,
            "used_kwh": float(kwh[a:b].sum()),
            "forecast_kwh": float(forecast[a:b].sum()),
            "excess_kwh": float((kwh[a:b] - forecast[a:b]).sum()),
            "peak_ratio": float((kwh[a:b] / np.maximum(forecast[a:b], 1e-9)).max()),
        }
        for a, b in runs(high, model.min_run)
    ]

    # Both forecasts on identical hours, as a share of this building's mean use.
    both = actual.notna() & x.lag168.notna()
    error = 100 * float((actual - predicted)[both].abs().mean())
    naive = 100 * float((actual - x.lag168)[both].abs().mean())
    inside = (residual >= limits["lo"]) & (residual <= limits["hi"])

    def column(values: np.ndarray) -> list:
        return [None if np.isnan(v) else round(float(v), 2) for v in values]

    return {
        "from": period[0].isoformat(),
        "to": period[-1].isoformat(),
        "learned_from": (start - pd.Timedelta(days=CAL_DAYS)).isoformat()
        if len(frame.loc[:start]) > 24 * (WARMUP_DAYS + CAL_DAYS)
        else (frame.index[0] + pd.Timedelta(days=WARMUP_DAYS)).isoformat(),
        "hours_missing": int(np.isnan(kwh).sum()),
        "error_pct": error,
        "naive_error_pct": naive,
        "band_coverage": float(inside[~np.isnan(residual)].mean()),
        "rule": [model.threshold, model.min_run],
        "notes": notes,
        "alerts": alerts,
        "series": {
            "kwh": column(kwh),
            "top": column(top),
            "high": [int(v) for v in high],
        },
    }
