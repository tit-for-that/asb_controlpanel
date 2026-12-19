// Estado (/) en inglés y en español: la página entera (tarjeta principal, mosaico, «Tu oferta», saldos, identidad,
// Tor, rendezvous, log y los controles del atomic_xmr) sale en el idioma elegido, sin restos del otro, y en español
// con los textos de siempre.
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
const A = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", B = "12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD";
const wa = `/dns4/discovery.example.org/tcp/443/wss/p2p/${A}`, oa = `/onion3/${"a".repeat(56)}:9841/p2p/${A}`;
const wb = `/dns4/rendezvous.example.net/tcp/443/wss/p2p/${B}`;
const ONION = "b".repeat(56);

// Una instantánea con un poco de todo: avisos en el log, Tor con fallos repetidos, un rendezvous desactivado,
// Electrum con un servidor que falla, XMR bloqueado y en mempool, swaps en curso.
function snapshot() {
  return {
    generated_at: new Date().toISOString(),
    service: { active: "active", sub: "running", started: now - 7200, restarts: 2, memory: "204800 kB" },
    log: {
      counts_in_window: { WARN: 3, ERROR: 1 },
      last_quote: { timestamp: new Date(Date.now() - 300000).toISOString(), ask_price: "0.00540000 BTC", unreserved_xmr_balance: "3.5 XMR" },
      recent: [{ timestamp: new Date(Date.now() - 300000).toISOString(), first: new Date(Date.now() - 900000).toISOString(), level: "WARN",
                 message: "Proposed swap fee rate 9000 sat/kvB is outside local limits 1000..=3000 sat/kvB", detail: "", count: 3,
                 hint: "Your fee is higher than the taker accepts." }],
      electrum_servers: [{ url: "ssl://electrum.example.org:50002", why: "does not respond in time", failures: 4 }],
    },
    xmr_detail: { unlocked: 1e12, locked: 2e12, pool: 5e11, incoming: [{ amount: 1e12, conf: 4, unlock_at: now + 900 }],
                  last_unlock_at: now + 900, last_unlock_blocks: 6, age: 30 },
    btc_redeem: { address: "bc1qexampleexampleexampleexampleexample0", confirmed: 1500000, unconfirmed: -20000 },
    tor_route: { direct: false, text: "Tor goes through Nym.", restart: null },
    rpc: { configured: true, methods: {
      monero_balance: { result: { balance: 4.5e12, unlocked_balance: 1e12 } },
      monero_address: { result: { address: "4AdUndXHHZ6cfufTMvppY6JwXNouMBzSkbLYfpAV5Usx3skxNgYeYTRj5UzqtReoS44qo9mtmXCqY45DJ852K5Jv2684Rge" } },
      bitcoin_balance: { result: { balance: 250000 } },
      get_current_quote: { result: { price: 540000, min_quantity: 10000, max_quantity: 10000000 } },
      peer_id: { result: { peer_id: A } },
      multiaddresses: { result: { multiaddresses: [`/onion3/${ONION}:9841`] } },
      registration_status: { result: { registrations: [
        { peer_id: A, address: wa, connection: "Connected", registration: "Registered", disabled: false },
        { peer_id: B, address: wb, connection: "Disconnected", registration: "WillRegisterAfterDelay", disabled: true },
      ] } },
      onion_service_status: { result: { state: "Running", reachable: true, working: true,
        incoming: { latest: { accepted: { t: now - 120 }, failed: { t: now - 60, reason: "client closed" }, quote: { t: now - 30 } },
                    rtt_med: 1.25, fail_alarm: "5 of 6 incoming connections failed in 10 min", cpu: { busy: true } },
        selftest: { streak: 2, warn: true, running: false, last: { t: now - 600, ok: false, port: 9841, reason: "Tor cannot reach the .onion", error: "unreachable" } } } },
      active_connections: { result: { connections: 3 } },
      get_swaps: { result: [{ swap_id: "x", completed: false }, { swap_id: "y", completed: true }] },
    } },
  };
}
const RVX = { nodes: [
  { peer_id: A, name: "discovery.example.org", addresses: [wa, oa], disabled: false, check: null },
  { peer_id: B, name: "rendezvous.example.net", addresses: [wb], disabled: true, checking: false,
    check: { t: now - 300, ok: false, results: [{ address: wb, ok: false, detail: "timed out" }], back: null } },
], pause: null };
const CARDS = { now, ask_spread: 0.02, ref: { label: "Kraken", source: "kraken" },
  btc: [{ id: "kraken", label: "Kraken", eur: 91234.5, age: 120 }, { id: "cg", label: "CoinGecko", eur: 91200, age: 4000, stale: true, stale_after: 1800, error: "HTTP 429" }],
  xmr: [{ id: "kraken", label: "Kraken", btc: "0.0052", eur: 474.4, age: 120, chosen: true }, { id: "cg", label: "CoinGecko", btc: null, age: null }],
  offer: { observed_at: now - 200, validity: 3600, every: 300, next_at: now + 100, label: "Kraken", published_at: now - 190, fetched_at: now - 200 } };

