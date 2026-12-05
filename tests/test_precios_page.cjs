const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const html = fs.readFileSync(path.join(__dirname, "../panel/precios.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>\s*<\/body>/)[1].replace(/\nload\(\); setInterval\(load, 30000\);\s*$/, "");

function load() {
  const app = { innerHTML: "" }, meta = { textContent: "" };
  const ctx = vm.createContext({
    document: { addEventListener() {}, querySelector: (s) => (s === "#app" ? app : s === "#meta" ? meta : null), activeElement: null },
    fetch: () => new Promise(() => {}), setInterval() {},
  });
  vm.runInContext(script, ctx);
  return { ctx, app };
}

const row = (id, label, extra = {}) => ({ id, label, enabled: true, available: true, sats_per_xmr: null, btc_per_xmr: null,
  age: null, stale: false, note: "", chosen: false, every: 900, route: null, error: null, deviation: null, ...extra });
function data(url) {
  return {
    sources: [row("url", "URL propia", { available: !!url, note: url ? "https://precio.example" : "sin URL" }),
              row("coingecko", "CoinGecko", { chosen: true, sats_per_xmr: 590000, btc_per_xmr: "0.00590000", age: 60 })],
    order: ["url", "coingecko"], off: [], why: null, warning: null, median_sats: 590000, validity: 3600, every: 300, spread_warn: 3,
    price_url: { url: url || "", every: 900, min: 10, max: 86400, default: 900 }, can_edit: true,
    validity_edit: { editable: true, in_file: null, min: 10, max: 86400, pending_restart: false },
  };
}

test("without a URL the row says «sin URL» with an inline «Añadir URL», not a pointer to Configuración", () => {
  const { ctx, app } = load();
  ctx.D_ = data("");
  vm.runInContext("D = D_; order = [...D.order]; off = [...D.off]; render()", ctx);
  assert.match(app.innerHTML, /sin URL <button class="btn mini" id="uopen">Añadir URL<\/button>/);
  assert.doesNotMatch(app.innerHTML, /Configuración/);
  assert.match(app.innerHTML, /id="vopen">Cambiar/);
  vm.runInContext("uEdit = { url: '', every: 900 }; render()", ctx);
  assert.match(app.innerHTML, /id="purl"/);
  assert.match(app.innerHTML, /id="pevery"[^>]*value="900"/);
  assert.match(app.innerHTML, /id="psave"/);
  assert.match(app.innerHTML, /<tr class="uedrow"><td><\/td><td colspan="9">/);   // a todo el ancho, fuera de la fila atenuada
  assert.doesNotMatch(app.innerHTML, /id="uopen"/);
});

test("with a URL it shows it and «Cambiar»; the validity editor and the restart notice", () => {
  const { ctx, app } = load();
  ctx.D_ = data("https://precio.example/p.json");
  ctx.D_.validity_edit = { editable: true, in_file: 1800, min: 10, max: 86400, pending_restart: true };
  vm.runInContext("D = D_; order = [...D.order]; off = [...D.off]; render()", ctx);
  assert.match(app.innerHTML, /https:\/\/precio\.example <button class="btn mini" id="uopen">Cambiar/);
  assert.match(app.innerHTML, /id="vrestart"/);
  vm.runInContext("vEdit = { value: 1800 }; render()", ctx);
  assert.match(app.innerHTML, /id="vval"[^>]*value="1800"/);
  assert.match(app.innerHTML, /id="vdef">Por defecto/);
});

test("when the ASB key can't be edited here it links to the editor; without the RPC password there are no buttons", () => {
  const { ctx, app } = load();
  ctx.D_ = data("");
  ctx.D_.validity_edit.editable = false;
  ctx.D_.can_edit = false;
  vm.runInContext("D = D_; order = [...D.order]; off = [...D.off]; render()", ctx);
  assert.match(app.innerHTML, /href="\/config#editar"/);
  assert.doesNotMatch(app.innerHTML, /id="uopen"|id="vopen"/);
});

test("the 30 s refresh doesn't run while an editor is open", () => {
  const { ctx } = load();
  let fetched = 0;
  ctx.fetch = () => { fetched++; return new Promise(() => {}); };
  vm.runInContext("uEdit = { url: 'x', every: 60 }; load(); uEdit = null; vEdit = { value: 1 }; load(); vEdit = null; load()", ctx);
  assert.equal(fetched, 1);
});
