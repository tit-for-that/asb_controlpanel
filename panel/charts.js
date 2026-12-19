// Gráficas SVG mínimas: líneas (con huecos, puntos y crosshair), barras (sencillas o apiladas, con tooltip) y mapa de
// calor. Colores de serie: --s1 (azul) y --s2 (naranja), definidos en style.css por modo claro/oscuro.
(function () {
  const NS = "http://www.w3.org/2000/svg";
  // Idioma (i18n.js): textos de «charts.*» y fechas con el locale del panel. Sin i18n.js (pruebas antiguas), español.
  const loc = () => (window.I18N && window.I18N.locale) || "es-ES";
  const tr = (key, def) => (window.I18N && typeof window.T === "function" && window.I18N.has(key) ? window.T(key) : def);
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
    const span = t1 - t0, steps = [600, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 604800, 1209600, 2592000, 7776000, 15552000, 31536000];
    const step = steps.find(s => span / s <= n) || 31536000;
    const out = [];
    for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) out.push(t);
    return { ticks: out, step };
  }

  function fmtT(t, step) {
    const d = new Date(t * 1000);
    if (step >= 2592000) return d.toLocaleDateString(loc(), { month: "short", year: "2-digit" });
    if (step >= 86400) return d.toLocaleDateString(loc(), { day: "numeric", month: "short" });
    return d.toLocaleTimeString(loc(), { hour: "2-digit", minute: "2-digit" });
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
    if (!series.length) { el.innerHTML = `<p class="empty">${esc(opt.empty || tr("charts.sin_datos", "Sin datos todavía."))}</p>`; return; }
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
      if (s.line !== false) g += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"${s.dash ? ` stroke-dasharray="${s.dash}"` : ""}/>`;
      // s.dots: un punto en cada valor (series con pocos puntos o con huecos, p. ej. los tramos con swaps)
      if (s.dots) s.points.forEach(([t, v]) => { if (v !== null) g += `<circle cx="${X(t).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="3.5" fill="${s.color}" stroke="var(--card)" stroke-width="1.5"/>`; });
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
      const rows = series.map(s => { const p = opt.exact ? s.points.find(q => q[0] === ref[0]) || [ref[0], null] : nearest(s.points, ref[0]);
        return `<div><i style="background:${s.color}"></i>${esc(s.name)} <b>${p[1] === null ? (s.nullText || "—") : esc(yf(p[1], true))}</b></div>`; }).join("");
      tip.innerHTML = `<div class="tt">${esc(opt.tFmt ? opt.tFmt(ref[0]) : new Date(ref[0] * 1000).toLocaleString(loc()))}</div>${rows}${opt.tipExtra ? opt.tipExtra(ref[0]) : ""}`;
      tip.hidden = false;
      const px = X(ref[0]) / W * r.width;
      tip.style.left = Math.min(Math.max(0, px + 12), r.width - tip.offsetWidth) + "px"; tip.style.top = "8px";
    });
    hit.addEventListener("mouseleave", () => { tip.hidden = true; xh.setAttribute("visibility", "hidden"); });
  }

  // bars: [{value, label, tick, color}] o, apiladas, [{stack: [{value, color, name}], label, tick}] (de abajo arriba).
  // opt: height, color, unit, yFmt (eje y tooltip), tip(b) → HTML propio del tooltip, maxTicks (etiquetas del eje x).
  function barChart(el, opt) {
    const { svg, tip, W, H } = frame(el, opt.height || 160);
    const bars = opt.bars;
    const total = b => b.stack ? b.stack.reduce((a, s) => a + (s.value || 0), 0) : b.value;
    const yf = opt.yFmt || (v => v);
    const max = Math.max(opt.yMin || 0, ...bars.map(total));
    const yt = niceTicks(0, max > 0 ? max : 1, 3);
    const lw = Math.max(...yt.map(v => String(yf(v)).length));
    const m = { l: Math.max(40, 12 + lw * 6.5), r: 10, t: 10, b: 24 };
    const Y = v => H - m.b - v / yt[yt.length - 1] * (H - m.t - m.b);
    const bw = (W - m.l - m.r) / Math.max(1, bars.length);
    const every = Math.max(1, Math.ceil(bars.filter(b => b.tick).length / (opt.maxTicks || Math.max(2, Math.floor((W - m.l - m.r) / 64)))));
    const gap = bw > 6 ? (bw > 24 ? 2 : 1) : 0;
    let g = "", k = 0;
    yt.forEach(v => { g += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}" class="grid"/><text x="${m.l - 6}" y="${Y(v) + 4}" text-anchor="end" class="axis">${esc(yf(v))}</text>`; });
    const top = (x, w, y, h, color) => `<path d="M${x},${y + h}V${y + Math.min(4, h)}q0,-4 4,-4h${Math.max(0, w - 8)}q4,0 4,4V${y + h}Z" fill="${color}"/>`;
    bars.forEach((b, i) => {
      const x = m.l + i * bw + gap / 2, w = Math.max(1, bw - gap);
      const segs = b.stack ? b.stack.filter(s => s.value > 0) : b.value > 0 ? [{ value: b.value, color: b.color || opt.color }] : [];
      let acc = 0;
      segs.forEach((sg, j) => {
        const y = Y(acc + sg.value), h = Y(acc) - y;
        acc += sg.value;
        // entre segmentos apilados, 2 px del fondo de la tarjeta (se distinguen sin depender solo del color)
        const cut = j > 0 && h > 3 ? 2 : 0;
        g += j === segs.length - 1 && w >= 8 ? top(x, w, y, h - cut, sg.color) : `<rect x="${x}" y="${y}" width="${w}" height="${Math.max(0, h - cut)}" fill="${sg.color}"/>`;
      });
      if (b.tick && k++ % every === 0) g += `<text x="${x + w / 2}" y="${H - 6}" text-anchor="middle" class="axis">${esc(b.tick)}</text>`;
      g += `<rect x="${m.l + i * bw}" y="${m.t}" width="${bw}" height="${H - m.t - m.b}" fill="transparent" data-i="${i}" class="hitbar"/>`;
    });
    svg.innerHTML = g;
    svg.querySelectorAll(".hitbar").forEach(rc => {
      rc.addEventListener("mousemove", () => {
        const b = bars[+rc.dataset.i], r = svg.getBoundingClientRect();
        tip.innerHTML = opt.tip ? opt.tip(b) : `<div class="tt">${esc(b.label)}</div><b>${esc(yf(total(b), true))}</b> ${esc(opt.unit || "")}`; tip.hidden = false;
        const px = (m.l + (+rc.dataset.i + 0.5) * bw) / W * r.width;
        tip.style.left = Math.min(Math.max(0, px + 10), r.width - tip.offsetWidth) + "px"; tip.style.top = "4px";
      });
      rc.addEventListener("mouseleave", () => { tip.hidden = true; });
    });
  }

  // Mapa de calor: values[fila][columna] (números); rows / cols: etiquetas; color: el de la escala (de transparente a
  // ese color); tip(fila, columna, valor) → HTML del tooltip; colEvery: cada cuántas columnas va una etiqueta.
  function heatmap(el, opt) {
    const rows = opt.rows, cols = opt.cols, vals = opt.values;
    const { svg, tip, W } = frame(el, 10);
    const m = { l: opt.labelW || 36, r: 4, t: 4, b: 20 };
    const cw = (W - m.l - m.r) / cols.length, ch = Math.max(14, Math.min(28, cw));
    const H = m.t + rows.length * ch + m.b;
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("height", H);
    const max = Math.max(1, ...vals.flat());
    const every = opt.colEvery || Math.max(1, Math.ceil(cols.length / Math.max(2, Math.floor((W - m.l) / 34))));
    let g = "";
    rows.forEach((rl, i) => {
      g += `<text x="${m.l - 6}" y="${m.t + i * ch + ch / 2 + 4}" text-anchor="end" class="axis">${esc(rl)}</text>`;
      cols.forEach((_, j) => {
        const v = vals[i][j] || 0, a = v ? 28 + Math.round(v / max * 72) : 0;
        g += `<rect x="${(m.l + j * cw + 1).toFixed(1)}" y="${(m.t + i * ch + 1).toFixed(1)}" width="${Math.max(1, cw - 2).toFixed(1)}" height="${ch - 2}" rx="3"
          fill="${v ? `color-mix(in srgb, ${opt.color} ${a}%, transparent)` : "var(--bg)"}" stroke="var(--line)" stroke-width="${v ? 0 : 1}" data-i="${i}" data-j="${j}" class="hm"/>`;
      });
    });
    cols.forEach((cl, j) => { if (j % every === 0) g += `<text x="${m.l + j * cw + cw / 2}" y="${H - 5}" text-anchor="middle" class="axis">${esc(cl)}</text>`; });
    svg.innerHTML = g;
    svg.addEventListener("mousemove", ev => {
      const c = ev.target.closest && ev.target.closest(".hm");
      if (!c) { tip.hidden = true; return; }
      const i = +c.dataset.i, j = +c.dataset.j, r = svg.getBoundingClientRect();
      tip.innerHTML = opt.tip ? opt.tip(i, j, vals[i][j] || 0) : `${esc(rows[i])} ${esc(cols[j])}: <b>${vals[i][j] || 0}</b>`;
      tip.hidden = false;
      const px = (m.l + (j + 0.5) * cw) / W * r.width, py = (m.t + (i + 1) * ch) / H * r.height;
      tip.style.left = Math.min(Math.max(0, px + 10), r.width - tip.offsetWidth) + "px"; tip.style.top = py + 4 + "px";
    });
    svg.addEventListener("mouseleave", () => { tip.hidden = true; });
  }

  window.Charts = { lineChart, barChart, heatmap, niceTicks, fmtT };
})();
