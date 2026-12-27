// "Try the alert rule": shows whatif.json, which scripts/build_demo.py computes with the project's own
// detection code. Nothing is detected here; this only picks a stored result and adds up its numbers.
(() => {
  const $ = id => document.getElementById(id);
  const NS = "http://www.w3.org/2000/svg", ROW = 14;
  const fmt = v => Math.round(v).toLocaleString("en-US");
  const short = id => id.split("_").slice(2).join(" ") + `, ${id.split("_")[0]} ${id.split("_")[1]}`;

  // Fetched only when the panel is near the screen, so the dashboard is not slowed by it.
  new IntersectionObserver((entries, seen) => {
    if (!entries.some(e => e.isIntersecting)) return;
    seen.disconnect();
    fetch("whatif.json").then(r => {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(start).catch(err => { $("tryProblem").textContent = `Could not load the results: ${err.message}.`; });
  }, { rootMargin: "400px" }).observe($("try"));

  function start(data) {
    const sigma = $("kSigma"), run = $("kRun"), price = $("kPrice"), pick = $("tryBuilding"), strip = $("strip");
    const t0 = Date.parse(data.start + "Z");
    const when = h => new Date(t0 + h * 36e5).toISOString().slice(5, 16).replace("T", " ");
    sigma.max = data.thresholds.length - 1;
    run.max = data.min_runs.length - 1;
    pick.append(...data.buildings.map((b, i) => new Option(b.includes("_") ? short(b) : b, i)));
    strip.setAttribute("viewBox", `0 0 ${data.hours} ${data.buildings.length * ROW}`);
    strip.style.height = `${data.buildings.length * ROW}px`;

    function reset() {
      // Left of the slider is the least sensitive setting.
      sigma.value = data.thresholds.length - 1 - data.thresholds.indexOf(data.default[0]);
      run.value = data.min_runs.indexOf(data.default[1]);
    }

    function draw() {
      const k = data.thresholds[data.thresholds.length - 1 - sigma.value], n = data.min_runs[run.value];
      const result = data.results.find(r => r.threshold === k && r.min_run === n);
      const published = k === data.default[0] && n === data.default[1];
      $("oSigma").textContent = (k ? `${k} robust standard deviations` : "anything above the 90% band") +
        (published ? " (published rule)" : "");
      sigma.setAttribute("aria-valuetext", $("oSigma").textContent);
      $("oRun").textContent = `${n} hour${n > 1 ? "s" : ""}`;

      const { alerts, ahead } = result, faults = data.faults;
      const caught = ahead.filter(v => v >= 0).length, matched = alerts.filter(a => a[4]).length;
      const weeks = data.buildings.length * data.hours / 168;
      const card = (name, value, sub, bad) => {
        const div = document.createElement("div"), dt = document.createElement("dt"),
          dd = document.createElement("dd"), small = document.createElement("small");
        dt.textContent = name; dd.textContent = value; small.textContent = sub;
        if (bad) div.className = "bad";
        dd.append(small); // a dl group may hold only dt and dd
        div.append(dt, dd);
        return div;
      };
      const bySize = [20, 40, 70].map(p => {
        const of = faults.map((f, i) => [f, i]).filter(([f]) => f[3] === p);
        return `+${p}%: ${of.filter(([, i]) => ahead[i] >= 0).length} of ${of.length}`;
      }).join(", ");
      $("outcome").replaceChildren(
        card("Faults caught", `${caught} of ${faults.length}`, bySize),
        card("Faults missed", fmt(faults.length - caught), `${Math.round(100 - 100 * caught / faults.length)}% of them`, true),
        card("False alarms", fmt(alerts.length - matched), `${((alerts.length - matched) / weeks).toFixed(2)} per building per week`, true),
        card("Alerts raised", fmt(alerts.length),
          alerts.length ? `${Math.round(100 * matched / alerts.length)}% point at a fault` : "none"));

      const sum = (values) => values.reduce((s, v) => s + v, 0);
      const total = sum(faults.map(f => f[4])), saveable = sum(ahead.filter(v => v > 0));
      const missed = sum(faults.filter((_, i) => ahead[i] < 0).map(f => f[4]));
      const rate = price.valueAsNumber;
      const cost = v => rate >= 0 && rate <= 1e9 ? `, about ${fmt(v * rate)} at your price` : " (type a price to see the cost)";
      $("money").replaceChildren(...[
        `The added faults used ${fmt(total)} extra kWh${cost(total)}.`,
        `Still ahead when the alert fired: ${fmt(saveable)} kWh${cost(saveable)}.`,
        `In faults it missed: ${fmt(missed)} kWh${cost(missed)}.`,
      ].map(text => Object.assign(document.createElement("span"), { textContent: text })));

      strip.replaceChildren();
      const rect = (cls, x, y, w, h) => {
        const node = document.createElementNS(NS, "rect");
        for (const [key, v] of Object.entries({ class: cls, x, y, width: Math.max(w, 6), height: h })) node.setAttribute(key, v);
        strip.append(node);
      };
      rect("picked", 0, pick.value * ROW, data.hours, ROW);
      faults.forEach(([b, from, hours], i) => rect(ahead[i] < 0 ? "miss" : "fault", from, b * ROW + 2, hours, ROW - 4));
      for (const [b, from, hours, , hit] of alerts) rect(hit ? "hit" : "false", from, b * ROW + 5, hours, ROW - 10);

      const b = Number(pick.value);
      const listed = [
        ...faults.map((f, i) => [f, i]).filter(([f]) => f[0] === b).map(([f, i]) =>
          [f[1], `Added fault, +${f[3]}%`, f[2], f[4], ahead[i] < 0 ? "Missed" : "Caught", ahead[i] < 0]),
        ...alerts.filter(a => a[0] === b).map(a =>
          [a[1], "Alert", a[2], a[3], a[4] ? "On a fault" : "False alarm", !a[4]]),
      ].sort((x, y) => x[0] - y[0]);
      $("tryRows").replaceChildren(...listed.map(([from, what, hours, energy, verdict, bad]) => {
        const tr = document.createElement("tr");
        if (bad) tr.className = "bad";
        tr.append(...[when(from), what, hours, fmt(energy), verdict].map(v =>
          Object.assign(document.createElement("td"), { textContent: v })));
        return tr;
      }));
    }

    $("knobs").addEventListener("input", draw);
    $("knobs").addEventListener("submit", e => e.preventDefault());
    $("kReset").addEventListener("click", () => { reset(); draw(); });
    pick.addEventListener("change", draw);
    strip.addEventListener("click", e => {
      const at = e.clientY - strip.getBoundingClientRect().top;
      pick.value = Math.min(data.buildings.length - 1, Math.max(0, Math.floor(at / ROW)));
      draw();
    });
    reset();
    draw();
    $("tryProblem").hidden = true;
    $("tryOut").hidden = false;
  }
})();
