// Swaps → XMR → BTC → Estadísticas (swaps-estadisticas.html): periodo en la URL, ▲/▼ frente al periodo anterior,
// etiquetas de los tramos en hora local, KPIs y estados vacíos.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

process.env.TZ = "Europe/Madrid";
const html = fs.readFileSync(path.join(__dirname, "../panel/swaps-estadisticas.html"), "utf8");
const script = html.match(/<script>\n([\s\S]*?)<\/script>/)[1];

function page(search) {
  const els = {}, replaced = [], calls = [];
  const el = (id) => els[id] || (els[id] = { id, hidden: false, value: "", innerHTML: "", textContent: "", classList: { toggle() {} },
    setAttribute() {}, addEventListener() {}, focus() {}, setCustomValidity() {}, reportValidity() {} });
  const ctx = vm.createContext({
    console, Date, Math, Number, String, JSON, URLSearchParams, Map, Array, Object, isFinite, encodeURIComponent,
    location: { search, pathname: "/swaps/estadisticas" },
    history: { replaceState: (_s, _t, url) => replaced.push(url) },
    document: { querySelector: (s) => el(s), querySelectorAll: () => [], addEventListener() {}, hidden: false },
    window: { addEventListener() {}, innerWidth: 1400 },
    fetch: (url) => { calls.push(url); return new Promise(() => {}); },
    setInterval() {}, setTimeout() {}, clearTimeout() {},
    Timeline: { dur: (s) => `${Math.round(s / 60)} min` }, Charts: {}, swapDateHtml: (t) => String(t),
  });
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
