// Data reaches the page only through textContent and attributes, never as HTML.
const $ = id => document.getElementById(id);
const NS = "http://www.w3.org/2000/svg";
const when = t => t ? t.slice(0, 16).replace("T", " ") : "…";
const num = v => Math.round(v).toLocaleString("en-US");
const kwh = v => v == null ? "–" : `${num(v)} kWh`;
const still = matchMedia("(prefers-reduced-motion: reduce)");

let selected = Number(location.hash.slice(1)) || null; // #12 links to order 12
let building = null, orders = [], rows = [], cursor = null, first = true, turn = 0;
let seen = null; // order ids already shown, to highlight new ones
const tiles = new Map(), items = new Map();

// Names this browser, so that on the public demo acknowledge and close change only your own view.
function sessionId() {
  const fresh = () => Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16)).join("-");
  try {
    if (!localStorage.session) localStorage.session = fresh();
    return localStorage.session;
  } catch {
    return fresh(); // storage blocked: lasts until the page is closed
  }
}
const session = sessionId();

async function get(url, options = {}) {
  const res = await fetch(url, { ...options, headers: { "X-Session": session } });
  if (!res.ok) throw new Error((await res.json()).detail || res.status);
  return res.json();
}

function el(tag, attrs = {}, ...children) {
  const node = tag === "svg" || tag === "path" ? document.createElementNS(NS, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  node.append(...children);
  return node;
}

// "Fox_education_Claude" -> ["Claude", "Education, Fox site"]
function names(id) {
  const [site, use, ...rest] = id.split("_");
  if (!rest.length) return [id, ""];
  return [rest.join(" "), `${use[0].toUpperCase()}${use.slice(1)}, ${site} site`];
}

const path = (values, x, y) => values.map((v, i) => v == null ? "" :
  `${i && values[i - 1] != null ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");

function drawWall(buildings, recent) {
  const rank = { open: 2, acknowledged: 1 };
  const state = new Map();
  for (const o of orders) if ((rank[o.status] || 0) > (rank[state.get(o.building)] || 0)) state.set(o.building, o.status);
  if (!tiles.size) {
    buildings.forEach((b, i) => {
      const [name, sub] = names(b.id);
      const line = el("path"), top = el("path", { class: "top" });
      const status = el("small", { class: "state" });
      const button = el("button", { type: "button", class: "tile", title: b.id },
        el("b", {}, name), el("small", {}, sub || b.use),
        el("svg", { viewBox: "0 0 100 30", preserveAspectRatio: "none", "aria-hidden": "true" }, top, line), status);
      button.style.setProperty("--i", i);
      button.addEventListener("click", () => pickBuilding(b.id, true));
      const li = el("li", {}, button);
      $("wall").append(li);
      tiles.set(b.id, { li, button, line, top, status, was: null });
    });
    $("building").append(...buildings.map(b => el("option", {}, b.id)));
    $("wall").classList.add("boot"); // lamp test, once
    setTimeout(() => $("wall").classList.remove("boot"), 1500);
  }
  for (const [id, t] of tiles) {
    const r = recent[id] || { kwh: [], hi: [] };
    const max = Math.max(1e-9, ...r.kwh, ...r.hi) * 1.05;
    const min = Math.min(max, ...r.kwh.filter(v => v != null)) * 0.85;
    const x = i => i * 100 / Math.max(r.kwh.length - 1, 1), y = v => 29 - (v - min) / (max - min || 1) * 28;
    t.line.setAttribute("d", path(r.kwh, x, y));
    t.top.setAttribute("d", path(r.hi, x, y));
    const s = state.get(id), last = r.kwh[r.kwh.length - 1];
    t.button.classList.toggle("flagged", s === "open");
    t.button.classList.toggle("acked", s === "acknowledged");
    t.button.setAttribute("aria-pressed", id === building);
    const label = s === "open" ? "Open order" : s === "acknowledged" ? "Acknowledged" : r.high ? "High now" : kwh(last);
    t.status.textContent = label;
    if (t.was !== null && s === "open" && t.was !== "open") flash(t.button);
    t.was = s || "";
  }
  // A phone shows the selected building and up to 5 others with orders; "Show all" reveals the rest.
  const short = new Set([building, ...[...tiles.keys()].filter(id => id !== building && state.has(id)).slice(0, 5)]);
  for (const [id, t] of tiles) t.li.classList.toggle("quiet", !short.has(id));
}

function flash(node) {
  node.classList.add("fresh");
  setTimeout(() => node.classList.remove("fresh"), 2500);
}

function drawTotals() {
  const unclosed = orders.filter(o => o.status === "open" || o.status === "acknowledged");
  $("kOpen").textContent = orders.filter(o => o.status === "open").length;
  $("kAck").textContent = orders.filter(o => o.status === "acknowledged").length;
  $("kExcess").textContent = num(unclosed.reduce((s, o) => s + o.excess_kwh, 0));
}

function drawOrders() {
  const list = $("orders"), focused = document.activeElement;
  for (const [id, item] of items) if (!orders.some(o => o.id === id)) { item.li.remove(); items.delete(id); }
  list.querySelector(".empty")?.remove();
  orders.forEach((o, at) => {
    let item = items.get(o.id);
    if (!item) {
      const tag = el("span"), title = el("b"), detail = el("small");
      const button = el("button", { type: "button" }, tag, title, detail);
      button.addEventListener("click", () => pickOrder(o.id));
      item = { li: el("li", {}, button), button, tag, title, detail };
      items.set(o.id, item);
      if (seen && !seen.has(o.id)) flash(item.li);
    }
    item.tag.textContent = o.status;
    item.tag.className = `tag ${o.status}`;
    item.title.textContent = `#${o.id} ${names(o.building)[0]}`;
    item.detail.textContent = `${when(o.started)}, est. +${num(o.excess_kwh)} kWh`;
    item.li.classList.toggle("selected", o.id === selected);
    item.button.setAttribute("aria-current", o.id === selected);
    if (list.children[at] !== item.li) list.insertBefore(item.li, list.children[at] || null);
  });
  if (!orders.length) list.append(el("li", { class: "empty" }, "No work orders yet."));
  if (list.contains(focused) && document.activeElement !== focused) focused.focus({ preventScroll: true });
  seen = new Set(orders.map(o => o.id));
}

