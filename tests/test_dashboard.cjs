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

test("the dashboard keeps its snapshot and schedules each poll after the previous one", async () => {
  const timers = new Map(), pending = [], rendered = [];
  const meta = { textContent: "" };
  const ctx = createContext({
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
  assert.deepEqual(rendered, [first, first]);   // mismos datos, repintados como antiguos
  assert.equal(vm.runInContext("STALE", ctx), "No se pudo consultar el RPC del atomic_xmr");
  assert.ok(meta.textContent.startsWith(timestampLabel));
  assert.match(meta.textContent, /últimos datos disponibles/);

  await respond(null, next().callback(), false);
  assert.equal(rendered.length, 3);
  assert.equal(vm.runInContext("STALE", ctx), "No se pudo contactar con el panel");
  assert.ok(meta.textContent.startsWith(timestampLabel));
  assert.match(meta.textContent, /No se pudo contactar con el panel/);

  const recovered = { generated_at: "2026-12-02T13:01:00+01:00" };
  await respond(recovered, next().callback());
  assert.deepEqual(rendered, [first, first, first, recovered]);
  assert.equal(vm.runInContext("STALE", ctx), null);
  assert.doesNotMatch(meta.textContent, /No se pudo|últimos datos disponibles/);
});

test("the offer card shows the live quote and how old the log quote is; the no-XMR notice is left to the main card", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const ts = new Date(Date.now() - 42 * 60000).toISOString();
  const q = { ask_price: "0.00651234 BTC", unreserved_xmr_balance: "1.5 XMR", max_bitcoin_for_monero: "0.0097 BTC", timestamp: ts };
  ctx.args = [q, { price: 651234, min_quantity: 10000, max_quantity: 977000 }, {}];
  const html = vm.runInContext("offerCard(...args)", ctx);
  assert.match(html, /0\.00651234 BTC/);
  assert.match(html, /en vivo/);
  assert.match(html, /0\.00977 BTC/);
  assert.match(html, /1\.5 XMR/);
  assert.match(html, /hace 42 min/);

  ctx.args = [{ ...q, timestamp: new Date().toISOString(), unreserved_xmr_balance: "0 XMR" }, null, {}];
  const fromLog = vm.runInContext("offerCard(...args)", ctx);
  assert.match(fromLog, /del log, hace menos de 1 min/);
  assert.doesNotMatch(fromLog, /Sin XMR disponible|deposites Monero/);
});

test("a zero XMR balance is told once, in a compact main card; the deposit address stays only in the identity card", () => {
  const app = { innerHTML: "", querySelectorAll: () => [] };
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => app, getElementById: () => null }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const addr = "4AdUndXHHZ6cfufTMvppY6JwXNouMBzSkbLYfpAV5Usx3skxNgYeYTRj5UzqtReoS44qo9mtmXCqY45DJ852K5Jv2684Rge";
  const A = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", B = "12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD";
  const wa = `/dns4/discovery.eigenwallet.org/tcp/443/wss/p2p/${A}`, wb = `/dns4/rendezvous.atomicworld.fun/tcp/443/wss/p2p/${B}`;
  ctx.adm = { nodes: [
    { peer_id: A, name: "discovery.eigenwallet.org", addresses: [wa], disabled: false, check: null },
    { peer_id: B, name: "rendezvous.atomicworld.fun", addresses: [wb], disabled: true, checking: false, check: null },
  ], pause: null };
  vm.runInContext("RVX = adm", ctx);
  // Sin XMR: el atomic_xmr pone en pausa el registro; B está desactivado a mano.
  const paused = { result: { registrations: [
    { peer_id: A, address: wa, connection: "Connected", registration: "Registered", disabled: false, paused: true },
    { peer_id: B, address: wb, connection: "Disconnected", registration: "WillRegisterAfterDelay", disabled: true, paused: false },
  ] } };
  const snap = (bal, unl = bal, address = { result: { address: addr } }, extra = {}, registration_status = paused) => ({
    generated_at: new Date().toISOString(),
    service: { active: "active", sub: "running" },
    log: { counts_in_window: { WARN: 189, ERROR: 0 }, recent: [], last_quote: null },
    rpc: { configured: true, methods: {
      monero_balance: { result: { balance: bal, unlocked_balance: unl, ...extra } }, monero_address: address,
      get_current_quote: { result: { price: 651234, min_quantity: 0, max_quantity: 0 } },
      peer_id: { result: { peer_id: "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw" } },
      multiaddresses: { result: { multiaddresses: [] } }, registration_status,
      onion_service_status: { result: { reachable: true, state: "Running" } }, active_connections: { result: { connections: 0 } }, get_swaps: { result: [] },
    } },
  });
  const page = (d) => { ctx.d = d; vm.runInContext("render(d)", ctx); return app.innerHTML; };
  const cards = (html) => html.split(/<section /).slice(1);

  let html = page(snap(0));
  const hero = cards(html).filter(c => /class="hero/.test(c));
  assert.equal(hero.length, 1);
  assert.match(hero[0], /class="hero warn"/);
  assert.match(hero[0], /<h3>Funciona, pero el atomic_xmr tiene el saldo XMR a 0 y no puede ofrecer swaps<\/h3>/);
  assert.match(hero[0], /Envía Monero a la dirección XMR de arriba; se puede usar unos 20 min \(10 confirmaciones\) después\./);
  assert.equal((hero[0].match(/<p[ >]/g) || []).length, 1);   // una sola línea bajo el título
  assert.match(hero[0], /189 avisos en el log/);
  assert.match(hero[0], /class="pswitch" role="switch" aria-checked="true"[^>]*data-asb="stop"/);
  assert.doesNotMatch(hero[0], /tarjetas en amarillo|sigue dando servicio|falta registro|punto de encuentro|Depósito|data-copy/);
  assert.doesNotMatch(html, /falta registro/);
  assert.doesNotMatch(html, /zerobal" role="alert"/);
  // (La tarjeta Rendezvous de Red explica la pausa: es otro tema y no cuenta.)
  assert.equal(cards(html).filter(c => !/data-rv=/.test(c) && /saldo XMR a 0|Saldo XMR a 0|no tiene XMR libre|Sin XMR disponible|deposites Monero/.test(c)).length, 1);
  // La dirección de depósito, una sola vez: en la tarjeta de identidad, encima de la principal.
  assert.equal(html.split(`data-copy="${addr}"`).length - 1, 1);
  assert.ok(html.indexOf(`data-copy="${addr}"`) < html.indexOf('class="hero'));
  assert.match(cards(html).find(c => c.includes(`data-copy="${addr}"`)), /idcard/);
  // Rendezvous en pausa (y uno desactivado a mano): no es un fallo, la tarjeta no va en amarillo.
  assert.match(html, /<a class="tile info" href="\/red">[\s\S]*?Rendezvous[\s\S]*?En pausa[\s\S]*?sin XMR para ofrecer · 1 desactivado/);

  // Un nodo activo y sin pausa que no se registra sí es un fallo, y se dice.
  const failing = { result: { registrations: [
    { peer_id: A, address: wa, connection: "Connected", registration: "WillRegisterAfterDelay", disabled: false, paused: false },
    { peer_id: B, address: wb, connection: "Connected", registration: "Registered", disabled: false, paused: false },
  ] } };
  vm.runInContext("RVX = null", ctx);
  html = page(snap(5e12, 5e12, undefined, {}, failing));
  assert.match(html, /<a class="tile warn" href="\/red">[\s\S]*?Rendezvous[\s\S]*?1 de 2/);
  assert.match(cards(html).find(c => /class="hero/.test(c)), /<h3>Funciona, pero [^<]*; falta registro en algún punto de encuentro<\/h3>/);
  vm.runInContext("RVX = adm", ctx);

  // Saldo bloqueado (tras un swap): el aviso dice hasta cuándo, sin dirección de depósito.
  html = page(snap(5e12, 0, undefined, { blocks_to_unlock: 7 }));
  const h2 = cards(html).find(c => /class="hero/.test(c));
  assert.match(h2, /XMR bloqueado hasta las \d\d:\d\d \/ 7 confirmaciones/);
  assert.doesNotMatch(h2, /Depósito|saldo XMR a 0/);
  assert.equal(cards(html).filter(c => /XMR bloqueado|XMR está bloqueado/.test(c)).length, 1);

  // Con saldo libre no hay aviso; sin dirección se dice dónde mirarla.
  ctx.d = snap(1); assert.equal(vm.runInContext("xmrShort(d)", ctx), null);
  ctx.d = { rpc: { methods: { monero_balance: { error: "sin respuesta" } } } };
  assert.equal(vm.runInContext("zeroXmrCard(d)", ctx), "");
  html = page(snap(0, 0, { error: "sin respuesta del RPC" }));
  assert.match(cards(html).find(c => /idcard/.test(c)), /idv empty">sin respuesta del RPC/);
  assert.doesNotMatch(cards(html).find(c => /class="hero/.test(c)), /sin respuesta del RPC/);

  // Con datos antiguos la tarjeta principal habla de otra cosa: entonces va el aviso suelto.
  ctx.d = snap(0);
  assert.match(vm.runInContext("zeroXmrCard(d)", ctx), /Saldo XMR a 0: el atomic_xmr no puede ofrecer swaps hasta que recibas XMR/);
});

test("the main card has the atomic_xmr switch on while running and, once stopped by hand, says so with it off", () => {
  const app = { innerHTML: "", querySelectorAll: () => [] };
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => app, getElementById: () => null }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const base = (service, methods) => ({ generated_at: new Date().toISOString(), service,
    log: { counts_in_window: { WARN: 0, ERROR: 0 }, recent: [], last_quote: null }, rpc: { configured: true, methods } });
  const hero = (d) => { ctx.d = d; vm.runInContext("render(d)", ctx); return app.innerHTML.split(/<section /).find(c => /class="hero/.test(c)); };

  let h = hero(base({ active: "active", sub: "running" }, { get_current_quote: { result: { price: 651234, max_quantity: 977000 } } }));
  assert.match(h, /<button type="button" class="pswitch" role="switch" aria-checked="true" aria-labelledby="asbname" aria-describedby="asbstate" data-asb="stop"/);
  assert.match(h, /<b id="asbname">atomic_xmr<\/b><small id="asbstate" class="on">En marcha<\/small>/);
  assert.match(h, /<button type="button" class="pbtn" aria-label="Reiniciar atomic_xmr" data-asb="restart"/);   // junto al interruptor
  assert.doesNotMatch(h, /data-asb="start"/);
  // Fuera de la tarjeta, en su propio bloque a la derecha, con el texto debajo de cada control.
  assert.match(app.innerHTML, /<div class="toprow"><section class="hero [a-z]+">[\s\S]*?<\/section><div class="asbbox"><div class="asbctl"><div class="psgrp"><button type="button" class="pswitch"[^]*?<\/button><span class="asblbl"><b id="asbname">/);
  assert.doesNotMatch(h.slice(0, h.indexOf("</section>")), /pswitch|pbtn/);
  assert.match(h, /<\/button><span class="pscap-txt" aria-hidden="true">Reiniciar<\/span><\/div><\/div><\/div><\/div>/);

  const down = { get_swaps: { error: "Connection refused" }, monero_balance: { error: "Connection refused" } };
  h = hero(base({ active: "inactive", sub: "dead", held: Math.floor(Date.now() / 1000) }, down));
  assert.match(h, /atomic_xmr detenido/);
  assert.match(h, /role="switch" aria-checked="false"[^>]*data-asb="start"/);
  assert.match(h, /id="asbstate" class="">Detenido a mano</);
  assert.match(h, /ni vuelve a arrancar solo/);
  assert.doesNotMatch(app.innerHTML, /tile bad/);   // lo que depende del RPC no sale en rojo
  assert.doesNotMatch(h, /data-asb="stop"/);
  assert.doesNotMatch(h, /data-asb="restart"/);
  assert.match(h, /class="pbtn" aria-label="Reiniciar atomic_xmr" disabled/);   // parado: el pulsador, apagado
  assert.match(app.innerHTML, /Detenido a mano/);   // la tarjeta del servicio

  // Parado sin la marca (caído): la tarjeta principal lo da como fallo y ofrece Iniciar.
  h = hero(base({ active: "inactive", sub: "dead" }, down));
  assert.match(h, /El servicio atomic_xmr no está en marcha/);
  assert.match(h, /role="switch" aria-checked="false"[^>]*data-asb="start"/);
  assert.match(h, /id="asbstate" class="">Parado</);
  assert.doesNotMatch(h, /data-asb="restart"/);   // parado: el pulsador no reinicia

  // Pendiente: tapa a medias, sin acción y con aria-busy; el pulsador también queda quieto.
  vm.runInContext('ASBPEND = { act: "stop", t0: 0 }', ctx);
  h = hero(base({ active: "active", sub: "running" }, { get_current_quote: { result: { price: 651234, max_quantity: 977000 } } }));
  assert.match(h, /class="pswitch pending" role="switch" aria-checked="true"[^>]* aria-disabled="true" aria-busy="true"/);
  assert.doesNotMatch(h, /data-asb=/);
  assert.match(h, /class="busy">Deteniendo…</);
  vm.runInContext('ASBPEND = { act: "restart", t0: 0 }', ctx);
  h = hero(base({ active: "inactive", sub: "dead" }, down));   // reiniciando: un momento parado sigue «encendido»
  assert.match(h, /class="pswitch" role="switch" aria-checked="true"/);
  assert.match(h, /class="pbtn busy" aria-label="Reiniciar atomic_xmr" aria-disabled="true" aria-busy="true"/);
  assert.match(h, />Reiniciando…</);
  vm.runInContext("ASBPEND = null", ctx);
});

test("Reiniciar asks first, posts /api/restart with X-Panel and shows the result inline", async () => {
  const app = { innerHTML: "", querySelectorAll: () => [] };
  const calls = [], confirms = [], alerts = [];
  let answer = false, reply;
  const ctx = createContext({
    document: { addEventListener() {}, querySelector: () => app, getElementById: () => null }, window: { addEventListener() {} },
    confirm: (m) => { confirms.push(m); return answer; }, alert: (m) => alerts.push(m),
    setTimeout: () => 0, clearTimeout() {},
    fetch: async (url, opts) => { calls.push({ url, opts }); return url === "/api/status" ? { ok: false, status: 503, json: async () => ({}) } : reply; },
  });
  vm.runInContext(script, ctx);   // sin LASTD, rerender no pinta nada

  await vm.runInContext('asbAction("restart")', ctx);   // cancelado: no se envía nada
  assert.equal(calls.length, 0);
  assert.match(confirms[0], /¿Reiniciar el atomic_xmr\? Unos segundos sin servicio\. No se reinicia si hay swaps en curso\./);

  answer = true;
  reply = { ok: true, status: 200, json: async () => ({ ok: true, message: "atomic_xmr parado; systemd lo vuelve a arrancar en unos 10 segundos." }) };
  await vm.runInContext('asbAction("restart")', ctx);
  assert.equal(calls[0].url, "/api/restart");
  assert.equal(calls[0].opts.method, "POST");
  assert.equal(calls[0].opts.headers["X-Panel"], "1");
  assert.match(vm.runInContext("ASBMSG", ctx), /lo vuelve a arrancar/);
  assert.equal(vm.runInContext("ASBPEND && ASBPEND.act", ctx), "restart");   // pendiente hasta que /api/status lo confirme
  calls.length = 0;
  await vm.runInContext('asbAction("restart")', ctx);   // mientras, no se manda otra
  assert.equal(calls.length, 0);
  vm.runInContext("ASBPEND = null", ctx);

  calls.length = 0;
  reply = { ok: false, status: 400, json: async () => ({ error: "Hay 1 swap(s) que podrían estar en curso. No se cambia nada." }) };
  await vm.runInContext('asbAction("restart")', ctx);
  assert.deepEqual(calls.map(c => c.url), ["/api/restart"]);
  assert.match(vm.runInContext("ASBMSG", ctx), /No se reinició: Hay 1 swap/);
  assert.equal(alerts.length, 0);   // el rechazo sale en la tarjeta, sin ventana
  assert.equal(vm.runInContext("ASBPEND", ctx), null);   // y el pulsador vuelve a su sitio
});

test("the switch stays pending until /api/status confirms, and snaps back when refused or cancelled", async () => {
  const app = { innerHTML: "", querySelectorAll: () => [] };
  const calls = [], timers = [];
  let answers = [], reply, svc = { active: "active", sub: "running" };
  const ctx = createContext({
    AbortController,
    document: { addEventListener() {}, querySelector: () => app, getElementById: () => null }, window: { addEventListener() {} },
    confirm: () => answers.shift(), alert() {},
    setTimeout: (cb, ms) => { if (ms === 1500) timers.push(cb); return 0; }, clearTimeout() {},
    fetch: async (url, opts) => { calls.push(url); return url === "/api/status"
      ? { ok: true, status: 200, json: async () => ({ generated_at: new Date().toISOString(), service: svc }) } : reply; },
  });
  vm.runInContext(script + "\nrender = () => {};", ctx);   // aquí solo cuenta el estado, no el HTML
  const tick = async () => { const cb = timers.shift(); assert.ok(cb, "espera un sondeo"); cb(); for (let i = 0; i < 10; i++) await null; };

  // Swaps en curso: el servidor pide confirmar; si se cancela, vuelve a «encendido» sin parar nada.
  answers = [true, false];
  reply = { ok: true, status: 200, json: async () => ({ ok: false, need_force: true, message: "Hay 1 swap(s) en curso." }) };
  await vm.runInContext('asbAction("stop")', ctx);
  assert.deepEqual(calls, ["/api/asb/stop"]);
  assert.equal(vm.runInContext("ASBPEND", ctx), null);
  assert.equal(vm.runInContext("ASBFROM.k", ctx), "mid");

  // Aceptado: sigue pendiente mientras /api/status diga que está en marcha y se asienta cuando ya no.
  calls.length = 0; answers = [true];
  reply = { ok: true, status: 200, json: async () => ({ ok: true, message: "atomic_xmr detenido." }) };
  await vm.runInContext('asbAction("stop")', ctx);
  assert.equal(vm.runInContext("ASBPEND.act", ctx), "stop");
  await tick();
  assert.equal(vm.runInContext("ASBPEND.act", ctx), "stop");
  svc = { active: "inactive", sub: "dead", held: 1 };
  await tick();
  assert.equal(vm.runInContext("ASBPEND", ctx), null);
  assert.equal(vm.runInContext("LASTD.service.active", ctx), "inactive");

  // Error del servidor al iniciar: vuelve a «apagado».
  calls.length = 0;
  reply = { ok: false, status: 400, json: async () => ({ error: "systemctl falló" }) };
  await vm.runInContext('asbAction("start")', ctx);
  assert.deepEqual(calls, ["/api/asb/start"]);
  assert.equal(vm.runInContext("ASBPEND", ctx), null);
});

test("rendezvous rows: disabled nodes are greyed with their last check, apply state and buttons", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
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
  const onHtml = vm.runInContext("rvRow(row)", ctx);
  assert.match(onHtml, /data-rv="disable"[^>]*>Desactivar/);
  // El atomic_xmr solo da la dirección web (la última usada): la .onion de config.toml también sale
  assert.deepEqual([...on.vias], ["WSS", "Tor"]);
  assert.deepEqual(JSON.parse(JSON.stringify(on.points.map(p => [p.address, p.via, p.cur]))), [[wa, "WSS", true], [oa, "Tor", false]]);
  assert.match(onHtml, /3xl2zfur4t…srl6qd\.onion <span class="tag">Tor<\/span>/);
  assert.match(onHtml, /discovery\.eigenwallet\.org <span class="tag">WSS<\/span> conectado por aquí/);
  assert.doesNotMatch(onHtml, /Tor<\/span> conectado por aquí/);
  assert.match(on.title, /onion3/);

  // Nodo solo .onion (sin dirección web) y sin entradas del atomic_xmr: sale igual, con su .onion
  const C = "12D3KooWA6cnqJpVnreBVnoro8midDL9Lpzmg8oJPoAGi7YYaamE";
  const oc = `/onion3/av2jauifny7dgpvzhsnhra3cwivf6ofaefxvwhhuh5y7hsolabehhaad:8888/p2p/${C}`;
  vm.runInContext(`RVX.nodes.push({ peer_id: "${C}", name: "av2jauifny…ehhaad.onion", addresses: ["${oc}"], disabled: false, check: null })`, ctx);
  ctx.r = reg(v => ({ disabled: v }));
  const onion = vm.runInContext("rendezvousRows(r)", ctx).rows.find(x => x.peer === C);
  assert.deepEqual([...onion.vias], ["Tor"]);
  assert.equal(onion.name, "av2jauifny…ehhaad.onion");
  assert.equal(onion.st[0], "sin conexión");
  // Sin conexión, con lo que dice el atomic_xmr del marcado (v1.0.93+)
  const dialing = (peer, extra) => {
    ctx.r = { result: { registrations: [{ peer_id: peer, address: null, connection: "Disconnected", registration: "RegisterOnceConnected", disabled: false, paused: false, ...extra }] } };
    ctx.row = vm.runInContext("rendezvousRows(r)", ctx).rows.find(x => x.peer === peer);
    return [ctx.row.st[0], vm.runInContext("rvRow(row)", ctx)];
  };
  assert.equal(dialing(C, { dialing: false, failed_dials: 0 })[0], "sin conexión");
  assert.equal(dialing(C, { dialing: true, failed_dials: 0 })[0], "conectando por Tor…");
  assert.equal(dialing(A, { dialing: true, failed_dials: 0 })[0], "conectando…");
  const [again, againHtml] = dialing(C, { dialing: true, failed_dials: 2, last_dial_error: "No answer in 90 s" });
  assert.equal(again, "reintentando por Tor… (intento 3)");
  assert.match(againHtml, /Último error: no contestó en 90 s</);
  assert.match(dialing(A, { failed_dials: 1, last_dial_error: "No answer in 10 s; No answer in 90 s" })[1],
    /reintentando… \(intento 2\).*Último error: no contestó en 10 s; no contestó en 90 s</s);
  assert.equal(dialing(C, { dialing: true, failed_dials: 2, paused: true })[0], "En pausa: sin XMR para ofrecer");
  vm.runInContext("RVX.nodes.pop()", ctx);

  // «Sólo rendezvous .onion»: B (solo web) se ignora; A (web y .onion) sigue, por la .onion
  vm.runInContext("RVX.only_onion = true; RVX.nodes[1].disabled = false; RVX.nodes[1].ignored = true", ctx);
  const ign = (peer, extra) => { dialing(peer, extra); return ctx.row; };
  let b = ign(B, { ignored: true });
  assert.deepEqual([b.st[0], b.st[1], b.ign, b.apply], ["ignorado: sólo onion", "none", true, "done"]);
  let h = vm.runInContext("rvRow(row)", ctx);
  assert.match(h, /class="rvoff"/);
  assert.doesNotMatch(h, /data-rv=|última comprobación|class="bad"/);
  assert.ok(!vm.runInContext("rendezvousRows(r)", ctx).active.some(x => x.peer === B));   // no cuenta como fallo
  assert.equal(ign(B, { ignored: false }).apply, "pending");
  assert.equal(ign(B, {}).apply, "old");
  const a = ign(A, { ignored: false, dialing: true });
  assert.deepEqual([a.st[0], a.ign], ["conectando por Tor…", false]);
  h = vm.runInContext("rvRow(row)", ctx);
  assert.match(h, /class="rvign"[^>]*>discovery\.eigenwallet\.org <span class="tag">WSS<\/span> · ignorado: sólo onion/);
  // Al desmarcar vuelve; mientras el atomic_xmr lo ignora todavía, sigue saliendo como ignorado
  vm.runInContext("RVX.only_onion = false; RVX.nodes[1].ignored = false", ctx);
  assert.equal(ign(B, { ignored: false }).ign, false);
  vm.runInContext("RVX.nodes[1].disabled = true", ctx);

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

test("rendezvous rows: auto-pause without XMR shows «En pausa» instead of «registrado»", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const A = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", B = "12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD";
  const wa = `/dns4/discovery.eigenwallet.org/tcp/443/wss/p2p/${A}`, wb = `/dns4/rendezvous.atomicworld.fun/tcp/443/wss/p2p/${B}`;
  ctx.adm = { nodes: [
    { peer_id: A, name: "discovery.eigenwallet.org", addresses: [wa], disabled: false, check: null },
    { peer_id: B, name: "rendezvous.atomicworld.fun", addresses: [wb], disabled: true, checking: false, check: null },
  ], pause: null };
  vm.runInContext("RVX = adm", ctx);
  // Registered todavía (en vuelo) pero el atomic_xmr ya dice que está en pausa: no cuenta como registrado
  ctx.r = { result: { registrations: [
    { peer_id: A, address: wa, connection: "Connected", registration: "Registered", disabled: false, paused: true },
    { peer_id: B, address: wb, connection: "Disconnected", registration: "WillRegisterAfterDelay", disabled: true, paused: false },
  ] } };
  const rv = vm.runInContext("rendezvousRows(r)", ctx);
  assert.equal(rv.paused, true);
  assert.equal(rv.ok, 0);
  const [on, off] = rv.rows;
  assert.equal(on.paused, true);
  assert.equal(on.reg, false);
  assert.deepEqual([...on.st], ["En pausa: sin XMR para ofrecer", "warn"]);
  assert.equal(off.paused, false);
  assert.equal(off.st[0], "desactivado");   // el desactivado a mano sigue desactivado
  ctx.row = on;
  const html = vm.runInContext("rvRow(row)", ctx);
  assert.match(html, /En pausa: sin XMR para ofrecer/);
  assert.match(html, /se vuelve a registrar solo cuando haya XMR/);
  assert.doesNotMatch(html, /registrado/);
  assert.match(html, /data-rv="disable"[^>]*>Desactivar/);   // los botones siguen
  ctx.row = off;
  assert.match(vm.runInContext("rvRow(row)", ctx), /data-rv="enable"[^>]*>Activar/);

  // Sin el campo (atomic_xmr anterior): vale rendezvous-pausa.json si es reciente
  ctx.r = { result: { registrations: [
    { peer_id: A, address: wa, connection: "Disconnected", registration: "WillRegisterAfterDelay", disabled: false },
  ] } };
  vm.runInContext("RVX.pause = { paused: true, fresh: true }", ctx);
  assert.equal(vm.runInContext("rendezvousRows(r)", ctx).rows[0].paused, true);
  vm.runInContext("RVX.pause = { paused: true, fresh: false }", ctx);
  const stale = vm.runInContext("rendezvousRows(r)", ctx).rows[0];
  assert.equal(stale.paused, false);
  assert.equal(stale.st[0], "sin conexión");

  // Con XMR otra vez
  ctx.r = { result: { registrations: [
    { peer_id: A, address: wa, connection: "Connected", registration: "Registered", disabled: false, paused: false },
  ] } };
  vm.runInContext("RVX.pause = { paused: false, fresh: true }", ctx);
  const back = vm.runInContext("rendezvousRows(r)", ctx);
  assert.equal(back.paused, false);
  assert.equal(back.rows[0].st[0], "registrado");
});

test("the balance cards list the price of each enabled source, mark the one in use and dim old or missing ones", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const when = (age, stale = false) => ({ at: 1, age, stale, stale_after: 2400 });
  ctx.cards = {
    ref: { eur: 43510.7, source: "coingecko", label: "CoinGecko" }, chosen: "kraken",
    xmr: [
      { id: "coingecko", label: "CoinGecko", btc: "0.00733600", eur: 319.21, eur_direct: true, chosen: false, error: null, ...when(300) },
      { id: "kraken", label: "Kraken", btc: "0.00735300", eur: 319.51, eur_direct: true, chosen: true, error: null, ...when(60) },
      { id: "wagyu", label: "Wagyu", btc: "0.00724000", eur: 315.02, eur_direct: false, chosen: false, error: null, note: "cotización de swap", ...when(5400, true) },
      { id: "changenow", label: "ChangeNOW", btc: null, eur: null, eur_direct: false, chosen: false, error: "ChangeNOW respondió 500", at: null, age: null, stale: false, stale_after: 1800 },
    ],
    btc: [
      { id: "coingecko", label: "CoinGecko", eur: 43510.7, error: null, ...when(300) },
      { id: "kraken", label: "Kraken", eur: 43500, error: null, ...when(60) },
    ],
  };
  vm.runInContext("CARDS = cards; EUR = { btc: 43510.7, xmr: 319.21 }", ctx);
  const items = (html) => html.split("1 BTC en XMR")[0].split("<li").slice(1);   // sin la lista en XMR de «Saldo Bitcoin»

  const xmr = vm.runInContext("xmrCard({ result: { balance: 2e12, unlocked_balance: 2e12 } })", ctx);
  assert.match(xmr, /Precio de 1 XMR/);
  const rows = items(xmr);
  assert.equal(rows.length, 4);   // una por fuente activada, en su orden
  assert.match(rows[0], /CoinGecko<\/span><span class="v"[^>]*><span>319,21 €<\/span><span class="b">· 0,0073360 BTC/);
  assert.match(rows[1], /^ class="on">/);   // la que usa el atomic_xmr
  assert.match(rows[1], /es el precio que usa ahora el atomic_xmr/);
  assert.doesNotMatch(rows[0] + rows[2] + rows[3], /class="on"/);
  assert.match(rows[2], /^ class="old">/);  // vieja: atenuada y con la edad en el título
  assert.match(rows[2], /title="Wagyu: hace 90 min · precio viejo \(más de 40 min\) · cotización de swap · € calculado con el BTC\/EUR de CoinGecko"/);
  assert.match(rows[2], /≈ 315,02 €/);      // € calculado, no de la fuente
  assert.doesNotMatch(rows[0] + rows[1], /≈/);
  assert.match(rows[3], /<span class="nd">sin datos<\/span>/);
  assert.match(rows[3], /último intento: ChangeNOW respondió 500/);
  assert.ok(xmr.indexOf("Precio de 1 XMR") < xmr.indexOf('class="grow"'));   // en el hueco, antes del pie

  const btc = vm.runInContext("btcCard(null, { result: { balance: 12345678 } })", ctx);
  const brows = items(btc);
  assert.match(btc, /Precio de 1 BTC/);
  assert.equal(brows.length, 2);
  assert.match(brows[0], /CoinGecko<\/span><span class="v"[^>]*><span>43\.511 €<\/span>/);
  assert.match(brows[0], /referencia para los € calculados/);
  assert.match(brows[1], /Kraken[\s\S]*43\.500 €/);
  assert.doesNotMatch(btc.split("1 BTC en XMR")[0], /class="on"/);
  const redeem = vm.runInContext("btcCard({ address: 'bc1qxyz0000000000', confirmed: 5000000 }, null)", ctx);
  assert.equal(items(redeem).length, 2);

  // Una sola fuente de BTC/EUR: una fila; sin datos de precios: nada (la tarjeta queda como antes)
  vm.runInContext("CARDS = { ...cards, btc: cards.btc.slice(0, 1) }", ctx);
  const one = vm.runInContext("btcCard(null, { result: { balance: 1 } })", ctx);
  assert.equal(items(one).length, 1);
  assert.doesNotMatch(one, /referencia/);
  vm.runInContext("CARDS = null", ctx);
  assert.doesNotMatch(vm.runInContext("xmrCard({ result: { balance: 2e12, unlocked_balance: 2e12 } })", ctx), /srcp/);
  vm.runInContext("CARDS = { ...cards, xmr: [], btc: [] }", ctx);
  assert.doesNotMatch(vm.runInContext("btcCard(null, { result: { balance: 1 } })", ctx), /srcp/);
});

test("Tu oferta: when the price was published, how often its source is asked and a live countdown to the next ask", () => {
  const nodes = [];
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}), querySelectorAll: (sel) => nodes.filter(n => sel === "[data-next]" ? n.dataset.next != null : n.dataset.ago != null) },
                                 window: { addEventListener() {} }, Date, AbortController, setTimeout: () => 0, clearTimeout() {} });
  vm.runInContext(script, ctx);
  const now = Math.floor(Date.now() / 1000);
  ctx.cards = { xmr: [], btc: [], now, offer: { source: "kraken", label: "Kraken", sats: 588400, observed_at: now - 185, age: 185,
    published_at: now - 180, fetched_at: now - 185, every: 300, next_at: now + 130, next_in: 130, validity: 3600 } };
  vm.runInContext("CARDS = cards; SKEW = 0", ctx);
  const q = { ask_price: "0.006 BTC", unreserved_xmr_balance: "1 XMR", max_bitcoin_for_monero: "0.01 BTC", timestamp: new Date().toISOString() };
  ctx.args = [q, { price: 600168, min_quantity: 10000, max_quantity: 977000 }, {}];
  const html = vm.runInContext("offerCard(...args)", ctx);
  const tail = html.slice(html.indexOf('class="grow"'));   // abajo del todo, antes del pie
  assert.match(tail, /Oferta publicada<\/span><span class="v" title="Fecha del precio de Kraken que lee el atomic_xmr en coingecko-price.json \(observed_at\)[^"]*Escrito en el archivo: [^"]*Última consulta a Kraken: [^"]*">\d\d\/\d\d\/\d{4}, \d\d:\d\d:\d\d · <span data-ago="\d+">hace 3 min<\/span><\/span>/);
  assert.match(tail, /Se actualiza cada<\/span><span class="v"[^>]*>5 min · Kraken</);
  assert.match(tail, /Próxima actualización<\/span><span class="v" data-next="\d+"[^>]*>en 2 min 10 s</);
  assert.ok(tail.indexOf("otimes") < tail.indexOf('class="foot"'));

  // La cuenta atrás corre sola, sin repintar; pasada la hora: «pendiente» (y se vuelven a pedir los precios)
  const next = { dataset: { next: String(now + 130) }, textContent: "" }, ago = { dataset: { ago: String(now - 185) }, textContent: "" };
  nodes.push(next, ago);
  vm.runInContext("tickTimes()", ctx);
  assert.match(next.textContent, /^en 2 min (9|10) s$/);
  assert.equal(ago.textContent, "hace 3 min");
  let asked = 0;
  ctx.fetchStub = () => { asked++; return new Promise(() => {}); };
  vm.runInContext("fetch = fetchStub; SKEW = 140000; cardsAt = 0; tickTimes()", ctx);
  assert.equal(next.textContent, "pendiente");
  assert.equal(asked, 1);
  vm.runInContext("tickTimes()", ctx);
  assert.equal(asked, 1);   // no más de una vez cada 15 s

  // Precio caducado (más viejo que la validez del atomic_xmr) y otros intervalos
  vm.runInContext("SKEW = 0; CARDS = { ...cards, offer: { ...cards.offer, observed_at: cards.now - 4000, every: 90, next_at: null } }", ctx);
  const old = vm.runInContext("offerCard(...args)", ctx);
  assert.match(old, /class="v bad"[^>]*>[^<]*<span data-ago="\d+">hace 66 min<\/span> · caducado/);
  assert.match(old, />1 min 30 s · Kraken</);
  assert.match(old, /data-next="0"[^>]*>pendiente</);
  assert.equal(vm.runInContext("[fmtEvery(3600), fmtEvery(5400), fmtEvery(45), fmtEvery(1200)].join('|')", ctx), "1 h|1 h 30 min|45 s|20 min");
  // Sin datos de precios, o sin precio: la tarjeta queda como antes; también la de «sin precio» los lleva
  vm.runInContext("CARDS = null", ctx);
  assert.doesNotMatch(vm.runInContext("offerCard(...args)", ctx), /otimes/);
  vm.runInContext("CARDS = cards", ctx);
  ctx.args = [null, null, { err: "No valid price snapshot available" }];
  assert.match(vm.runInContext("offerCard(...args)", ctx), /sin precio[\s\S]*Oferta publicada/);
});

test("Saldo Bitcoin: 1 BTC in XMR per enabled source, the one in use marked, and the offer with the spread", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const when = (age, stale = false) => ({ at: 1, age, stale, stale_after: 2400 });
  ctx.cards = { ref: null, chosen: "kraken", ask_spread: "0.02", btc: [], xmr: [
    { id: "coingecko", label: "CoinGecko", btc: "0.00320000", eur: null, chosen: false, error: null, ...when(300) },
    { id: "kraken", label: "Kraken", btc: "0.00320100", eur: null, chosen: true, error: null, ...when(60) },
    { id: "wagyu", label: "Wagyu", btc: "0.00310000", eur: null, chosen: false, error: null, note: "cotización de swap", ...when(5400, true) },
    { id: "changenow", label: "ChangeNOW", btc: null, eur: null, chosen: false, error: "ChangeNOW respondió 500", at: null, age: null, stale: false, stale_after: 1800 },
  ] };
  vm.runInContext("CARDS = cards; EUR = {}", ctx);
  const btc = vm.runInContext("btcCard(null, { result: { balance: 12345678 } })", ctx);
  const block = btc.slice(btc.indexOf("1 BTC en XMR"));
  const rows = block.split("<li").slice(1);
  assert.equal(rows.length, 4);
  assert.match(rows[0], /CoinGecko<\/span><span class="v"[^>]*><span>312,50 XMR<\/span>/);    // 1 / 0,0032
  assert.match(rows[1], /^ class="on">/);
  assert.match(rows[1], /Kraken<\/span><span class="v"[^>]*><span>312,40 XMR</);
  assert.match(rows[1], /es el precio que usa ahora el atomic_xmr · 1 XMR = 0,0032010 BTC/);
  assert.match(rows[2], /^ class="old">/);
  assert.match(rows[3], /sin datos/);
  // Sin cotización en vivo: con maker.ask_spread, como swap-feed (320100 + 6402 = 326502 sats)
  assert.match(block, /Tu oferta \(comisión \+2,00 %\)<\/span><span class="v">1 BTC = 306,28 XMR</);
  // Con cotización en vivo: la del atomic_xmr
  const live = vm.runInContext("btcCard({ address: 'bc1qxyz0000000000', confirmed: 5000000 }, null, { price: 326502, min_quantity: 1, max_quantity: 2 })", ctx);
  assert.match(live, /Tu oferta \(\+2,00 %\), en vivo<\/span><span class="v">1 BTC = 306,28 XMR</);
  assert.ok(live.indexOf("Precio de 1 BTC") === -1 || live.indexOf("Precio de 1 BTC") < live.indexOf("1 BTC en XMR"));
  // Sin comisión conocida ni cotización: solo la lista; sin precios: nada
  vm.runInContext("CARDS = { ...cards, ask_spread: null }", ctx);
  assert.doesNotMatch(vm.runInContext("btcCard(null, { result: { balance: 1 } })", ctx), /Tu oferta/);
  vm.runInContext("CARDS = { ...cards, xmr: [] }", ctx);
  assert.doesNotMatch(vm.runInContext("btcCard(null, { result: { balance: 1 } })", ctx), /1 BTC en XMR/);
});

// Lo que de verdad contesta el atomic_xmr (solo «balance») más el desglose de la copia del panel (d.xmr_detail).
const FIX = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/xmr_transfers_dos_bloqueadas.json"), "utf8"));
const detail = (over = {}) => {
  const now = Math.floor(Date.now() / 1000);
  return { copy_balance: 4.6e12, unlocked: 1e12, locked: 3.1e12, pool: 5e11, asb_missing: 0, synced: now, age: 0,
    incoming: [{ txid: "bb02", amount: 1.5e12, conf: 7, blocks_left: 3, unlock_at: now + 360 },
               { txid: "cc03", amount: 1.6e12, conf: 3, blocks_left: 7, unlock_at: now + 840 }],
    next_unlock_blocks: 3, last_unlock_blocks: 7, next_unlock_at: now + 360, last_unlock_at: now + 840, ...over };
};

test("Saldo Monero: two locked deposits and one in the mempool are all counted and listed", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}), getElementById: () => null }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  ctx.bal = { result: { balance: FIX.balance.balance } };
  ctx.det = detail();
  const card = vm.runInContext("xmrCard(bal, det)", ctx);
  assert.match(card, /class="big">4\.6 XMR</);
  assert.match(card, /desbloqueado 1 XMR/);
  assert.match(card, /bloqueado 3\.1 XMR · desbloqueo ~\d\d:\d\d \/ faltan 7 conf\./);
  assert.match(card, /\+1\.5 XMR · 7\/10 conf\. · desbloqueo ~\d\d:\d\d/);
  assert.match(card, /\+1\.6 XMR · 3\/10 conf\. · desbloqueo ~\d\d:\d\d/);
  assert.match(card, /\+0\.5 XMR · pendiente en mempool \(0 conf\.\)/);
  assert.doesNotMatch(card, /todo desbloqueado|el resto en unos 20 min/);
  // Sin desglose (copia sin sincronizar) sigue el saldo del atomic_xmr, sin inventar nada.
  assert.match(vm.runInContext("xmrCard(bal, null)", ctx), /class="big">4\.6 XMR<[\s\S]*wallet del atomic_xmr/);
  // El atomic_xmr va por detrás de la copia: se dice cuánto le falta contar.
  ctx.det = detail({ asb_missing: 1.6e12 });
  assert.match(vm.runInContext("xmrCard(bal, det)", ctx), /aún no cuenta 1\.6 XMR que ya ve la copia del panel/);
});

