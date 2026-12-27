const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

const html = fs.readFileSync(path.join(__dirname, "../panel/precios.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>\s*<\/body>/)[1].replace(/\nload\(\); setInterval\(load, 30000\);\s*$/, "");

function load(hash = "", lang = "es") {
  const app = { innerHTML: "" }, meta = { textContent: "" };
  const ctx = vm.createContext({
    document: { addEventListener() {}, querySelector: (s) => (s === "#app" ? app : s === "#meta" ? meta : null), activeElement: null },
    location: { hash }, fetch: () => new Promise(() => {}), setInterval() {},
  });
  loadI18n(ctx, lang);
  vm.runInContext(script, ctx);
  return { ctx, app };
}
const show = (ctx, d) => { ctx.D_ = d; vm.runInContext("D = D_; order = [...D.order]; off = [...D.off]; render()", ctx); };

const row = (id, label, extra = {}) => ({ id, label, enabled: true, available: true, sats_per_xmr: null, btc_per_xmr: null,
  age: null, stale: false, note: "", chosen: false, every: 900, route: null, error: null, deviation: null, ...extra });
function data(url) {
  return {
    sources: [row("url", "URL propia", { available: !!url, note: url ? "https://precio.example" : "sin URL" }),
              row("coingecko", "CoinGecko", { chosen: true, sats_per_xmr: 590000, btc_per_xmr: "0.00590000", age: 60 })],
    order: ["url", "coingecko"], off: [], why: null, warning: null, median_sats: 590000, validity: 3600, every: 300, spread_warn: 3,
    price_url: { url: url || "", every: 900, min: 10, max: 86400, default: 900 }, can_edit: true, pending_restart: false,
    intervals: { url: { every: 900, min: 10, max: 86400, default: 900 }, coingecko: { every: 1200, min: 60, max: 86400, default: 1200 } },
    validity_edit: { editable: true, in_file: null, min: 10, max: 86400, pending_restart: false },
    asb_edit: {
      "maker.ask_spread": { editable: true, in_file: 0.02, effective: "0.02", min: 0, max: 1 },
      "maker.min_buy_btc": { editable: true, in_file: 0.001, effective: 0.001, min: 0.0001, max: 100 },
      "maker.max_buy_btc": { editable: true, in_file: 0.01, effective: 0.01, min: 0.0001, max: 100 },
      "maker.price_ticker_validity_duration_secs": { editable: true, in_file: null, effective: 3600, min: 10, max: 86400 },
    },
    offer: { market_sats: 590000, market_btc: "0.00590000", label: "CoinGecko", age: 60, spread: "0.02", spread_pct: 2,
             offer_sats: 601800, offer_btc: "0.00601800", min_btc: "0.00100000", max_btc: "0.01000000", live: null, notes: [] },
  };
}

test("Precios tab: market price, offered price with the spread and min/max per swap; no editors", () => {
  const { ctx, app } = load();
  show(ctx, data(""));
  assert.match(app.innerHTML, /<a href="#precios" class="on">Precios<\/a><a href="#config">Configuración<\/a>/);
  assert.match(app.innerHTML, /Precio de mercado que usa<\/div><div class="big">590\.000/);
  assert.match(app.innerHTML, /\+2 % de comisión/);
  assert.match(app.innerHTML, /601\.800 <span class="sub">sats\/XMR/);
  assert.match(app.innerHTML, /0\.00601800 BTC por XMR/);
  assert.match(app.innerHTML, /0\.00100000 – 0\.01000000/);
  assert.doesNotMatch(app.innerHTML, /id="sel"|data-on=|data-up=|id="purl"|data-asb=/);
});

test("Precios tab: live quote and its notes", () => {
  const { ctx, app } = load();
  const d = data("");
  d.offer.live = { price_sats: 595900, price_btc: "0.00595900", min_btc: "0.00100000", max_btc: "0.00400000", spread_pct: 1 };
  d.offer.notes = ["El máximo en vivo (0.00400000 BTC) es menor que el configurado"];
  show(ctx, d);
  assert.match(app.innerHTML, /Cotización en vivo del atomic_xmr<\/b> \(<code>get_current_quote<\/code>\): 595\.900 sats\/XMR/);
  assert.match(app.innerHTML, /\+1 % sobre el mercado/);
  assert.match(app.innerHTML, /de 0\.00100000 a 0\.00400000 BTC/);
  assert.match(app.innerHTML, /<div class="notice">El máximo en vivo/);
  d.offer.live = { error: "Contraseña RPC rechazada (401)" };
  show(ctx, d);
  assert.match(app.innerHTML, /no se pudo pedir al atomic_xmr \(Contraseña RPC rechazada \(401\)\)/);
});

test("Configuración tab: sources with intervals, URL, spread as %, min/max and validity", () => {
  const { ctx, app } = load("#config");
  show(ctx, data(""));
  assert.match(app.innerHTML, /<a href="#config" class="on">Configuración/);
  assert.match(app.innerHTML, /id="sel"/);
  assert.match(app.innerHTML, /data-on="url"/);
  assert.match(app.innerHTML, /data-iv="coingecko"[^>]*value="20"/);   // 1200 s → 20 min
  assert.match(app.innerHTML, /data-ivu="coingecko"[\s\S]*?<option value="min" selected>/);
  assert.match(app.innerHTML, /entre 1 min y 24 h · por defecto 20 min/);
  assert.match(app.innerHTML, /id="purl"[^>]*value=""/);
  assert.doesNotMatch(app.innerHTML, /id="pclear"/);
  assert.match(app.innerHTML, /data-f="spread"[^>]*value="2"/);
  assert.match(app.innerHTML, /data-f="min"[^>]*value="0.001"/);
  assert.match(app.innerHTML, /data-f="max"[^>]*value="0.01"/);
  assert.match(app.innerHTML, /data-f="validity"[^>]*value="3600"/);
  assert.match(app.innerHTML, /data-asb="spread"/);
  assert.match(app.innerHTML, /data-asb="min"/);
  assert.doesNotMatch(app.innerHTML, /data-restart/);
  const d = data("https://precio.example/p.json");
  d.pending_restart = true;
  show(ctx, d);
  assert.match(app.innerHTML, /id="pclear"/);
  assert.match(app.innerHTML, /data-restart="1">Reiniciar atomic_xmr/);
});

test("percent → ask_spread fraction without float noise", () => {
  const { ctx } = load();
  const f = (s) => vm.runInContext(`pctToFraction(${JSON.stringify(s)})`, ctx);
  assert.equal(f("2"), "0.02");
  assert.equal(f("1,1"), "0.011");
  assert.equal(f("0.25 %"), "0.0025");
  assert.equal(f("100"), "1");
  assert.equal(f("0"), "0");
  assert.equal(f("101"), null);
  assert.equal(f("-1"), null);
  assert.equal(f("abc"), null);
  assert.equal(f("1.23456"), null);
  assert.equal(f("0,07"), "0.0007");
  assert.equal(f("29"), "0.29");
  // con un atomic_xmr que admite márgenes negativos (min -0.5)
  const g = (s) => vm.runInContext(`pctToFraction(${JSON.stringify(s)}, -0.5, 1)`, ctx);
  assert.equal(g("-1"), "-0.01");
  assert.equal(g("-1,5"), "-0.015");
  assert.equal(g("−2"), "-0.02");
  assert.equal(g("-50"), "-0.5");
  assert.equal(g("-50.01"), null);
  assert.equal(vm.runInContext("pctText(0.015)", ctx), "1,5");
  assert.equal(vm.runInContext("pctText('-0.01')", ctx), "-1");
});

test("negative margin: allowed by the ASB range, shown with a clear warning", () => {
  const { ctx, app } = load("#config");
  const d = data("");
  Object.assign(d.asb_edit["maker.ask_spread"], { in_file: -0.01, effective: "-0.01", min: -0.5, max: 1 });
  show(ctx, d);
  assert.match(app.innerHTML, /data-f="spread"[^>]*value="-1"/);
  assert.match(app.innerHTML, /Entre -50 y 100 %: un valor negativo vende por debajo del precio de mercado/);
  assert.match(app.innerHTML, /<div id="spwarn"><div class="notice"[^>]*>Margen negativo: vendes por debajo del precio de mercado/);
  d.asb_edit["maker.ask_spread"].in_file = 0.02;
  show(ctx, d);
  assert.match(app.innerHTML, /<div id="spwarn"><\/div>/);
});

test("without the ASB keys or the RPC password there are no editors", () => {
  const { ctx, app } = load("#config");
  const d = data("");
  for (const k of Object.keys(d.asb_edit)) d.asb_edit[k].editable = false;
  show(ctx, d);
  assert.match(app.innerHTML, /href="\/config#editar"/);
  assert.doesNotMatch(app.innerHTML, /data-asb=/);
  const d2 = data("");
  d2.can_edit = false;
  show(ctx, d2);
  assert.match(app.innerHTML, /panel\/rpc-password/);
  assert.match(app.innerHTML, /data-asb="spread" disabled/);
  assert.match(app.innerHTML, /id="psave" disabled/);
});

test("the 30 s refresh doesn't run while something is being edited in Configuración", () => {
  const { ctx } = load("#config");
  let fetched = 0;
  ctx.fetch = () => { fetched++; return new Promise(() => {}); };
  vm.runInContext("F = { spread: '3' }; load(); F = { iv: {} }; load(); F = {}; dirty = true; load(); dirty = false; load()", ctx);
  assert.equal(fetched, 1);
});

test("on the Precios tab the refresh goes on, keeping the unsaved order", () => {
  const { ctx, app } = load();
  show(ctx, data(""));
  let fetched = 0;
  ctx.fetch = () => { fetched++; return new Promise(() => {}); };
  vm.runInContext("dirty = true; order = ['coingecko', 'url']; F = { spread: '3' }; load()", ctx);
  assert.equal(fetched, 1);
  ctx.J_ = data("");
  vm.runInContext("fresh(J_)", ctx);
  assert.deepEqual([...vm.runInContext("order", ctx)], ["coingecko", "url"]);
});

test("in English: texts, numbers and the percentage with a decimal point", () => {
  const { ctx, app } = load("", "en");
  show(ctx, data(""));
  assert.match(app.innerHTML, /<a href="#precios" class="on">Prices<\/a><a href="#config">Settings<\/a>/);
  assert.match(app.innerHTML, /Market price it uses<\/div><div class="big">590,000/);
  assert.match(app.innerHTML, /\+2 % fee/);
  assert.equal(vm.runInContext("pctText(0.015)", ctx), "1.5");
  assert.equal(vm.runInContext("pctToFraction('1.5')", ctx), "0.015");
  const c = load("#config", "en");
  const d = data("");
  d.pending_restart = true;
  show(c.ctx, d);
  assert.match(c.app.innerHTML, /data-restart="1">Restart atomic_xmr/);
  assert.match(c.app.innerHTML, /between 1 min and 24 h · default 20 min/);
  assert.doesNotMatch(c.app.innerHTML, /[áéíóúñ¿]/);
});

function withNode(ok) {
  const d = data("");
  d.sources.unshift(row("nodo", "Nodo-cripto", { chosen: ok, sats_per_xmr: 660000, age: 60, note: "tu nodo-cripto; precio de Kraken" }));
  d.order = ["nodo", ...d.order]; d.node_configured = true;
  d.intervals.nodo = { every: 120, min: 60, max: 300, default: 120 };
  d.node = { ok, since: ok ? null : 1800000000, last: 1799999000, age: 60, sats: 660000, eur: { xmr: 330.25, btc: 50000.5 }, from: "Kraken",
             error: ok ? null : "<b>404", using: ok ? null : "CoinGecko", hold: null, schema: null, swaps: [{ name: "Wagyu", sell: 655000, buy: 666000, age: 60 }] };
  return d;
}

test("Nodo-cripto: su precio arriba y el respaldo plegado y en espera", () => {
  const { ctx, app } = load();
  show(ctx, withNode(true));
  const h = app.innerHTML;
  assert.ok(h.indexOf("nodecard") < h.indexOf("Precio del atomic_xmr"));
  assert.match(h, /330,25 €/); assert.match(h, /de Kraken/); assert.match(h, /Wagyu: vender 655\.000, comprar 666\.000/);
  assert.match(h, /<details id="backups"><summary>/);
  assert.match(h, /en espera/);
  assert.doesNotMatch(h, /Usando respaldo/);
});

test("Nodo-cripto caído: dice qué respaldo se usa, desde cuándo y por qué, y abre la lista", () => {
  for (const [lang, re] of [["es", /Usando respaldo: CoinGecko\. El nodo no da un precio válido desde/], ["en", /Using backup: CoinGecko/]]) {
    const { ctx, app } = load("", lang);
    show(ctx, withNode(false));
    assert.match(app.innerHTML, re);
    assert.match(app.innerHTML, /&lt;b&gt;404/);
    assert.match(app.innerHTML, /<details id="backups" open>/);
    assert.doesNotMatch(app.innerHTML, /en espera|on standby/);
  }
});

test("Nodo-cripto: en Configuración va siempre el primero, no se mueve y se puede desactivar", () => {
  const { ctx, app } = load("#config");
  show(ctx, withNode(true));
  const h = app.innerHTML, sel = h.match(/<select id="sel"[\s\S]*?<\/select>/)[0];
  assert.doesNotMatch(sel, /nodo/);
  assert.match(h, /Primera de respaldo/);
  assert.match(h, /data-on="nodo" checked/);
  assert.match(h, /data-up="0" disabled/); assert.match(h, /data-down="0" disabled/); assert.match(h, /data-up="1" disabled/);
});
