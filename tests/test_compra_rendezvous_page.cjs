// Swaps → BTC→XMR → tabla de puntos de encuentro en un Firefox sin ventana: el arranque de Tor, los reintentos y el último error,
// en español y en inglés. Con I18N_SHOTS=<carpeta> guarda capturas. Sin Firefox, se salta.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { execFileSync } = require("node:child_process");
const { api } = require("./fixtures/i18n_api.cjs");
const { launch, findFirefox } = require("./firefox_bidi.cjs");

const ROOT = path.join(__dirname, ".."), PANEL = path.join(ROOT, "panel");
const PY = `
import sys, types
try:
    import tomlkit
except ImportError:
    m = types.ModuleType("tomlkit"); m.exceptions = types.SimpleNamespace(TOMLKitError=Exception); sys.modules["tomlkit"] = m
sys.path[:0] = [sys.argv[1] + "/deploy", sys.argv[1] + "/panel"]
import panel
panel.I18N.catalog().current = lambda: sys.argv[2]
sys.stdout.buffer.write(panel.i18n_js())
`;
const wait = (ms) => new Promise(r => setTimeout(r, ms));
async function until(page, expr, ms = 6000) {
  for (let t = 0; t < ms; t += 50) { if (await page.eval(expr)) return; await wait(50); }
  assert.fail("no llega: " + expr);
}
const SHOTS = process.env.I18N_SHOTS;
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
const shot = async (page, name) => { if (SHOTS) await page.screenshot(path.join(SHOTS, name + ".png")); };
const run = findFirefox() ? test : test.skip;
const ID = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw";
const onion = (c, port) => `/onion3/${c.repeat(56)}:${port}/p2p/${ID}`;
const fill = (s, v) => s.replace(/\{(\w+)\}/g, (_, k) => v[k]);

for (const lang of ["es", "en"]) {
  run(`puntos de encuentro (${lang})`, { timeout: 60000 }, async () => {
    const js = execFileSync("python3", ["-c", PY, ROOT, lang]);
    const rv = JSON.parse(fs.readFileSync(path.join(PANEL, "i18n", lang + ".json"), "utf8")).compra.rv;
    let watch = {};
    const srv = await new Promise(ok => { const s = http.createServer((req, res) => {
      const u = new URL(req.url, "http://x");
      const send = (code, body, type = "application/json") => { res.writeHead(code, { "Content-Type": type + "; charset=utf-8" }); res.end(typeof body === "string" || Buffer.isBuffer(body) ? body : JSON.stringify(body)); };
      if (u.pathname === "/i18n.js") return send(200, js, "text/javascript");
      if (u.pathname === "/swaps/comprar") return send(200, fs.readFileSync(path.join(PANEL, "compra.html"), "utf8").replace("<head>", '<head>\n<script src="/i18n.js"></script>').replace('<html lang="es"', `<html lang="${lang}"`), "text/html");
      if (/^\/[\w-]+\.(css|js)$/.test(u.pathname) && fs.existsSync(path.join(PANEL, u.pathname))) return send(200, fs.readFileSync(path.join(PANEL, u.pathname), "utf8"), u.pathname.endsWith("css") ? "text/css" : "text/javascript");
      const body = u.pathname.startsWith("/api/") ? api(u.pathname, u.searchParams, req.method, lang) : undefined;
      if (u.pathname === "/api/compra") return send(200, { ...body, sellers: [], nodes_problem: null, watch: { running: true, since: Date.now() / 1000 - 20, updated: null, count: 0, error: null, rendezvous: null, tor: null, log: [], ...watch } });
      body === undefined ? send(404, {}) : send(200, body);
    }); s.listen(0, "127.0.0.1", () => ok(s)); });
    const browser = await launch();
    try {
      const page = await browser.page({ width: 1200, height: 1500 });
      const open = async (w, ready) => { watch = w; await page.goto(`http://127.0.0.1:${srv.address().port}/swaps/comprar?${Math.random()}#makers`); await until(page, ready); };
      const table = () => page.eval("[...document.querySelectorAll('.rvt tbody tr')].map(r => ({ st: r.cells[1].querySelector('span').textContent, err: (r.querySelector('[data-rverr]') || {}).textContent || '', n: r.cells[2].textContent }))");

      // Tor arrancando: el porcentaje y, si no avanza, por qué. Todavía no hay tabla.
      await open({ tor: { percent: 45, ready: false, blocked: null } }, "!!document.querySelector('#torboot')");
      assert.equal(await page.eval("document.querySelector('#torboot').textContent"), fill(rv.tor_arranca, { pct: 45 }));
      assert.equal(await page.eval("!!document.querySelector('.rvt')"), false);
      await shot(page, "rendezvous-tor-arrancando-" + lang);
      await open({ tor: { percent: 8, ready: false, blocked: "<b>x</b>" } }, "!!document.querySelector('#torboot .msg-bad')");
      assert.equal(await page.eval("document.querySelector('#torboot .msg-bad').textContent"), fill(rv.tor_bloqueado, { error: "<b>x</b>" }));

      // Con Tor listo: primer intento, reintento con su error, fallo entre intentos, conectado, y uno que no es .onion.
      const row = (addr, state, more) => ({ peer_id: ID, addr, addrs: [addr], state, makers: null, last_discover: null, error: null, failed_dials: 0, ...more });
      await open({ tor: { percent: 100, ready: true, blocked: null }, rendezvous: [
        row(onion("a", 8888), "connecting"), row(onion("b", 8891), "connecting", { error: "No answer in 90 s", failed_dials: 2 }),
        row(onion("c", 8890), "failed", { error: "tor: no descriptor", failed_dials: 1 }), row(onion("d", 8888), "connected", { makers: 42 }),
        row(`/dns4/rv.example.org/tcp/443/wss/p2p/${ID}`, "connecting", { error: "Connection refused", failed_dials: 1 }),
        row(onion("e", 8888), "discover_failed", { error: "No answer in time", makers: 57 })] }, "document.querySelectorAll('.rvt tbody tr').length === 6");
      assert.deepEqual(await table(), [
        { st: rv.st.connecting_tor, err: "", n: "—" },
        { st: fill(rv.st.retrying_tor, { n: 3 }), err: fill(rv.ultimo_error, { error: fill(rv.sin_respuesta, { s: 90 }) }), n: "—" },
        { st: rv.st.failed, err: fill(rv.ultimo_error, { error: "tor: no descriptor" }), n: "—" },
        { st: rv.st.connected, err: "", n: "42" },
        { st: fill(rv.st.retrying, { n: 2 }), err: fill(rv.ultimo_error, { error: "Connection refused" }), n: "—" },
        { st: rv.st.discover_failed, err: fill(rv.ultimo_error, { error: rv.sin_respuesta_consulta }), n: "57" }]);
      assert.deepEqual(await page.eval("[!!document.querySelector('#torboot'), !!document.querySelector('#rvlento')]"), [false, true]);
      await shot(page, "rendezvous-tabla-" + lang);
    } finally { await browser.close(); srv.close(); }
  });
}