test("hero: with nothing unlocked it says until when (next unlock) or that the XMR is still in the mempool", () => {
  const app = { innerHTML: "", querySelectorAll: () => [] };
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => app, getElementById: () => null }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const snap = (det) => ({ generated_at: new Date().toISOString(), service: { active: "active", sub: "running" },
    log: { counts_in_window: { WARN: 0, ERROR: 0 }, recent: [], last_quote: null }, xmr_detail: det,
    rpc: { configured: true, methods: { monero_balance: { result: { balance: 3.6e12 } }, monero_address: { result: { address: "4ASB" } },
      get_current_quote: { result: { price: 651234, min_quantity: 0, max_quantity: 0 } } } } });
  ctx.d = snap(detail({ unlocked: 0, pool: 5e11, locked: 3.1e12 }));
  const z = vm.runInContext("xmrShort(d)", ctx);
  assert.equal(z.kind, "locked");
  assert.equal(z.blk, 3);
  assert.match(vm.runInContext("xmrShortHtml(xmrShort(d))", ctx), /XMR bloqueado hasta las \d\d:\d\d \/ 3 confirmaciones/);
  vm.runInContext("render(d)", ctx);
  const hero = app.innerHTML.split(/<section /).find(c => /class="hero/.test(c));
  assert.match(hero, /XMR bloqueado hasta las \d\d:\d\d \/ 3 confirmaciones/);
  // Solo en el mempool: aún no hay confirmaciones que contar.
  ctx.d = snap(detail({ unlocked: 0, locked: 0, pool: 3.6e12, incoming: [], next_unlock_blocks: null, last_unlock_blocks: null, next_unlock_at: null, last_unlock_at: null }));
  assert.match(vm.runInContext("xmrShortHtml(xmrShort(d))", ctx), /aún está en el mempool/);
  // Con algo desbloqueado no hay aviso.
  ctx.d = snap(detail());
  assert.equal(vm.runInContext("xmrShort(d)", ctx), null);
});

