const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const html = fs.readFileSync(path.join(__dirname, "../panel/index.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1]
  .replace(/\nloadRv\(\);\nload\(\);\nloadDetails\(\);\s*$/, "");

test("the dashboard keeps its snapshot and schedules each poll after the previous one", async () => {
  const timers = new Map(), pending = [], rendered = [];
  const meta = { textContent: "" };
  const ctx = vm.createContext({
    AbortController,
    document: {
      addEventListener() {},
      querySelector: () => meta,
    },
    window: { addEventListener() {} },
    fetch: url => new Promise(resolve => pending.push({ url, resolve })),
    setTimeout: (callback, delay) => {
      const id = Symbol();
      timers.set(id, { callback, delay });
      return id;
    },
    clearTimeout: id => timers.delete(id),
    rendered,
  });
  vm.runInContext(script + "\nrender = snapshot => rendered.push(snapshot);", ctx);
  const next = () => {
    assert.equal(timers.size, 1);
    const [id, timer] = timers.entries().next().value;
    assert.notEqual(timer.delay, 12000);
    timers.delete(id);
    return timer;
  };
  const respond = async (data, request, ok = true) => {
    assert.equal(pending.length, 1);
    const { url, resolve } = pending.shift();
    assert.equal(url, "/api/status");
    assert.deepEqual([...timers.values()].map(t => t.delay), [12000]);
    resolve({ ok, status: ok ? 200 : 503, json: async () => data });
    await request;
  };

  await respond({ refreshing: true }, vm.runInContext("load()", ctx));
  assert.match(meta.textContent, /Actualizando/);
  assert.equal(rendered.length, 0);
  let timer = next();
  assert.equal(timer.delay, 2000);

  const first = { generated_at: "2026-12-02T13:00:00+01:00" };
  await respond(first, timer.callback());
  assert.equal(rendered.length, 1);
  assert.match(meta.textContent, /Datos del/);
  const timestampLabel = meta.textContent;

  timer = next();
  assert.equal(timer.delay, 15000);
  await respond({ ...first, refresh_error: "No se pudo consultar el RPC del atomic_xmr" }, timer.callback());
  assert.equal(rendered.length, 1);
  assert.ok(meta.textContent.startsWith(timestampLabel));
  assert.match(meta.textContent, /últimos datos disponibles/);

  await respond(null, next().callback(), false);
  assert.equal(rendered.length, 1);
  assert.ok(meta.textContent.startsWith(timestampLabel));
  assert.match(meta.textContent, /No se pudo contactar con el panel/);

  const recovered = { generated_at: "2026-12-02T13:01:00+01:00" };
  await respond(recovered, next().callback());
  assert.deepEqual(rendered, [first, recovered]);
  assert.doesNotMatch(meta.textContent, /No se pudo|últimos datos disponibles/);
});

test("the quote card shows the live quote, the wallet balance and how old the log quote is", () => {
  const ctx = vm.createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const ts = new Date(Date.now() - 42 * 60000).toISOString();
  const q = { ask_price: "0.00651234 BTC", unreserved_xmr_balance: "1.5 XMR", max_bitcoin_for_monero: "0.0097 BTC", timestamp: ts };
  ctx.args = [q, { price: 651234, min_quantity: 10000, max_quantity: 977000 }, { v: { balance: 3250000000000 } }];
  const html = vm.runInContext("quoteCard(...args)", ctx);
  assert.match(html, /0\.00651234 BTC/);
  assert.match(html, /en vivo/);
  assert.match(html, /0\.00977 BTC/);
  assert.match(html, /3\.25 XMR/);
  assert.match(html, /hace 42 min/);
  assert.match(html, /pill warn/);
  assert.doesNotMatch(html, /Sin XMR disponible/);

  ctx.args = [{ ...q, timestamp: new Date().toISOString(), unreserved_xmr_balance: "0 XMR" }, null, { err: "x" }];
  const fromLog = vm.runInContext("quoteCard(...args)", ctx);
  assert.match(fromLog, /del log, hace menos de 1 min/);
  assert.match(fromLog, /Sin XMR disponible/);
  assert.doesNotMatch(fromLog, /Saldo wallet|pill warn/);
});

test("a zero XMR balance shows a fixed warning with the deposit address, gone once there is balance", () => {
  const ctx = vm.createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const addr = "4AdUndXHHZ6cfufTMvppY6JwXNouMBzSkbLYfpAV5Usx3skxNgYeYTRj5UzqtReoS44qo9mtmXCqY45DJ852K5Jv2684Rge";
  const snap = (balance, address = { result: { address: addr } }) => ({ rpc: { methods: { monero_balance: { result: { balance, unlocked_balance: balance } }, monero_address: address } } });
  ctx.d = snap(0);
  const html = vm.runInContext("zeroXmrCard(d)", ctx);
  assert.match(html, /Saldo XMR a 0: el atomic_xmr no puede ofrecer swaps hasta que recibas XMR/);
  assert.match(html, new RegExp(`data-copy="${addr}"`));
  ctx.d = snap(1);
  assert.equal(vm.runInContext("zeroXmrCard(d)", ctx), "");
  ctx.d = { rpc: { methods: { monero_balance: { error: "sin respuesta" } } } };
  assert.equal(vm.runInContext("zeroXmrCard(d)", ctx), "");
  ctx.d = snap(0, { error: "x" });
  assert.match(vm.runInContext("zeroXmrCard(d)", ctx), /No se pudo leer la dirección XMR/);
});

test("rendezvous rows: disabled nodes are greyed with their last check, apply state and buttons", () => {
  const ctx = vm.createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const A = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", B = "12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD";
  const wa = `/dns4/discovery.eigenwallet.org/tcp/443/wss/p2p/${A}`, oa = `/onion3/3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd:8888/p2p/${A}`;
  const wb = `/dns4/rendezvous.atomicworld.fun/tcp/443/wss/p2p/${B}`;
  const t = Math.floor(new Date(2026, 11, 8, 14, 5).getTime() / 1000);
  ctx.adm = { nodes: [
    { peer_id: A, name: "discovery.eigenwallet.org", addresses: [wa, oa], disabled: false, check: null },
    { peer_id: B, name: "rendezvous.atomicworld.fun", addresses: [wb], disabled: true, checking: false,
      check: { t, ok: false, results: [{ address: wb, ok: false, detail: "timed out" }], back: null } },
  ] };
  vm.runInContext("RVX = adm", ctx);
  const reg = (disabledField) => ({ result: { registrations: [
    { peer_id: A, address: wa, connection: "Connected", registration: "Registered", ...disabledField(false) },
    { peer_id: A, address: null, connection: "Connected", registration: "Registered", ...disabledField(false) },
    { peer_id: B, address: null, connection: "Disconnected", registration: "WillRegisterAfterDelay", ...disabledField(true) },
  ] } });

  ctx.r = reg(v => ({ disabled: v }));
  const rv = vm.runInContext("rendezvousRows(r)", ctx);
  assert.equal(rv.rows.length, 2);
  assert.equal(rv.active.length, 1);
  assert.equal(rv.ok, 1);
  const [on, off] = rv.rows;
  assert.equal(on.peer, A);
  assert.equal(off.peer, B);
  assert.equal(off.apply, "done");
  ctx.row = off;
  const html = vm.runInContext("rvRow(row)", ctx);
  assert.match(html, /class="rvoff"/);
  assert.match(html, /desactivado/);
  assert.match(html, /última comprobación 14:05: no responde/);
  assert.match(html, /Comprobar ahora/);
  assert.match(html, /aplicado/);
  assert.match(html, /data-rv="enable"/);
  ctx.row = on;
  assert.match(vm.runInContext("rvRow(row)", ctx), /data-rv="disable"[^>]*>Desactivar/);

  // El atomic_xmr todavía no lo ha leído
  ctx.r = reg(v => ({ disabled: false }));
  assert.equal(vm.runInContext("rendezvousRows(r)", ctx).rows[1].apply, "pending");
  // atomic_xmr anterior: no manda «disabled»
  ctx.r = reg(() => ({}));
  const old = vm.runInContext("rendezvousRows(r)", ctx).rows[1];
  assert.equal(old.apply, "old");
  ctx.row = old;
  assert.match(vm.runInContext("rvRow(row)", ctx), /necesita la versión nueva del atomic_xmr/);

  // Vuelve a responder: aviso arriba con «Activar»
  assert.equal(vm.runInContext("rvBackCard()", ctx), "");
  vm.runInContext("RVX.nodes[1].check = { ...RVX.nodes[1].check, ok: true, back: " + (t + 3600) + " }", ctx);
  const back = vm.runInContext("rvBackCard()", ctx);
  assert.match(back, /El rendezvous rendezvous\.atomicworld\.fun vuelve a responder; puedes activarlo/);
  assert.match(back, /data-rv="enable"/);
  assert.match(back, /data-rv="dismiss"/);
});
