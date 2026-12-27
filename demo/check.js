// "Check your own meter file": runs src/chillerwatch/check.py in this tab with Pyodide.
// The file is read locally; the only requests are for the runtime, the code and the model.
(() => {
  const PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.28.3/full/";
  const PYODIDE_SRI = "sha384-4X7gSPzQ4pHfjTE5aBEPJAQcHu55sciq+NWO3OUOZ3zHSJhn4te9CBjUyRSr+nei";
  const MAX_BYTES = 8e6;
  const $ = id => document.getElementById(id);
  const fmt = v => Math.round(v).toLocaleString("en-US");
  const when = t => t.slice(0, 16).replace("T", " ");
  const el = (tag, text) => Object.assign(document.createElement(tag), { textContent: text });
  let engine = null, last = null;

  // The live region stays in the page (empty when quiet) so screen readers hear every change.
  const say = text => { $("status").textContent = text; };

  async function load() {
    say("Downloading the Python runtime and the model (first run only)…");
    await new Promise((resolve, reject) => {
      const tag = Object.assign(document.createElement("script"),
        { src: PYODIDE + "pyodide.js", integrity: PYODIDE_SRI, crossOrigin: "anonymous", onload: resolve });
      tag.onerror = () => { tag.remove(); reject(new Error("could not download the Python runtime")); };
      document.head.append(tag);
    });
    const py = await loadPyodide({ indexURL: PYODIDE });
    await py.loadPackage(["lightgbm", "numpy", "pandas"]);
    py.FS.mkdirTree("chillerwatch/artifacts");
    for (const name of ["__init__.py", "data.py", "model.py", "check.py", "artifacts/model.txt", "artifacts/meta.json"]) {
      const res = await fetch(`py/${name}`);
      if (!res.ok) throw new Error(`${name}: ${res.status}`);
      py.FS.writeFile(`chillerwatch/${name}`, await res.text());
    }
    py.runPython(`
import json
from chillerwatch.check import check
from chillerwatch.model import Forecaster
model = Forecaster.load()
def run(text, use):
    try:
        return json.dumps(check(text, use, model), allow_nan=False)
    except ValueError as err:
        return json.dumps({"error": str(err)})
`);
    return py.globals.get("run");
  }

  async function analyse(read, name) {
    $("report").hidden = true;
    const from = document.activeElement; // disabling the controls drops focus
    for (const c of $("form").elements) c.disabled = true;
    try {
      const text = await read();
      engine ??= load().catch(err => { engine = null; throw err; });
      const run = await engine;
      say("Checking the file…");
      await new Promise(resolve => setTimeout(resolve, 50)); // let that message paint
      const result = JSON.parse(run(text, $("use").value));
      if (result.error) return say(`Could not check this file: ${result.error}.`);
      last = { ...result, name, use: $("use").value };
      show();
      $("report").hidden = false;
      say("");
      $("reportTitle").focus({ preventScroll: true });
      $("report").scrollIntoView();
    } catch (err) {
      say(`Could not check this file: ${err.message}`);
    } finally {
      for (const c of $("form").elements) c.disabled = false;
      if ($("report").hidden) from.focus({ preventScroll: true });
    }
  }

  function show() {
    const r = last, price = $("price").valueAsNumber, priced = price >= 0 && price <= 1e9;
    const alerts = [...r.alerts].sort((a, b) => b.excess_kwh - a.excess_kwh);
    const excess = alerts.reduce((s, a) => s + a.excess_kwh, 0);
    const cost = v => priced ? fmt(v * price) : "–";
    $("about").textContent = `File: ${r.name}. Building type given: ${r.use}. Checked ${when(r.from)} to ${when(r.to)}. ` +
      `Made ${new Date().toISOString().slice(0, 10)} with ChillerWatch.`;
    const card = (label, value) => {
      const div = document.createElement("div");
      div.append(el("dt", label), el("dd", value));
      return div;
    };
    $("totals").replaceChildren(card("Alerts", alerts.length), card("Estimated excess kWh", fmt(excess)),
      card("Estimated cost, at your price", priced ? fmt(excess * price) : "no price"));

    const worse = r.error_pct >= r.naive_error_pct, loose = r.band_coverage < 0.75;
    $("warn").hidden = !worse && !loose;
    $("warn").textContent = [
      worse && "On this file the forecast did no better than repeating the previous week, so treat the alerts as unreliable.",
      loose && "Many more hours than expected fell outside the band, so these 30 days differ from the period learned from " +
        "(holidays or a change in use can do this). Check each alert against what was happening in the building.",
    ].filter(Boolean).join(" ");

    $("rows").replaceChildren(...alerts.map(a => {
      const tr = document.createElement("tr");
      tr.append(...[when(a.start), when(a.end), a.hours, fmt(a.used_kwh), fmt(a.forecast_kwh), fmt(a.excess_kwh),
        cost(a.excess_kwh), `${a.peak_ratio.toFixed(1)}×`].map(v => el("td", v)));
      return tr;
    }));
    $("none").hidden = alerts.length > 0;

    $("trust").replaceChildren(...[
      `On your 30 days, the forecast was off by ${r.error_pct.toFixed(1)}% of average use per hour. Repeating the ` +
        `same hour of the previous week was off by ${r.naive_error_pct.toFixed(1)}%. Real faults in these days count as forecast error.`,
      `${Math.round(r.band_coverage * 100)}% of checked hours were inside a band meant to hold about 90%.` +
        (r.band_coverage < 0.85 ? " The band ran narrow here, so expect more hours above it than there should be." : ""),
      $("evidence").textContent,
      "An alert is a prompt to check the plant, events and occupancy. It is not a diagnosis.",
      `Checked hours with no reading: ${r.hours_missing}.`, ...r.notes,
    ].filter(Boolean).map(t => el("li", t)));
    $("assumptions").replaceChildren(...[
      "Estimated excess = actual use minus forecast, summed over the alert's hours. It is not a measured saving.",
      priced ? `Cost = estimated excess × ${price} per kWh, flat. No demand charges or time-of-use rates.`
        : "No price was typed, so no cost is shown.",
      `An alert needs ${r.rule[1]} hours in a row above the 90% band and more than ${r.rule[0]} robust standard ` +
        "deviations above forecast. Unusually low use is not flagged.",
      `"Normal" was learned from ${when(r.learned_from).slice(0, 10)} up to the first checked hour. A fault already ` +
        "running then is treated as normal.",
      "The model was trained on 2016 to mid-2017 data from the Building Data Genome Project 2. Holidays are not modelled. " +
        "The forecast uses the temperature that occurred, not a weather forecast.",
    ].map(t => el("li", t)));
    draw(r);
  }

  function draw({ series }) {
    const NS = "http://www.w3.org/2000/svg", svg = $("chart"), n = series.kwh.length;
    const max = Math.max(1e-9, ...series.kwh, ...series.top) * 1.05;
    const x = i => i * 1000 / (n - 1), y = v => 258 - v / max * 256;
    const path = values => values.map((v, i) => v == null ? "" :
      `${i && values[i - 1] != null ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
    const add = (tag, attrs) => {
      const node = document.createElementNS(NS, tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      svg.append(node);
    };
    svg.replaceChildren();
    svg.setAttribute("aria-label", `Hourly use over the checked days, peak ${fmt(max / 1.05)} kWh; alerts are listed in the table above`);
    series.high.forEach((high, i) => { if (high) add("rect", { class: "window", x: x(i - 0.5), y: 0, width: x(1), height: 260 }); });
    add("path", { class: "fc", d: path(series.top) });
    add("path", { class: "actual", d: path(series.kwh) });
  }

  $("file").addEventListener("change", e => {
    const file = e.target.files[0];
    if (!file) return;
    if (file.size > MAX_BYTES) return say("Could not check this file: it is larger than 8 MB.");
    analyse(() => file.text(), file.name);
    e.target.value = ""; // choosing the same file again should run it again
  });
  $("sample").addEventListener("click", () => {
    $("use").value = "Office";
    analyse(async () => {
      const res = await fetch("sample.csv");
      if (!res.ok) throw new Error(`sample.csv: ${res.status}`);
      return res.text();
    }, "sample.csv (real 2017 readings from the public dataset)");
  });
  $("price").addEventListener("input", () => { if (last && !$("report").hidden) show(); });
  $("form").addEventListener("submit", e => e.preventDefault());
  $("print").addEventListener("click", () => print());

  fetch("py/unseen.json").then(r => r.json()).then(u => {
    const pct = v => `${Math.round(v * 100)}%`;
    $("evidence").textContent = `Tested on ${u.buildings} dataset buildings the model was not trained on: it caught ` +
      `${pct(u.model.recall)} of artificially added faults, and ${pct(1 - u.model.precision)} of its alerts matched none ` +
      `of them. Median hourly forecast error ${u.mae_pct_median.toFixed(1)}% of average use ` +
      `(median of past loads, no model: ${u.median_mae_pct_median.toFixed(1)}%, which caught ` +
      `${pct(u.median_of_past_loads.recall)} of the faults with ${pct(1 - u.median_of_past_loads.precision)} of alerts ` +
      `matching none; repeating last week: ${u.naive_mae_pct_median.toFixed(1)}%). Your building may do worse.`;
  }).catch(() => {});
})();