test("Wallets: the Monero card and the Carteras row show every pending entry", () => {
  const w = fs.readFileSync(path.join(__dirname, "../panel/wallets.html"), "utf8");
  const src = w.match(/<script>([\s\S]*?)<\/script>/)[1];
  const pick = (name) => src.slice(src.indexOf(`function ${name}(`), src.indexOf("\n}\n", src.indexOf(`function ${name}(`)) + 2);
  const head = src.slice(0, src.indexOf("function copyBtn"));
  const ctx = createContext({ document: { querySelector: () => null } });
  vm.runInContext(head + pick("xmrPending"), ctx);
  ctx.det = detail();
  const html = vm.runInContext("xmrPending(det)", ctx);
  assert.match(html, /bloqueado 3\.1 XMR · desbloqueo ~\d\d:\d\d \/ faltan 7 conf\./);
  assert.match(html, /\+1\.5 XMR · 7\/10 conf\./);
  assert.match(html, /\+1\.6 XMR · 3\/10 conf\./);
  assert.match(html, /\+0\.5 XMR · pendiente en mempool/);
  assert.equal(vm.runInContext("xmrPending(null)", ctx), "");
  assert.ok(src.includes('E("all.bloqueado", { cantidad: amt(x, x.locked) })}${x.incoming > 1 ? ` (${E("all.entradas", { n: x.incoming })})` : ""}'));
  assert.ok(src.includes('x.kind === "xmr" ? E("all.en_mempool") : E("sin_confirmar")'));
});

