# ChillerWatch

**ChillerWatch tells you which building is wasting power, from its hourly meter readings, before the utility bill does.**

### [▶ Open the live demo](https://ompatelz.github.io/chillerwatch/)

A static page replaying historical 2017 meter data (not a live building): click a building, read why it was flagged,
acknowledge or close the work order. Nothing to install, and your clicks stay in your browser tab.

**[Check your own meter file](https://ompatelz.github.io/chillerwatch/check.html):** choose an hourly CSV
(`timestamp,kwh`, optional `air_temp`, at least 115 days) and get a printable alert report for its last 30 days, with
estimated excess kWh and the assumptions behind it. The project's Python code and model run in your browser
(Pyodide, downloaded from jsDelivr); the file is not uploaded.

**[Try the alert rule](https://ompatelz.github.io/chillerwatch/#try):** move the sensitivity and hours-in-a-row
sliders and see which synthetic faults are caught and missed, the false alarms, and what the extra kWh would cost
at a price you type. Every setting is computed in advance by [whatif.py](src/chillerwatch/whatif.py) with the same
functions as the published evaluation; the page only looks them up.

[![Try the alert rule: sensitivity and hours-in-a-row sliders, faults caught and missed, false alarms and the cost at a typed price](docs/try-rule.png)](https://ompatelz.github.io/chillerwatch/#try)

[![ci](https://github.com/ompatelz/chillerwatch/actions/workflows/ci.yml/badge.svg)](https://github.com/ompatelz/chillerwatch/actions/workflows/ci.yml)
[![code licence: MIT](https://img.shields.io/badge/code%20licence-MIT-blue)](LICENSE)

[![A work order: hourly use leaves the forecast band, with estimated excess kWh and Acknowledge and Close buttons](docs/dashboard.png)](https://ompatelz.github.io/chillerwatch/)

*Real meter data from the held-out test period, replayed. Excess kWh is an estimate (actual minus forecast).
Data: [Building Data Genome Project 2](#data-and-licence) (Miller et al.), CC BY-SA. [Screen recording](docs/demo.mp4) (about 65 s).*

## Measured results

| Held-out test quarter, 36 buildings | ChillerWatch | Seasonal naive |
|---|---|---|
| Forecast MAE (% of mean use, median) | **8.0%** | 11.9% |
| Recall on synthetic anomalies | **64%** | 52% |
| Precision on synthetic anomalies | **63%** | 52% |

More than a third of alerts still match no injected event; see [Results](#results) and
[Limitations](#limitations).

Each reading is compared with a day-ahead forecast; four unusually high hours in a row raise a work order
with a chart that shows why.

## How it works

![Data flow: replayed or posted meter readings are validated, forecast with a 90% band and checked by the alert rule; four high hours in a row open or extend a work order, stored in SQLite and served by FastAPI to the dashboard](docs/architecture.svg)

- **Forecast:** one LightGBM model across all buildings. Inputs are calendar, outdoor temperature, building
  type and consumption at least 24 hours old, so an ongoing fault does not immediately become "normal".
- **Band:** each building's 5th to 95th percentile of forecast error on a calibration quarter, separately
  for each hour of the day on weekdays and on weekends (each averaged with the building's all-hours value).
- **Alert rule:** hour is above the band *and* more than 3 robust standard deviations above forecast, for
  4 consecutive hours. Only excess use is flagged. Events within 24 hours extend the same order unless it was
  closed (on the public demo, where closing is private to you, new high hours show it as open again).
- **Clearing:** an order nobody acknowledges is marked *cleared* once 72 hours pass without another flagged
  run, so old alerts do not keep a building amber.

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
uv run python scripts/reproduce_readme.py   # previous-rule, ten-seed and open-order figures
uv run pytest
```

Settings are listed in [.env.example](.env.example) (set them as environment variables). API docs are at `/docs` (FastAPI's page, which loads
Swagger UI from the jsDelivr CDN; the dashboard itself loads nothing from other hosts).

To post a reading yourself, start the server with `REPLAY=0` (the history then ends on 2017-09-30), and:

```bash
curl -X POST http://127.0.0.1:8000/api/readings -H "Content-Type: application/json" \
  -d '{"building_id":"Wolf_office_Bobbie","timestamp":"2017-10-01T00:00:00","kwh":42.5,"air_temp":3}'
```

A reading must be newer than that building's latest one. While the replay runs, a reading dated far ahead of
it moves the dashboard's clock there and leaves the wall empty until the replay restarts.

## Results

36 buildings. Trained on 2016-01 to 2017-06, calibrated on 2017-07 to 09, tested on 2017-10 to 12.
The seasonal-naive baseline is "same hour last week". Errors are a percentage of each building's mean
training-period use; values are the median over buildings.

| Forecast, test quarter | MAE | CV(RMSE) |
|---|---|---|
| ChillerWatch | **8.0%** | **12.4%** |
| Seasonal naive | 11.9% | 18.3% |

The model has lower MAE than the baseline in 35 of 36 buildings. The nominal 90% band covered **86.5%** of
test hours.

### Anomaly detection (on synthetic anomalies)

The dataset has no fault labels. To measure detection, **synthetic** excess-use events (+20, +40 or +70%
for 4 to 24 hours, one per building per 10 days, 324 in total) were added to the real test data. The
threshold and the number of hours were chosen on 2017-07 to 09 only, separately for both forecasts.

| Test quarter | Recall | Precision* | Unmatched alerts per building-week |
|---|---|---|---|
| ChillerWatch | **64%** | **63%** | 0.29 |
| Seasonal naive, same band and selection | 52% | 52% | 0.36 |
| ChillerWatch, previous rule (one band per building, 3 hours) | 68% | 53% | 0.47 |

| Recall by size | +20% | +40% | +70% |
|---|---|---|---|
| ChillerWatch | 39% | 70% | 83% |
| Seasonal naive | 26% | 51% | 78% |
| Previous rule | 45% | 71% | 85% |

The current rule is a trade: fewer false alarms, and some small (+20%) events that the previous rule caught
are now missed. Averaged over ten sets of injected events (seeds 0 to 9) instead of one, the previous rule gives
67% recall and 52% precision, the current one 65% and 62%.

Replaying the test quarter without injected events and without anyone touching the orders, a building had
an open order 73% of the time under the previous version and 11% now. Most of that drop comes from clearing
old orders, not from better detection: clearing alone takes the previous rule to 18%, while the current rule
without clearing is at 51%.

The hour-of-day band was chosen on the calibration quarter, which also fits the bands, and the rule is the best
F1 there of 28 threshold and hour combinations, so validation scores (F1 0.67) are optimistic next to test
(0.63). The test quarter took no part in the choice, but results for the previous rule on it had already been
seen.

The previous-rule rows, the ten-seed averages, the open-order shares and the validation F1 are recomputed by
[scripts/reproduce_readme.py](scripts/reproduce_readme.py) (needs `fetch`; about 90 s on a laptop).

\*An alert counts as correct only if it overlaps an injected event. Some "unmatched" alerts are probably
real unusual use in the raw data, but that cannot be verified, so they count against precision.

Full numbers: [metrics.json](src/chillerwatch/artifacts/metrics.json).

### Buildings the model never saw

The same model on 50 other buildings from the dataset, with scale and band learned per building from the quarter before
the test quarter, as the file check does. Some are on the same sites as training buildings.

| Test quarter, 50 untrained buildings | ChillerWatch | Seasonal naive |
|---|---|---|
| Forecast MAE (% of mean use, median) | **9.4%** | 13.9% |
| Recall on synthetic anomalies | **60%** | 49% |
| Precision on synthetic anomalies | **54%** | 48% |

So nearly half of alerts match no injected event. Without outdoor temperature: recall 58%, precision 56%. The page
checks 30 days with the same quarter of history; a shorter history (8 weeks is the minimum) was not measured.
Full numbers: [unseen.json](src/chillerwatch/artifacts/unseen.json), written by
[scripts/evaluate_unseen.py](scripts/evaluate_unseen.py).

## Limitations

- More than a third of alerts did not match an injected event. This is a triage aid, not a fault diagnosis.
- Injected events are simple multipliers; real faults can be subtler or shaped differently.
- A fault lasting more than a day enters the lag features and slowly looks normal. Low use is never flagged.
- Holidays are not modelled. The forecast uses the observed outdoor temperature; a true day-ahead forecast
  would have to use a weather forecast and would likely do worse.
- New buildings need about four weeks of history plus calibration. The file check does this from your CSV; the intake
  API only accepts the buildings loaded at startup.
- One process with SQLite. The default database is in memory, so a restart starts the replay again.
- Work order buttons have no authentication; `API_KEY` protects only the intake endpoint. With the default
  in-memory database (the public demo) **acknowledge and close change only the clicking browser's view**,
  for the 200 most recently active browsers, and are forgotten when the replay restarts. A visitor can
  push others out of that list but cannot change what they see otherwise. With `DB_PATH` set to a file the
  buttons change the shared database for everyone: put real authentication in front before doing that. (They
  require an `X-Session` header, which stops another website from pressing them through your browser, nothing more.)
- There is no request rate limit.
- The meter data is the dataset's `cleaned` file, with outliers already removed by its authors, and only
  buildings with more than 97% of hours present were sampled. A raw meter feed would be noisier.

## Deploy

**Live demo (static):** [pages.yml](.github/workflows/pages.yml) downloads the data sample, runs the real service over
the first three weeks of the test quarter ([scripts/build_demo.py](scripts/build_demo.py)) and publishes the dashboard
with that recording, plus every setting of the alert rule scored on the test
quarter, to GitHub Pages. The page opens one week in, advances one meter hour per second and starts over
after about 6 minutes. There is no server: [demo.js](demo/demo.js) answers the dashboard's requests in the browser,
and the intake API is not part of it. To build it locally: `uv run python scripts/build_demo.py` (writes `dist/demo`).

**Server:** `Dockerfile` downloads the data sample at build time (`--build-arg FETCH_DATA=0` for synthetic data) and runs
as a non-root user. [render.yaml](render.yaml) targets Render's free plan (512 MB). Not deployed yet.

Measured on a Windows laptop, not on Linux or Render: the server answers 10 to 13 s after starting (mostly importing
libraries) and the 168-hour warm-up finishes 3 to 4 s later (it was 6 to 11 s). One dashboard poll, every 2 s, is
about 19 kB compressed (93 kB before). Memory peaked at 182 MB while replaying the test quarter (measured before
those two changes). A small shared CPU will be several times slower. Responses carry a Content-Security-Policy and
the usual security headers.

## Data and licence

Meter, weather and building metadata come from the
[Building Data Genome Project 2](https://github.com/buds-lab/building-data-genome-project-2)
(Miller et al., *Scientific Data* 7, 368, 2020, https://doi.org/10.1038/s41597-020-00712-x).

The upstream [`LICENSE`](https://github.com/buds-lab/building-data-genome-project-2/blob/master/LICENSE) file is
headed "Attribution-ShareAlike 4.0 Unported", but no such licence exists (4.0 is called "International"); its text
is [CC BY-SA 3.0 Unported](https://creativecommons.org/licenses/by-sa/3.0/), so that is the licence treated as
governing the source data. The dataset's [Zenodo record](https://zenodo.org/records/3887306) is tagged CC BY 4.0,
which is more permissive; the stricter repository licence is followed here. **No raw data is committed**; it is
downloaded from the source. The live demo publishes rounded excerpts of the 36 sampled buildings (three weeks of
readings with forecasts, fault and alert summaries for the test quarter, and a 150-day sample file from one office
building), shared as an adaptation under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), which 3.0 allows.

Not everything here is MIT:

| Files | Licence |
|---|---|
| Code, tests, configuration | [MIT](LICENSE) |
| [`static/fonts/`](src/chillerwatch/static/fonts/) (Barlow, latin subset from [Fontsource](https://fontsource.org)) | [SIL Open Font License 1.1](src/chillerwatch/static/fonts/OFL.txt) |
| [`src/chillerwatch/artifacts/`](src/chillerwatch/artifacts/) (model, calibration, metrics), the live demo's `snapshot.json`, `whatif.json` and `sample.csv`, [`docs/dashboard.png`](docs/dashboard.png), [`docs/try-rule.png`](docs/try-rule.png), [`docs/demo.mp4`](docs/demo.mp4) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), derived from BDG2 ([notice](src/chillerwatch/artifacts/NOTICE.md)) |
