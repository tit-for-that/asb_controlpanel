// Swaps → XMR → BTC → Estadísticas (swaps-estadisticas.html): periodo en la URL, ▲/▼ frente al periodo anterior,
// etiquetas de los tramos en hora local, KPIs y estados vacíos.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

process.env.TZ = "Europe/Madrid";
const html = fs.readFileSync(path.join(__dirname, "../panel/swaps-estadisticas.html"), "utf8");
const script = html.match(/<script>\n([\s\S]*?)<\/script>/)[1];

function page(search, lang = "es") {
  const els = {}, replaced = [], calls = [];
  const el = (id) => els[id] || (els[id] = { id, hidden: false, value: "", innerHTML: "", textContent: "", classList: { toggle() {} },
    setAttribute() {}, addEventListener() {}, focus() {}, setCustomValidity() {}, reportValidity() {} });
  const ctx = vm.createContext({
    console, Date, Math, Number, String, JSON, URLSearchParams, Map, Array, Object, isFinite, encodeURIComponent,
    location: { search, pathname: "/swaps/estadisticas" },
    history: { replaceState: (_s, _t, url) => replaced.push(url) },
    document: { querySelector: (s) => el(s), querySelectorAll: () => [], addEventListener() {}, hidden: false },
    fetch: (url) => { calls.push(url); return new Promise(() => {}); },
    setInterval() {}, setTimeout() {}, clearTimeout() {},
    Timeline: { dur: (s) => `${Math.round(s / 60)} min` }, Charts: {}, swapDateHtml: (t) => String(t),
  });
  loadI18n(ctx, lang);                                  // T() e I18N, como los mete el servidor en <head>
  ctx.window = { addEventListener() {}, innerWidth: 1400 };
  vm.runInContext(script, ctx);
  return { ctx, els, replaced, calls };
}

test("el periodo va en la URL y en la petición, con la zona horaria del navegador", () => {
  const p = page("?p=90d&g=semana");
  assert.equal(p.replaced.at(-1), "/swaps/estadisticas?p=90d&g=semana");
  assert.match(p.calls[0], /^\/api\/swaps\/estadisticas\?p=90d&g=semana&tz=60$/);   // Madrid en invierno: UTC+1
  const c = page("?desde=2026-11-01&hasta=2026-11-30");
  assert.equal(c.replaced.at(-1), "/swaps/estadisticas?p=custom&desde=2026-11-01&hasta=2026-11-30");
  assert.match(c.calls[0], /p=custom&g=auto&tz=60&desde=2026-11-01&hasta=2026-11-30/);
  const bad = page("?p=cosa&g=minuto");
  assert.equal(bad.replaced.at(-1), "/swaps/estadisticas?p=30d");
});

test("delta: ▲/▼ en %, puntos en tasas, menos es mejor en la duración y sin comparación en «todo»", () => {
  const { ctx } = page("");
  assert.match(ctx.delta(150, 100), /class="delta up"[^>]*>▲ \+50 %/);
  assert.match(ctx.delta(90, 100), /class="delta down"[^>]*>▼ −10 %/);
  assert.match(ctx.delta(90, 100, { better: -1 }), /class="delta up"/);          // duración: más corta, mejor
  assert.match(ctx.delta(82.5, 80, { points: true }), /▲ \+2,5 p\.p\./);
  assert.match(ctx.delta(5, 0), /▲ nuevo/);
  assert.match(ctx.delta(0, 0), /igual que el periodo anterior/);
  assert.match(ctx.delta(3, null), /sin dato del periodo anterior/);
  assert.equal(ctx.delta(null, null), "");
  assert.equal(ctx.delta(3, undefined), "");                                     // «todo»: no hay periodo anterior
});