test("Wallets → Movimientos: XMR entries show N/10 conf., 0/10 · mempool or ✓", () => {
  const w = fs.readFileSync(path.join(__dirname, "../panel/wallets.html"), "utf8");
  const src = w.match(/<script>([\s\S]*?)<\/script>/)[1];
  const pick = (name) => src.slice(src.indexOf(`function ${name}(`), src.indexOf("\n}\n", src.indexOf(`function ${name}(`)) + 2);
  const head = src.slice(0, src.indexOf("function copyBtn"));
  const ctx = createContext({ document: { querySelector: () => null } });
  vm.runInContext(head + pick("movConf"), ctx);
  const c = (t) => vm.runInContext(`movConf(${JSON.stringify(t)})`, ctx);
  assert.match(c({ direction: "in", status: "ok", conf: 7, blocks_left: 3, unlock_at: 1800000000 }), /7\/10 conf\.<\/span> <span class="sub">desbloqueo ~\d\d:\d\d/);
  assert.match(c({ direction: "in", status: "ok", conf: 1, blocks_left: 9 }), /1\/10 conf\./);
  assert.match(c({ direction: "in", status: "pool", conf: 0, mempool: true }), /0\/10 · mempool/);
  assert.match(c({ direction: "in", status: "ok", conf: 1000, unlocked: true }), /✓/);
  assert.equal(c({ direction: "out", status: "ok", conf: 3, blocks_left: 7 }), "");
  assert.equal(c({ direction: "in", status: "ok" }), "");
  // En el mempool la etiqueta sustituye a «sin confirmar»; la columna Transacción la añade.
  assert.match(src, /\$\{t\.mempool \? "" : st\[t\.status\] \|\| ""\} \$\{movConf\(t\)\}/);
});

