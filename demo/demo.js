// Static demo: answers the dashboard's api/ calls from snapshot.json, a replay recorded from the real
// backend and model by scripts/build_demo.py. Acknowledge and close live in this tab's memory only.
(() => {
  const realFetch = window.fetch.bind(window);
  const snapshot = realFetch("snapshot.json").then(r => {
    if (!r.ok) throw new Error(`snapshot.json: ${r.status}`);
    return r.json();
  });
  let began = null, lap = 0;
  const clicks = new Map(); // order id -> { status, at: last_high when clicked }
  // As in service.py: "closed" covers the hours the visitor saw, so new high hours show the order again.
  const shown = (o, c = clicks.get(o.id)) => !c || (c.status === "closed" && c.at !== o.last_high) ? o.status : c.status;
  const TARGET = { ack: ["acknowledged", ["open"]], close: ["closed", ["open", "acknowledged", "cleared"]] };
  const reply = (body, status = 200) => new Response(JSON.stringify(body), { status });

  function answer(s, url, options) {
    began ??= Date.now();
    const steps = s.hours - s.warmup; // one replayed hour per second, then start over
    const elapsed = Math.floor((Date.now() - began) / 1000);
    if (Math.floor(elapsed / (steps + 1)) !== lap) { lap = Math.floor(elapsed / (steps + 1)); clicks.clear(); }
    const now = s.warmup - 1 + elapsed % (steps + 1); // hour index since s.start
    const t0 = Date.parse(s.start + "Z");
    const iso = i => new Date(t0 + i * 36e5).toISOString().slice(0, 19);

    const state = new Map();
    for (const [hour, order] of s.changes) if (hour <= now) state.set(order.id, order);
    const done = ["cleared", "closed"];
    const orders = [...state.values()].map(o => ({ ...o, status: shown(o) }))
      .sort((a, b) => done.indexOf(a.status) - done.indexOf(b.status) ||
        b.last_high.localeCompare(a.last_high) || b.id - a.id);

    // Readings of one building up to hour `to`; kwh -1 marks an hour with no reading at all.
    const series = (id, from, to) => {
      const c = s.series[id], out = [];
      for (let i = Math.max(from, -s.lead); i <= to; i++) {
        const j = i + s.lead;
        if (c.kwh[j] !== -1) out.push({ ts: iso(i), kwh: c.kwh[j], forecast: c.forecast[j], lo: c.lo[j],
          hi: c.hi[j], high: c.high[j] });
      }
      return out;
    };

    const [, route, a, b] = url.pathname.match(/\/api\/([^/]+)(?:\/([^/]+))?(?:\/([^/]+))?$/);
    if (route === "status") return reply({ source: s.source, replaying: true, private_clicks: true, now: iso(now),
      buildings: s.buildings.map(x => ({ ...x,
        open_orders: orders.filter(o => o.building === x.id && !done.includes(o.status)).length })) });
    if (route === "work-orders" && options.method === "POST") {
      const order = orders.find(o => o.id === Number(a)), [target, allowed] = TARGET[b];
      if (!order) return reply({ detail: `not found: ${a}` }, 404);
      if (!allowed.includes(order.status))
        return reply({ detail: `cannot ${b} a work order that is ${order.status}` }, 409);
      clicks.set(order.id, { status: target, at: order.last_high });
      return reply({ ...order, status: target });
    }
    if (route === "work-orders") return reply(orders);
    if (route === "portfolio") return reply(Object.fromEntries(s.buildings.map(x => {
      const r = series(x.id, now - 71, now);
      return [x.id, { kwh: r.map(v => v.kwh), hi: r.map(v => v.hi), high: !!r.at(-1)?.high }];
    })));
    if (route === "readings") {
      const end = url.searchParams.get("end");
      const to = end ? Math.min(now, Math.floor((Date.parse(end + "Z") - t0) / 36e5)) : now;
      const hours = Number(url.searchParams.get("hours") || 168);
      return reply(series(decodeURIComponent(a), to - hours + 1, to));
    }
    return reply({ detail: "not found" }, 404);
  }

  window.fetch = async (input, options = {}) => {
    const url = new URL(input, document.baseURI);
    if (url.pathname.endsWith("/api/metrics")) return realFetch("metrics.json");
    if (!url.pathname.includes("/api/")) return realFetch(input, options);
    return answer(await snapshot, url, options);
  };
})();
