// Swaps → BTC→XMR en un Firefox sin ventana: la prueba de reserva de cada maker (y que no deje comprar sin ella) y «saldo
// desconocido» en vez de 0, en español y en inglés. Con I18N_SHOTS=<carpeta> guarda capturas. Sin Firefox, se salta.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { execFileSync } = require("node:child_process");
const { api } = require("./fixtures/i18n_api.cjs");
const { launch, findFirefox } = require("./firefox_bidi.cjs");
const { spanishIn, collect } = require("./i18n_detect.cjs");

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
const id = (n) => "12D3KooW" + String(n).repeat(44);
const mk = (n, proof) => ({ peer_id: id(n), multiaddr: `/dns4/m${n}.example.org/tcp/9939/p2p/${id(n)}`, price: 350000 + n, min: 1000, max: 9000000, version: "5.3.2", via: "clear", where: `m${n}.example.org`, last_seen: Date.now() / 1000, stale: false, proof });
const P = (status, unspent = null) => ({ status, reason: null, unspent });

for (const lang of ["es", "en"]) {
  run(`prueba de reserva y saldo desconocido (${lang})`, { timeout: 120000 }, async () => {
    const js = execFileSync("python3", ["-c", PY, ROOT, lang]);
    const all = JSON.parse(fs.readFileSync(path.join(PANEL, "i18n", lang + ".json"), "utf8")), dic = all.compra;
    const sellers = [mk(1, P("valid", 3e12)), mk(2, P("invalid")), mk(3, P("too_small", 1e11)), mk(4, P("missing")), mk(5, P("unchecked")), mk(6, null)];
    let balance = 1000000;
    const srv = await new Promise(ok => { const s = http.createServer((req, res) => {
      const u = new URL(req.url, "http://x");
      const send = (code, body, type = "application/json") => { res.writeHead(code, { "Content-Type": type + "; charset=utf-8" }); res.end(typeof body === "string" || Buffer.isBuffer(body) ? body : JSON.stringify(body)); };
      if (u.pathname === "/i18n.js") return send(200, js, "text/javascript");
      if (u.pathname === "/swaps/comprar") return send(200, fs.readFileSync(path.join(PANEL, "compra.html"), "utf8").replace("<head>", '<head>\n<script src="/i18n.js"></script>').replace('<html lang="es"', `<html lang="${lang}"`), "text/html");
      if (/^\/[\w-]+\.(css|js)$/.test(u.pathname) && fs.existsSync(path.join(PANEL, u.pathname))) return send(200, fs.readFileSync(path.join(PANEL, u.pathname), "utf8"), u.pathname.endsWith("css") ? "text/css" : "text/javascript");
      if (u.pathname === "/api/compra") { const c = api("/api/compra", u.searchParams, "GET", lang);
        return send(200, { ...c, sellers, balance, balance_total: balance, job: null, order: null, asb_off: null, mine: null, xmr: { ...c.xmr, balance: balance == null ? null : 0, unlocked: null } }); }
      const body = u.pathname.startsWith("/api/") ? api(u.pathname, u.searchParams, req.method, lang) : undefined;
      body === undefined ? send(404, {}) : send(200, body);
    }); s.listen(0, "127.0.0.1", () => ok(s)); });
    const browser = await launch();
    try {
      const base = `http://127.0.0.1:${srv.address().port}/swaps/comprar`;
      const page = await browser.page({ width: 1200, height: 1700 });
      await page.goto(base + "#swaps");
      await until(page, "document.querySelectorAll('.makers .mk').length === 6");
      assert.deepEqual(await page.eval("[...document.querySelectorAll('.makers .mk')].map(n => (n.querySelector('[data-proof]') || {}).textContent || '')"),
        [...["valid", "invalid", "too_small", "missing", "unchecked"].map(k => dic.prueba[k]), ""]);
      const pick = async (n) => { await page.eval(`document.querySelector('input[name=cpsel][value="${id(n)}"]').click()`); await until(page, `document.querySelector('.mk.on input').value === "${id(n)}"`);
        return page.eval("[!document.querySelector('[data-cp=compra]').disabled, (document.querySelector('#noprueba') || {}).textContent || '', !!document.querySelector('#sinprueba')]"); };
      assert.deepEqual(await pick(1), [true, "", false]);
      assert.deepEqual(await pick(2), [false, dic.err.prueba_invalid, false]);
      assert.deepEqual(await pick(3), [false, dic.err.prueba_too_small, false]);
      assert.deepEqual(await pick(4), [false, dic.err.prueba_missing, false]);
      await shot(page, "makers-" + lang);
      assert.deepEqual(await pick(5), [true, "", true]);
      assert.deepEqual(await pick(6), [true, "", false]);
      if (lang === "en") for (const it of await collect(page)) { const hit = spanishIn(it.text); assert.ok(!hit, `${it.where}: «${hit}» en «${it.text}»`); }

      // Un 0 leído es 0; lo que no se sabe, no.
      const bigs = () => page.eval("[...document.querySelectorAll('.kp .big')].map(n => n.textContent.trim())");
      balance = 0;
      await page.goto(base + "?a#xmr"); await until(page, "document.querySelectorAll('.kp .big').length >= 2");
      const known = await bigs();
      assert.ok(/^0[.,]0000 XMR$/.test(known[0]), known[0]);
      assert.equal(known[1], all.comun.saldo_desconocido);
      balance = null;
      await page.goto(base + "?b#btc"); await until(page, "document.querySelectorAll('.kp .big').length >= 1");
      assert.equal((await bigs())[0], all.comun.saldo_desconocido);
      await shot(page, "saldo-desconocido-" + lang);
    } finally { await browser.close(); srv.close(); }
  });
}
