# ChillerWatch

**Turns hourly meter readings into work orders, so a chiller stuck on is noticed before the utility bill.**

[![ci](https://github.com/ompatelz/chillerwatch/actions/workflows/ci.yml/badge.svg)](https://github.com/ompatelz/chillerwatch/actions/workflows/ci.yml)
[![code licence: MIT](https://img.shields.io/badge/code%20licence-MIT-blue)](LICENSE)

[![Demo: the building wall, a work order with its chart and explanation, acknowledge, measured results](docs/demo.gif)](docs/demo.mp4)

[Watch the demo as MP4](docs/demo.mp4) (about 65 s). It is a screen recording of the app running locally on
real meter data from the test period, replayed faster than real time.
Data: [Building Data Genome Project 2](#data-and-licence), CC BY-SA.

Each reading is compared with a day-ahead forecast; three unusually high hours in a row raise a work order
with a chart that shows why.

| Held-out test quarter, 36 buildings | ChillerWatch | Seasonal naive |
|---|---|---|
| Forecast MAE (% of mean use, median) | **8.0%** | 11.9% |
| Recall on synthetic anomalies | **68%** | 54% |
| Precision on synthetic anomalies | **53%** | 49% |

About half of alerts match no injected event; see [Results](#results) and [Limitations](#limitations).

## How it works

```mermaid
flowchart LR
  R[Replay task<br>stored meter data] --> I
  C[Any client<br>POST /api/readings] --> I[Intake: validate]
  I --> F[LightGBM day-ahead forecast<br>+ calibrated 90% band]
  F --> D{Above band and > 3 sigma<br>for 3 hours?}
  D -->|yes| W[Open or extend work order]
  I --> DB[(SQLite)]
  W --> DB
  DB --> A[FastAPI] --> U[Dashboard<br>polls every 2 s]
```

- **Forecast:** one LightGBM model across all buildings. Inputs are calendar, outdoor temperature, building
  type and consumption at least 24 hours old, so an ongoing fault does not immediately become "normal".
- **Band:** each building's 5th to 95th percentile of forecast error on a calibration quarter.
- **Alert rule:** hour is above the band *and* more than 3 robust standard deviations above forecast, for
  3 consecutive hours. Only excess use is flagged. Events within 24 hours extend the same open order.

![The full dashboard: a wall of 36 building tiles, a chart with a work order, its explanation and the measured results](docs/dashboard.png)

*Real meter data from the held-out test period, replayed. Amber marks work orders and unusually high hours.
The wall shows each building's last 72 hours; excess kWh is an estimate (actual minus forecast).*

## Quickstart

Needs [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run chillerwatch fetch   # streams the upstream files (~200 MB), keeps ~10 MB in ./data
uv run chillerwatch serve   # http://127.0.0.1:8000
```

Skip `fetch` to run on **synthetic** demo buildings instead (the dashboard says so).

```bash
uv run chillerwatch train   # rebuilds the model and metrics from ./data (about 2 minutes on a laptop)
uv run pytest
```

Settings are listed in [.env.example](.env.example) (set them as environment variables). API docs are at `/docs`.

```bash
curl -X POST http://127.0.0.1:8000/api/readings -H "Content-Type: application/json" \
  -d '{"building_id":"Wolf_office_Bobbie","timestamp":"2018-01-01T00:00:00","kwh":42.5,"air_temp":3}'
```

(Use a timestamp newer than the building's latest reading, or run with `REPLAY=0`.)

## Results

36 buildings. Trained on 2016-01 to 2017-06, calibrated on 2017-07 to 09, tested on 2017-10 to 12.
The seasonal-naive baseline is "same hour last week". Errors are a percentage of each building's mean
training-period use; values are the median over buildings.

| Forecast, test quarter | MAE | CV(RMSE) |
|---|---|---|
| ChillerWatch | **8.0%** | **12.4%** |
| Seasonal naive | 11.9% | 18.3% |

The model has lower MAE than the baseline in 35 of 36 buildings. The nominal 90% band covered **87.2%** of
test hours.

### Anomaly detection (on synthetic anomalies)

The dataset has no fault labels. To measure detection, **synthetic** excess-use events (+20, +40 or +70%
for 4 to 24 hours, one per building per 10 days, 324 in total) were added to the real test data. The same
rule was run on both forecasts, with each threshold chosen on the calibration quarter.

| Detector | Recall | Precision* | Unmatched alerts per building-week |
|---|---|---|---|
| ChillerWatch | **68%** | **53%** | 0.47 |
| Seasonal naive | 54% | 49% | 0.43 |

| Recall by size | +20% | +40% | +70% |
|---|---|---|---|
| ChillerWatch | 45% | 71% | 85% |
| Seasonal naive | 31% | 53% | 78% |

\*An alert counts as correct only if it overlaps an injected event. Some "unmatched" alerts are probably
real unusual use in the raw data, but that cannot be verified, so they count against precision.

Full numbers: [metrics.json](src/chillerwatch/artifacts/metrics.json).

## Limitations

- About half of alerts did not match an injected event. This is a triage aid, not a fault diagnosis.
- Injected events are simple multipliers; real faults can be subtler or shaped differently.
- A fault lasting more than a day enters the lag features and slowly looks normal. Low use is never flagged.
- Holidays are not modelled. The forecast uses the observed outdoor temperature; a true day-ahead forecast
  would have to use a weather forecast and would likely do worse.
- New buildings need about four weeks of history plus calibration; the intake API only accepts the
  buildings loaded at startup.
- One process with SQLite. The default database is in memory, so a restart starts the replay again.
- Work order buttons have no authentication; `API_KEY` protects only the intake endpoint. With the default
  in-memory database the replay starts over when it reaches the end of the data, which also undoes visitors'
  clicks. Add real authentication before using this with real work orders.
- The meter data is the dataset's `cleaned` file, with outliers already removed by its authors, and only
  buildings with more than 97% of hours present were sampled. A raw meter feed would be noisier.

## Deploy

`Dockerfile` downloads the data sample at build time (`--build-arg FETCH_DATA=0` for synthetic data) and runs
as a non-root user. [render.yaml](render.yaml) targets Render's free plan. Not deployed yet.

## Data and licence

Meter, weather and building metadata come from the
[Building Data Genome Project 2](https://github.com/buds-lab/building-data-genome-project-2)
(Miller et al., *Scientific Data* 7, 368, 2020, https://doi.org/10.1038/s41597-020-00712-x).

The upstream `LICENSE` file is Creative Commons Attribution-ShareAlike: its heading says "4.0 Unported"
while the body reads like the 3.0 Unported text. Because of that ambiguity **no raw data is committed here**;
it is downloaded from the source.

Not everything here is MIT:

| Files | Licence |
|---|---|
| Code, tests, configuration | [MIT](LICENSE) |
| [`static/fonts/`](src/chillerwatch/static/fonts/) (Barlow, latin subset from [Fontsource](https://fontsource.org)) | [SIL Open Font License 1.1](src/chillerwatch/static/fonts/OFL.txt) |
| [`src/chillerwatch/artifacts/`](src/chillerwatch/artifacts/) (model, calibration, metrics), [`docs/dashboard.png`](docs/dashboard.png), [`docs/demo.mp4`](docs/demo.mp4), [`docs/demo.gif`](docs/demo.gif) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), derived from BDG2 ([notice](src/chillerwatch/artifacts/NOTICE.md)) |
