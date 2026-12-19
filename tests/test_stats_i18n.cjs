// Estadísticas de swaps (swaps-estadisticas.html) y charts.js en inglés: KPIs, periodo, ejes, tooltips y mapa de calor
// con datos sintéticos, cifras en formato en-GB y sin restos en español; y el español, igual que siempre.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

process.env.TZ = "Europe/Madrid";
const html = fs.readFileSync(path.join(__dirname, "../panel/swaps-estadisticas.html"), "utf8");
const script = html.match(/<script>\n([\s\S]*?)<\/script>/)[1];
const chartsSrc = fs.readFileSync(path.join(__dirname, "../panel/charts.js"), "utf8");

const T0 = Date.UTC(2026, 10, 30, 23) / 1000;   // 1 dic 2026, 00:00 en Madrid (martes)
const K = { total: 12, n_completado: 9, n_reembolso: 1, n_castigo: 1, n_abortado: 0, n_en_curso: 1, finished: 11, success: 81.818,
  xmr: 12_345_600_000_000_000, btc: 7_000_000, fee: 3000, btc_net: 6_997_000, eur: 61234.4, eur_missing: 2, approx: true,
  profit: 1298.5, spread: -1.62, rate: 0.0056, xmr_per_btc: 178.5, dur_mean: 1800, dur_median: 1500, clients: 5, avg_xmr: 1.3717e12, avg_eur: 680.4 };
const DATA = {
  range: { p: "30d", group: "dia", desde: T0 - 30 * 86400, hasta: T0 + 86400, prev: [T0 - 60 * 86400, T0 - 30 * 86400] },
  kpis: K, prev: { ...K, n_completado: 6, success: 80, dur_mean: 2000 },
  series: [{ t: T0, n: { completado: 3, reembolso: 1, castigo: 0, abortado: 2, en_curso: 0 }, xmr: 4e11, btc: 2_000_000, eur: 20000, approx: true, rate: 0.05, market_swaps: 0.049 },
           { t: T0 + 86400, n: { completado: 0, reembolso: 0, castigo: 0, abortado: 0, en_curso: 0 }, xmr: 0, btc: 0, eur: null, rate: null, market_swaps: null }],
  market: [[T0, 0.048], [T0 + 86400, null]],
  sizes: [{ lo: 1000, hi: 2000, n: 2 }, { lo: 2000, hi: 3000, n: 1 }],
  sizes_btc: [{ lo: 0.005, hi: 0.0075, n: 2 }],
  durations: [{ lo: 0, hi: 600, n: { completado: 1, reembolso: 0, castigo: 0, abortado: 0 } }, { lo: 3600, hi: null, n: { completado: 2, reembolso: 1, castigo: 0, abortado: 0 } }],
  heatmap: Array.from({ length: 7 }, () => Array(24).fill(1)),
  top: [{ peer: "12D3KooWPeerAAAAAAAAAAAAAA", n: 3, done: 1, xmr: 2e12, eur: 300, approx: true, last: T0 }],
  swaps: Array.from({ length: 30 }, (_, i) => ({ t: T0 - i * 3600, swap_id: "abcdef0123456789" + i, outcome: ["completado", "reembolso", "castigo", "abortado", "en_curso"][i % 5],
    xmr: 1e12, btc: 5e6, rate: 0.05, spread: i % 2 ? 1.5 : -0.3, eur: 1234.5, approx: false, dur: 1800, peer: "12D3KooWPeer" })),
  swaps_total: 40, all_swaps: 41, first: T0 - 90 * 86400, price_now: { xmr_eur: 300.5, btc_eur: 90000 },
};

