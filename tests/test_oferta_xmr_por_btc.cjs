// Estado → «Tu oferta»: debajo de «≈ x € por XMR», la línea «x,xxxx XMR por 1 BTC» con el precio que se ofrece
// (el de la oferta publicada: mercado con maker.ask_spread aplicado), con 4 decimales.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");
// El script de la página usa T() e I18N (los pone /i18n.js antes que él): se cargan en español en cada contexto
// (con el «window» falso aparte, para que i18n.js los deje en el global del contexto).
const createContext = (o = {}) => {
  const w = o.window;
  delete o.window;
  const c = vm.createContext(o);
  loadI18n(c, "es");
  if (w) c.window = w;
  return c;
};

const html = fs.readFileSync(path.join(__dirname, "../panel/index.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1]
  .replace(/\nloadRv\(\);\nload\(\);\nloadDetails\(\);\nsetInterval\(tickTimes, 1000\);\s*$/, "");
const ctx = createContext({ AbortController, document: { addEventListener() {}, querySelector: () => ({}) },
  window: { addEventListener() {} }, fetch: () => new Promise(() => {}), setTimeout: () => 0, clearTimeout() {} });
vm.runInContext(script, ctx);

test("xmrPerBtc: 1 ÷ precio de la oferta, 4 decimales en castellano", () => {
  assert.equal(ctx.xmrPerBtc(0.0054), "185,1852 XMR");
  assert.equal(ctx.xmrPerBtc("0.005"), "200,0000 XMR");
  assert.equal(ctx.xmrPerBtc(0.000054), "18.518,5185 XMR");
  for (const bad of [null, undefined, 0, -1, "x", NaN, Infinity]) assert.equal(ctx.xmrPerBtc(bad), "");
});

test("offerCard: la línea va justo debajo de la de € y usa la cotización en vivo (ya con ask_spread)", () => {
  vm.runInContext("EUR.btc = 90000;", ctx);
  // 540000 sats por XMR: el precio que da el atomic_xmr (mercado 0,0053 BTC + 1,9 % de ask_spread, por ejemplo)
  const h = ctx.offerCard(null, { price: 540000, max_quantity: 10000000, min_quantity: 10000 }, {}, null);
  const eur = h.indexOf("por XMR</div>"), line = h.indexOf("185,1852 XMR por 1 BTC");
  assert.ok(eur > 0 && line > eur, "la línea XMR por 1 BTC va después de la de €");
  assert.equal((h.slice(eur, line).match(/<div/g) || []).length, 1, "justo debajo, sin nada en medio");
  assert.match(h, /<div class="eur" title="[^"]*ask_spread[^"]*">185,1852 XMR por 1 BTC<\/div>/);
});

test("offerCard: sin cotización en vivo, con el ask_price del log; sin precio, sin línea", () => {
  vm.runInContext("EUR.btc = null;", ctx);
  const h = ctx.offerCard({ ask_price: "0.00500000 BTC", timestamp: new Date().toISOString() }, null, {}, null);
  assert.match(h, /200,0000 XMR por 1 BTC/);
  const none = ctx.offerCard(null, null, { err: "sin precio" }, null);
  assert.doesNotMatch(none, /por 1 BTC/);
});

test("offerCard: avisa cuando el tope mínimo de venta está actuando, y solo entonces", () => {
  const card = (price, floor) => { ctx.C_ = { floor }; vm.runInContext("CARDS = C_;", ctx); return ctx.offerCard(null, { price, max_quantity: 1e7, min_quantity: 1e4 }, {}, null); };
  const floor = { sats: 620000, btc: "0.00620000", base_sats: 601800, base_btc: "0.00601800", below: true };
  assert.match(card(620000, floor), /id="floornote"[^>]*>Tope mínimo activo: ofreciendo a 0\.00620000 en vez de 0\.00601800 BTC por XMR/);
  assert.doesNotMatch(card(601800, floor), /floornote/);   // guardado, sin reiniciar
  assert.doesNotMatch(card(630000, { ...floor, below: false }), /floornote/);
  assert.doesNotMatch(card(620000, null), /floornote/);
  vm.runInContext("CARDS = null;", ctx);
});