const date = t => el("span", { class: "nw" }, when(t));

let whyKey = "";
function drawWhy(order) {
  const hits = order ? rows.filter(r => r.high && r.ts >= order.started && r.ts <= order.last_high) : [];
  const worst = hits.reduce((a, r) => !a || r.kwh - r.forecast > a.kwh - a.forecast ? r : a, null);
  const key = order ? [order.id, order.status, order.excess_kwh, order.last_high, hits.length].join() : "none";
  if (key === whyKey) return; // keep focus, and do not re-announce
  whyKey = key;
  const box = $("why"), focused = box.contains(document.activeElement);
  if (!order) {
    box.replaceChildren(el("h3", {}, "Why was it flagged?"),
      el("p", {}, orders.length ? "Select a work order to see the hours and numbers behind it."
        : "A work order opens after 4 hours in a row above the forecast band."));
    return;
  }
  const actions = el("div", { class: "actions" });
  const act = (label, action, primary) => {
    const b = el("button", { type: "button", class: primary ? "primary" : "" }, label);
    b.addEventListener("click", () => transition(order.id, action));
    actions.append(b);
  };
  if (order.status === "open") act("Acknowledge", "ack", true);
  if (order.status !== "closed") act("Close order", "close", false);
  box.replaceChildren(
    el("span", { class: `tag ${order.status}` }, order.status),
    el("h3", {}, `#${order.id} ${names(order.building)[0]}`),
    el("p", { class: "big" }, `+${num(order.excess_kwh)} `, el("small", {}, "kWh estimated excess")),
    el("p", {}, `${hits.length} hours between `, date(order.started), " and ", date(order.last_high), " were above the 90% band for that time of day and more than 3 robust standard deviations over forecast."),
    ...(worst ? [el("p", {}, "Largest gap at ", date(worst.ts), `: ${num(worst.kwh)} kWh used, ${num(worst.forecast)} forecast, ` +
      `band top ${num(worst.hi)}. Peak ratio ${order.peak_ratio.toFixed(1)}×.`)] : []),
    ...(order.status === "cleared" ? [el("p", {}, "Cleared automatically: nobody took it up and the building had no " +
      "flagged run for 3 days. It no longer counts as open.")] : []),
    el("p", {}, "Excess is actual minus forecast, so it is an estimate. This is a prompt to check the plant, not a diagnosis."),
    actions);
  if (focused) actions.querySelector("button")?.focus({ preventScroll: true });
}

