"""Build the static demo (GitHub Pages): the real dashboard plus a replay recorded from the real backend.

Run `uv run chillerwatch fetch` first, then `uv run python scripts/build_demo.py`.
"""

import argparse
import json
import shutil
from pathlib import Path

import pandas as pd

from chillerwatch.app import REPLAY_START, STATIC, build, replay_hour
from chillerwatch.model import ARTIFACT_DIR, Forecaster

ROOT = Path(__file__).resolve().parents[1]
HOURS, WARMUP = 24 * 21, 24 * 7  # first three weeks of the test quarter; the demo opens after the first one
LEAD = 24 * 6  # history before the replay, so a chart around an early order is complete
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'"
)
REPO = "https://github.com/ompatelz/chillerwatch"
BANNER = (
    '<p class="demo"><strong>Static demo</strong> replaying historical 2017 meter data, not a live building. '
    f'Your clicks stay in this tab. <a href="{REPO}">Source code</a> · Data: '
    '<a href="https://github.com/buds-lab/building-data-genome-project-2">BDG2</a>, '
    '<a href="https://creativecommons.org/licenses/by-sa/4.0/">CC BY-SA</a></p>'
)


def record(data_dir: Path, hours: int = HOURS, warmup: int = WARMUP) -> dict:
    """Run the real service over the first `hours` of the test period and keep what the dashboard reads."""
    service, _, energy, temp, forecasts, source = build(data_dir, ":memory:", Forecaster.load())
    energy, temp = energy.iloc[:hours], temp.iloc[:hours]
    scores = forecasts(energy.index)
    seen: dict[int, dict] = {}
    changes = []  # [hour index, work order as it is from that hour on]
    for i, ts in enumerate(energy.index):
        replay_hour(service, ts, energy.loc[ts], temp.loc[ts], scores)
        for order in service.work_orders():
            if seen.get(order["id"]) != order:
                seen[order["id"]] = order
                rounded = {"excess_kwh": round(order["excess_kwh"], 1)}
                rounded["peak_ratio"] = round(order["peak_ratio"], 2)
                changes.append([i, order | rounded])

    grid = pd.date_range(REPLAY_START - pd.Timedelta(hours=LEAD), energy.index[-1], freq="h")
    series = {}
    for b in service.buildings:
        rows = {r["ts"]: r for r in service.series(b, len(grid))}
        columns = {k: [] for k in ("kwh", "forecast", "lo", "hi", "high")}
        for ts in grid:
            row = rows.get(ts.isoformat())
            for k, column in columns.items():
                value = row and row[k]
                if row is None and k == "kwh":
                    value = -1  # no reading for this hour
                column.append(value if value is None or k == "high" else round(value, 1))
        series[b] = columns

    return {
        "source": source,
        "start": REPLAY_START.isoformat(),
        "hours": len(energy),
        "warmup": warmup,
        "lead": LEAD,
        "buildings": [{"id": b, "use": c["use"]} for b, c in service.buildings.items()],
        "series": series,
        "changes": changes,
    }


def page() -> str:
    """The server's index.html, adjusted for static hosting."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    edits = [
        (
            '<meta charset="utf-8">',
            f'<meta charset="utf-8">\n<meta http-equiv="Content-Security-Policy" content="{CSP}">',
        ),
        ("</head>", '<link rel="preload" href="snapshot.json" as="fetch" crossorigin>\n</head>'),
        ('<header class="bar">', f'{BANNER}\n<header class="bar">'),
        (' <a href="docs">API documentation</a>.', ""),  # no server, so no API
        ('<script src="static/app.js">', '<script src="demo.js"></script>\n<script src="static/app.js">'),
    ]
    for old, new in edits:
        if html.count(old) != 1:
            raise SystemExit(f"index.html no longer contains {old!r} exactly once")
        html = html.replace(old, new)
    return html


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "demo")
    args = parser.parse_args()
    if not (args.data / "energy.csv").exists():
        raise SystemExit("no real data: run `uv run chillerwatch fetch` first")
    shutil.copytree(STATIC, args.out / "static", dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.html"))
    shutil.copy(ROOT / "demo" / "demo.js", args.out)
    shutil.copy(ARTIFACT_DIR / "metrics.json", args.out)
    (args.out / "index.html").write_text(page(), encoding="utf-8")
    snapshot = json.dumps(record(args.data), separators=(",", ":"), allow_nan=False)
    (args.out / "snapshot.json").write_text(snapshot, encoding="utf-8")
    print(f"wrote {args.out} (snapshot {len(snapshot) / 1024:.0f} KiB)")


if __name__ == "__main__":
    main()