function page(lang, mutate) {
  const app = { innerHTML: "", querySelectorAll: () => [] };
  const ctx = vm.createContext({ AbortController });
  loadI18n(ctx, lang);
  Object.assign(ctx, { document: { addEventListener() {}, querySelector: () => app, querySelectorAll: () => [], getElementById: () => null },
    window: { addEventListener() {} }, fetch: () => new Promise(() => {}), setTimeout: () => 0, clearTimeout() {} });
  vm.runInContext(script, ctx);
  ctx.rvx = RVX; ctx.cards = CARDS;
  vm.runInContext("RVX = rvx; CARDS = cards; EUR = { btc: 91234.5, xmr: 474.4 }; NODE = { primary: { last: { ok: true, ms: 85, t: Date.now() / 1000 }, h24: { uptime: 99.5 } } };", ctx);
  const d = snapshot();
  if (mutate) mutate(d, ctx);
  ctx.d = d;
  vm.runInContext("render(d)", ctx);
  return { html: app.innerHTML, ctx };
}

// Texto visible y atributos que se leen (title, aria-label) de un trozo de HTML.
const visible = (h) => [
  h.replace(/<svg[\s\S]*?<\/svg>/g, " ").replace(/<[^>]+>/g, " "),
  ...[...h.matchAll(/(?:title|aria-label)="([^"]*)"/g)].map(m => m[1]),
].join("\n").replace(/&quot;/g, '"').replace(/&amp;/g, "&").replace(/&#39;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">");
// Restos de español: letras propias y palabras corrientes que en inglés no salen.
const SPANISH = /[áéíóúñ¿¡«»]|\b(de|del|el|la|los|las|sin|hace|en|con|por|para|que|una?|se|está|nodo|cartera|saldo|oferta|precio|desbloqueado|bloqueado|conexión|registrado|desactivado|Reiniciar|Probar)\b/i;
// Funciones y constantes de la página (las «const» no quedan en el contexto: se evalúan dentro).
const call = (ctx, fn, ...args) => { ctx.args = args; return vm.runInContext(`${fn}(...args)`, ctx); };
const leftovers = (h) => visible(h).split("\n").map(s => s.trim()).filter(s => s && SPANISH.test(s));

test("Estado en inglés: toda la página en inglés, sin restos en español", () => {
  const { html: h } = page("en");
  assert.deepEqual(leftovers(h), []);
  for (const s of ["Working, but", "atomic_xmr service", "Your offer", "Bitcoin balance", "Monero balance", "Offer and balances",
    "Tor service", "Test now", "Last connection accepted over Tor", "Repeated incoming failures", "Median ping: 1.25 s.",
    "registered with 1 of 1", "disabled", "Check now", "Recent log warnings", "See all in Logs →", "1 error in the log", "3 warnings in the log",
    "1 in progress", "Restart", "Monero node", "One server failing", "peers connected now", "Copy Peer ID", "per 1 XMR", "Minimum", "Unreserved XMR",
    "Offer published", "Updates every", "Next update", "1 BTC in XMR", "Your offer (", "unconfirmed (outgoing)", "locked 2 XMR", "pending in mempool",
    "4/10 conf.", "Price of 1 BTC", "stale price (over 30 min)", "last attempt: HTTP 429", "Loading chart…", "7 days", "Market (average",
    "Tor goes through Nym.", "×3, last"])
    assert.ok(h.includes(s) || visible(h).includes(s), `falta «${s}»`);
  assert.match(h, /€91,235/);                  // € con el formato inglés
  assert.match(h, /185\.1852 XMR per 1 BTC/);             // 1 ÷ 0,0054 con punto decimal
});

test("Estado en inglés: atomic_xmr detenido a mano, datos antiguos y controles pendientes", () => {
  let { html: h, ctx } = page("en", (d) => { d.service = { active: "inactive", sub: "dead", held: now - 600 }; });
  assert.deepEqual(leftovers(h), []);
  assert.match(h, /<h3>atomic_xmr stopped<\/h3>/);
  assert.match(h, /You stopped it manually from the panel/);
  assert.match(h, /title="Start atomic_xmr"/);
  assert.match(h, /Stopped manually/);
  assert.match(h, /aria-label="Restart atomic_xmr"[^>]* disabled title="It is stopped: nothing to restart"/);

  ({ html: h, ctx } = page("en", (d, c) => { vm.runInContext("STALE = 'Could not query the atomic_xmr RPC'; ASBPEND = { act: 'restart', t0: 0 }", c); }));
  assert.deepEqual(leftovers(h), []);
  assert.match(h, /The cards show the latest data \(from [^)]+\) and may be out of date/);
  assert.match(h, /data from /);

  ({ html: h } = page("en", (d, c) => { vm.runInContext("ASBPEND = { act: 'stop', t0: 0 }", c); }));
  assert.match(h, /Stopping…/);
  assert.deepEqual(leftovers(h), []);
});

