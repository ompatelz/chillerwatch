# How it works and how to run it

The data is **whole-building electricity** meters. Despite the project's name, it is not chiller data.

## The live demo

**[Check your own meter file](https://ompatelz.github.io/chillerwatch/check.html):** choose an hourly CSV
(`timestamp,kwh`, optional `air_temp`, at least 115 days) and get a printable alert report for its last 30 days, with
estimated excess kWh and the assumptions behind it. The project's Python code and model run in your browser
(Pyodide, downloaded from jsDelivr); the file is not uploaded.

**[Try the alert rule](https://ompatelz.github.io/chillerwatch/#try):** move the sensitivity and hours-in-a-row
sliders and see which synthetic faults are caught and missed, the false alarms, and what the extra kWh would cost
at a price you type. Every setting is computed in advance by [whatif.py](../src/chillerwatch/whatif.py) with the same
functions as the published evaluation; the page only looks them up.

## How it works

![Data flow: replayed or posted meter readings are validated, forecast with a 90% band and checked by the alert rule; four high hours in a row open or extend a work order, stored in SQLite and served by FastAPI to the dashboard](architecture.svg)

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

Settings are listed in [.env.example](../.env.example) (set them as environment variables). API docs are at `/docs` (FastAPI's page, which loads
Swagger UI from the jsDelivr CDN; the dashboard itself loads nothing from other hosts).

To post a reading yourself, start the server with `REPLAY=0` (the history then ends on 2017-09-30), and:

```bash
curl -X POST http://127.0.0.1:8000/api/readings -H "Content-Type: application/json" \
  -d '{"building_id":"Wolf_office_Bobbie","timestamp":"2017-10-01T00:00:00","kwh":42.5,"air_temp":3}'
```

A reading must be newer than that building's latest one. While the replay runs, a reading dated far ahead of
it moves the dashboard's clock there and leaves the wall empty until the replay restarts.

## Deploy

**Live demo (static):** [pages.yml](../.github/workflows/pages.yml) downloads the data sample, runs the real service over
the first three weeks of the test quarter ([scripts/build_demo.py](../scripts/build_demo.py)) and publishes the dashboard
with that recording, plus every setting of the alert rule scored on the test
quarter, to GitHub Pages. The page opens one week in, advances one meter hour per second and starts over
after about 6 minutes. There is no server: [demo.js](../demo/demo.js) answers the dashboard's requests in the browser,
and the intake API is not part of it. To build it locally: `uv run python scripts/build_demo.py` (writes `dist/demo`).

**Server:** `Dockerfile` downloads the data sample at build time (`--build-arg FETCH_DATA=0` for synthetic data) and runs
as a non-root user. [render.yaml](../render.yaml) targets Render's free plan (512 MB). Not deployed yet.

Responses carry a Content-Security-Policy and the usual security headers.
