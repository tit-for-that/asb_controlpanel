const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const html = fs.readFileSync(path.join(__dirname, "../panel/config.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/g).map(s => s.replace(/<\/?script>/g, "")).join("\n");

function load(hash = "") {
  const app = { innerHTML: "" }, meta = { textContent: "" };
  const ctx = vm.createContext({
    location: { hash }, history: { replaceState() {} },
    document: { addEventListener() {}, querySelector: (s) => (s === "#app" ? app : s === "#meta" ? meta : null), getElementById: () => null },
    window: { addEventListener() {}, scrollTo() {}, scrollY: 0 },
    fetch: () => new Promise(() => {}), getComputedStyle: () => ({}),
  });
  vm.runInContext(script, ctx);
  return { ctx, app };
}
const plain = (h) => h.replace(/<[^>]+>/g, "").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");

test("the config.toml highlighter keeps every character, so the coloured layer lines up with the text", () => {
  const { ctx } = load();
  const lines = [
    "# comentario con <html> & \"comillas\"",
    "[maker.refund_policy]",
    "  [[tabla.array]]  # x",
    'daemon_url = "http://user:pa\\"ss@node:18089"  # nodo',
    "ask_spread = 0.02",
    "max_buy_btc=1e-3",
    "enabled = true",
    "listen = ['/ip4/0.0.0.0/tcp/9939', \"/onion3/x\"]",
    'key."con punto".otra = -5_000',
    'roto = "sin cerrar',
    "\ttab = 1",
    "",
  ];
  for (const l of lines) assert.equal(plain(vm.runInContext(`hlLine(${JSON.stringify(l)})`, ctx)), l, l);
  const h = vm.runInContext(`hlLine('ask_spread = 0.02 # margen')`, ctx);
  assert.match(h, /t-key">ask_spread/);
  assert.match(h, /t-num">0\.02/);
  assert.match(h, /t-com"># margen/);
  assert.match(vm.runInContext(`hlLine('[maker]')`, ctx), /t-sec">\[maker\]/);
  assert.match(vm.runInContext(`hlLine('x = "a # no es comentario"')`, ctx), /t-str">&quot;a # no es comentario&quot;</);
});

test("the page has the four tabs and opens the one in the address", () => {
  const data = { file: "/x/config.toml", modified: "hoy", can_edit: true, config: {}, market: {}, editable: {}, config_backups: [
    { name: "config-20261203-020000.toml", size: 2048, date: "2026-12-03 02:00:00" }] };
  const { ctx, app } = load("#backup");
  ctx.DATA_ = data;
  vm.runInContext("render(DATA_)", ctx);
  for (const t of ["Configuración", "Editar configuración", "Editar config.toml", "Backup"]) assert.ok(app.innerHTML.includes(`>${t}</a>`), t);
  assert.match(app.innerHTML, /href="#backup" class="on"/);
  assert.match(app.innerHTML, /id="bkdown"/);
  assert.match(app.innerHTML, /id="bkfile"/);
  assert.match(app.innerHTML, /data-bkuse="config-20261203-020000.toml"/);

  const t2 = load("#toml");
  vm.runInContext("render(" + JSON.stringify(data) + ")", t2.ctx);
  assert.match(t2.app.innerHTML, /href="#toml" class="on"/);
  assert.match(t2.app.innerHTML, /id="rawedit"/);
  const t3 = load("#nada");
  assert.equal(vm.runInContext("tab", t3.ctx), "ver");
});

// ---- listas editables (rendezvous, listen, external_addresses, Electrum)
const RV = [
  "/dns4/discovery.eigenwallet.org/tcp/443/wss/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw",
  "/onion3/3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd:8888/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw",
  "/dns4/rendezvous.atomicworld.fun/tcp/443/wss/p2p/12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD",
];
const EL = ["ssl://electrum.blockstream.info:50002", "tcp://bitcoin.lu.ke:50001"];
const LDATA = {
  file: "/x/config.toml", modified: "hoy", can_edit: true, market: {},
  config: { network: { rendezvous_point: RV, listen: ["/ip4/0.0.0.0/tcp/9939"] }, bitcoin: { electrum_rpc_urls: EL } },
  effective: { network: { rendezvous_point: RV, listen: ["/ip4/0.0.0.0/tcp/9939"], external_addresses: [] }, bitcoin: { electrum_rpc_urls: EL, target_block: 1 } },
  editable: { "network.rendezvous_point": ["maddrs", null, null], "network.listen": ["maddrs", null, null],
    "network.external_addresses": ["maddrs", null, null], "bitcoin.electrum_rpc_urls": ["urls", null, null], "bitcoin.target_block": ["int", 1, 1008] },
};
function editing() {
  const t = load("#editar");
  t.ctx.DATA_ = JSON.parse(JSON.stringify(LDATA));
  vm.runInContext("DATA = DATA_; editing = true; render(DATA)", t.ctx);
  const run = (code) => vm.runInContext(code, t.ctx);
  return { ...t, run, add: (key, v) => { run(`listDraft[${JSON.stringify(key)}] = ${JSON.stringify(v)}`); return run(`listAdd(${JSON.stringify(key)})`); } };
}

test("each list entry is one line: short label, the value (ellipsis) and a trash button; no textarea left", () => {
  const { app } = editing();
  const h = app.innerHTML;
  assert.doesNotMatch(h, /<textarea/);
  assert.doesNotMatch(h, /uno por línea/);
  for (const v of [...RV, ...EL, "/ip4/0.0.0.0/tcp/9939"]) assert.ok(h.includes(`<code class="lval">${v}</code>`), v);
  const rv = h.slice(h.indexOf('data-list="network.rendezvous_point"'), h.indexOf('data-list="network.listen"'));
  assert.equal((rv.match(/<li class="lrow/g) || []).length, 3);
  assert.equal((rv.match(/data-ldel="network.rendezvous_point"/g) || []).length, 3);
  // una sola línea: etiqueta, valor y papelera seguidos, sin segunda línea de detalles
  assert.doesNotMatch(h, /lsub|lmain|<div class="ltit"/);
  assert.match(rv, /<li class="lrow" title="\/dns4\/discovery\.eigenwallet\.org\/tcp\/443\/wss\/p2p\/[^"]*\npuerto 443 · wss · 12D3KooW…PvxL4mw"><span class="ltit">discovery\.eigenwallet\.org<\/span><code class="lval">\/dns4\/discovery[^<]*<\/code><button type="button" class="ldel"/);
  assert.match(rv, /<span class="ltit">onion 3xl2zf…6qd<\/span>/);
  assert.match(rv, /title="\/onion3\/[^"]*\npuerto 8888 · 12D3KooW…PvxL4mw"/);
  assert.match(rv, /rendezvous\.atomicworld\.fun/);
  assert.match(rv, /aria-label="Quitar discovery\.eigenwallet\.org: \/dns4\/discovery\.eigenwallet\.org\/tcp\/443\/wss\/p2p\/12D3KooW[^"]*"/);
  assert.match(rv, /<svg viewBox="0 0 24 24" aria-hidden="true">/);
  assert.match(rv, /data-ladd="network.rendezvous_point"/);
  assert.match(rv, /data-laddbtn="network.rendezvous_point">Añadir</);
  assert.match(rv, /data-reset="network.rendezvous_point" title="[^"]*">↺ por defecto</);
  assert.match(h, /title="\/ip4\/0\.0\.0\.0\/tcp\/9939\npuerto 9939"><span class="ltit">todas las IPv4 \(0\.0\.0\.0\)<\/span>/);
  assert.match(h, /\nssl \(cifrado\) · puerto 50002"><span class="ltit">electrum\.blockstream\.info<\/span>/);
  assert.match(h, /\ntcp \(sin cifrar\) · puerto 50001"><span class="ltit">bitcoin\.lu\.ke<\/span>/);
  // external_addresses no está en el archivo: lista vacía y sin «por defecto»
  const ex = h.slice(h.indexOf('data-list="network.external_addresses"'));
  assert.match(ex.slice(0, 1500), /Lista vacía/);
  assert.doesNotMatch(ex.slice(0, ex.indexOf("</div></div>") + 12), /data-reset/);
  assert.match(h, /tr class="editable"><td class="key"><div class="kname">rendezvous_point<\/div><div class="kdesc" title="[^"]+">[^<]+<\/div><\/td><td class="value">/);
  assert.doesNotMatch(h, /<td class="desc">/);
});

test("adding and removing entries edits the list, marks it changed and saves it as a list", async () => {
  const t = editing();
  const NEW = "/dns4/rv.example.org/tcp/443/wss/p2p/12D3KooWA6cnqJpVnreBVnoro8midDL9Lpzmg8oJPoAGi7YYaamE";
  assert.equal(t.add("network.rendezvous_point", "  " + NEW + "  "), "");
  assert.deepEqual(JSON.parse(t.run("JSON.stringify(changes)")), { "network.rendezvous_point": [...RV, NEW] });
  assert.match(t.app.innerHTML, /<ul class="lrows changed"/);
  assert.match(t.app.innerHTML, /<li class="lrow new" title="[^"]*"><span class="ltit">rv\.example\.org<\/span><code class="lval">[^<]*<\/code><span class="tag newt">nueva<\/span><button/);
  assert.equal(t.run('listDraft["network.rendezvous_point"]'), "");
  t.run('listRemove("network.rendezvous_point", 1)');
  assert.deepEqual(JSON.parse(t.run("JSON.stringify(changes)"))["network.rendezvous_point"], [RV[0], RV[2], NEW]);
  // quitar lo añadido y volver a poner la onion en su sitio no basta: el orden cuenta, sigue habiendo cambio
  t.run('listRemove("network.rendezvous_point", 2)');
  assert.ok(t.run('"network.rendezvous_point" in changes'));
  t.run('listRemove("network.rendezvous_point", 0)'); t.run('listRemove("network.rendezvous_point", 0)');
  assert.deepEqual(JSON.parse(t.run("JSON.stringify(changes)"))["network.rendezvous_point"], []);
  assert.match(t.app.innerHTML, /lrows lempty changed">Lista vacía/);
  // volver a dejar Electrum como estaba quita el cambio
  t.run('listRemove("bitcoin.electrum_rpc_urls", 1)');
  assert.equal(t.add("bitcoin.electrum_rpc_urls", EL[1]), "");
  assert.equal(t.run('"bitcoin.electrum_rpc_urls" in changes'), false);
  // el guardado manda la lista tal cual a /api/config
  let sent = null;
  t.run("post = async (url, body) => { POSTED = [url, JSON.parse(JSON.stringify(body))]; return { backup: 'b', changed: {} }; }; fetch = async () => ({ json: async () => DATA_ })");
  t.ctx.document.querySelector = (s) => (s === "#app" ? t.app : s === "#meta" ? { textContent: "" } : s === "#smsg" ? { textContent: "" } : null);
  await vm.runInContext("onClick({ target: { id: 'save', dataset: {}, closest: () => null } })", t.ctx);
  sent = JSON.parse(t.run("JSON.stringify(POSTED)"));
  assert.equal(sent[0], "/api/config");
  assert.deepEqual(sent[1], { changes: { "network.rendezvous_point": [] } });
});

test("invalid or repeated entries are rejected with a message next to the field", () => {
  const t = editing();
  const bad = (key, v, re) => { const e = t.add(key, v); assert.match(e, re, v); assert.equal(t.run(`${JSON.stringify(key)} in changes`), false, v); };
  const rv = "network.rendezvous_point";
  bad(rv, "", /Escribe/);
  bad(rv, RV[0], /Ya está en la lista/);
  bad(rv, "dns4/x.org/tcp/443/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", /empieza por \//);
  bad(rv, "/dns4/x.org/tcp/443/wss", /p2p\/12D3KooW/);
  bad(rv, "/dns4/x.org/tcp/443/p2p/hola", /Id de nodo no válido/);
  bad(rv, "/dns4/x.org/tcp/99999/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", /Puerto no válido/);
  bad(rv, "/onion3/abc.onion:8888/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", /onion3/);
  bad(rv, "/dns4/x.org/tcp/443 /p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", /espacios/);
  bad(rv, "/dns4//tcp/443/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", /barra/);
  bad("network.listen", "/ip4/0.0.0.0/tcp/9939", /Ya está/);
  bad("network.listen", "/ip4/300.1.1.1/tcp/9939", /IPv4 no válida/);
  bad("network.listen", "/tcp/9939", /Tiene que empezar por/);
  assert.equal(t.add("network.listen", "/ip6/::/tcp/9939"), "");
  assert.equal(t.add("network.external_addresses", "/ip4/203.0.113.5/tcp/9939"), "");
  const el = "bitcoin.electrum_rpc_urls";
  bad(el, "https://electrum.example.org:50002", /ssl:\/\/máquina:puerto/);
  bad(el, "ssl://electrum.example.org", /Falta el puerto/);
  bad(el, "ssl://electrum.example.org:99999", /Puerto no válido/);
  bad(el, EL[0], /Ya está/);
  assert.equal(t.add(el, "ssl://[2001:db8::1]:50002"), "");
  // el error se ve junto al campo, el texto escrito se conserva, y escribir lo borra
  t.add(rv, "/dns4/x.org/tcp/443/wss");
  const h = t.app.innerHTML;
  assert.match(h, /data-ladd="network.rendezvous_point" value="\/dns4\/x\.org\/tcp\/443\/wss"/);
  assert.match(h, /aria-invalid="true" aria-describedby="lerr-network-rendezvous-point"/);
  assert.match(h, /<div class="lerr" id="lerr-network-rendezvous-point" role="alert">A un rendezvous/);
  const input = { dataset: { ladd: rv }, value: "/x", classList: { remove() {} }, removeAttribute() {}, closest: () => null };
  t.ctx.EV_ = { target: input };
  t.run("onInput(EV_)");
  assert.equal(t.run(`listErr[${JSON.stringify(rv)}]`), "");
  assert.equal(t.run(`listDraft[${JSON.stringify(rv)}]`), "/x");
});

test("«↺ por defecto» still removes the key, and «deshacer» brings the list back", () => {
  const t = editing();
  t.add("network.rendezvous_point", "/dns4/a.org/tcp/1/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw");
  t.run("onClick({ target: { id: '', dataset: { reset: 'network.rendezvous_point' }, closest: () => null } })");
  assert.equal(t.run('changes["network.rendezvous_point"]'), null);
  assert.match(t.app.innerHTML, /se quitará del archivo/);
  t.run("onClick({ target: { id: '', dataset: { undo: 'network.rendezvous_point' }, closest: () => null } })");
  assert.equal(t.run('"network.rendezvous_point" in changes'), false);
  assert.equal((t.app.innerHTML.match(/data-ldel="network.rendezvous_point"/g) || []).length, 3);
});
