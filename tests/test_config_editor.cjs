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