const fact = (label, value) => el("div", {}, el("dt", {}, label), el("dd", {}, value));

function drawFacts(order) {
  const last = rows[rows.length - 1];
  $("facts").replaceChildren(...order ? [
    fact("Estimated excess", `+${num(order.excess_kwh)} kWh`), fact("Peak vs forecast", `${order.peak_ratio.toFixed(1)}×`),
    fact("First high hour", when(order.started).slice(5)), fact("Last high hour", when(order.last_high).slice(5)),
  ] : last ? [
    fact("Latest hour", kwh(last.kwh)), fact("Forecast", kwh(last.forecast)),
    fact("90% band", last.hi == null ? "–" : `${num(last.lo)} to ${num(last.hi)}`), fact("Hour", when(last.ts).slice(5)),
  ] : []);
}

function drawChart(order) {
  const svg = $("chart"), W = Math.max(svg.clientWidth, 260), H = W < 560 ? 260 : 400;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("height", H);
  const add = (tag, attrs, text) => {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (text != null) node.textContent = text;
    svg.append(node);
  };
  svg.replaceChildren();
  const n = rows.length, L = 46, B = 24, T = 24;
  if (!n) { add("text", { x: W / 2, y: H / 2, "text-anchor": "middle" }, "No readings yet"); return; }
  const max = Math.max(1, ...rows.flatMap(r => [r.kwh || 0, r.hi || 0])) * 1.08;
  const step = (W - L - 6) / Math.max(n - 1, 1);
  const x = i => L + i * step, y = v => H - B - v / max * (H - B - T);
  add("text", { x: 0, y: 12 }, "kWh");
  for (let k = 0; k <= 4; k++) {
    const v = max * k / 4;
    add("line", { class: "grid", x1: L, x2: W, y1: y(v), y2: y(v) });
    add("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, num(v));
  }
  const gap = Math.max(1, Math.ceil(48 / (step * 24)));
  rows.filter(r => r.ts.slice(11, 13) === "00").forEach((r, day) => {
    const i = rows.indexOf(r);
    if (day % gap === 0 && x(i) > L + 12 && x(i) < W - 16)
      add("text", { x: x(i), y: H - 4, "text-anchor": "middle" }, r.ts.slice(5, 10));
  });
  const scored = rows.map((r, i) => [r, i]).filter(([r]) => r.hi != null);
  if (scored.length) add("path", { class: "band", d: "M" + scored.map(([r, i]) => `${x(i)},${y(r.hi)}`).join("L") + "L" +
    [...scored].reverse().map(([r, i]) => `${x(i)},${y(r.lo)}`).join("L") + "Z" });
  const hit = order ? rows.map((r, i) => r.ts >= order.started && r.ts <= order.last_high ? i : -1).filter(i => i >= 0) : [];
  if (hit.length) {
    const from = x(hit[0]) - step / 2, to = x(hit[hit.length - 1]) + step / 2;
    add("rect", { class: "window", x: from, y: T, width: to - from, height: H - B - T });
    add("line", { class: "edge", x1: from, x2: to, y1: T, y2: T });
    add("text", { class: "flag", x: Math.min(Math.max((from + to) / 2, L + 55), W - 55), y: 14, "text-anchor": "middle" },
      `Work order #${order.id}`);
  }
  // The gap between forecast and actual, on unusually high hours.
  rows.forEach((r, i) => {
    if (r.high) add("rect", { class: "excess", x: x(i) - step / 2, y: y(r.kwh), width: step,
      height: Math.max(0, y(r.forecast) - y(r.kwh)) });
  });
  add("path", { class: "fc", d: path(rows.map(r => r.forecast), x, y) });
  add("path", { class: "actual", d: path(rows.map(r => r.kwh), x, y) });
  rows.forEach((r, i) => { if (r.high) add("circle", { class: "dotmark", cx: x(i), cy: y(r.kwh), r: W < 560 ? 3 : 4.5 }); });
  if (cursor != null && rows[cursor]) add("line", { class: "cursor", x1: x(cursor), x2: x(cursor), y1: T, y2: H - B });
  svg.geometry = { L, step };
}

function point(i) {
  cursor = i == null ? null : Math.min(Math.max(i, 0), rows.length - 1);
  const r = rows[cursor];
  $("readout").textContent = r ? `${when(r.ts)}: ${kwh(r.kwh)} used, ${kwh(r.forecast)} forecast` +
    (r.hi == null ? "" : `, band ${num(r.lo)} to ${num(r.hi)}`) + (r.high ? ", unusually high" : "")
    : "Point at the chart, or focus it and use the arrow keys, to read an hour.";
  drawChart(orders.find(o => o.id === selected));
}

async function refresh() {
  const mine = ++turn; // a slower, older refresh must not overwrite a newer one
  const [status, list, recent] = await Promise.all([get("api/status"), get("api/work-orders"), get("api/portfolio")]);
  if (mine !== turn) return;
  orders = list;
  if (first) {
    first = false;
    if (!selected) selected = orders.find(o => o.status === "open")?.id ?? null;
    building = status.buildings[0].id;
  }
  const order = orders.find(o => o.id === selected);
  if (order) building = order.building;
  let hours = 168, end = "";
  if (order) {
    // several days of context before the event, one day after
    const to = new Date(order.last_high + "Z"); to.setUTCHours(to.getUTCHours() + 24);
    // ...and always back past the first high hour, however long the order has run (API limit 1000).
    const span = Math.ceil((to - new Date(order.started + "Z")) / 36e5) + 24;
    hours = Math.min(1000, Math.max(hours, span));
    end = `&end=${to.toISOString().slice(0, 19)}`;
  }
  const series = await get(`api/readings/${encodeURIComponent(building)}?hours=${hours}${end}`);
  if (mine !== turn) return;
  rows = series;
  $("source").textContent = `Source: ${status.source}.`;
  $("private").hidden = !status.private_clicks;
  $("now").textContent = when(status.now);
  $("kBuildings").textContent = status.buildings.length;
  drawTotals();
  drawWall(status.buildings, recent);
  drawOrders();
  $("building").value = building;
  const [name] = names(building);
  $("chartTitle").textContent = order ? `${name}, around work order #${order.id}` : `${name}, latest 7 days`;
  drawFacts(order);
  drawWhy(order);
  drawChart(order);
  $("live").setAttribute("aria-pressed", !order);
}

const jump = () => $("console").scrollIntoView({ behavior: still.matches ? "auto" : "smooth" });

function choose(id, b) {
  selected = id;
  building = b;
  cursor = null;
  history.replaceState(null, "", id ? `#${id}` : location.pathname);
  $("problem").hidden = true;
  refresh().catch(down);
}
function pickOrder(id) { choose(id, orders.find(o => o.id === id).building); }
function pickBuilding(id, scroll) {
  // An old cleared order must not replace the current readings the tile was showing.
  choose(orders.find(o => o.building === id && (o.status === "open" || o.status === "acknowledged"))?.id ?? null, id);
  if (scroll) jump();
}

async function transition(id, action) {
  try {
    await get(`api/work-orders/${id}/${action}`, { method: "POST" });
    $("problem").hidden = true;
  } catch (err) {
    $("problem").textContent = `Could not update order #${id}: ${err.message}`;
    $("problem").hidden = false;
  }
  refresh().catch(down);
}

function down(err) {
  $("health").classList.add("down");
  $("problem").textContent = `Cannot reach the server: ${err.message}. Retrying.`;
  $("problem").hidden = false;
}

$("building").addEventListener("change", e => pickBuilding(e.target.value, false));
$("live").addEventListener("click", () => choose(null, building));
$("all").addEventListener("click", () => {
  const all = $("wall").classList.toggle("all");
  $("all").setAttribute("aria-expanded", all);
  $("all").textContent = all ? "Show fewer buildings" : "Show all buildings";
});
$("chart").addEventListener("pointermove", e => {
  const g = $("chart").geometry;
  if (g) point(Math.round((e.clientX - $("chart").getBoundingClientRect().left - g.L) / g.step));
});
$("chart").addEventListener("pointerleave", () => point(null));
$("chart").addEventListener("keydown", e => {
  const move = { ArrowLeft: -1, ArrowRight: 1, PageUp: -24, PageDown: 24 }[e.key];
  if (!move && e.key !== "Escape") return;
  e.preventDefault();
  point(move ? (cursor ?? rows.length - 1) + move : null);
});
addEventListener("resize", () => drawChart(orders.find(o => o.id === selected)));

// Fixed text plus numbers from the committed metrics file.
get("api/metrics").then(m => {
  const f = m.forecast_median_over_buildings, d = m.detection_on_synthetic_injections;
  const pct = v => `${Math.round(v * 100)}%`;
  const measure = (title, pairs, max) => el("div", { class: "measure" }, el("h3", {}, title),
    ...pairs.flatMap(([who, value, shown], i) => {
      const fill = el("i"); fill.style.width = `${value / max * 100}%`;
      const row = el("div", { class: i ? "" : "ours" },
        el("div", { class: "row" }, el("span", {}, who), el("b", {}, shown)), el("div", { class: "track" }, fill));
      return [row];
    }));
  const vs = (title, get, max, show) => measure(title, [["ChillerWatch", "model"], ["Median of past loads", "median_of_past_loads"],
    ["Same hour last week", "seasonal_naive"]].map(([who, key]) => [who, get(key), show(get(key))]), max);
  $("resultsLede").textContent = `Held-out test quarter (${m.test}), ${m.buildings} buildings, compared with two ` +
    "forecasts that need no model: the median of the loads 1 day, 1 week and 2 weeks earlier and of the last 4 " +
    "weeks, and the same hour last week. The model clearly lowers forecast error and only modestly improves detection.";
  $("measures").replaceChildren(
    vs("Forecast error (lower is better)", k => f[k].mae_pct, 20, v => `${v.toFixed(1)}%`),
    vs("Synthetic anomalies caught", k => d[k].recall, 1, pct),
    vs("Alerts matching an anomaly", k => d[k].precision, 1, pct),
    vs("Caught when use is only 20% higher", k => d[k].recall_by_increase["+20%"], 1, pct));
  $("resultsNote").textContent = `The dataset has no fault labels, so detection is measured on ${d.model.events} synthetic ` +
    `excess-use events added to real test data. About ${pct(1 - d.model.precision)} of alerts match no injected event. ` +
    `The band is meant to hold about 90% of hours but can run narrow: it covered ` +
    `${(m.band_90_test_coverage * 100).toFixed(1)}% of test hours, and under 80% in ` +
    `${m.buildings_with_band_coverage_below_80} of the ${m.buildings} buildings.`;
  $("results").hidden = false;
}).catch(() => {});

(async function loop() {
  try {
    await refresh();
    if ($("health").classList.contains("down")) $("problem").hidden = true;
    $("health").classList.remove("down");
  } catch (err) {
    down(err);
  }
  setTimeout(loop, 2000);
})();
