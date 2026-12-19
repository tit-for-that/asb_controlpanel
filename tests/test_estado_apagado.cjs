// Estado con el atomic_xmr apagado (o sin contestar): solo la tarjeta con el interruptor, los nodos (Monero y Electrum,
// comprobados por el panel) y todas las carteras con su saldo; nada de oferta, saldos del RPC, Tor, rendezvous ni
// «Connection refused». En español y en inglés. Y Swaps → BTC → XMR: el aviso y los botones desactivados.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

const html = fs.readFileSync(path.join(__dirname, "../panel/index.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1]
  .replace(/\nloadRv\(\);\nload\(\);\nloadDetails\(\);\nsetInterval\(tickTimes, 1000\);\s*$/, "");
const now = Math.floor(Date.now() / 1000);

function off(state, extra = {}) {
  return {
    generated_at: new Date().toISOString(),
    service: state === "held" ? { active: "inactive", sub: "dead", held: now - 600 } : state === "stopped" ? { active: "inactive", sub: "exited" } : { active: "active", sub: "running" },
    log: { counts_in_window: { WARN: 0, ERROR: 2 }, recent: [{ timestamp: new Date().toISOString(), level: "ERROR", message: "<urlopen error [Errno 111] Connection refused>" }] },
    rpc: { configured: true, methods: {}, down: true },
    asb_running: false,
    asb_off: { state, since: now - 900, ...(state === "stopped" ? { last_log: { timestamp: new Date(Date.now() - 960000).toISOString(), level: "ERROR", message: "Failed to open Monero wallet", detail: "wallet file locked" } } : {}) },
    electrum_check: { url: "ssl://electrum.example.org:50002", ok: true, ms: 120, height: 901234, at: now - 30 },
    wallets: [
      { key: "btc:asb", kind: "btc", label: "Wallet interna del atomic_xmr", balance: 250000, available: 250000, at: now - 3600, source: "electrum" },
      { key: "btc:mina1", kind: "btc", label: "minada bc1qcafe", address: "bc1qcafecafecafecafecafecafecafecafecafe00", balance: 1500000, available: 1400000, pending: 100000, at: now - 120 },
      { key: "xmr:asb", kind: "xmr", label: "Wallet del atomic_xmr · principal", address: "4AdUndXHHZ6cfufTMvppY6JwXNouMBzSkbLYfpAV5Usx3sk", balance: 4.5e12, available: 1e12, at: now - 300 },
      { key: "xmr:vieja", kind: "xmr", label: "vieja", balance: null, available: null, at: null, syncing: true },
      { key: "btc:atomic_btc", kind: "btc", label: "Monedero de atomic_btc (Comprar XMR)", address: "bc1qcompra", balance: 300000, available: 200000, at: now - 60 },
    ],
    ...extra,
  };
}

function page(lang, d) {
  const app = { innerHTML: "", querySelectorAll: () => [] };
  const ctx = vm.createContext({ AbortController });
  loadI18n(ctx, lang);
  Object.assign(ctx, { document: { addEventListener() {}, querySelector: () => app, querySelectorAll: () => [], getElementById: () => null },
    window: { addEventListener() {} }, fetch: () => new Promise(() => {}), setTimeout: () => 0, clearTimeout() {} });
  vm.runInContext(script, ctx);
  vm.runInContext("NODE = { primary: { last: { ok: true, ms: 85, t: Date.now() / 1000 }, h24: { uptime: 99.5 } } }; RVX = { nodes: [], pause: null };", ctx);
  ctx.d = d;
  vm.runInContext("render(d)", ctx);
  return { html: app.innerHTML, ctx };
}
const visible = (h) => [
  h.replace(/<svg[\s\S]*?<\/svg>/g, " ").replace(/<[^>]+>/g, " "),
  ...[...h.matchAll(/(?:title|aria-label)="([^"]*)"/g)].map(m => m[1]),
].join("\n").replace(/&quot;/g, '"').replace(/&amp;/g, "&").replace(/&#39;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">");
const SPANISH = /[áéíóúñ¿¡«»]|\b(de|del|el|la|los|las|sin|hace|en|con|por|para|que|una?|se|está|nodo|cartera|saldo|oferta|precio|Reiniciar)\b/i;
const leftovers = (h) => visible(h).split("\n").map(s => s.trim()).filter(s => s && SPANISH.test(s));
// Lo que solo sale con el atomic_xmr en marcha.
const FULL_ONLY = /class="card offer"|class="money"|id="pchart"|Rendezvous|Tor \(\.onion\)|idcard|logl|class="hero (?!.*asboff)/;

test("apagado a mano (es): solo la tarjeta con el interruptor, los dos nodos y todas las carteras", () => {
  const { html: h } = page("es", off("held"));
  assert.match(h, /class="hero warn asboff" data-off="held"/);
  assert.match(h, /<h3>atomic_xmr detenido<\/h3>/);
  assert.match(h, /role="switch" aria-checked="false"[^>]*data-asb="start"/);
  assert.match(h, /El atomic_btc \(compra de XMR\) está parado con él\./);
  assert.match(h, /href="\/swaps\/comprar"/);
  assert.match(h, /<div class="sec">Nodos<\/div><div class="tiles two">/);
  assert.equal((h.match(/class="tile /g) || []).length, 2);
  assert.match(h, /Nodo Monero[\s\S]*85 ms/);
  assert.match(h, /Electrum \(BTC\)[\s\S]*120 ms[\s\S]*bloque 901234/);
  assert.match(h, /Todas las carteras/);
  for (const k of ["btc:asb", "btc:mina1", "xmr:asb", "xmr:vieja", "btc:atomic_btc"]) assert.match(h, new RegExp(`data-w="${k}"`));
  assert.match(h, /Wallet interna del atomic_xmr/);
  assert.match(h, /Wallet del atomic_xmr · principal/);
  assert.match(h, /Monedero de atomic_btc \(Comprar XMR\)/);
  assert.match(h, /0\.0025 BTC/);
  assert.match(h, /4\.5 XMR/);
  assert.match(h, /\+0\.001 BTC pendiente/);
  assert.match(h, /sincronizando…/);
  assert.match(h, /hace 60 min/);
  assert.doesNotMatch(h, /Connection refused|urlopen/i);
  assert.doesNotMatch(h, /class="card offer"|class="money"|id="pchart"|Rendezvous|idcard|class="logl"|Tor \(\.onion\)|Tu oferta|Saldo Monero/);
});

test("caído (es): dice que no está en marcha y la última línea útil del log", () => {
  const { html: h } = page("es", off("stopped"));
  assert.match(h, /class="hero bad asboff" data-off="stopped"/);
  assert.match(h, /<h3>El atomic_xmr no está en marcha<\/h3>/);
  assert.match(h, /Última línea del log: <b>Failed to open Monero wallet<\/b> <span class="detail">wallet file locked<\/span>/);
  assert.match(h, /id="asbstate" class="">Parado</);
  assert.doesNotMatch(h, /Connection refused/);
});

test("arrancando (es): «Arrancando…» y la página completa vuelve sola cuando contesta el RPC", () => {
  let { html: h, ctx } = page("es", off("starting"));
  assert.match(h, /class="hero ok asboff" data-off="starting"/);
  assert.match(h, /<h3>Arrancando…<\/h3>/);
  assert.match(h, /desde hace 15 min/);
  assert.match(h, /aria-checked="true"[^>]*data-asb="stop"/);
  // Ya contesta: la vista completa, con su oferta y sus saldos.
  const full = { ...off("starting"), asb_running: true, asb_off: null, xmr_detail: null, btc_redeem: null,
    rpc: { configured: true, methods: { get_current_quote: { result: { price: 540000, min_quantity: 10000, max_quantity: 10000000 } },
      monero_balance: { result: { balance: 4.5e12 } }, bitcoin_balance: { result: { balance: 250000 } } } } };
  ctx.d = full;
  vm.runInContext("render(d)", ctx);
  h = ctx.document.querySelector().innerHTML;
  assert.doesNotMatch(h, /asboff/);
  assert.match(h, /class="card offer"/);
  assert.match(h, /Saldo Monero/);
});

test("el sondeo va más rápido mientras arranca", async () => {
  const timers = [];
  const meta = { textContent: "" };
  const app = { innerHTML: "", querySelectorAll: () => [] };
  const ctx = vm.createContext({ AbortController });
  loadI18n(ctx, "es");
  Object.assign(ctx, { document: { addEventListener() {}, querySelector: (s) => s === "#meta" ? meta : app, querySelectorAll: () => [], getElementById: () => null },
    window: { addEventListener() {} }, setTimeout: (f, ms) => { timers.push(ms); return 0; }, clearTimeout() {},
    fetch: async () => ({ ok: true, json: async () => off("starting") }) });
  vm.runInContext(script, ctx);
  await vm.runInContext("load()", ctx);
  assert.equal(timers.at(-1), 5000);
});

test("off view in English: no Spanish leftovers, nodes and every wallet", () => {
  for (const st of ["held", "stopped", "starting", "unresponsive"]) {
    const { html: h } = page("en", off(st));
    assert.deepEqual(leftovers(h), [], st);
    assert.doesNotMatch(h, /Connection refused/);
    assert.doesNotMatch(h, FULL_ONLY, st);
  }
  const { html: h } = page("en", off("stopped"));
  for (const s of ["atomic_xmr is not running", "Last log line:", "atomic_btc (XMR purchase) is stopped with it.", "Nodes", "Monero node",
    "Electrum (BTC)", "block 901234", "All wallets", "Wallet", "Balance", "Available", "Last data", "atomic_xmr internal wallet",
    "atomic_xmr wallet · principal", "atomic_btc wallet (Buy XMR)", "+0.001 BTC pending", "syncing…", "60 min ago"])
    assert.ok(visible(h).includes(s), `falta «${s}»`);
  assert.match(page("en", off("unresponsive")).html, /<h3>atomic_xmr is not responding<\/h3>/);
  assert.match(page("en", off("starting")).html, /<h3>Starting…<\/h3>/);
});

test("Electrum sin respuesta o solo .onion", () => {
  let { html: h } = page("es", off("held", { electrum_check: { url: "ssl://e.example:50002", ok: false, error: "timed out", at: now - 10 } }));
  assert.match(h, /tile bad[\s\S]*Electrum \(BTC\)[\s\S]*No responde[\s\S]*tiempo agotado/);
  ({ html: h } = page("en", off("held", { electrum_check: { url: "tcp://x.onion:50001", onion: true, ok: null } })));
  assert.match(h, /\.onion only/);
});

// ---- Swaps → BTC → XMR ----
const chtml = fs.readFileSync(path.join(__dirname, "../panel/compra.html"), "utf8");
const cscript = chtml.match(/<script>([\s\S]*?)<\/script>/)[1].replace(/\nload\(\);\s*$/, "");
const PEER = "12D3KooWQQeUXdvmB9nNjUzUqtyfdZzBJMhKXMt2NSWJ9e4P1JpN";
function compra(lang, asbOff) {
  const els = {};
  const el = (id) => (els[id] = els[id] || { innerHTML: "", textContent: "", contains: () => false });
  const ctx = vm.createContext({});
  loadI18n(ctx, lang);
  Object.assign(ctx, { document: { addEventListener() {}, querySelector: (s) => el(s), activeElement: null, hidden: false },
    window: { addEventListener() {}, scrollTo() {} }, location: { hash: "#swaps" }, localStorage: { getItem: () => null, setItem() {} },
    pagerHtml: () => "", swapDateHtml: () => "", askPanelPassword: async () => "", fetch: () => new Promise(() => {}), setTimeout: () => 0, clearTimeout() {} });
  vm.runInContext(cscript, ctx);
  ctx.c = { available: true, network: "mainnet", asb_off: asbOff, xmr_address: "4Abc", balance: 500000, settings: { margin_pct: 0.5 },
    sellers: [{ peer_id: PEER, price: 690000, min: 10000, max: 2000000, multiaddr: `/dns4/x/tcp/1/p2p/${PEER}` }], watch: {},
    swaps: [{ swap_id: "ea030832-3be9-454f-bb98-5ea9a788406b", state: "BtcLocked", done: false, started: "2026-12-19 08:00:00" }], history: [] };
  vm.runInContext(`C = c; CSEL = ${JSON.stringify(PEER)}; render(true);`, ctx);
  return els["#cp"].innerHTML;
}

test("BTC → XMR con el atomic_xmr apagado: aviso con enlace a Estado y buscar/comprar/reanudar desactivados", () => {
  const h = compra("es", "El atomic_xmr está apagado. El atomic_btc va con él: para buscar makers, comprar o reanudar swaps, inícialo en Estado.");
  assert.match(h, /<section class="card asboff" role="alert"><h2>El atomic_xmr está apagado<\/h2>/);
  assert.match(h, /<a href="\/">Ir a Estado para iniciarlo →<\/a>/);
  assert.match(h, /data-cp="buscar" disabled title="No disponible con el atomic_xmr apagado"/);
  assert.match(h, /data-cp="compra" disabled title="No disponible con el atomic_xmr apagado"/);
  assert.match(h, /data-cp="reanudar" data-id="[^"]+" disabled title=/);
  assert.match(h, /data-cp="reembolso"/);   // el reembolso sigue a mano
  assert.doesNotMatch(h, /data-cp="reembolso"[^>]*disabled/);
  const en = compra("en", "atomic_xmr is off.");
  assert.match(en, /<h2>atomic_xmr is off<\/h2>/);
  assert.match(en, /Go to Status to start it →/);
  assert.match(en, /title="Not available while atomic_xmr is off"/);
  // Encendido: ni aviso ni botones desactivados por esto.
  const on = compra("es", null);
  assert.doesNotMatch(on, /asboff|No disponible con el atomic_xmr apagado/);
  assert.match(on, /data-cp="compra" >|data-cp="compra" (?!disabled)/);
  assert.doesNotMatch(on, /data-cp="buscar" disabled/);
});
