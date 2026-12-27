// Cripto-nodo en un Firefox sin ventana: la página Configuración → Nodo-cripto y el campo del
// asistente de alta, en español y en inglés. Con I18N_SHOTS=<carpeta> guarda capturas. Sin Firefox, se salta.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { execFileSync } = require("node:child_process");
const { api } = require("./fixtures/i18n_api.cjs");
const { setupReply, panelCripto } = require("./fixtures/cripto.cjs");
const { launch, findFirefox } = require("./firefox_bidi.cjs");
const { spanishIn, collect } = require("./i18n_detect.cjs");

const ROOT = path.join(__dirname, ".."), PANEL = path.join(ROOT, "panel");
const PY = `
import sys, types, json
try:
    import tomlkit
except ImportError:
    m = types.ModuleType("tomlkit"); m.exceptions = types.SimpleNamespace(TOMLKitError=Exception); sys.modules["tomlkit"] = m
sys.path[:0] = [sys.argv[1] + "/deploy", sys.argv[1] + "/panel"]
if sys.argv[2] == "setup":
    import firstboot
    sys.stdout.buffer.write(firstboot.page(sys.argv[3]))
else:
    import panel
    panel.I18N.catalog().current = lambda: sys.argv[3]
    sys.stdout.buffer.write(panel.i18n_js())
`;
const py = (...a) => execFileSync("python3", ["-c", PY, ROOT, ...a]);
const wait = (ms) => new Promise(r => setTimeout(r, ms));
async function until(page, expr, ms = 6000) {
  for (let t = 0; t < ms; t += 100) { if (await page.eval(expr)) return; await wait(100); }
  assert.fail("no llega: " + expr);
}
const listen = (handler) => new Promise(ok => { const s = http.createServer(handler); s.listen(0, "127.0.0.1", () => ok(s)); });
const bodyOf = (req) => new Promise(ok => { let raw = ""; req.on("data", d => raw += d); req.on("end", () => ok(JSON.parse(raw || "{}"))); });
const run = findFirefox() ? test : test.skip;
const SHOTS = process.env.I18N_SHOTS;
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
const shot = async (page, name) => { if (SHOTS) await page.screenshot(path.join(SHOTS, name + ".png")); };
async function noSpanish(page, sel) {
  for (const it of await collect(page)) { const hit = spanishIn(it.text.replaceAll("nodo-cripto.lan", "")); assert.ok(!hit, `${sel} ${it.where}: «${hit}» en «${it.text}»`); }
}

