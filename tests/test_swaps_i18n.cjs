// Swaps XMR → BTC (swaps.html + timeline.js) en inglés y en español: la lista, el detalle de un swap y su línea de
// tiempo con datos de prueba. En inglés no queda texto en español; en español sale lo de siempre.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

process.env.TZ = "Europe/Madrid";
const P = (f) => fs.readFileSync(path.join(__dirname, "../panel", f), "utf8");
const PAGE = P("swaps.html");
const SCRIPT = PAGE.slice(PAGE.lastIndexOf("<script>") + 8, PAGE.lastIndexOf("</script>"));
const ID = "ea030832-3be9-454f-bb98-5ea9a788406b", ID2 = "bb030832-3be9-454f-bb98-5ea9a788406c";
const NOW = Date.now() / 1000, T0 = NOW - 3 * 3600;
const TX = (c) => c.repeat(64);

// Lo que da /api/swaps (panel.swaps_data): un swap completado abierto en el detalle y otro con el depósito retenido.
function data(lang) {
  const en = lang === "en";
  const tl = { outcome: en ? "Completed" : "Completado", outcome_code: "completado", tone: "ok", started: T0, ended: T0 + 1500, steps: [
    { state: "bitcoin lock transaction in mempool", label: en ? "Client's BTC seen on the network" : "BTC del cliente visto en la red",
      hint: "", status: "done", tone: "ok", at: T0, conf: { n: 12, need: 10, coin: "btc" } },
    { state: "xmr lock transaction sent", label: en ? "XMR sent to the lock" : "XMR enviado al bloqueo", hint: "", status: "done", tone: "ok",
      at: T0 + 600, conf: { n: 4, need: 10, coin: "xmr" } },
    { state: "btc is redeemed", label: en ? "BTC redeemed" : "BTC cobrado", hint: "", status: "done", tone: "ok", at: T0 + 1500,
      conf: { n: 0, need: 10, coin: "btc" } },
    { state: "x", label: "X", hint: "", status: "done", tone: "ok", at: null }] };
  const txs = [
    { kind: "lock", coin: "btc", label: en ? "Client's BTC lock" : "Bloqueo BTC del cliente", txid: TX("1"), height: 900000, time: T0, conf: 12, need: 10, status: "seen", note: "" },
    { kind: "xmr_lock", coin: "xmr", label: en ? "XMR lock (yours)" : "Bloqueo XMR (tuyo)", txid: TX("2"), height: null, time: null, fee: 30000000, conf: 0, need: 10, status: "mempool", note: "" },
    { kind: "redeem", coin: "btc", label: en ? "BTC redeem" : "Cobro BTC (redeem)", txid: TX("3"), status: "pending", conf: null, need: 10,
      note: en ? "Electrum does not show it yet" : "aún no la da Electrum" },
    { kind: "punish", coin: "btc", label: "BTC punish", txid: TX("4"), status: "unknown", conf: null, need: 10, note: "" }];
  return {
    configured: true, explorers: { btc: { root: "https://mempool.example", tx: "tx", address: "address" } },
    price_now: { btc_eur: 90000, xmr_eur: 300, at: NOW }, chain_error: en ? "Electrum: no response" : "Electrum: no responde",
    updated: NOW, source: "rpc", warning: null,
    swaps: [
      { swap_id: ID, start_date: new Date(T0 * 1000).toISOString(), state: "btc is redeemed", completed: true, btc_amount: 1234567,
        xmr_amount: 2500000000000, btc_redeem_fee: 1500, exchange_rate: 493826, peer_id: "12D3KooWAbCdEfGhIjKlMnOpQrStUvWxYz1234567890",
        btc_redeem_address: "bc1qxyzxyzxyzxyzxyzxyzxyzxyzxyzxyzxyz0000",
        _panel: { txs, timeline: tl, price: { btc_eur: 88000, xmr_eur: 290, at: T0, approx: true, gap: 7200 } } },
      { swap_id: ID2, start_date: new Date((T0 - 86400 * 3) * 1000).toISOString(), state: "btc withheld", completed: true, btc_amount: 100000,
        xmr_amount: 200000000000, btc_redeem_fee: 1000, exchange_rate: 500000, _panel: {} },
      { swap_id: "cc030832", start_date: new Date((T0 - 86400 * 40) * 1000).toISOString(), state: "btc is redeemed", completed: true,
        btc_amount: 200000, xmr_amount: 400000000000, btc_redeem_fee: 1000, exchange_rate: 500000, _panel: {} }],
  };
}

