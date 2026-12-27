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

const NODO = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/precio_nodo_pagina.json"), "utf8"));   // lo que manda precios.py con el ejemplo del nodo
function withNode(change = () => {}) {
  const d = { ...data(""), ...structuredClone(NODO), sources: [], node_configured: true, node_admin: "http://192.168.10.11:8090/admin#precios" };
  d.intervals.nodo = { every: 120, min: 60, max: 300, default: 120 };
  change(d);
  return d;
}
const showNode = (ctx, d) => { ctx.D_ = d; vm.runInContext("dirty = false; fresh(D_); render()", ctx); };
const down = (d) => Object.assign(d.node, { ok: false, expired: false, error: "<b>404" });

test("Nodo-cripto: su precio y sus fuentes en uso; las propias no salen", () => {
  const { ctx, app } = load();
  showNode(ctx, withNode());
  const h = app.innerHTML;
  assert.match(h, /id="nodecard"/); assert.match(h, /<b>Kraken<\/b> · XMR 330,25 € · BTC 50\.000,50 €/);
  for (const n of ["Kraken", "CoinGecko", "NonKYC", "Wagyu", "ChangeNOW"]) assert.match(h, new RegExp(`<td><b>${n}</b>`));
  assert.doesNotMatch(h, /URL propia|Bitstamp|id="nodewarn"|respaldo/);
});

test("Nodo-cripto caído: hasta qué hora se oferta, o que ya no", () => {
  for (const [lang, will, over] of [["es", /dejará de ofertar a las \d\d:\d\d/, /caducó a las/], ["en", /will stop offering at \d\d:\d\d/, /expired at/]]) {
    for (const hash of ["", "#config"]) {
      const { ctx, app } = load(hash, lang);
      showNode(ctx, withNode(down));
      assert.match(app.innerHTML, will); assert.match(app.innerHTML, /&lt;b&gt;404/);
      showNode(ctx, withNode(d => { down(d); d.node.expired = true; }));
      assert.match(app.innerHTML, over);
      showNode(ctx, withNode(d => { down(d); Object.assign(d.node, { expired: true, expires: null, sats: null, from: null, eur: {} }); d.node_sources = null; }));   // aún sin leer
      assert.match(app.innerHTML, lang === "es" ? /todavía no ha dado ningún precio/ : /has not given any price yet/);
    }
  }
});