for (const lang of ["es", "en"]) {
  run(`panel (${lang}): leer, exploradores y nodos`, { timeout: 120000 }, async () => {
    const state = { posts: [], restarts: 0, cripto: null, diff: null, swaps: 0 };
    const js = py("panel", lang);
    const srv = await listen(async (req, res) => {
      const u = new URL(req.url, "http://x");
      const send = (code, body, type = "application/json") => { res.writeHead(code, { "Content-Type": type + "; charset=utf-8" }); res.end(typeof body === "string" || Buffer.isBuffer(body) ? body : JSON.stringify(body)); };
      if (u.pathname === "/i18n.js") return send(200, js, "text/javascript");
      if (u.pathname === "/config/nodo-cripto") return send(200, fs.readFileSync(path.join(PANEL, "nodo-cripto.html"), "utf8").replace("<head>", '<head>\n<script src="/i18n.js"></script>').replace('<html lang="es"', `<html lang="${lang}"`), "text/html");
      if (["/style.css", "/nav.js"].includes(u.pathname)) return send(200, fs.readFileSync(path.join(PANEL, u.pathname), "utf8"), u.pathname === "/nav.js" ? "text/javascript" : "text/css");
      if (u.pathname === "/api/ajustes") {
        const st = { ...api("/api/ajustes", u.searchParams, "GET", lang), cripto: state.cripto, swaps: state.swaps, pending_restart: false };
        if (req.method !== "POST") return send(200, st);
        const b = await bodyOf(req); state.posts.push(b);
        if (b.action === "cripto_apply" && b.password !== "clave-buena") return send(401, { error: "x", need_password: true });
        if (b.action === "cripto_read") { if (state.fail) return send(400, { error: state.fail }); state.cripto = state.next; st.cripto = state.cripto; }
        return send(200, { ok: true, diff: state.diff, config_backup: "backups/config-1.toml", ...st });
      }
      if (u.pathname === "/api/restart") { state.restarts++; return send(200, { ok: true, message: "OK-R" }); }
      const body = u.pathname.startsWith("/api/") ? api(u.pathname, u.searchParams, req.method, lang) : undefined;
      body === undefined ? send(404, {}) : send(200, body);
    });
    const browser = await launch();
    try {
      const page = await browser.page({ width: 1200, height: 1500 });
      await page.goto(`http://127.0.0.1:${srv.address().port}/config/nodo-cripto`);
      await until(page, "!!document.querySelector('#cnurl')");
      const type = (v) => page.eval(`(n => { n.value = ${JSON.stringify(v)}; n.dispatchEvent(new Event("input", { bubbles: true })); })(document.querySelector("#cnurl"))`);
      const click = (s) => page.eval(`document.querySelector(${JSON.stringify(s)}).click()`);
      // Un fallo sale en la tarjeta y no se pierde lo escrito.
      state.fail = "HTTP 404 <b>";
      await type("192.168.10.11"); await click("#cnread");
      await until(page, "document.querySelector('#m-cn').textContent.includes('404 <b>')");
      assert.equal(await page.eval("document.querySelector('#cnurl').value"), "192.168.10.11");
      state.fail = null; state.next = panelCripto();
      await click("#cnread");
      await until(page, "!!document.querySelector('#cnapply')");
      const text = await page.eval("document.querySelector('#app').innerText");
      for (const s of ["nodo-cripto.lan", "Bitcoin Knots", "Ethereum", "https://192.168.10.11/btc/tx/", "https://192.168.10.11/btc/address/", "https://192.168.10.11/xmr/tx/", "tcp://192.168.10.11:50001, ssl://respaldo.example:50002", "2036"])
        assert.ok(text.includes(s), s + " en:\n" + text);
      if (lang === "en") await noSpanish(page, "panel");
      await shot(page, "panel-" + lang);
      // https/http cambia los enlaces que se enseñan y lo que se envía.
      await page.eval(`(n => { n.value = "http"; n.dispatchEvent(new Event("change", { bubbles: true })); })(document.querySelector("#cnscheme"))`);
      assert.ok((await page.eval("document.querySelector('#app').innerText")).includes("http://192.168.10.11/btc/tx/"));
      assert.ok(text.includes("660") && text.includes("Kraken") && text.includes("304"), text);
      // Con swaps en curso no se ofrece reiniciar; sin ellos, sí.
      assert.equal(await page.eval("!!document.querySelector('#cnapplyrs')"), true);
      // Se desmarca Monero: solo se aplica Electrum, con los exploradores elegidos y los precios; pide la contraseña del panel.
      await click("[data-cnkey='monero.daemon_url']"); await click("#cnapplyrs");
      await until(page, "!!document.querySelector('input[type=password]:not(#app input)')");
      await page.eval(`(n => { n.value = "clave-buena"; n.dispatchEvent(new Event("input", { bubbles: true })); (n.form ? n.form.requestSubmit() : n.closest("dialog,div").querySelector("button.primary").click()); })(document.querySelector("input[type=password]:not(#app input)"))`);
      await until(page, "document.querySelector('#m-cn').textContent.includes('OK-R')");
      assert.deepEqual(state.posts.at(-1), { action: "cripto_apply", scheme: "http", keys: ["bitcoin.electrum_rpc_urls"], id: "id-1", password: "clave-buena" });
      assert.equal(state.restarts, 1);
      state.swaps = 2;
      // Volver a leer: diferencias, avisos y un nodo sin sincronizar que no se puede marcar.
      state.next = panelCripto({ "monero.sincronizado": false, "bitcoin.red": "testnet" });
      state.diff = [{ key: "monero.sincronizado", old: "true", new: "<i>false" }];
      await click("#cnread");
      await until(page, "document.querySelector('#m-cn').textContent.includes('<i>false')");
      assert.equal(await page.eval("document.querySelector('[data-cnkey=\"monero.daemon_url\"]').disabled"), true);
      assert.ok((await page.eval("document.querySelector('#app').innerText")).includes("testnet"));
      assert.equal(await page.eval("!!document.querySelector('#cnapplyrs')"), false);
      if (lang === "en") await noSpanish(page, "panel con avisos");
      await shot(page, "panel-avisos-" + lang);
      await page.close();
      const movil = await browser.page({ width: 390, height: 1800 });
      await movil.goto(`http://127.0.0.1:${srv.address().port}/config/nodo-cripto`);
      await until(movil, "!!document.querySelector('#cnapply')");
      await shot(movil, "panel-movil-" + lang);
      assert.equal(await movil.eval("document.documentElement.scrollWidth <= innerWidth"), true, "scroll horizontal en el móvil: " + await movil.eval("[...document.querySelectorAll('main *')].filter(n => n.getBoundingClientRect().right > innerWidth).map(n => n.tagName + '.' + n.className + '#' + n.id).slice(0, 8).join(' ')"));
      assert.deepEqual(movil.logs.filter(l => l.level === "error").map(l => l.text), []);
    } finally { await browser.close(); srv.close(); }
  });

  run(`asistente (${lang}): rellena los campos y manda los exploradores`, { timeout: 120000 }, async () => {
    const state = { probes: [], setup: null, reply: setupReply(lang), fail: null };
    const html = py("setup", lang);
    const srv = await listen(async (req, res) => {
      const send = (code, body, type = "application/json") => { res.writeHead(code, { "Content-Type": type + "; charset=utf-8" }); res.end(typeof body === "object" && !Buffer.isBuffer(body) ? JSON.stringify(body) : body); };
      if (req.method === "GET") return req.url === "/" ? send(200, html, "text/html") : send(503, "");
      if (req.url === "/token") return send(200, "");
      const b = await bodyOf(req);
      if (req.url === "/cripto") return state.fail ? send(400, state.fail, "text/plain") : send(200, state.reply);
      if (req.url === "/probar") { state.probes.push(b.kind); return send(200, [{ ok: true, url: b.value, text: "OK" }]); }
      state.setup = b; send(200, "ok", "text/plain");
    });
    const browser = await launch();
    try {
      const page = await browser.page({ width: 900, height: 1900 });
      await page.goto(`http://127.0.0.1:${srv.address().port}/#t`);
      await until(page, "!document.querySelector('#setup').hidden");
      const type = (id, v) => page.eval(`(n => { n.value = ${JSON.stringify(v)}; n.dispatchEvent(new Event("input", { bubbles: true })); })(document.getElementById("${id}"))`);
      assert.equal(await page.eval("document.getElementById('cnex').hidden && document.getElementById('cnread').disabled"), true);
      await type("electrum", "ssl://mio.example:50002");
      state.fail = "404";
      await type("cnurl", "192.168.10.11"); await page.eval("document.getElementById('cnread').click()");
      await until(page, "document.getElementById('cnresult').textContent === '404'");
      state.fail = null;
      await page.eval("document.getElementById('cnread').click()");
      await until(page, "!document.getElementById('cnex').hidden && !document.getElementById('r-electrum').hidden");
      assert.equal(await page.eval("document.getElementById('daemon').value"), "http://192.168.10.11:18089");
      assert.equal(await page.eval("document.getElementById('electrum').value"), "tcp://192.168.10.11:50001\nssl://mio.example:50002");
      assert.deepEqual(state.probes.sort(), ["electrum", "monero"]);
      assert.ok((await page.eval("document.getElementById('cnlinks').innerText")).includes("https://192.168.10.11/xmr/tx/"));
      if (lang === "en") await noSpanish(page, "asistente");
      await shot(page, "asistente-" + lang);
      await page.eval("document.querySelector('.generate').click(), document.getElementById('save').click()");
      for (let i = 0; i < 50 && !state.setup; i++) await wait(100);
      assert.deepEqual({ ...state.setup.cripto, datos: state.setup.cripto.datos.version }, { url: "192.168.10.11", scheme: "https", datos: 1 });
      assert.equal(state.setup.daemon, "http://192.168.10.11:18089");
      assert.deepEqual(page.logs.filter(l => l.level === "error" && !/503/.test(l.text)).map(l => l.text), []);
    } finally { await browser.close(); srv.close(); }
  });
}