test("a wallet that stays behind the panel's copy shows «no avanza» and the rescan button; a short lag does not", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const now = Math.floor(Date.now() / 1000);
  const base = { copy_balance: 405e12, unlocked: 0, locked: 405e12, incoming: [], age: 0, synced: now, asb_missing: 5e12 };
  ctx.det = { ...base, asb_stuck: null };
  const brief = vm.runInContext("xmrPendingHtml(det)", ctx);
  assert.match(brief, /al día en breve/);
  assert.doesNotMatch(brief, /data-xmrscan/);
  ctx.det = { ...base, asb_stuck: { since: now - 9 * 60, cycles: 4, missing: 5e12 } };
  const stuck = vm.runInContext("xmrPendingHtml(det)", ctx);
  assert.match(stuck, /no avanza/);
  assert.match(stuck, /hace 9 min/);
  assert.match(stuck, /data-xmrscan="1"[^>]*>Reescanear cartera del atomic_xmr/);
  assert.doesNotMatch(stuck, /al día en breve/);
});

test("Electrum failures go to the Electrum tile and the hero; «Tu oferta» only says it does not quote meanwhile", () => {
  const app = { innerHTML: "", querySelectorAll: () => [] };
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => app, getElementById: () => null }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const DNS = '{"code":-32603,"message":"Failed to compute quote: Bitcoin wallet health check failed: Bitcoin wallet failed to reach the Electrum backend: All Electrum nodes failed: tcp://electrum.example:50001: IOError: [Errno -3] Temporary failure in name resolution"}';
  const snap = (quote, { redeem = null, recent = [], bal = { result: { balance: 0 } } } = {}) => ({
    generated_at: new Date().toISOString(), service: { active: "active", sub: "running" },
    log: { counts_in_window: { WARN: 0, ERROR: 0 }, recent, last_quote: { ask_price: "0.006 BTC", max_bitcoin_for_monero: "0.01 BTC", unreserved_xmr_balance: "1 XMR", timestamp: new Date().toISOString() } },
    btc_redeem: redeem,
    rpc: { configured: true, methods: {
      monero_balance: { result: { balance: 3.6e12, unlocked_balance: 3.6e12 } }, monero_address: { result: { address: "4ASB" } },
      bitcoin_balance: bal, get_current_quote: quote, registration_status: { result: { registrations: [] } },
      onion_service_status: { result: { reachable: true, state: "Running" } }, active_connections: { result: { connections: 0 } }, get_swaps: { result: [] } } } });
  const page = (d) => { ctx.d = d; vm.runInContext("render(d)", ctx); return app.innerHTML; };
  const tiles = (d) => { ctx.d = d; return vm.runInContext("health(d)", ctx); };
  const offer = (html) => html.split(/<section /).find(c => /class="card offer/.test(c));
  const hero = (html) => html.split(/<section /).find(c => /class="hero/.test(c));

  // 1. El atomic_xmr no cotiza porque su Electrum no resuelve el DNS
  let d = snap({ error: DNS }, { redeem: { address: "bc1qx", confirmed: 1000, error: "[Errno -3] Temporary failure in name resolution" } });
  let t = tiles(d), el = t.find(x => x.k === "electrum"), q = t.find(x => x.k === "quote");
  assert.equal(el.level, "bad");
  assert.equal(el.value, "Sin conexión");
  assert.equal(el.detail, "DNS no resuelve");
  assert.equal(el.tip, DNS);
  assert.equal(q.by, "electrum");
  assert.equal(q.value, "Sin cotización");
  assert.doesNotMatch(q.detail, /Electrum backend|name resolution|code/);
  let html = page(d);
  assert.match(hero(html), /<h3>Electrum \(BTC\) no responde \(DNS no resuelve\): el atomic_xmr no puede cotizar<\/h3>/);
  assert.doesNotMatch(hero(html), /no tiene precio/);
  assert.match(offer(html), /Sin cotización mientras Electrum no responda\. <a href="\/wallets"/);
  assert.doesNotMatch(offer(html), /Ahora no cotiza|name resolution|Failed to compute|timed out/);
  assert.match(html, /class="tile bad" href="\/wallets"[\s\S]*?Sin conexión<\/span><span class="td" title="[^"]*Temporary failure in name resolution[^"]*">DNS no resuelve</);

  // 2. «timed out» de la llamada del panel al RPC: el atomic_xmr tarda; si además falla Electrum, es Electrum
  html = page(snap({ error: "timed out" }));
  assert.match(offer(html), /Ahora no cotiza: el atomic_xmr tarda en responder/);
  assert.equal(tiles(ctx.d).find(x => x.k === "electrum"), undefined);
  d = snap({ error: "timed out" }, { redeem: { address: "bc1qx", confirmed: 1000, error: "timed out" } });
  html = page(d);
  assert.match(offer(html), /Sin cotización mientras Electrum no responda/);
  el = tiles(d).find(x => x.k === "electrum");
  assert.deepEqual([el.level, el.value, el.detail], ["bad", "Sin conexión", "tiempo agotado"]);
  assert.match(hero(html), /<h3>Electrum \(BTC\) no responde \(tiempo agotado\): el atomic_xmr no puede cotizar<\/h3>/);
  // … o si el log del atomic_xmr trae un fallo de Electrum reciente (uno viejo no cuenta)
  const logEl = (min) => [{ timestamp: new Date(Date.now() - min * 60000).toISOString(), level: "ERROR", message: "Failed to subscribe to header notifications", detail: "Broken pipe (os error 32)" }];
  assert.match(offer(page(snap({ error: "timed out" }, { recent: logEl(2) }))), /Sin cotización mientras Electrum no responda/);
  assert.equal(tiles(ctx.d).find(x => x.k === "electrum").detail, "conexión cortada (Broken pipe)");
  assert.match(offer(page(snap({ error: "timed out" }, { recent: logEl(30) }))), /el atomic_xmr tarda en responder/);
  // Cotizando en vivo, un fallo del log no pone Electrum en rojo
  assert.equal(tiles(snap({ result: { price: 600000, min_quantity: 0, max_quantity: 977000 } }, { recent: logEl(2) })).find(x => x.k === "electrum"), undefined);

  // 3. Las demás causas siguen igual
  html = page(snap({ error: "Failed to get latest rate: price is 4000 s old, more than price_ticker_validity_duration_secs = 3600" }));
  assert.match(offer(html), /Ahora no cotiza: el atomic_xmr no ha podido leer el precio del panel: el precio tiene 67 min/);
  assert.match(hero(html), /El atomic_xmr no tiene precio para cotizar/);
  // La comisión que rechaza un cliente no es Electrum
  assert.equal(vm.runInContext("isElectrumErr('Proposed swap fee rate 900 sat/kvB is outside local limits 1000..=9000 sat/kvB')", ctx), false);
  // Solo la consulta del panel falla (el atomic_xmr cotiza): dato antiguo, en amarillo y legible
  el = tiles(snap({ result: { price: 600000, min_quantity: 0, max_quantity: 977000 } }, { redeem: { address: "bc1qx", confirmed: 1000, error: "[Errno -3] Temporary failure in name resolution" } })).find(x => x.k === "electrum");
  assert.deepEqual([el.level, el.value, el.detail], ["warn", "Dato antiguo", "DNS no resuelve"]);
});

test("Electrum servers that keep failing in the atomic_xmr log are flagged on the Electrum tile with a hint to remove them", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}), getElementById: () => null }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const snap = (servers, redeem = null) => ({
    generated_at: new Date().toISOString(), service: { active: "active", sub: "running" },
    log: { counts_in_window: { WARN: 0, ERROR: 0 }, recent: [], electrum_servers: servers,
           last_quote: { ask_price: "0.006 BTC", max_bitcoin_for_monero: "0.01 BTC", unreserved_xmr_balance: "1 XMR", timestamp: new Date().toISOString() } },
    btc_redeem: redeem,
    rpc: { configured: true, methods: {
      monero_balance: { result: { balance: 3.6e12, unlocked_balance: 3.6e12 } }, monero_address: { result: { address: "4ASB" } },
      bitcoin_balance: { result: { balance: 0 } }, get_current_quote: { result: { price: 600000, min_quantity: 0, max_quantity: 977000 } },
      registration_status: { result: { registrations: [] } }, onion_service_status: { result: { reachable: true, state: "Running" } },
      active_connections: { result: { connections: 0 } }, get_swaps: { result: [] } } } });
  const tiles = (d) => { ctx.d = d; return vm.runInContext("health(d)", ctx); };
  // Sin fallos: nada cambia (sin dirección de cobro, no hay tarjeta Electrum)
  assert.equal(tiles(snap([])).find(x => x.k === "electrum"), undefined);
  // Un servidor con el certificado no reconocido: tarjeta en amarillo que dice cuál quitar
  const bad = [{ url: "ssl://fulcrum.example:50002", failures: 7, last: Date.now() / 1000, why: "su certificado TLS no es de confianza" }];
  let el = tiles(snap(bad)).find(x => x.k === "electrum");
  assert.equal(el.level, "warn");
  assert.equal(el.value, "Un servidor falla");
  assert.equal(el.detail, "quita de electrum_rpc_urls: fulcrum.example:50002");
  assert.match(el.tip, /fulcrum\.example:50002 \(su certificado TLS no es de confianza, 7 fallos en 30 min\)/);
  // Con la dirección de cobro al día, la tarjeta existente pasa a amarillo con la misma pista
  el = tiles(snap(bad, { address: "bc1qx", confirmed: 1000 })).find(x => x.k === "electrum");
  assert.deepEqual([el.level, el.value], ["warn", "Un servidor falla"]);
});