test("etiquetas de los tramos en hora local", () => {
  const { ctx } = page("");
  const t = Date.UTC(2026, 10, 30, 23, 0, 0) / 1000;   // 1 dic 2026, 00:00 en Madrid (martes)
  assert.equal(ctx.bucketLabel(t, "dia"), "mar 1 dic 2026");
  assert.equal(ctx.bucketLabel(t + 14 * 3600, "hora"), "1 dic, 14:00–15:00");
  assert.equal(ctx.bucketLabel(t - 86400, "semana", t + 6 * 86400), "Semana del 30 nov al 6 dic 2026");
  assert.equal(ctx.bucketLabel(t, "mes"), "dic 2026");
  assert.equal(ctx.bucketTick(t, "hora"), "1 dic");
  assert.equal(ctx.bucketTick(t + 3600, "hora"), "01:00");
  assert.equal(ctx.bucketTick(t, "mes"), "dic 26");
});

test("KPIs: cifras en castellano, «≈» si hay precios aproximados y estado vacío", () => {
  const { ctx } = page("");
  const k = { total: 12, n_completado: 9, n_reembolso: 1, n_castigo: 1, n_abortado: 0, n_en_curso: 1, finished: 11, success: 81.818,
    xmr: 12_345_600_000_000, btc: 7_000_000, fee: 3000, btc_net: 6_997_000, eur: 6123.4, eur_missing: 1, approx: true,
    profit: 98.5, spread: 1.62, rate: 0.0056, dur_mean: 1800, dur_median: 1500, clients: 5, avg_xmr: 1.3717e12, avg_eur: 680.4 };
  const h = ctx.kpiTiles(k, { ...k, n_completado: 6, xmr: 10e12 });
  assert.match(h, /12,3456 <small>XMR<\/small>/);
  assert.match(h, /0,06997000 <small>BTC<\/small>/);
  assert.match(h, /approx-tag/);
  assert.match(h, /1 swap sin precio en €/);
  assert.match(h, /\+1,62 % sobre el mercado/);
  assert.match(h, /81,8 <small>%<\/small>/);
  assert.match(h, /▲ \+50 %/);                                   // 9 completados frente a 6
  assert.match(h, /mediana 25 min/);
  const none = ctx.kpiTiles({ ...k, total: 0, n_completado: 0, finished: 0, success: null, eur: null, profit: null, spread: null, approx: false,
    dur_mean: null, dur_median: null, avg_xmr: null, avg_eur: null, rate: null, eur_missing: 0 }, null);
  assert.match(none, /ningún swap terminado/);
  assert.doesNotMatch(none, /delta/);
});

test("KPI «Precio medio en XMR»: XMR por 1 BTC con 4 decimales, ▲/▼ y cómo se calcula", () => {
  const { ctx } = page("");
  const k = { total: 2, n_completado: 2, n_reembolso: 0, n_castigo: 0, n_abortado: 0, n_en_curso: 0, finished: 2, success: 100,
    xmr: 1e12, btc: 5_100_000, fee: 0, btc_net: 5_100_000, eur: 500, eur_missing: 0, approx: false, profit: 1, spread: 0.5,
    rate: 0.051, xmr_per_btc: 19.607843, dur_mean: 1800, dur_median: 1800, clients: 1, avg_xmr: 5e11, avg_eur: 250 };
  const h = ctx.kpiTiles(k, { ...k, xmr_per_btc: 20 });
  const tile = h.match(/<section class="card" title="([^"]*)"><h2>Precio medio en XMR<\/h2>(.*?)<\/section>/s);
  assert.ok(tile, "falta la tarjeta");
  assert.match(tile[1], /Ponderado por volumen: todo el XMR vendido ÷ todo el BTC/);
  assert.match(tile[2], /19,6078 <small>XMR\/BTC<\/small>.*XMR por 1 BTC: XMR vendido ÷ BTC de los swaps/s);
  assert.match(tile[2], /class="delta flat"[^>]*>▼ −2,0 %/);               // neutro: ni bueno ni malo
  assert.match(h, /<h2>Precio medio<\/h2><div class="big">0,05100000 <small>BTC\/XMR<\/small>/);   // el de antes sigue
  const none = ctx.kpiTiles({ ...k, xmr_per_btc: null }, null);
  assert.match(none, /<h2>Precio medio en XMR<\/h2><div class="big">—<\/div>/);
});

