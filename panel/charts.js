// Gráficas SVG mínimas: líneas (con huecos y crosshair) y barras (con tooltip).
// Colores de serie: --s1 (azul) y --s2 (naranja), definidos en style.css por modo claro/oscuro.
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

  function niceTicks(min, max, n = 4) {
    if (min === max) { min -= 1; max += 1; }
    const span = max - min, step0 = span / n, mag = Math.pow(10, Math.floor(Math.log10(step0)));
    const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= step0) || step0;
    const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step, out = [];
    for (let v = lo; v <= hi + step / 2; v += step) out.push(+v.toFixed(12));
    return out;
  }

  function timeTicks(t0, t1, n = 6) {
    const span = t1 - t0, steps = [600, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800];
    const step = steps.find(s => span / s <= n) || 86400 * 7;
    const out = [];
    for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) out.push(t);
    return { ticks: out, step };
  }

  function fmtT(t, step) {
    const d = new Date(t * 1000);
    if (step >= 86400) return d.toLocaleDateString("es-ES", { day: "numeric", month: "short" });
    return d.toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" });
  }

  function frame(el, height) {
    el.innerHTML = "";
    el.style.position = "relative";
    const W = Math.max(320, el.clientWidth || 600), H = height || 220;
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("width", "100%"); svg.setAttribute("height", H);
    svg.style.display = "block"; svg.style.overflow = "visible";
    el.appendChild(svg);
    const tip = document.createElement("div");
    tip.className = "chart-tip"; tip.hidden = true;
    el.appendChild(tip);
    return { svg, tip, W, H };
  }

  function lineChart(el, opt) {
    const { svg, tip, W, H } = frame(el, opt.height);
    const series = opt.series.filter(s => s.points.length);
    if (!series.length) { el.innerHTML = `<p class="empty">${esc(opt.empty || "Sin datos todavía.")}</p>`; return; }
    const m = { l: 74, r: series.length > 1 ? 92 : 16, t: 10, b: 26 };
    const all = series.flatMap(s => s.points);
    const ts = all.map(p => p[0]), vs = all.map(p => p[1]).filter(v => v !== null);
    const t0 = opt.t0 ?? Math.min(...ts), t1 = opt.t1 ?? Math.max(...ts);
    let yt = niceTicks(opt.yMin ?? Math.min(...vs), Math.max(...vs));
    const y0 = yt[0], y1 = yt[yt.length - 1];
    const X = t => m.l + (t - t0) / Math.max(1, t1 - t0) * (W - m.l - m.r);
    const Y = v => H - m.b - (v - y0) / (y1 - y0 || 1) * (H - m.t - m.b);
    const yf = opt.yFmt || (v => v);
    let g = "";
    yt.forEach(v => { g += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}" class="grid"/><text x="${m.l - 8}" y="${Y(v) + 4}" text-anchor="end" class="axis">${esc(yf(v))}</text>`; });
    const { ticks, step } = timeTicks(t0, t1);
    ticks.forEach(t => { g += `<text x="${X(t)}" y="${H - 6}" text-anchor="middle" class="axis">${esc(fmtT(t, step))}</text>`; });
    series.forEach(s => {
      let d = "", pen = false;
      s.points.forEach(([t, v]) => {
        if (v === null) { pen = false; return; }
        d += `${pen ? "L" : "M"}${X(t).toFixed(1)},${Y(v).toFixed(1)}`; pen = true;
      });
      g += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
      // marcas de fallo (valor null) como ticks en la base
      if (s.markNulls) s.points.forEach(([t, v]) => { if (v === null) g += `<line x1="${X(t)}" x2="${X(t)}" y1="${H - m.b}" y2="${H - m.b - 8}" stroke="var(--bad)" stroke-width="2"/>`; });
    });
    // Etiquetas al final de cada línea, separadas para que no se pisen.
    if (series.length > 1) {
      const labels = series.map(s => { const last = [...s.points].reverse().find(p => p[1] !== null);
        return last ? { name: s.name, y: Y(last[1]) + 4 } : null; }).filter(Boolean).sort((a, b) => a.y - b.y);
      for (let i = 1; i < labels.length; i++) if (labels[i].y - labels[i - 1].y < 15) labels[i].y = labels[i - 1].y + 15;
      const over = labels.length ? labels[labels.length - 1].y - (H - m.b) : 0;
      if (over > 0) labels.forEach(l => l.y -= over);
      labels.forEach(l => { g += `<text x="${W - m.r + 8}" y="${l.y}" class="lbl">${esc(l.name)}</text>`; });
    }
    g += `<line class="xhair" x1="0" x2="0" y1="${m.t}" y2="${H - m.b}" visibility="hidden"/>`;
    g += `<rect x="${m.l}" y="${m.t}" width="${W - m.l - m.r}" height="${H - m.t - m.b}" fill="transparent" class="hit"/>`;
    svg.innerHTML = g;
    const hit = svg.querySelector(".hit"), xh = svg.querySelector(".xhair");
    const nearest = (pts, t) => pts.reduce((b, p) => Math.abs(p[0] - t) < Math.abs(b[0] - t) ? p : b, pts[0]);
    hit.addEventListener("mousemove", (ev) => {
      const r = svg.getBoundingClientRect(), sx = (ev.clientX - r.left) * W / r.width;
      const t = t0 + (sx - m.l) / (W - m.l - m.r) * (t1 - t0);
      const ref = nearest(series[0].points, t);
      xh.setAttribute("x1", X(ref[0])); xh.setAttribute("x2", X(ref[0])); xh.setAttribute("visibility", "visible");
      const rows = series.map(s => { const p = nearest(s.points, ref[0]);
        return `<div><i style="background:${s.color}"></i>${esc(s.name)} <b>${p[1] === null ? (s.nullText || "—") : esc(yf(p[1], true))}</b></div>`; }).join("");
      tip.innerHTML = `<div class="tt">${esc(new Date(ref[0] * 1000).toLocaleString("es-ES"))}</div>${rows}${opt.tipExtra ? opt.tipExtra(ref[0]) : ""}`;
      tip.hidden = false;
      const px = X(ref[0]) / W * r.width;
      tip.style.left = Math.min(Math.max(0, px + 12), r.width - tip.offsetWidth) + "px"; tip.style.top = "8px";
    });
    hit.addEventListener("mouseleave", () => { tip.hidden = true; xh.setAttribute("visibility", "hidden"); });
  }

  function barChart(el, opt) {
    const { svg, tip, W, H } = frame(el, opt.height || 160);
    const bars = opt.bars;
    const m = { l: 40, r: 10, t: 10, b: 24 };
    const max = Math.max(1, ...bars.map(b => b.value));
    const yt = niceTicks(0, max, 3);
    const Y = v => H - m.b - v / yt[yt.length - 1] * (H - m.t - m.b);
    const bw = (W - m.l - m.r) / bars.length;
    let g = "";
    yt.forEach(v => { g += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}" class="grid"/><text x="${m.l - 6}" y="${Y(v) + 4}" text-anchor="end" class="axis">${v}</text>`; });
    bars.forEach((b, i) => {
      const x = m.l + i * bw + 1, w = Math.max(1, bw - 2), y = Y(b.value), h = H - m.b - y;
      if (b.value > 0) g += `<path d="M${x},${H - m.b}V${y + Math.min(4, h)}q0,-4 4,-4h${Math.max(0, w - 8)}q4,0 4,4V${H - m.b}Z" fill="${b.color || opt.color}"/>`;
      if (b.tick) g += `<text x="${x + w / 2}" y="${H - 6}" text-anchor="middle" class="axis">${esc(b.tick)}</text>`;
      g += `<rect x="${m.l + i * bw}" y="${m.t}" width="${bw}" height="${H - m.t - m.b}" fill="transparent" data-i="${i}" class="hitbar"/>`;
    });
    svg.innerHTML = g;
    svg.querySelectorAll(".hitbar").forEach(rc => {
      rc.addEventListener("mousemove", () => {
        const b = bars[+rc.dataset.i], r = svg.getBoundingClientRect();
        tip.innerHTML = `<div class="tt">${esc(b.label)}</div><b>${esc(b.value)}</b> ${esc(opt.unit || "")}`; tip.hidden = false;
        const px = (m.l + (+rc.dataset.i + 0.5) * bw) / W * r.width;
        tip.style.left = Math.min(Math.max(0, px + 10), r.width - tip.offsetWidth) + "px"; tip.style.top = "4px";
      });
      rc.addEventListener("mouseleave", () => { tip.hidden = true; });
    });
  }

  window.Charts = { lineChart, barChart };
})();