test("Tor distinguishes recent inbound failures from historical connections and local quotes", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const now = Math.floor(Date.now() / 1000);
  ctx.on = {v: {state: "Running", reachable: true, incoming: {count: 1, latest: {
    accepted: {t: now - 2700}, failed: {t: now - 30, reason: "tiempo agotado al abrir el circuito Tor"}
  }}}};
  // Un fallo suelto solo se informa (línea gris), sin amarillo
  let info = vm.runInContext("torInfo(on)", ctx);
  assert.deepEqual([info.level, info.label, info.what], ["ok", "En marcha", ""]);
  assert.match(info.text, /45 min/);
  assert.match(info.text, /Último fallo entrante: .*tiempo agotado/);
  assert.match(info.text, /cotización recibida: sin registro/);
  // Fallos repetidos (lo decide el panel): amarillo con el motivo
  ctx.on.v.incoming.fail_alarm = "3 fallos entrantes en 10 min y ninguna conexión aceptada";
  info = vm.runInContext("torInfo(on)", ctx);
  assert.deepEqual([info.level, info.label], ["warn", "Fallos entrantes repetidos"]);
  assert.match(info.what, /fallan una y otra vez/);
  assert.match(info.text, /^Fallos entrantes repetidos: 3 fallos/);
  // Caso real: DegradedReachable por DescriptorUpload con entradas y cotizaciones llegando, un fallo 1 s después
  ctx.on = {v: {state: "DegradedReachable", reachable: true, working: true, problem: "DescriptorUpload(RetryError { CircTimeout ×13 })",
    incoming: {rtt_med: 0.29, fail_alarm: null, latest: {accepted: {t: now - 4}, failed: {t: now - 3, reason: "negociando protocolo · el cliente cerró"},
      quote: {t: now - 6}}}}};
  info = vm.runInContext("torInfo(on)", ctx);
  assert.deepEqual([info.level, info.label], ["ok", "En marcha"]);
  assert.match(info.problem, /DescriptorUpload/);
});