// La página en un contexto de vm con su idioma; los gráficos se capturan (opciones) en vez de dibujarse.
function page(lang) {
  const els = {}, charts = {};
  const el = (id) => els[id] || (els[id] = { id, hidden: false, value: "", innerHTML: "", textContent: "", classList: { toggle() {} },
    setAttribute() {}, addEventListener(ev, fn) { this["on" + ev] = fn; }, focus() {}, setCustomValidity(m) { this.validity = m; }, reportValidity() {} });
  const ctx = vm.createContext({ console, URLSearchParams, location: { search: "", pathname: "/swaps/estadisticas" },
    history: { replaceState() {} }, document: { querySelector: (s) => el(s), querySelectorAll: () => [], addEventListener() {}, hidden: false },
    fetch: () => new Promise(() => {}), setInterval() {}, setTimeout() {}, clearTimeout() {},
    Timeline: { dur: (s) => `${Math.round(s / 60)} min` }, swapDateHtml: (t) => String(t) });
  loadI18n(ctx, lang);
  ctx.window = { addEventListener() {}, innerWidth: 1400 };
  ctx.Charts = { barChart: (e, o) => { charts[e.id] = o; }, lineChart: (e, o) => { charts[e.id] = o; }, heatmap: (e, o) => { charts[e.id] = o; } };
  vm.runInContext(script, ctx);
  const render = (d) => { vm.runInContext(`D = ${JSON.stringify(d)}; render();`, ctx); return els; };
  return { ctx, els, charts, render };
}
const J = (v) => JSON.parse(JSON.stringify(v));   // arrays del contexto de vm → de este
const text = (h) => String(h).replace(/<[^>]*>/g, " ").replace(/&#39;/g, "'").replace(/\s+/g, " ");
// Palabras y signos que delatan español sin traducir.
const SPANISH = /[áéíóúñ¿¡«»]|\b(de|del|el|la|los|las|en|por|sin|con|ningún|ninguno|completados?|reembolsados?|castigados?|abortados?|semana|mes|hora|día|periodo|precio|mercado|clientes?|tamaño|duración|mediana|media|ahora|actualizado|lun|mar|mié|jue|vie|sáb|dom|ene|abr|ago|dic)\b/i;
const noSpanish = (s, what) => { const m = text(s).match(SPANISH); assert.equal(m, null, `${what}: «${m && m[0]}» en «${text(s).slice(0, 300)}»`); };

test("en: KPIs, ▲/▼ y rango del periodo en inglés con cifras en-GB", () => {
  const p = page("en");
  const els = p.render(DATA);
  const app = els["#app"].innerHTML;
  assert.match(app, /<h2>Completed swaps<\/h2><div class="big">9<\/div>/);
  assert.match(app, /12,345\.6000 <small>XMR<\/small>/);             // en-GB: coma de miles, punto decimal
  assert.match(app, /after 3,000 sats redeem fee/);
  assert.match(app, /€61,234/);
  assert.match(app, /2 swaps without a € price/);
  assert.match(app, /−1\.62% vs\. market/);
  assert.match(app, /9 of 11 finished · 1 refunded · 1 punished · 0 aborted/);
  assert.match(app, /▲ \+50% <span>vs\. previous/);
  assert.match(app, /▲ \+1\.8 pp/);
  assert.match(app, /median 25 min/);
  assert.match(app, /title="Volume-weighted: all XMR sold ÷ all BTC paid by clients/);
  assert.match(app, /On average, swaps in this period were 1\.62% below the market price at the time\./);
  assert.match(app, /<h2 id="h-vol">Volume by day<\/h2>/);
  assert.match(app, />BTC per 1 XMR<\/button><button[^>]*>XMR per 1 BTC</);
  assert.match(app, /25 of 40 swaps in this period \(showing the 30 most recent\)/);
  assert.match(app, />Show 5 more</);
  assert.match(app, /class="pill bad">Punished</);
  noSpanish(app, "#app");
  const range = els["#range"].innerHTML;
  assert.equal(text(range).trim(), "Last 30 days: 1 Nov 2026, 00:00 → 2 Dec 2026, 00:00 · grouped by day · compared with 2 Oct 2026 → 1 Nov 2026");
  assert.match(els["#meta"].textContent, /^Data saved in the panel \(41 swaps total\) · now 1 XMR = €300\.50 · 1 BTC = €90,000 · updated at \d\d:\d\d:\d\d$/);
  noSpanish(els["#meta"].textContent, "#meta");
  assert.equal(p.ctx.delta(5, 0).replace(/<[^>]*>/g, ""), "▲ new (was 0)");
  assert.match(p.ctx.delta(0, 0), /= same as previous period/);
  assert.match(p.ctx.delta(3, null), /no data for the previous period/);
});

test("en: etiquetas de los tramos y marcas de los ejes", () => {
  const { ctx } = page("en");
  assert.equal(ctx.bucketLabel(T0, "dia"), "Tue 1 Dec 2026");
  assert.equal(ctx.bucketLabel(T0 + 14 * 3600, "hora"), "1 Dec, 14:00–15:00");
  assert.equal(ctx.bucketLabel(T0 - 86400, "semana", T0 + 6 * 86400), "Week of 30 Nov – 6 Dec 2026");
  assert.equal(ctx.bucketLabel(T0, "mes"), "Dec 2026");
  assert.equal(ctx.bucketTick(T0, "hora"), "1 Dec");
  assert.equal(ctx.bucketTick(T0 + 3600, "hora"), "01:00");
  assert.equal(ctx.bucketTick(T0, "mes"), "Dec '26");
  assert.equal(ctx.bucketTick(T0, "dia"), "1 Dec");
});

test("en: gráficos (ejes, leyendas, tooltips y mapa de calor)", () => {
  const p = page("en");
  p.render(DATA);
  const C = p.charts;
  const vol = C["#c-vol"];
  assert.equal(vol.yFmt(12345.678), "12,345.68");
  assert.equal(vol.yFmt(12345.678, true), "12,345.6780 XMR");
  const vt = vol.tip(vol.bars[0]);
  assert.match(vt, /Tue 1 Dec 2026/);
  assert.match(vt, /XMR sold.*0\.4000 XMR/s);
  assert.match(vt, /Client&#39;s BTC.*0\.02000000 BTC/s);
  assert.match(vt, /In €.*≈ €20,000\.00/s);
  assert.match(vt, /3 completed swaps/);
  noSpanish(vt, "tooltip volumen");
  const res = C["#c-res"];
  assert.deepEqual(J(res.bars[0].stack.map(s => s.name)), ["Completed", "Refunded", "Punished", "Aborted", "In progress"]);
  const rt = res.tip(res.bars[0]);
  assert.match(rt, /6 total/);
  assert.match(res.tip(res.bars[1]), /no swaps/);
  noSpanish(rt, "tooltip resultados");
  const pr = C["#c-price"];
  assert.deepEqual(J(pr.series.map(s => s.name)), ["Swaps", "Market"]);
  assert.equal(pr.yFmt(0.05, true), "0.05000000 BTC");
  assert.match(pr.tipExtra(T0), /\+2\.04% vs\. the market price for these swaps/);
  const sz = C["#c-size"];
  assert.deepEqual(J(sz.bars.map(b => b.tick)), ["1,000–2,000", "2,000–3,000"]);
  assert.match(sz.tip(sz.bars[0]), /From 1,000 to 2,000 XMR<\/div><b>2<\/b> swaps/);
  assert.match(sz.tip(sz.bars[1]), /<b>1<\/b> swap$/);
  const du = C["#c-dur"];
  assert.match(du.tip(du.bars[0]), /under 10 min/);
  assert.match(du.tip(du.bars[1]), /over 60 min.*Completed.*Refunded/s);
  const hm = C["#c-heat"];
  assert.deepEqual(J(hm.rows), ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]);
  assert.equal(hm.cols[9], "09");
  assert.equal(hm.tip(2, 23, 1), '<div class="tt">Wed · 23:00–00:00</div><b>1</b> swap');
  assert.match(hm.tip(0, 5, 3), /<b>3<\/b> swaps/);
});

test("en: vacíos, error del servidor y validación del rango propio", () => {
  const p = page("en");
  const els = p.render({ ...DATA, kpis: { ...K, total: 0, n_completado: 0, finished: 0, success: null }, prev: null, top: [], swaps: [], all_swaps: 1,
    range: { ...DATA.range, p: "todo", prev: null } });
  const app = els["#app"].innerHTML;
  assert.match(app, /No swaps in this period<\/b>The panel has 1 swap saved, the first one on 2 Sep 2026\./);
  assert.match(app, />View full history</);
  assert.match(app, /no finished swaps/);
  assert.match(app, /No clients in this period\./);
  assert.match(text(els["#range"].innerHTML), /^Full history: .* · no comparison \(full history\)$/);
  noSpanish(app, "vacío");
  for (const id of ["#c-vol", "#c-res", "#c-heat"]) assert.equal(els[id].innerHTML, '<div class="st-empty">No swaps in this period.</div>');
  p.render({ ...DATA, kpis: { ...K, total: 0 }, all_swaps: 0 });
  assert.match(els["#app"].innerHTML, /No swaps saved yet: statistics will appear as soon as a client makes the first one\./);
  p.render({ error: "invalid period" });
  assert.match(els["#app"].innerHTML, /<span class="pill bad">error<\/span>.*invalid period/s);
  const $ = (id) => p.ctx.document.querySelector(id);
  $("#desde").value = "2026-12-10"; $("#hasta").value = "2026-12-01";
  $("#custom").onsubmit({ preventDefault() {} });
  assert.equal($("#hasta").validity, "“To” must be the same as or later than “From”");
});

test("es: los mismos textos que siempre", () => {
  const p = page("es");
  const els = p.render(DATA);
  const app = els["#app"].innerHTML;
  assert.match(app, /<h2>Swaps completados<\/h2>/);
  assert.match(app, /12\.345,6000 <small>XMR<\/small>/);
  assert.match(app, /−1,62 % sobre el mercado/);
  assert.match(app, /▲ \+1,8 p\.p\./);
  assert.match(app, /De media, los swaps del periodo fueron un 1,62 % por debajo del mercado del momento\./);
  assert.match(app, /25 de 40 swaps del periodo \(se muestran los 30 más recientes\)/);
  assert.equal(text(els["#range"].innerHTML).trim(), "los últimos 30 días: 1 nov 2026, 00:00 → 2 dic 2026, 00:00 · agrupado por día · comparado con 2 oct 2026 → 1 nov 2026");
  assert.match(els["#meta"].textContent, /^Datos guardados en el panel \(41 swaps en total\) · ahora 1 XMR = 300,50\s€ · 1 BTC = 90\.000\s€ · actualizado a las /);
  assert.deepEqual(J(p.charts["#c-heat"].rows), ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]);
  assert.equal(p.charts["#c-heat"].tip(2, 23, 1), '<div class="tt">mié · 23:00–00:00</div><b>1</b> swap');
  assert.equal(p.charts["#c-vol"].yFmt(12345.678), "12.345,68");
  assert.equal(p.ctx.bucketTick(T0, "mes"), "dic 26");
  assert.equal(p.ctx.bucketLabel(T0 - 86400, "semana", T0 + 6 * 86400), "Semana del 30 nov al 6 dic 2026");
});

// ---- charts.js: un DOM mínimo para dibujar (solo lo que usa) y leer los textos.
function chartsCtx(lang) {
  const node = () => ({ style: {}, attrs: {}, children: [], hidden: false, innerHTML: "", setAttribute(k, v) { this.attrs[k] = v; },
    appendChild(c) { this.children.push(c); return c; }, querySelector: () => node(), querySelectorAll: () => [], addEventListener() {} });
  const ctx = vm.createContext({ console, document: { createElementNS: () => node(), createElement: () => node() } });
  if (lang) loadI18n(ctx, lang);
  ctx.window = ctx;   // en el navegador, window es el global
  vm.runInContext(chartsSrc, ctx);
  return { ctx, node };
}

test("charts.js: «sin datos» y fechas del eje en el idioma del panel; sin i18n.js, en español", () => {
  for (const [lang, empty, day, month] of [["en", "No data yet.", "1 Dec", "Dec 26"], ["es", "Sin datos todavía.", "1 dic", "dic 26"], [null, "Sin datos todavía.", "1 dic", "dic 26"]]) {
    const { ctx, node } = chartsCtx(lang);
    const el = node();
    ctx.Charts.lineChart(el, { series: [{ points: [] }] });
    assert.equal(el.innerHTML, `<p class="empty">${empty}</p>`, String(lang));
    assert.equal(ctx.Charts.fmtT(T0, 86400), day, String(lang));
    assert.equal(ctx.Charts.fmtT(T0, 2592000).replace(".", ""), month, String(lang));
    assert.equal(ctx.Charts.fmtT(T0 + 14 * 3600, 3600), "14:00", String(lang));
  }
});