test("Nodo-cripto, Configuración: todo lo que da, en el orden elegido", () => {
  const { ctx, app } = load("#config");
  showNode(ctx, withNode());
  const h = app.innerHTML;
  assert.match(h, /por Tor/); assert.match(h, /href="http:\/\/192\.168\.10\.11:8090\/admin#precios"/);
  assert.deepEqual([...h.matchAll(/data-src="(\w+)"/g)].map(m => m[1]), ["kraken", "coingecko", "nonkyc", "wagyu", "changenow", "bitstamp", "coinbase"]);
  for (const re of [/XMR\/EUR 330,25 €/, /BTC\/USD 58\.000,00 \$/, /cada 2 min \(intervalo propio\)/, /prioridad 1 en el nodo/, /Bloquea las peticiones por Tor/, /Último error: HTTP 403/,
    /desactivada en el nodo/, /calculado/, /incluye su comisión/, /1 BTC = 150,1000 XMR/, /0\.00655000 BTC/, /-0\.76 % frente al mercado/, /↑ <span title="[^"]+">670\.000/, /id="hsrc"/, /Más alto/]) assert.match(h, re);
  assert.match(h, /<option value="kraken" selected>/); assert.match(h, /data-up="0" disabled/); assert.match(h, /data-down="4" disabled/);
  assert.doesNotMatch(h, /id="purl"|data-iv="kraken"|id="nreset"|null|undefined|NaN/);
  assert.match(h, /id="save" disabled/);
});

test("Nodo-cripto, Configuración: la dirección de los swaps", () => {
  const li = (h, id) => h.split('data-src="').find(x => x.startsWith(id + '"'));
  const { ctx, app } = load("#config");
  const d = withNode(d => { d.node_sources.list[3].name = "Wagyu"; d.node_sources.list[4].ways.buy = { sats: null, btc: null, raw: null }; });
  showNode(ctx, d);
  let h = app.innerHTML;
  assert.match(h, /id="sel"[\s\S]*?<\/select>\s*<label for="swapdir"[^>]*title="Cada dirección lleva la comisión[^"]+">Swap:<\/label>/);
  assert.match(h, /<option value="sell" selected>1 XMR → BTC<\/option><option value="buy">1 BTC → XMR/);
  assert.match(li(h, "wagyu"), /swap · 1 XMR → BTC[\s\S]*<b>655\.000<\/b>[\s\S]*class="sub other">1 BTC → XMR: 666\.223 sats/);
  vm.runInContext('swap = "buy"; dirty = true; render()', ctx);   // elegida, sin guardar: se ve cómo quedaría
  h = app.innerHTML;
  assert.match(h, /<option value="buy" selected>/); assert.doesNotMatch(h, /id="save" disabled/);
  assert.match(li(h, "wagyu"), /swap · 1 BTC → XMR[\s\S]*Lo que cuesta cada XMR[\s\S]*<b>666\.223<\/b>[\s\S]*\+0\.94 %[\s\S]*class="sub other">1 XMR → BTC: 655\.000 sats/);
  assert.match(li(h, "changenow"), /sin precio[\s\S]*class="sub other">1 XMR → BTC: 652\.000/);   // no la da: no se enseña la otra en su lugar
  assert.match(li(h, "kraken"), /<b>660\.000<\/b>/); assert.doesNotMatch(li(h, "kraken"), /sub other|swap/);
  showNode(ctx, withNode(d => { d.node_sources.list = d.node_sources.list.filter(r => !r.swap); }));
  assert.doesNotMatch(app.innerHTML, /id="swapdir"/);
});

test("Nodo-cripto: qué dirección del swap se usa", () => {
  const { ctx, app } = load();
  showNode(ctx, withNode(d => {
    Object.assign(d.node, { src: "wagyu", from: "Wagyu · 1 BTC → XMR", swap: true, way: "buy", sats: 666223 }); d.offer.label = "Wagyu · 1 BTC → XMR (nodo-cripto)";
    d.node_sources.swap_dir = "buy"; d.node_sources.list[0].chosen = false;
    for (const r of d.node_sources.list) if (r.ways) Object.assign(r, { way: "buy", sats: r.ways.buy.sats, btc: r.ways.buy.btc, chosen: r.id === "wagyu" });
  }));
  const h = app.innerHTML;
  assert.match(h, /<b>Wagyu · 1 BTC → XMR<\/b>/); assert.match(h, /suele estar por encima del mercado/); assert.match(h, /Wagyu · 1 BTC → XMR \(nodo-cripto\)/);
  assert.match(h, /<b>Wagyu<\/b> <span class="tag on">en uso<\/span> <span[^>]*>swap · 1 BTC → XMR<\/span><div class="sub other">1 XMR → BTC: 655\.000/);
});

test("Nodo-cripto, Configuración: recogida apagada, fuente nueva y campos que faltan", () => {
  const { ctx, app } = load("#config");
  showNode(ctx, withNode(d => {
    const ns = d.node_sources;
    Object.assign(ns, { connection: "off", next: null, generated: null, swaps: [{ id: "x", name: "<i>X", sell: null, buy: null, sell_pct: null, buy_pct: null, spread: null, at: null, age: null, error: "no" }], extremes: {}, saved: true });
    ns.pairs.xmr_btc.across.max.source = null; ns.pairs.btc_eur.across = null;
    Object.assign(ns.list[4], { new: true, enabled: false, at: null, age: null, sats: null, btc: null, fresh: false, deviation: null, web: null, note: "<img>" });
  }));
  const h = app.innerHTML;
  assert.match(h, /id="nodeoff"/); assert.match(h, /tag att">nueva/); assert.match(h, /id="nreset"/); assert.match(h, /&lt;i&gt;X/); assert.match(h, /&lt;img&gt;/);
  assert.doesNotMatch(h, /<img>|null|undefined|NaN/);
});

test("Nodo-cripto configurado sin usar: las fuentes propias y un botón para volver", () => {
  const { ctx, app } = load("#config");
  showNode(ctx, { ...data(""), node: null, node_sources: null, node_configured: true, off: ["nodo"] });
  assert.match(app.innerHTML, /data-nodeuse="1"/); assert.match(app.innerHTML, /id="purl"/); assert.match(app.innerHTML, /data-on="coingecko"/);
  assert.equal(vm.runInContext("off.length", ctx), 0);
});

test("Nodo-cripto en inglés: sin textos en español", () => {
  const { spanishIn } = require("./i18n_detect.cjs");
  for (const hash of ["", "#config"]) {
    const { ctx, app } = load(hash, "en");
    showNode(ctx, withNode(d => { down(d); d.node.error = null; d.asb_edit = {}; d.node_sources.connection = "off"; for (const r of [...d.node_sources.list, ...d.node_sources.others]) r.note = null; d.node_sources.list[4].new = true; d.node_sources.saved = true; d.offer.label = "Kraken"; }));
    for (const x of app.innerHTML.replace(/<code>.*?<\/code>/g, "").split(/<[^>]*>/).map(x => x.trim()).filter(Boolean)) assert.ok(!spanishIn(x), x);
  }
});

// ------------------------------------------------ precio mínimo de venta
const FLOOR = "maker.min_ask_price_btc_per_xmr";
function withFloor(value, editable = true) {
  const d = data("");
  d.asb_edit[FLOOR] = { editable, in_file: value, effective: value, min: editable ? 0.0001 : null, max: editable ? 0.99 : null };
  d.btc_eur = 50000;
  return d;
}
const acting = () => {
  const d = withFloor(0.0062);
  d.offer.floor = { sats: 620000, btc: "0.00620000", base_sats: 601800, base_btc: "0.00601800", below: true, active: true };
  Object.assign(d.offer, { offer_sats: 620000, offer_btc: "0.00620000" });
  return d;
};
const card = (app) => app.innerHTML.slice(app.innerHTML.indexOf('id="floorcard"'));

test("Precio mínimo: la última tarjeta de Configuración; vacío es sin tope", () => {
  const { ctx, app } = load("#config");
  show(ctx, withFloor(null));
  assert.ok(app.innerHTML.indexOf('id="floorcard"') > app.innerHTML.indexOf('data-asb="validity"'));
  assert.match(card(app), /data-f="floor"[^>]*value=""/);
  assert.match(card(app), /Sin tope: el atomic_xmr sigue al mercado/);
  assert.doesNotMatch(card(app), /flclear|flactive/);
});

test("Precio mínimo: sats y euros, y aviso si queda más de un 20 % por encima del mercado", () => {
  const { ctx, app } = load("#config");
  show(ctx, withFloor(0.0062));
  assert.match(card(app), /<b>620\.000<\/b> sats\/XMR · ≈ 310,00 €\/XMR/);
  assert.match(card(app), /id="flclear"/);
  assert.doesNotMatch(card(app), /por encima del mercado/);
  const info = (v) => { ctx.V_ = v; return vm.runInContext("F.floor = V_; floorInfo()", ctx); };
  assert.doesNotMatch(info("0,00708"), /por encima/);   // justo el 20 %
  assert.match(info("0,00885"), /un 50 % por encima del mercado \(0\.00590000 BTC por XMR\)/);
  for (const bad of ["0", "x", "-1", "0.123456789"]) assert.match(info(bad), /mayor que 0/);
});

test("Precio mínimo: con un atomic_xmr anterior no se puede poner", () => {
  const { ctx, app } = load("#config");
  show(ctx, withFloor(null, false));
  assert.match(card(app), /hace falta el de la v1\.0\.89/);
  assert.doesNotMatch(card(app), /data-f="floor"|data-asb="floor"/);
});

test("Precio mínimo: se ve cuándo está actuando", () => {
  const { ctx, app } = load();
  show(ctx, acting());
  assert.match(app.innerHTML, /Tope mínimo activo: ofreciendo a 0\.00620000 en vez de 0\.00601800 BTC por XMR/);
  assert.match(app.innerHTML, /0\.00620000 BTC por XMR · tu precio mínimo/);
  const d = acting();
  d.offer.floor.active = false;
  show(ctx, d);
  assert.doesNotMatch(app.innerHTML, /Tope mínimo activo/);
  const en = load("#config", "en");
  show(en.ctx, acting());
  assert.match(en.app.innerHTML, /Minimum price active: offering at 0\.00620000 instead of 0\.00601800/);
});

test("Precio mínimo: guardar pide la contraseña, confirma un tope lejano y quitarlo manda null", async () => {
  const { ctx } = load("#config");
  show(ctx, withFloor(0.0062));
  const sent = [], asked = [], msg = { innerHTML: "" };
  let yes = false, pws = 0;
  Object.assign(ctx, { confirm: (q) => { asked.push(q); return yes; }, askRpcPassword: async () => { pws++; return "clave"; },
    fetch: async (url, o) => { if (o && o.body) sent.push([url, JSON.parse(o.body)]); return { ok: true, json: async () => withFloor(0.0062) }; } });
  const query = ctx.document.querySelector;
  ctx.document.querySelector = (s) => (s === "#m-floor" ? msg : query(s));
  const save = (v, clear) => { ctx.V_ = v; return vm.runInContext(`F = { floor: V_ }; saveAsb({}, "floor", ${!!clear})`, ctx); };
  await save("0");
  assert.match(msg.innerHTML, /mayor que 0/);
  await save("0,00885");
  assert.equal(asked.length, 1);
  assert.deepEqual([sent.length, pws], [0, 0]);
  yes = true;
  await save("0,00885");
  assert.deepEqual(sent[0], ["/api/config", { password: "clave", changes: { [FLOOR]: "0.00885" } }]);
  assert.equal(pws, 1);
  assert.match(msg.innerHTML, /Guardado en config\.toml[\s\S]*data-restart/);
  await save("0.0062", true);
  assert.deepEqual(sent[1][1].changes, { [FLOOR]: null });
});
