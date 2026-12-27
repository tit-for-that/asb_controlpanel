// Configuración → atomic_xmr: la casilla «Sólo rendezvous .onion» en un Firefox sin ventana, en español y en inglés: pide la
// contraseña, deja en gris los que no son .onion, vuelve al desmarcar y no deja quedarse sin ninguno. Y Estado, con los
// ignorados. Con I18N_SHOTS=<carpeta> guarda capturas. Sin Firefox, se salta.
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
async function until(page, expr, ms = 8000) {
  for (let t = 0; t < ms; t += 50) { if (await page.eval(expr)) return; await wait(50); }
  assert.fail("no llega: " + expr);
}
const SHOTS = process.env.I18N_SHOTS;
if (SHOTS) fs.mkdirSync(SHOTS, { recursive: true });
const shot = async (page, name) => { if (SHOTS) await page.screenshot(path.join(SHOTS, name + ".png")); };
const run = findFirefox() ? test : test.skip;
const A = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw", B = "12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD";
const ON = "a".repeat(56), WEB = `/dns4/rv1.example.org/tcp/443/wss/p2p/${A}`, WEB2 = `/dns4/rv2.example.org/tcp/443/wss/p2p/${B}`, ONION = `/onion3/${ON}:8888/p2p/${A}`;

for (const lang of ["es", "en"]) {
  run(`casilla «Sólo rendezvous .onion» (${lang})`, { timeout: 120000 }, async () => {
    const js = execFileSync("python3", ["-c", PY, ROOT, lang]);
    const dic = JSON.parse(fs.readFileSync(path.join(PANEL, "i18n", lang + ".json"), "utf8"));
    const posts = [];
    let only = false;
    const points = [WEB, ONION, WEB2];
    const rv = () => ({ file: "rendezvous-desactivados.json", check_every: 3600, pause: null, only_onion: only, nodes: [
      { peer_id: A, name: "rv1.example.org", addresses: [WEB, ONION], disabled: false, ignored: false, checking: false, check: null },
      { peer_id: B, name: "rv2.example.org", addresses: [WEB2], disabled: false, ignored: only, checking: false, check: null }] });
    const srv = await new Promise(ok => { const s = http.createServer(async (req, res) => {
      const u = new URL(req.url, "http://x");
      const send = (code, body, type = "application/json") => { res.writeHead(code, { "Content-Type": type + "; charset=utf-8" }); res.end(typeof body === "string" || Buffer.isBuffer(body) ? body : JSON.stringify(body)); };
      const page = { "/config/atomic-xmr": "config.html", "/": "index.html" }[u.pathname];
      if (u.pathname === "/i18n.js") return send(200, js, "text/javascript");
      if (page) return send(200, fs.readFileSync(path.join(PANEL, page), "utf8").replace("<head>", '<head>\n<script src="/i18n.js"></script>').replace('<html lang="es"', `<html lang="${lang}"`), "text/html");
      if (/^\/[\w-]+\.(css|js)$/.test(u.pathname) && fs.existsSync(path.join(PANEL, u.pathname))) return send(200, fs.readFileSync(path.join(PANEL, u.pathname), "utf8"), u.pathname.endsWith("css") ? "text/css" : "text/javascript");
      if (u.pathname === "/api/rendezvous" && req.method === "POST") {
        let raw = ""; for await (const d of req) raw += d;
        const b = JSON.parse(raw);
        if (b.password !== "clave-prueba") return send(401, { error: "x", need_password: true });
        posts.push([b.action, b.on]); only = b.on;
        return send(200, { ok: true, ...rv() });
      }
      if (u.pathname === "/api/rendezvous") return send(200, rv());
      let body = u.pathname.startsWith("/api/") ? api(u.pathname, u.searchParams, req.method, lang) : undefined;
      if (u.pathname === "/api/config") {
        body = JSON.parse(JSON.stringify(body));
        for (const c of [body.config, body.effective]) if (c && c.network) c.network.rendezvous_point = points;
        Object.assign(body, { rendezvous_only_onion: only, can_edit: true });
      }
      body === undefined ? send(404, {}) : send(200, body);
    }); s.listen(0, "127.0.0.1", () => ok(s)); });
    const browser = await launch();
    try {
      const base = `http://127.0.0.1:${srv.address().port}`;
      const page = await browser.page({ width: 1200, height: 1400 });
      const click = (s) => page.eval(`document.querySelector(${JSON.stringify(s)}).click()`);
      const see = () => page.eval("document.querySelector('.onlyon').scrollIntoView({ block: 'center' })");
      const checked = () => page.eval("document.querySelector('#rvonly').checked");
      const password = async () => {
        await until(page, "!!(document.querySelector('#pwdlg') || {}).open");
        await page.eval("document.querySelector('#pwconfirm').value = 'clave-prueba', document.querySelector('#pwform').requestSubmit()");
      };
      await page.goto(base + "/config/atomic-xmr#editar");
      await until(page, "!!document.querySelector('#rvonly')");
      const rows = () => page.eval("[...document.querySelectorAll('.lrow')].filter(r => /p2p/.test(r.title || r.textContent)).map(r => [r.classList.contains('ign'), r.textContent.includes(" + JSON.stringify(dic.config.solo_onion.ignorado) + ")])");
      const none = [[false, false], [false, false], [false, false]], gray = [[true, true], [false, false], [true, true]];
      assert.equal(await checked(), false);
      assert.deepEqual(await rows(), none);
      await see(); await shot(page, "config-sin-marcar-" + lang);

      // Cancelar la contraseña lo deja como estaba
      await click("#rvonly");
      await until(page, "!!(document.querySelector('#pwdlg') || {}).open");
      await click("#pwcancel");
      await until(page, "document.querySelector('#rvonly') && !document.querySelector('#rvonly').disabled");
      assert.equal(await checked(), false);
      assert.deepEqual(posts, []);

      await click("#rvonly"); await password();
      await until(page, "document.querySelectorAll('.lrow.ign').length === 2");
      assert.equal(await checked(), true);
      assert.deepEqual(await rows(), gray);
      await see(); await shot(page, "config-marcada-" + lang);
      if (lang === "en") for (const it of await collect(page)) { const hit = spanishIn(it.text); assert.ok(!hit, `${it.where}: «${hit}» en «${it.text}»`); }

      // Vista sin editar
      await page.goto(base + "/config/atomic-xmr?ver");
      await until(page, "!!document.querySelector('ul.vals li.ign')");
      assert.equal(await page.eval("document.querySelectorAll('ul.vals li.ign').length"), 2);
      await see(); await shot(page, "config-vista-" + lang);

      // Estado: el nodo sin .onion sale ignorado, no como fallo
      await page.goto(base + "/");
      await until(page, "!!document.querySelector('#rvonly')");
      const est = await page.eval("[...document.querySelectorAll('tr.rvoff')].map(r => r.innerText).join('|')");
      assert.ok(est.includes("rv2.example.org") && est.includes(dic.estado.rv.st_ignorado), est);
      await page.eval("document.querySelector('#rvonly').scrollIntoView({ block: 'end' })");
      await shot(page, "estado-ignorado-" + lang);
      if (lang === "en") for (const it of await collect(page)) { const hit = spanishIn(it.text); assert.ok(!hit, `${it.where}: «${hit}» en «${it.text}»`); }

      // Desmarcar los trae de vuelta
      await page.goto(base + "/config/atomic-xmr?otra#editar");
      await until(page, "!!document.querySelector('#rvonly')");
      await click("#rvonly"); await password();
      await until(page, "document.querySelector('#rvonly') && !document.querySelector('#rvonly').checked && !document.querySelector('.lrow.ign')");
      assert.deepEqual(await rows(), none);
      assert.deepEqual(posts, [["only_onion", true], ["only_onion", false]]);

      // Sin ninguno .onion: aviso y no se marca
      points.splice(1, 1);
      await page.goto(base + "/config/atomic-xmr?sin#editar");
      await until(page, "!!document.querySelector('#rvonly')");
      await click("#rvonly");
      await until(page, "document.querySelector('#rvonlymsg').textContent !== ''");
      assert.equal(await page.eval("document.querySelector('#rvonlymsg').textContent"), dic.config.solo_onion.falta);
      assert.equal(await checked(), false);
      assert.equal(posts.length, 2);
      await see(); await shot(page, "config-falta-onion-" + lang);
    } finally { await browser.close(); srv.close(); }
  });
}
