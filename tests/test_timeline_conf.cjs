// Confirmaciones en la línea de tiempo de Swaps (timeline.js): «[ N / 10 ]» hasta llegar, «✓ 10+ conf.» después.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

const ctx = { Date, Math, String, Number, Intl, console };
ctx.window = ctx;
vm.createContext(ctx);
loadI18n(ctx, "es");   // timeline.js usa T() / I18N (los carga el servidor antes en todas las páginas)
vm.runInContext(fs.readFileSync(path.join(__dirname, "../panel/timeline.js"), "utf8"), ctx);
const T = ctx.Timeline;

test("conf: en vivo, hecho y desconocido", () => {
  assert.match(T.conf({ n: 3, need: 10, coin: "btc" }), /\[ 3 \/ 10 \]/);
  assert.match(T.conf({ n: 3, need: 10, coin: "btc" }), /--pct:30%/);
  assert.match(T.conf({ n: 0, need: 10, coin: "btc" }), /en el mempool/);
  assert.match(T.conf({ n: 10, need: 10, coin: "xmr" }), /✓ 10\+ conf\./);
  assert.match(T.conf({ n: 57, need: 10, coin: "xmr" }), /57 confirmaciones de la tx XMR/);
  assert.match(T.conf({ n: null, need: 10, coin: "btc" }), /\[ – \/ 10 \]/);
  assert.equal(T.conf(null), "");
});

test("el paso enseña sus confirmaciones junto al nombre", () => {
  const tl = { outcome: "En curso", outcome_code: "en_curso", tone: "ok", started: 100, ended: null, steps: [
    { state: "bitcoin lock transaction in mempool", label: "BTC del cliente visto en la red", status: "done", tone: "ok", at: 100,
      conf: { n: 4, need: 10, coin: "btc" } },
    { state: "btc is locked", label: "BTC del cliente confirmado", status: "current", tone: "ok", at: 200 }] };
  const html = T.html(tl, 300);
  assert.match(html, /BTC del cliente visto en la red <span class="tl-conf live"[^>]*>\[ 4 \/ 10 \]/);
  assert.equal((html.match(/tl-conf/g) || []).length, 1);
});