test("Tor: la prueba propia del .onion sale en la tarjeta y dos fallos seguidos la ponen en amarillo", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  const now = Math.floor(Date.now() / 1000);
  const inc = {latest: {accepted: {t: now - 60}}};
  ctx.on = {v: {state: "Running", reachable: true, working: true, incoming: inc,
    selftest: {streak: 0, warn: false, running: false, last: {t: now - 120, ok: true, port: 9939, total_s: 4.2, connect_s: 3.1, first_byte_s: 0.9}}}};
  const line = () => vm.runInContext("selftestHtml(selftestOf(on.v))", ctx);
  let info = vm.runInContext("torInfo(on)", ctx);
  assert.deepEqual([info.level, info.label], ["ok", "En marcha"]);
  // La línea de la prueba y «Probar ahora» van aparte, siempre visibles en la tarjeta (no dentro del texto largo)
  assert.doesNotMatch(info.text, /Prueba propia/);
  assert.match(line(), /✓ Prueba propia por Tor \(puerto 9939\): responde en 4,2 s \(Tor 3,1 s, primer byte 0,9 s\)/);
  assert.match(line(), /<button[^>]*data-selftest="1"[^>]*>\s*Probar ahora<\/button>/);
  ctx.on.v.selftest = {streak: 1, warn: false, running: false, last: {t: now - 5, ok: false, port: 9939, error: "unreachable", reason: "Tor no llega a la .onion"}};
  info = vm.runInContext("torInfo(on)", ctx);
  assert.equal(info.level, "ok");
  assert.match(line(), /✗ Prueba propia por Tor \(puerto 9939\): no responde \(Tor no llega a la .onion\)/);
  ctx.on.v.selftest = {...ctx.on.v.selftest, streak: 2, warn: true};
  info = vm.runInContext("torInfo(on)", ctx);
  assert.deepEqual([info.level, info.label], ["warn", "El .onion no responde a una prueba propia"]);
  assert.match(info.what, /prueba|panel/);
  assert.match(info.text, /^El .onion no responde a una prueba propia: 2 fallos seguidos/);
  assert.match(line(), /2 fallos seguidos\./);
  // Sin Tor del panel: dice por qué y qué hacer, una sola vez (no «motivo (motivo)»)
  ctx.on.v.selftest = {streak: 0, warn: false, running: false, last: {t: now - 5, ok: null, port: 9939, error: "tor_down",
    reason: "el Tor del panel no está disponible", detail: "El Tor del panel no está instalado: actualiza el panel (Configuración → Actualizaciones)."}};
  let l = line();
  assert.match(l, /– Prueba propia por Tor: no se pudo hacer · .*El Tor del panel no está instalado: actualiza el panel/);
  assert.doesNotMatch(l, /no está disponible/);
  ctx.on.v.selftest.last.detail = "el Tor del panel no está disponible";   // estado guardado por v1.0.66
  l = line();
  assert.equal(l.match(/no está disponible/g).length, 1);
  // Sin datos de la prueba (p. ej. RPC con error): la línea y el botón siguen ahí
  assert.match(vm.runInContext("selftestHtml(null)", ctx), /sin datos todavía[\s\S]*Probar ahora/);
  // «Probar ahora»: mientras prueba, lo que devuelve /api/onion-autoprueba manda sobre /api/status
  vm.runInContext("STX = {running: true, streak: 2, warn: true, last: on.v.selftest.last}", ctx);
  assert.match(line(), /probando…[\s\S]*<button[^>]*disabled/);
});