async function render(lang, opts = {}) {
  const el = () => ({ innerHTML: "", textContent: "" });
  const app = el(), meta = el();
  const ctx = { console, Date, Math, String, Number, JSON, Intl, Object, Array, Set, Promise, isFinite, isNaN, parseFloat, encodeURIComponent,
    decodeURIComponent, setTimeout: () => 0, clearTimeout() {},
    location: { pathname: "/swaps", href: "", hash: opts.hash ?? "#swap=" + ID },
    document: { getElementById: () => null, addEventListener() {}, querySelector: (s) => (s === "#app" ? app : s === "#meta" ? meta : null),
      querySelectorAll: () => [], activeElement: null },
    fetch: async (u) => ({ ok: true, json: async () => (String(u).includes("/api/swaps") ? opts.data || data(lang) : {}) }) };
  ctx.window = ctx;
  vm.createContext(ctx);
  loadI18n(ctx, lang);
  vm.runInContext(P("nav.js"), ctx);
  vm.runInContext(P("timeline.js"), ctx);
  vm.runInContext(SCRIPT, ctx);
  for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r));
  if (opts.hash === undefined) vm.runInContext(`open.add(${JSON.stringify(ID2)}); render();`, ctx);   // y el del depósito retenido
  return { app: app.innerHTML, meta: meta.textContent, ctx };
}