test("Estado en inglés: confirmaciones y mensajes del interruptor, del rendezvous y del reescaneo", async () => {
  const { ctx } = page("en");
  const asked = [];
  ctx.confirm = (m) => { asked.push(m); return false; };
  await vm.runInContext("asbAction('stop')", ctx);
  await vm.runInContext("asbAction('restart')", ctx);
  await vm.runInContext("rvAction('disable', 'x', 'rendezvous.example.net')", ctx);
  await vm.runInContext("xmrRescan()", ctx);
  assert.equal(asked.length, 4);
  assert.match(asked[0], /^Stop atomic_xmr\?\n\nIt stops offering swaps/);
  assert.match(asked[1], /^Restart atomic_xmr\? A few seconds without service/);
  assert.match(asked[2], /^Disable rendezvous point rendezvous\.example\.net\?/);
  assert.match(asked[3], /^Rescan the atomic_xmr wallet\?/);
  for (const m of asked) assert.doesNotMatch(m, SPANISH);
  assert.equal(vm.runInContext("asbControls({ active: 'active' })", ctx).includes("Restart"), true);
});

test("Estado en inglés: motivos sin precio y fallos de Electrum (el texto del atomic_xmr sigue en inglés)", () => {
  const { ctx } = page("en");
  const why = call(ctx, "priceWhy", "Failed to get latest rate: price is 4000 s old, more than maker.price_ticker_validity_duration_secs = 3600");
  assert.equal(why, "atomic_xmr could not read the panel's price: the price is 67 min old and the maximum accepted age is 60 min (Failed to get latest rate: price is 4000 s old, more than maker.price_ticker_validity_duration_secs = 3600)");
  assert.equal(call(ctx, "electrumWhy", "Name or service not known"), "DNS does not resolve");
  assert.equal(call(ctx, "electrumWhy", "connection refused"), "connection refused");
  assert.equal(call(ctx, "electrumWhy", "something else"), "not responding");
  const card = ctx.offerCard(null, null, { err: "Failed to get latest rate: cannot open coingecko-price.json" }, null);
  assert.match(card, /no price/);
  assert.match(card, /cannot open coingecko-price\.json/);
  assert.deepEqual(leftovers(card), []);
  const el = ctx.offerCard(null, null, { err: "Electrum: connection refused" }, { asb: true });
  assert.match(el, /No quote until Electrum responds\./);
  assert.deepEqual(leftovers(el), []);
  assert.equal(ctx.selftestText(null), "Tor self-test: no data yet (runs every 30 min or with “Test now”).");
  assert.match(ctx.selftestText({ last: { ok: true, port: 9841, total_s: 2.5, connect_s: 1.2, first_byte_s: 0.4, t: now } }),
    /^✓ Tor self-test \(port 9841\): answers in 2\.5 s \(Tor 1\.2 s, first byte 0\.4 s\) · /);
  assert.equal(ctx.nextTxt(0), "pending");
  assert.equal(call(ctx, "ago", 300), "5 min ago");
});

test("Estado en español: los textos de siempre", () => {
  const { html: h, ctx } = page("es");
  for (const s of ["Funciona, pero", "Servicio atomic_xmr", "Tu oferta", "Saldo Bitcoin", "Saldo Monero", "Oferta y saldos", "Servicio Tor",
    "Probar ahora", "Última conexión aceptada por Tor", "Fallos entrantes repetidos", "Ping mediano: 1,25 s.", "registrado en 1 de 1",
    "Comprobar ahora", "Avisos recientes del log", "Ver todos en Logs →", "1 error en el log", "3 avisos en el log", "1 en curso", "Reiniciar",
    "Nodo Monero", "Un servidor falla", "pares conectados ahora", "Copiar Peer ID", "por 1 XMR", "Mínimo", "XMR libre", "Oferta publicada",
    "Se actualiza cada", "Próxima actualización", "1 BTC en XMR", "sin confirmar (saliendo)", "bloqueado 2 XMR", "pendiente en mempool",
    "4/10 conf.", "Precio de 1 BTC", "precio viejo (más de 30 min)", "último intento: HTTP 429", "Cargando gráfico…", "7 días",
    "Mercado (media de los exchanges que registra el atomic_xmr)", "lleva 2 h 0 min", "2 reinicios", "200 MB"])
    assert.ok(h.includes(s) || visible(h).includes(s), `falta «${s}»`);
  assert.match(h, /91\.235 €/);
  assert.match(h, /185,1852 XMR por 1 BTC/);
  assert.equal(ctx.selftestText(null), "Prueba propia por Tor: sin datos todavía (se hace cada 30 min o con «Probar ahora»).");
  assert.equal(call(ctx, "priceWhy", "Failed to get latest rate: in the future"),
    "el atomic_xmr no ha podido leer el precio del panel: la fecha del precio está en el futuro (¿reloj del sistema?) (Failed to get latest rate: in the future)");
  assert.equal(call(ctx, "electrumWhy", "timed out"), "tiempo agotado");
  assert.equal(call(ctx, "ago", 300), "hace 5 min");
  assert.equal(ctx.nextTxt(0), "pendiente");
});