test("Tor con Nym: la tarjeta dice si pasa por Nym y el reinicio pendiente", () => {
  const ctx = createContext({ document: { addEventListener() {}, querySelector: () => ({}) }, window: { addEventListener() {} } });
  vm.runInContext(script, ctx);
  assert.equal(vm.runInContext("torRoute({})", ctx), null);
  ctx.d = { tor_route: { direct: true, text: "Tor sale directo, fuera de Nym." } };
  assert.equal(vm.runInContext("torRoute(d).warn", ctx), false);
  assert.match(vm.runInContext("torRouteHtml(d)", ctx), /class="sub"[^>]*>Tor sale directo/);
  ctx.d = { tor_route: { direct: false, text: "Tor pasa por Nym: nym-vpnd no tiene su túnel dividido en este equipo." } };
  assert.equal(vm.runInContext("torRoute(d).short", ctx), "Tor pasa por Nym");
  assert.match(vm.runInContext("torRouteHtml(d)", ctx), /class="notice"[^>]*>Tor pasa por Nym: nym-vpnd/);
  ctx.d = { tor_route: { direct: true, text: "x", restart: { notice: "Reinicia el atomic_xmr cuando termine el swap" } } };
  assert.equal(vm.runInContext("torRoute(d).short", ctx), "reinicio pendiente tras cambiar Nym");
});