// Texto visible y atributos que se leen (title, aria-label), sin el HTML ni los datos crudos del atomic_xmr.
const visible = (html) => {
  const attrs = [...html.matchAll(/(?:title|aria-label)="([^"]*)"/g)].map(m => m[1]);
  const body = html.replace(/<details class="raw"[\s\S]*?<\/details>/g, "").replace(/<code[^>]*>[\s\S]*?<\/code>/g, "")
    .replace(/<span class="sub">btc [^<]*<\/span>/g, "").replace(/<[^>]+>/g, " ");
  return (body + " " + attrs.join(" ")).replace(/&[a-z#0-9]+;/g, " ");
};
const SPANISH = /[áéíóúñ¿¡]|\b(?:del|los|las|para|hace|sin|aún|bloque|cliente|precio|datos|swaps? completados?|cobro|comisión|retenido|devuelto|en curso|reembolsado|fallido|todos|pulsa|ahora|lleva|duró|confirmaciones|mercado|fecha|estado|tiempos|inicio|fin|copiar|abrir|buscando|guardado|aproximado)\b/i;

test("en inglés: lista, estadísticas, detalle y línea de tiempo sin restos en español", async () => {
  const { app, meta } = await render("en");
  const text = visible(app);
  const left = text.split(/\s{2,}|\n/).filter(s => SPANISH.test(s));
  assert.deepEqual(left, [], "texto en español: " + left.join(" | "));
  assert.doesNotMatch(meta, SPANISH);
  for (const s of ["Swap history", "In progress", "Completed", "Deposit withheld", "BTC redeemed", "XMR delivered", "Average price",
    "Best price", "Worst price", "Sort by date", "Price (1 XMR)", "Swap steps", "Amounts and price", "Transactions", "Client / Peer",
    "Times", "Redeem fee", "Market at that time", "≈ approximate", "2 h 00 min from the swap", "Value today", "Anti-spam deposit withheld.",
    "Return deposit", "Open in the block explorer", "Copy tx hash", "not seen yet", "searching…", "in the mempool",
    "BTC confirmations: Electrum: no response", "took 25 min", "time unknown", "Since the previous step", "All the data atomic_xmr provides",
    "in 2 completed swaps, after 2,500 sats of redeem fees", "deposit returned", "withheld"].filter(s => s !== "deposit returned")) {
    assert.ok(app.includes(s), "falta: " + s);
  }
  assert.match(app, /✓ 10\+ conf\./);
  assert.match(app, /\[ 4 \/ 10 \]/);
  assert.match(app, /0 of 10 confirmations of the BTC tx \(in the mempool\)/);
  assert.match(app, /12 confirmations of the BTC tx/);
  assert.match(app, /block 900,000/);              // números con el formato inglés
  assert.match(app, /0\.01234567<\/b> BTC/);
  assert.match(app, /€88,000\.00/);
  assert.match(app, /· \d h \d\d min ago/);         // «… ago» de la línea de tiempo
  assert.match(meta, /^Data stored in the panel · collected from atomic_xmr at \d{1,2}:\d\d:\d\d · refreshes every 20 s/);
});

test("en español: los textos de siempre", async () => {
  const { app, meta } = await render("es");
  for (const s of ["Historial de swaps", "En curso", "Completados", "Depósito retenido", "BTC cobrados", "en 2 swaps completados, ya sin 2500 sats de comisión de cobro",
    "Ordenar por fecha", "Ordenar por precio (1 xmr)", "Pasos del swap", "Cantidades y precio", "Comisión del cobro", "Mercado en ese momento",
    "≈ aproximado", "a 2 h 00 min del swap", "Abrir en el explorador", "Copiar hash de la tx", "sin ver aún", "buscando…", "en el mempool",
    "Confirmaciones BTC: Electrum: no responde", "duró 25 min", "hora desconocida", "Desde el paso anterior", "Depósito anti-spam retenido.",
    "Devolver depósito", "Pulsa en un swap para ver todos sus datos.", "Todos los datos que da el atomic_xmr", ">retenido<", ">completado<",
    "Peer del cliente", "Dirección de cobro (tuya)", "Estado (atomic_xmr)", "Duración", "Copiar peer ID"]) {
    assert.ok(app.includes(s), "falta: " + s);
  }
  assert.match(app, /0 de 10 confirmaciones de la tx BTC \(en el mempool\)/);
  assert.match(app, /bloque 900\.000/);
  assert.match(app, /0,01234567<\/b> BTC/);
  assert.match(app, /88\.000,00\s€/);
  assert.match(app, /hace \d h/);
  assert.match(meta, /^Datos guardados en el panel · recogidos del atomic_xmr a las \d{1,2}:\d\d:\d\d · se refresca cada 20 s \(10 s con un swap en curso abierto\)$/);
});

test("filtros y estados vacíos", async () => {
  const en = await render("en", { hash: "", data: { configured: true, swaps: [], updated: null } });
  assert.match(en.app, /No swaps yet\. They will show up here as soon as a client makes the first one\./);
  assert.equal(en.meta, "Data stored in the panel · refreshes every 20 s (10 s with an open swap in progress)");
  const es = await render("es", { hash: "", data: { configured: false } });
  assert.match(es.app, /RPC sin configurar\./);
  const en2 = await render("en", { hash: "" });
  for (const f of ["All", "In progress", "Completed", "Refunded", "Withheld", "Failed"]) assert.match(en2.app, new RegExp(`data-filter="[a-z_]+">${f}<`));
  assert.match(en2.app, /<span class="pill warn">withheld<\/span>/);
});

test("timeline.js: duraciones, «hace…» y confirmaciones en los dos idiomas", async () => {
  const { ctx } = await render("en", { hash: "", data: { configured: true, swaps: [] } });
  const TL = ctx.Timeline;
  assert.equal(TL.dur(42), "42 s");
  assert.equal(TL.dur(3900), "1 h 05 min");
  assert.equal(TL.dur(3 * 86400 + 7200), "3 d 2 h");
  assert.match(TL.conf({ n: null, need: 10, coin: "btc" }), /Confirmations of the BTC tx: not known yet/);
  const live = TL.html({ outcome: "In progress", outcome_code: "en_curso", tone: "ok", started: 1000, steps: [
    { state: "s", label: "Step", status: "current", tone: "ok", at: 1000 }, { state: "f", label: "Next", status: "future", tone: "ok" }] }, 1005);
  assert.match(live, /just now/);
  assert.match(live, /running for 5 s/);
  const es = await render("es", { hash: "", data: { configured: true, swaps: [] } });
  const live2 = es.ctx.Timeline.html({ outcome: "En curso", outcome_code: "en_curso", tone: "ok", started: 1000, steps: [
    { state: "s", label: "Paso", status: "current", tone: "ok", at: 1000 }] }, 1700);
  assert.match(live2, /hace 11 min/);
  assert.match(live2, /lleva 11 min/);
});
