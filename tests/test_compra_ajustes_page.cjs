// Swaps → BTC→XMR → Ajustes en un Firefox sin ventana: las listas de nodos (añadir, quitar, comprobar), «usar los del
// atomic_xmr», «Sólo rendezvous .onion», «Usar Tor para todo» y «Sólo makers .onion», en español y en inglés. Con I18N_SHOTS=<carpeta> guarda capturas.
// Sin Firefox, se salta.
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
const O1 = "a".repeat(56) + ".onion", O2 = "b".repeat(56) + ".onion", ID = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw";
const RV = [`/dns4/rv.example.org/tcp/443/wss/p2p/${ID}`, `/onion3/${"a".repeat(56)}:8888/p2p/${ID}`];

for (const lang of ["es", "en"]) {
  run(`ajustes de atomic_btc (${lang})`, { timeout: 120000 }, async () => {
    const js = execFileSync("python3", ["-c", PY, ROOT, lang]);
    const dic = JSON.parse(fs.readFileSync(path.join(PANEL, "i18n", lang + ".json"), "utf8")).compra;
    const posts = [];
    let settings = { auto_resume: true, margin_pct: 0.5, rendezvous: [...RV], rendezvous_default: false, electrum: [], monero: [], monero_login: [], only_onion_rendezvous: false, only_onion_makers: false, tor_all: false };
    let hidden = 0, sellers = null;
    const srv = await new Promise(ok => { const s = http.createServer(async (req, res) => {
      const u = new URL(req.url, "http://x");
      const send = (code, body, type = "application/json") => { res.writeHead(code, { "Content-Type": type + "; charset=utf-8" }); res.end(typeof body === "string" || Buffer.isBuffer(body) ? body : JSON.stringify(body)); };
      if (u.pathname === "/i18n.js") return send(200, js, "text/javascript");
      if (u.pathname === "/swaps/comprar") return send(200, fs.readFileSync(path.join(PANEL, "compra.html"), "utf8").replace("<head>", '<head>\n<script src="/i18n.js"></script>').replace('<html lang="es"', `<html lang="${lang}"`), "text/html");
      if (/^\/[\w-]+\.(css|js)$/.test(u.pathname) && fs.existsSync(path.join(PANEL, u.pathname))) return send(200, fs.readFileSync(path.join(PANEL, u.pathname), "utf8"), u.pathname.endsWith("css") ? "text/css" : "text/javascript");
      if (u.pathname === "/api/compra") {
        if (req.method === "POST") {
          let raw = ""; for await (const d of req) raw += d;
          const { password, ...b } = JSON.parse(raw); posts.push(b);
          const { action, ...rest } = b; settings = { ...settings, ...rest };
          return send(200, { ok: true, settings });
        }
        const c = api("/api/compra", u.searchParams, "GET", lang);
        return send(200, { ...c, settings, sellers_hidden: hidden, sellers: sellers || c.sellers, nodes_problem: null, monero_login: false,
          nodes: { electrum: ["ssl://electrum.example.org:50002", `tcp://${O1}:50001`], monero: "http://node.example.org:18089", monero_from: "asb", monero_why_not: null } });
      }
      const body = u.pathname.startsWith("/api/") ? api(u.pathname, u.searchParams, req.method, lang) : undefined;
      body === undefined ? send(404, {}) : send(200, body);
    }); s.listen(0, "127.0.0.1", () => ok(s)); });
    const browser = await launch();
    try {
      const url = `http://127.0.0.1:${srv.address().port}/swaps/comprar#ajustes`;
      const page = await browser.page({ width: 1200, height: 1500 });
      await page.goto(url);
      await until(page, "!!document.querySelector('[data-ncard=monero]')");
      const rows = (k) => page.eval(`[...document.querySelectorAll('[data-ncard=${k}] .lrow')].map(r => ({ v: r.querySelector('.lval').textContent, off: r.classList.contains('off'), del: !!r.querySelector('[data-ndel]'), tags: [...r.querySelectorAll('.tag')].map(t => t.textContent) }))`);
      const click = (s) => page.eval(`document.querySelector(${JSON.stringify(s)}).click()`);
      const write = (k, v) => page.eval(`(n => { n.focus(); n.value = ${JSON.stringify(v)}; n.dispatchEvent(new Event("input", { bubbles: true })); })(document.querySelector('[data-nadd=${k}]'))`);
      const add = async (k, v) => { await write(k, v); await click(`[data-naddbtn=${k}]`); };
      const err = (k) => page.eval(`(document.querySelector('#nerr-${k}') || {}).textContent || ""`);
      const canSave = () => page.eval("!document.querySelector('[data-cp=ajustes]').disabled");

      // De entrada: casillas sin marcar, los nodos del atomic_xmr (sin papelera) y nada que guardar.
      assert.deepEqual(await page.eval("[...document.querySelectorAll('#sonion,#smakers,#storall')].map(n => n.checked)"), [false, false, false]);
      assert.deepEqual((await rows("electrum")).map(r => [r.v, r.off, r.del]), [["ssl://electrum.example.org:50002", false, false], [`tcp://${O1}:50001`, true, false]]);
      assert.ok((await rows("electrum"))[0].tags.includes(dic.aj.de_asb));
      assert.deepEqual((await rows("rendezvous")).map(r => [r.v, r.del]), RV.map(v => [v, true]));
      assert.equal(await canSave(), false);
      await shot(page, "ajustes-" + lang);

      const via = async (k) => (await rows(k)).map(r => ["via_tor", "via_local", "via_directo"].filter(t => r.tags.includes(dic.aj[t])).join());
      assert.deepEqual([await via("rendezvous"), await via("electrum"), await via("monero")], [["via_tor", "via_tor"], ["via_directo", ""], ["via_directo"]]);

      // «Sólo rendezvous .onion»: solo cambian los puntos de encuentro; sin ninguno .onion, un aviso y no deja guardar.
      await click("#sonion");
      assert.deepEqual((await rows("rendezvous")).map(r => [r.off, r.tags.includes(dic.aj.ignorado)]), [[true, true], [false, false]]);
      assert.deepEqual([(await rows("electrum")).map(r => r.off), (await rows("monero")).map(r => r.off)], [[false, true], [false]]);
      assert.equal(await page.eval("document.querySelectorAll('[data-ncard] .notice').length"), 0);
      assert.equal(await canSave(), true);
      await shot(page, "ajustes-solo-rendezvous-onion-" + lang);
      await click("[data-ndel=rendezvous][data-i='1']");
      assert.ok((await page.eval("document.querySelector('[data-ncard=rendezvous]').innerText")).includes(dic.aj.falta));
      assert.equal(await canSave(), false);
      await shot(page, "ajustes-falta-onion-" + lang);
      await add("rendezvous", RV[1]);
      assert.equal(await canSave(), true);

      // Lista propia de Monero: empieza con el del atomic_xmr; se comprueba cada dirección antes de añadirla.
      await click("[data-nasb=monero]");
      assert.deepEqual((await rows("monero")).map(r => [r.v, r.off, r.del]), [["http://node.example.org:18089", false, true]]);
      for (const bad of ["nodo", "tcp://x.org:1", "http://x.org:99999", "http://corta.onion:18081", `https://${O2}:18081`, "http://node.example.org:18089"]) {
        await add("monero", bad);
        assert.notEqual(await err("monero"), "", bad);
      }
      assert.equal((await rows("monero")).length, 1);
      await add("monero", `http://${O2}:18081`);
      assert.equal(await err("monero"), "");
      assert.deepEqual((await rows("monero")).map(r => r.off), [false, true]);

      // «Usar Tor para todo»: lo de fuera por Tor y lo de la red local directo, como en is_local_host de la herramienta.
      await click("#storall");
      await click("[data-nasb=electrum]");
      for (const v of ["tcp://192.168.10.11:50001", "tcp://nodo.lan:50001", "tcp://[fd00::1]:50001", "tcp://172.31.0.1:1", "tcp://172.32.0.1:1", "ssl://milan:1"]) { await add("electrum", v); assert.equal(await err("electrum"), "", v); }
      assert.deepEqual(await via("electrum"), ["via_tor", "", "via_local", "via_local", "via_local", "via_local", "via_tor", "via_tor"]);
      assert.deepEqual([await via("rendezvous"), await via("monero")], [["", "via_tor"], ["via_tor", ""]]);
      await shot(page, "ajustes-tor-para-todo-" + lang);
      await click("[data-nasb=electrum]");
      await click("[data-ndel=monero][data-i='0']");
      assert.deepEqual((await rows("monero")).map(r => r.v), [`http://${O2}:18081`]);
      await add("rendezvous", "/dns4/mal/tcp/1"); assert.notEqual(await err("rendezvous"), "");
      await write("rendezvous", "");
      await click("#smakers");
      assert.equal(await canSave(), true);
      await shot(page, "ajustes-guardar-" + lang);
      if (lang === "en") for (const it of await collect(page)) { const hit = spanishIn(it.text); assert.ok(!hit, `${it.where}: «${hit}» en «${it.text}»`); }
      await click("[data-cp=ajustes]");
      await until(page, `document.querySelector('#cmsg').textContent.includes(${JSON.stringify(dic.aj.guardados)})`);
      assert.deepEqual(posts.at(-1), { action: "ajustes", auto_resume: true, margin_pct: "0.5", rendezvous: RV, electrum: [], monero: [`http://${O2}:18081`], only_onion_rendezvous: true, only_onion_makers: true, tor_all: true });

      // Descartar deja lo guardado; volver a los del atomic_xmr manda la lista vacía.
      await until(page, "document.querySelector('#sonion').checked && document.querySelector('[data-cp=ajustes]').disabled");
      await click("[data-ndel=rendezvous][data-i='0']"); await click("[data-cp=descartar]");
      assert.equal((await rows("rendezvous")).length, 2);
      await click("#sonion"); await click("[data-nasb=monero]"); await click("[data-cp=ajustes]");
      for (let t = 0; t < 60 && posts.length < 2; t++) await wait(50);
      assert.deepEqual([posts.length, posts[1].monero, posts[1].only_onion_rendezvous], [2, [], false]);

      // «Solo makers .onion» en la lista: cuántos se ocultan.
      hidden = 4;
      await page.goto(url.replace("#ajustes", "?x#swaps"));
      await until(page, "!!document.querySelector('#mkonion')");
      assert.match(await page.eval("document.querySelector('#mkonion').textContent"), /4/);
      await shot(page, "makers-ocultos-" + lang);
      assert.deepEqual(page.logs.filter(l => l.level === "error").map(l => l.text), []);
      await page.close();

      const movil = await browser.page({ width: 390, height: 2400 });
      await movil.goto(url);
      await until(movil, "!!document.querySelector('[data-ncard=monero]')");
      await shot(movil, "ajustes-movil-" + lang);
      assert.equal(await movil.eval("document.documentElement.scrollWidth <= innerWidth"), true, "scroll horizontal en el móvil");
      assert.deepEqual(await movil.eval("[...document.querySelectorAll('[data-ncard] .lrow')].filter(r => { const b = r.getBoundingClientRect(); return r.querySelector('.ltit').offsetWidth < 60 || [...r.children].some(n => n.getBoundingClientRect().right > b.right + 1); }).map(r => r.innerText)"), [], "filas cortadas en el móvil");
    } finally { await browser.close(); srv.close(); }
  });
}
