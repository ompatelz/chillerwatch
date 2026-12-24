"""Load meter data: a small sample of Building Data Genome Project 2, or a synthetic fallback."""

import csv
import io
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

REPO = "buds-lab/building-data-genome-project-2"
MEDIA = f"https://media.githubusercontent.com/media/{REPO}/master/data"
USES = ["Education", "Office", "Lodging/residential", "Public services", "Entertainment/public assembly"]


def _open(url: str) -> io.TextIOWrapper:
    return io.TextIOWrapper(urllib.request.urlopen(url, timeout=120), encoding="utf-8", newline="")


def _stream_columns(url: str, wanted: list[str]) -> pd.DataFrame:
    """Stream a wide CSV and keep only `wanted` columns, so the full file never touches disk."""
    with _open(url) as fh:
        rows = csv.reader(fh)
        header = next(rows)
        idx = [header.index(c) for c in ["timestamp", *wanted]]
        kept = [[row[i] for i in idx] for row in rows]
    frame = pd.DataFrame(kept, columns=["timestamp", *wanted])
    frame.index = pd.to_datetime(frame.pop("timestamp"))
    return frame.apply(pd.to_numeric, errors="coerce")


def fetch(out: Path, n_buildings: int = 36) -> None:
    """Download metadata, pick buildings, and save only their electricity and weather series."""
    with _open(f"{MEDIA}/metadata/metadata.csv") as fh:
        meta = pd.read_csv(fh)
    meta = meta[(meta.electricity == "Yes") & meta.primaryspaceusage.isin(USES)]
    # Deterministic candidate pool: same buildings on every run.
    candidates = meta.sample(frac=1, random_state=7).groupby("primaryspaceusage").head(30)
    energy = _stream_columns(f"{MEDIA}/meters/cleaned/electricity_cleaned.csv", list(candidates.building_id))

    positive = energy.where(energy > 0)
    ok = (positive.notna().mean() > 0.97) & (positive.median() > 5)
    good = candidates[candidates.building_id.map(ok)]
    per_use = -(-n_buildings // len(USES))
    chosen = good.groupby("primaryspaceusage").head(per_use).head(n_buildings)

    out.mkdir(parents=True, exist_ok=True)
    positive[list(chosen.building_id)].to_csv(out / "energy.csv", index_label="timestamp")
    chosen[["building_id", "site_id", "primaryspaceusage"]].rename(
        columns={"primaryspaceusage": "use"}
    ).to_csv(out / "buildings.csv", index=False)
    with _open(f"{MEDIA}/weather/weather.csv") as fh:
        weather = pd.read_csv(fh, usecols=["timestamp", "site_id", "airTemperature"])
    weather[weather.site_id.isin(chosen.site_id)].to_csv(out / "weather.csv", index=False)
    print(f"saved {len(chosen)} buildings to {out}")


def load(data_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Return (energy, temperature, buildings); energy and temperature are hourly, one column per building."""
    energy = pd.read_csv(data_dir / "energy.csv", index_col="timestamp", parse_dates=True).asfreq("h")
    buildings = pd.read_csv(data_dir / "buildings.csv").set_index("building_id")
    weather = pd.read_csv(data_dir / "weather.csv", parse_dates=["timestamp"])
    by_site = weather.pivot_table(index="timestamp", columns="site_id", values="airTemperature")
    by_site = by_site.reindex(energy.index)
    temp = pd.DataFrame(
        {b: by_site.get(site, np.nan) for b, site in buildings.site_id.items()}, index=energy.index
    )
    return energy[list(buildings.index)], temp, buildings


def synthetic(seed: int = 0) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Made-up buildings with daily/weekly cycles and a few spikes. Not real meter data."""
    rng = np.random.default_rng(seed)
    index = pd.date_range("2017-07-01", "2017-12-31 23:00", freq="h", name="timestamp")
    season = 15 + 8 * np.cos(2 * np.pi * (index.day_of_year.to_numpy() - 200) / 365)
    outdoor = season + 5 * np.sin(2 * np.pi * (index.hour.to_numpy() - 9) / 24) + rng.normal(0, 1, len(index))
    energy, temp, rows = {}, {}, []
    for i, use in enumerate(["Office", "Education", "Lodging/residential"] * 2, start=1):
        name = f"SYNTHETIC_{use.split('/')[0]}_{i}"
        busy = (index.hour >= 8) & (index.hour < 19) & ((index.day_of_week < 5) | (use.startswith("Lodging")))
        load_kwh = 40 + 20 * i + np.where(busy, 60 + 10 * i, 0) + 1.5 * np.maximum(outdoor - 18, 0)
        load_kwh = load_kwh * rng.normal(1, 0.03, len(index))
        for start in range(24 * 95 + 31 * i, len(index) - 24, 24 * 13):
            load_kwh[start : start + 10] *= 1.6
        energy[name], temp[name] = load_kwh, outdoor
        rows.append({"building_id": name, "site_id": "synthetic", "use": use})
    return (
        pd.DataFrame(energy, index=index),
        pd.DataFrame(temp, index=index),
        pd.DataFrame(rows).set_index("building_id"),
    )
