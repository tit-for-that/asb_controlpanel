// Identidad: tarjeta de la identidad actual (compacta, fija arriba) y pestañas con #hash.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const html = fs.readFileSync(path.join(__dirname, "../panel/identity.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function boot(hash, stored) {
  const ls = new Map(stored ? [["id_tab", stored]] : []);
  const location = { hash };
  const ctx = vm.createContext({
    location, localStorage: { getItem: k => ls.get(k) ?? null, setItem: (k, v) => ls.set(k, String(v)) },
    history: { replaceState: (_s, _t, h) => { location.hash = h; } },
    document: { querySelector: () => null, querySelectorAll: () => [], addEventListener() {} },
    window: { addEventListener() {} }, setInterval() {}, setTimeout() {}, clearTimeout() {},
    fetch: () => new Promise(() => {}),
  });
  vm.runInContext(script, ctx);
  return { run: c => vm.runInContext(c, ctx), location, ls };
}

test("tabs: hash wins, then the remembered tab, then «Generar»; old or other names go to the right tab", () => {
  assert.equal(boot("#carteras").run("TAB"), "carteras");
  const r = boot("", "copias");
  assert.equal(r.run("TAB"), "copias");
  assert.equal(r.location.hash, "#copias");
  assert.equal(boot("").run("TAB"), "generar");
  assert.equal(boot("#nada", "tampoco").run("TAB"), "generar");
  const cases = { "#resultados": "guardadas", "#lista": "guardadas", "#Minería": "mineria", "#miner%C3%ADa": "mineria",
    "#grupos": "mineria", "#grupo": "generar", "#minar": "generar", "#wallets": "carteras", "#backups": "copias",
    "#copias-de-identidades-anteriores": "copias" };
  for (const [h, t] of Object.entries(cases)) {
    const b = boot(h);
    assert.equal(b.run("TAB"), t, h);
    assert.equal(b.location.hash, "#" + t, h);
    assert.equal(b.ls.get("id_tab"), t, h);
  }
});

const PEER = "12D3KooWFixturePeerIdValueForTheCompactCardOnlyABCDE";
const W = { dir: "/w", btc_external: "bc1qfixtureexternal0000000000000000000000",
  xmr: [{ id: "a", label: "AXMR", address: "4AXMRfixture" + "9".repeat(83), mined: true, active: true, files: true, height_ok: false }],
  btc: [{ id: "b", label: "m0ner0", address: "bc1qfixtureexternal0000000000000000000000", mined: true, active: true }] };

test("current card: one line per item, middle-truncated with the full value on hover and a copy button", () => {
  const { run } = boot("");
  run(`D = ${JSON.stringify({ peer_id: PEER, onion: "x".repeat(55) + "d", peer_blockers: ["Hay swaps en curso"], wallets: W })}`);
  const h = run("currentCard(D)");
  assert.equal((h.match(/class="idr"/g) || []).length, 4);
  assert.match(h, new RegExp(`<span class="idv" title="${PEER}"><span class="a">${PEER.slice(0, -10)}</span><span class="b">${PEER.slice(-10)}</span></span>`));
  assert.match(h, new RegExp(`data-copy="${PEER}"`));
  assert.match(h, /data-copy="x{55}d\.onion"/);
  assert.match(h, /title="Ahora no se puede aplicar un Peer ID nuevo: Hay swaps en curso">cambio bloqueado</);
  assert.match(h, />revisar altura</);
  assert.match(h, /<span class="tag" title="Minada">AXMR<\/span>/);
  assert.match(h, /<span class="tag" title="Minada">m0ner0<\/span><span class="tag"[^>]*>externa</);
  assert.doesNotMatch(h, /Las claves nunca se muestran/);
});

test("current card: missing values say why, with no copy button", () => {
  const { run } = boot("");
  run(`D = ${JSON.stringify({ peer_id: null, onion: null, wallets: { xmr: [], btc: [] } })}`);
  const h = run("currentCard(D)");
  assert.match(h, /<span class="idv empty">sin respuesta del atomic_xmr<\/span>/);
  assert.match(h, /<span class="idv empty">wallet interna del atomic_xmr<\/span>/);
  assert.doesNotMatch(h, /data-copy/);
});

test("tab bar: short names, counts, and a dot on «Minería» while something is being mined", () => {
  const { run } = boot("#guardadas");
  run(`D = ${JSON.stringify({ results: [{}, {}, {}], backups: [{}], wallets: W, groups: [{ status: "running", items: [] }] })}`);
  const h = run("tabsNav(D)");
  assert.deepEqual([...h.matchAll(/<a href="#(\w+)"/g)].map(m => m[1]), ["generar", "mineria", "guardadas", "carteras", "copias"]);
  assert.match(h, /<a href="#guardadas" class="on" aria-current="page">Guardadas<small>3<\/small><\/a>/);
  assert.match(h, /Minería<span class="tdot"/);
  assert.match(h, /Carteras<small>2<\/small>/);
  assert.doesNotMatch(h, /identidades/i);
});

test("long help texts live in tooltips, not in the page", () => {
  assert.doesNotMatch(html, /<div class="sub">\$\{K\.help\}<\/div>/);
  assert.match(html, /tipH\(esc\(K\.title\), esc\(K\.help\)\)/);
  assert.doesNotMatch(html, /Copias de identidades anteriores|Resultados minados|<h2>Minado en grupo<\/h2>/);
  assert.doesNotMatch(html, /Las claves nunca se muestran ni salen de esta VM/);
});
