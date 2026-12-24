"""Build the static demo (GitHub Pages): the real dashboard plus a replay recorded from the real backend.

Run `uv run chillerwatch fetch` first, then `uv run python scripts/build_demo.py`.
"""

import argparse
import json
import shutil
from pathlib import Path

import pandas as pd

from chillerwatch.app import REPLAY_START, STATIC, build, replay_hour
from chillerwatch.check import check
from chillerwatch.data import load
from chillerwatch.model import ARTIFACT_DIR, Forecaster
from chillerwatch.whatif import sweep

ROOT = Path(__file__).resolve().parents[1]
HOURS, WARMUP = 24 * 21, 24 * 7  # first three weeks of the test quarter; the demo opens after the first one
LEAD = 24 * 6  # history before the replay, so a chart around an early order is complete
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'"
)
REPO = "https://github.com/ompatelz/chillerwatch"
SOURCE = "https://github.com/buds-lab/building-data-genome-project-2"
BY_SA_3, BY_SA_4 = (f"https://creativecommons.org/licenses/by-sa/{v}/" for v in ("3.0", "4.0"))
# Travels inside the JSON files, which can be downloaded without the page around them.
ATTRIBUTION = (
    f"Derived from The Building Data Genome Project 2 (Miller et al., 2020), {SOURCE}. Upstream licence: "
    f"CC BY-SA 3.0 Unported ({BY_SA_3}; the upstream file's heading says 4.0). "
    "Changes: sample of 36 buildings, excerpted, rounded, with forecasts and synthetic faults added. "
    f"This file: CC BY-SA 4.0 ({BY_SA_4})."
)
BANNER = (
    '<p class="demo"><strong>Static demo</strong> replaying historical 2017 meter data, not a live building. '
    f'Your clicks stay in this tab. <a href="{REPO}">Source code</a></p>'
)
CREDIT = (
    f'Data: <a href="{SOURCE}">The Building Data Genome Project 2</a> (Miller et al., 2020), '
    f'<a href="{BY_SA_3}">CC BY-SA 3.0</a> (the upstream licence file is headed 4.0; its text is 3.0). '
    "Changed here: a sample of 36 buildings, excerpted and rounded, "
    "with forecasts and synthetic faults added. "
    f'These derived figures are shared under <a href="{BY_SA_4}">CC BY-SA 4.0</a>.'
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
        "attribution": ATTRIBUTION,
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
    panel = (ROOT / "demo" / "whatif.html").read_text(encoding="utf-8")
    edits = [
        (
            '<a href="#console">Work orders</a>',
            '<a href="#console">Work orders</a><a href="#try">Try the rule</a>'
            '<a href="check.html">Your data</a>',
        ),
        (
            '<p class="replay">',
            '<p class="cta"><a class="go" href="check.html">Check your own meter file</a> '
            "Runs in your browser; the file is not uploaded.</p>\n        " + '<p class="replay">',
        ),
        (
            "work order when a building stays high for four hours.",
            'work order when a building stays high for four hours. <a href="#try">Change that rule and see '
            "what it catches, misses and costs.</a>",
        ),
        ('  <section class="results wrap"', panel + '\n  <section class="results wrap"'),
        (
            f'Data: <a href="{SOURCE}">Building Data Genome Project 2</a>\n'
            "  (Miller et al., 2020), CC BY-SA.",
            CREDIT,
        ),
        (
            '<link rel="stylesheet" href="static/app.css">',
            '<link rel="stylesheet" href="static/app.css">\n<link rel="stylesheet" href="whatif.css">',
        ),
        (
            '<script src="static/app.js"></script>',
            '<script src="static/app.js"></script>\n<script src="whatif.js"></script>',
        ),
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


def check_page(out: Path, energy: pd.DataFrame, temp: pd.DataFrame, use: pd.Series) -> None:
    """The "check your own file" page, with the Python it runs and a sample meter file."""
    for name in ("check.html", "check.js", "check.css"):
        shutil.copy(ROOT / "demo" / name, out)
    (out / "py" / "artifacts").mkdir(parents=True, exist_ok=True)
    for name in ("__init__.py", "data.py", "model.py", "check.py"):
        shutil.copy(ARTIFACT_DIR.parent / name, out / "py" / name)
    for name in ("model.txt", "meta.json"):
        shutil.copy(ARTIFACT_DIR / name, out / "py" / "artifacts" / name)
    for name in ("unseen.json", "NOTICE.md"):
        shutil.copy(ARTIFACT_DIR / name, out / "py" / name)
    model = Forecaster.load()
    # An office whose last 30 days raise an alert, so the sample shows what a report looks like.
    for building in (b for b in energy if use[b] == "Office"):
        sample = pd.DataFrame({"kwh": energy[building], "air_temp": temp[building]}).iloc[-24 * 150 :]
        text = sample.round(1).to_csv(index_label="timestamp", date_format="%Y-%m-%d %H:%M")
        if check(text, "Office", model)["alerts"]:
            break
    (out / "sample.csv").write_text(text, encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=ROOT / "data")
    parser.add_argument("--out", type=Path, default=ROOT / "dist" / "demo")
    args = parser.parse_args()
    if not (args.data / "energy.csv").exists():
        raise SystemExit("no real data: run `uv run chillerwatch fetch` first")
    shutil.copytree(STATIC, args.out / "static", dirs_exist_ok=True, ignore=shutil.ignore_patterns("*.html"))
    for name in ("demo.js", "whatif.js", "whatif.css"):
        shutil.copy(ROOT / "demo" / name, args.out)
    shutil.copy(ARTIFACT_DIR / "metrics.json", args.out)
    (args.out / "index.html").write_text(page(), encoding="utf-8")
    snapshot = json.dumps(record(args.data), separators=(",", ":"), allow_nan=False)
    (args.out / "snapshot.json").write_text(snapshot, encoding="utf-8")
    energy, temp, info = load(args.data)
    panel = {"attribution": ATTRIBUTION} | sweep(energy, temp, info.use, Forecaster.load())
    whatif = json.dumps(panel, separators=(",", ":"), allow_nan=False)
    (args.out / "whatif.json").write_text(whatif, encoding="utf-8")
    check_page(args.out, energy, temp, info.use)
    print(f"wrote {args.out} (snapshot {len(snapshot) / 1024:.0f} KiB, whatif {len(whatif) / 1024:.0f} KiB)")


if __name__ == "__main__":
    main()
