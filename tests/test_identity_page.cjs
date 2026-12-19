// Identidad: tarjeta de la identidad actual (compacta, fija arriba) y pestañas con #hash.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

const html = fs.readFileSync(path.join(__dirname, "../panel/identity.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function boot(hash, stored, lang = "es") {
  const ls = new Map(stored ? [["id_tab", stored]] : []);
  const location = { hash };
  const ctx = vm.createContext({});
  loadI18n(ctx, lang);   // T() e I18N, antes de que exista window
  Object.assign(ctx, {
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
  assert.deepEqual([...h.matchAll(/<a href="#(\w+)"/g)].map(m => m[1]), ["generar", "mineria", "guardadas", "carteras", "rotacion", "copias"]);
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

// ------------------------------------------------------------ Guardadas por tipo y Rotación
const P1 = "12D3KooWAaaa" + "1".repeat(40), P2 = "12D3KooWBbbb" + "2".repeat(40), P3 = "12D3KooWCccc" + "3".repeat(40);

test("Guardadas: Peer ID, .onion, Monero, Bitcoin; inside each type the order stays (newest first)", () => {
  const { run } = boot("#guardadas");
  const res = [{ id: "1", kind: "btc" }, { id: "2", kind: "xmr" }, { id: "3", kind: "peer" }, { id: "4", kind: "onion" },
    { id: "5", kind: "peer" }, { id: "6", kind: "btc" }, { id: "7", kind: "onion" }, { id: "8", kind: "xmr" }];
  assert.deepEqual(JSON.parse(run(`JSON.stringify(sortResults(${JSON.stringify(res)}).map(r => r.id))`)), ["3", "5", "4", "7", "2", "8", "1", "6"]);
  const mk = (id, kind, value) => ({ id, kind, value, text: "", found: 1765000000, seconds: 5, tries: 10 });
  run(`D = ${JSON.stringify({ results: [mk("a", "btc", "bc1qx"), mk("b", "peer", P1), mk("c", "xmr", "4x"),
    { ...mk("d", "peer", P2), engine: "importado", label: "anterior" }], wallets: W, backups: [] })}`);
  run(`moneroCliAction = () => ""; document.querySelector = (s) => s === "#app" ? (globalThis.APP = { innerHTML: "" }) : { textContent: "", innerHTML: "" };`);
  run("render()");
  const h = run("APP.innerHTML").split('data-pane="guardadas"')[1].split('data-pane="carteras"')[0];
  const heads = [...h.matchAll(/<tr class="kh"><th colspan="3">([^<]+)<small>(\d+)<\/small>/g)].map(m => m[1] + m[2]);
  assert.deepEqual(heads, ["Peer ID2", "Monero1", "Bitcoin1"]);
  assert.ok(h.indexOf(P1) < h.indexOf(P2) && h.indexOf(P2) < h.indexOf(">4x<") && h.indexOf(">4x<") < h.indexOf("bc1qx"));
  assert.match(h, /Peer ID anterior, guardado para la rotación/);
});

function rotBoot(rotation, extra = {}) {
  const b = boot("#rotacion");
  b.run(`D = ${JSON.stringify({ peer_id: P2, wallets: W, results: [], backups: [], rotation, ...extra })}`);
  return b;
}
const ROTD = { enabled: false, minutes: 30, min: 10, max: 1440, last: null, status: null, checked: null,
  items: [{ peer: P1, tag: "Xmr", checked: true, current: false, key: true }, { peer: P2, tag: "", checked: true, current: true, key: false },
    { peer: P3, tag: "Abc", checked: false, current: false, key: true }] };

test("Rotación tab: off by default, 30 min, every Peer ID with a checkbox, the current one marked and middle-truncated", () => {
  const { run } = rotBoot(ROTD);
  const h = run("rotationCards(D)");
  assert.match(h, /<input type="checkbox" data-rot="enabled"> Activar rotación automática del Peer ID/);
  assert.match(h, /data-rot="minutes" value="30"/);
  assert.match(h, /min="10" max="1440"/);
  assert.equal((h.match(/data-rotpeer=/g) || []).length, 3);
  assert.match(h, new RegExp(`data-rotpeer="${P1}" checked`));
  assert.match(h, new RegExp(`data-rotpeer="${P3}" aria-label`));
  assert.match(h, new RegExp(`<span class="idv" title="${P2}"><span class="a">${P2.slice(0, -10)}</span><span class="b">${P2.slice(-10)}</span></span></td><td class="badges"><span class="pill ok">actual</span>`));
  assert.match(h, /<span class="tag" title="Minado">Xmr<\/span>/);
  assert.match(h, />sin guardar</);
  assert.match(h, /Rotación desactivada/);
  assert.match(h, /Ninguna todavía/);
  assert.match(h, /2 marcados/);
});

test("Rotación: minutes are validated (10–1440) and the save button is disabled when wrong", () => {
  const { run } = rotBoot(ROTD);
  assert.equal(run(`rotMinutesError("30", D.rotation)`), "");
  assert.equal(run(`rotMinutesError("10", D.rotation)`), "");
  assert.equal(run(`rotMinutesError("1440", D.rotation)`), "");
  for (const v of ["9", "1441", "", "abc", "12.5", "-30"]) assert.equal(run(`rotMinutesError(${JSON.stringify(v)}, D.rotation)`), "Entre 10 y 1440 minutos", v);
  run(`rotDraft(D.rotation); ROT.minutes = "5"; ROT.dirty = true`);
  const h = run("rotationCards(D)");
  assert.match(h, /data-act="rot_save" disabled/);
  assert.match(h, /aria-invalid="true"/);
  assert.match(h, /Cambios sin guardar/);
});

test("Rotación: the draft survives the 15 s reloads until it is saved or discarded", () => {
  const { run } = rotBoot(ROTD);
  run("rotDraft(D.rotation); ROT.pool.delete(D.rotation.items[0].peer); ROT.dirty = true");
  run(`D.rotation = ${JSON.stringify({ ...ROTD, minutes: 45 })}`);
  assert.equal(run("rotDraft(D.rotation).minutes"), "30");
  assert.equal(run("ROT.pool.size"), 1);
  run("ROT = null");
  assert.equal(run("rotDraft(D.rotation).minutes"), "45");
});

test("Rotación state: last rotation, next earliest one and why it is waiting", () => {
  const now = Math.floor(Date.now() / 1000);
  const st = { rotate: false, target: P1, next_at: now + 600, reasons: [{ code: "recent", text: "swap reciente (terminó hace 20 min)" }] };
  const { run } = rotBoot({ ...ROTD, enabled: true, last: { t: now - 3600, from: P1, to: P2 }, status: st, checked: now });
  const h = run("rotStatus(D.rotation)");
  assert.match(h, new RegExp(`…${P1.slice(-6)} → …${P2.slice(-6)}`));
  assert.match(h, /si siguen 30 min sin swaps desde que terminó el último/);
  assert.match(h, /<dt>Esperando<\/dt><dd><ul><li>swap reciente \(terminó hace 20 min\)<\/li>/);
  assert.match(h, /<dt>Siguiente Peer ID<\/dt>/);
  run(`D.rotation.status = ${JSON.stringify({ rotate: false, next_at: null, reasons: [{ code: "swap", text: "1 swap en curso" }, { code: "held", text: "atomic_xmr detenido a mano" }] })}`);
  const h2 = run("rotStatus(D.rotation)");
  assert.match(h2, /tras 30 min sin swaps desde que terminó el último \(ahora no se puede: 1 swap en curso · atomic_xmr detenido a mano\)/);
  const t = run("tabsNav(D)");
  assert.match(t, /Rotación<span class="tdot on"/);
});

test("Rotación: saving sends the checked Peer IDs in list order, through the panel-password action", () => {
  assert.match(html, /post\(\{ action: "rotation_save", enabled: ROT\.enabled, minutes: ROT\.minutes, pool \}\)/);
  assert.match(html, /items\.map\(i => i\.peer\)\.filter\(p => ROT\.pool\.has\(p\)\)/);
  for (const h of ["#rotacion", "#rotación", "#rotar"]) assert.equal(boot(h).run("TAB"), "rotacion", h);
});

// ------------------------------------------------------------ en inglés
test("English: Generar with the group table and estimates, and the other tabs, show no Spanish", () => {
  const { spanishIn } = require("./i18n_detect.cjs");
  const { run } = boot("#generar", null, "en");
  run(`D = ${JSON.stringify({ procs: 8, gpu: null, peer_id: P2, onion: null, peer_blockers: [], results: [], backups: [], groups: [],
    wallets: { dir: "/w", xmr: [], btc: [], monero_cli: true }, rotation: { ...ROTD, enabled: true, items: [] } })}`);
  run(`G = { word: "monero", rows: { peer: { on: true, text: "monero", pos: "start", icase: true, seconds: 5000 },
    onion: { on: true, text: "monero", pos: "middle", seconds: 120 }, btc: { on: false, text: "m0ner0", pos: "start", err: "x" },
    xmr: { on: true, text: "Monero", pos: "middle", icase: false, seconds: 2e5 } } };
    EST = { peer: { tries: 1e12, rate: 1e5 }, onion: null, btc: { error: "bad" }, xmr: { tries: 50, rate: 1e5 } };
    moneroCliAction = () => ""; globalThis.APP = { innerHTML: "" }; globalThis.EL = {};
    document.querySelector = (s) => s === "#app" ? APP : s === "#meta" ? { textContent: "" } : (EL[s] = EL[s] || { innerHTML: "" });`);
  run("render()");
  const text = (h) => h.replace(/<span class="tip"[^>]*>/g, " ").replace(/<[^>]+>/g, " ").replace(/&\w+;/g, " ");
  const all = text(run("APP.innerHTML")) + " " + Object.values(run("EL")).map(e => text(e.innerHTML || "")).join(" ");
  assert.match(all, /Group · all four at once/);
  assert.match(all, /Total average time/);
  assert.match(all, /Estimated average time/);
  assert.equal(spanishIn(all.replace(/monero|m0ner0|Monero/g, " ")), null);
  assert.match(run("rotStatus(D.rotation)"), /Rotation off|Checked every minute/);
  assert.equal(run(`rotMinutesError("5", D.rotation)`), "Between 10 and 1440 minutes");
  assert.equal(run("fmtDur(3 * 86400)"), "3.0 days");
});
