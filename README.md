# ChillerWatch: excess whole-building electricity use

A building can waste electricity for days before anyone sees the bill. ChillerWatch compares each building's hourly
**whole-building electricity** meter with a day-ahead forecast and opens a work order, with the estimated extra kWh,
when use stays unusually high for four hours. Despite the name, this is not chiller data: the meters cover the whole
building.

[![The demo: 36 buildings' last 72 hours, open work orders, and buttons to see a flagged building or check your own meter file](docs/dashboard.png)](https://ompatelz.github.io/chillerwatch/)

### [▶ Open the live demo](https://ompatelz.github.io/chillerwatch/)

It replays historical 2017 data, not a live building. You can also
[try the alert rule](https://ompatelz.github.io/chillerwatch/#try) or
[check your own meter file](https://ompatelz.github.io/chillerwatch/check.html) (runs in your browser, not uploaded).
[Screen recording](docs/demo.mp4) (about 40 s; the wait for the browser's Python runtime is cut).

[![ci](https://github.com/ompatelz/chillerwatch/actions/workflows/ci.yml/badge.svg)](https://github.com/ompatelz/chillerwatch/actions/workflows/ci.yml)
[![code licence: MIT](https://img.shields.io/badge/code%20licence-MIT-blue)](LICENSE)

## Results

The model **clearly improves forecast error and only modestly improves detection** over a forecast that needs no model
(the median of past loads). Held-out test quarter, 36 buildings:

| | LightGBM model | Median of past loads | Same hour last week |
|---|---|---|---|
| Forecast MAE (% of mean use, median building) | **8.0%** | 10.6% | 11.9% |
| Recall on synthetic anomalies | **64%** | 57% | 52% |
| Precision on synthetic anomalies | 63% | 64% | 52% |
| F1 | **0.63** | 0.61 | 0.52 |

[Full evaluation](docs/evaluation.md), including buildings the model never saw.

## Three limits

- **Detection is measured on synthetic faults**, because the dataset has no fault labels. More than a third of alerts
  match none of them. This is a triage aid, not a diagnosis.
- **The 90% band can run narrow.** It covered 86.5% of test hours on average, under 80% in 7 of 36 buildings, and
  about 75% on the sample file in the demo (a building the model was trained on).
- **Real use would be harder.** The source data already has outliers removed, and the forecast uses the temperature
  that actually occurred, not a weather forecast.

## Run it

Needs [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run chillerwatch fetch   # about 200 MB streamed, 10 MB kept; skip it to run on synthetic buildings
uv run chillerwatch serve   # http://127.0.0.1:8000
uv run pytest
```

[How it works, training, the API and deployment](docs/running.md).

## How this was built

Built with heavy AI assistance (Claude Code), as the `Co-Authored-By` trailers on the commits show.

## Data and licence

Meter, weather and building data: [Building Data Genome Project 2](https://github.com/buds-lab/building-data-genome-project-2)
(Miller et al., *Scientific Data* 7, 368, 2020, https://doi.org/10.1038/s41597-020-00712-x), under
[CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/). No raw data is committed. The model, metrics, demo
data, screenshots and video derived from it are [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)
([notice](src/chillerwatch/artifacts/NOTICE.md)). Fonts are [SIL OFL](src/chillerwatch/static/fonts/OFL.txt); the code is
[MIT](LICENSE). [Details](docs/data.md).