test("stepDec: decimales justos para los rangos del histograma", () => {
  const { ctx } = page("");
  assert.equal(ctx.stepDec(10), 0);
  assert.equal(ctx.stepDec(0.5), 1);
  assert.equal(ctx.stepDec(0.25), 2);
  assert.equal(ctx.stepDec(0.005), 3);
  assert.equal(ctx.stepDec(0.0025), 4);
  assert.equal(ctx.stepDec(0.00025000000000000044), 5);   // con ruido de coma flotante
});

const J = (v) => JSON.parse(JSON.stringify(v));   // arrays de otro contexto (vm) → de este
function drawn(p, data) {
  const bars = {}, lines = {};
  p.ctx.Charts = { barChart: (el, o) => { bars[el.id] = o; }, lineChart: (el, o) => { lines[el.id] = o; }, heatmap() {} };
  vm.runInContext(`D = ${JSON.stringify(data)};`, p.ctx);
  p.ctx.drawCharts();
  return { bars, lines };
}
const T0 = Date.UTC(2026, 10, 30, 23) / 1000;
const DATA = {
  range: { group: "dia" }, kpis: { total: 3, n_completado: 3 },
  series: [{ t: T0, n: { completado: 3 }, xmr: 4e11, btc: 2_000_000, eur: 200, rate: 0.05, market_swaps: 0.0049 },
           { t: T0 + 86400, n: { completado: 0 }, xmr: 0, btc: 0, eur: null, rate: null, market_swaps: null }],
  market: [[T0, 0.004], [T0 + 86400, null]],
  sizes: [{ lo: 0.1, hi: 0.2, n: 2 }, { lo: 0.2, hi: 0.3, n: 1 }],
  sizes_btc: [{ lo: 0.005, hi: 0.0075, n: 2 }, { lo: 0.0075, hi: 0.01, n: 0 }, { lo: 0.01, hi: 0.0125, n: 1 }],
  durations: [], heatmap: [],
};

test("histograma de tamaños en BTC junto al de XMR, con rangos legibles", () => {
  const { bars } = drawn(page(""), DATA);
  assert.deepEqual(J(bars["#c-size"].bars.map(b => b.tick)), ["0,1–0,2", "0,2–0,3"]);
  const b = bars["#c-size-btc"];
  assert.ok(b, "falta el histograma en BTC");
  assert.deepEqual(J(b.bars.map(x => x.tick)), ["0,005–0,0075", "0,0075–0,01", "0,01–0,0125"]);
  assert.deepEqual(J(b.bars.map(x => x.value)), [2, 0, 1]);
  assert.match(b.tip(b.bars[0]), /De 0,005 a 0,0075 BTC<\/div><b>2<\/b> swaps/);
  assert.match(bars["#c-size"].tip(bars["#c-size"].bars[1]), /De 0,2 a 0,3 XMR<\/div><b>1<\/b> swap$/);
  const p = page("");
  const e = drawn(p, { ...DATA, sizes_btc: [] });
  assert.equal(e.bars["#c-size-btc"], undefined);
  assert.match(p.els["#c-size-btc"].innerHTML, /Ningún swap completado/);
});

test("precio frente al mercado: selector BTC por 1 XMR / XMR por 1 BTC", () => {
  const p = page("");
  let { lines } = drawn(p, DATA);
  let o = lines["#c-price"];
  assert.deepEqual(J(o.series[0].points[0]), [T0, 0.05]);
  assert.match(o.yFmt(0.05, true), /^0,05000000 BTC$/);
  vm.runInContext(`PRICE = "xmr";`, p.ctx);
  ({ lines } = drawn(p, DATA));
  o = lines["#c-price"];
  assert.deepEqual(J(o.series[0].points.map(x => x[1])), [20, null]);       // 1 ÷ 0,05; sin swaps: hueco
  assert.deepEqual(J(o.series[1].points.map(x => x[1])), [250, null]);      // mercado: 1 ÷ 0,004
  assert.equal(o.yFmt(19.60784, true), "19,6078 XMR");
});
