// Swaps → Contabilidad en un Firefox sin ventana, en español y en inglés: menú, resumen, tabla, filtros, enlace del CSV,
// páginas, «sin precio» y móvil. Con I18N_SHOTS=<carpeta> guarda capturas. Sin Firefox, se salta.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { execFileSync } = require("node:child_process");
const { api, setPython } = require("./fixtures/i18n_api.cjs");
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

for (const lang of ["es", "en"]) {
  run(`contabilidad (${lang})`, { timeout: 120000 }, async () => {
    const js = execFileSync("python3", ["-c", PY, ROOT, lang]);
    setPython(lang, JSON.parse(execFileSync("python3", [path.join(__dirname, "fixtures/i18n_api_py.py"), lang], { encoding: "utf8", maxBuffer: 1 << 26 })));
    const dic = JSON.parse(fs.readFileSync(path.join(PANEL, "i18n", lang + ".json"), "utf8")).conta;
    const asked = [];
    const srv = await new Promise(ok => { const s = http.createServer((req, res) => {
      const u = new URL(req.url, "http://x");
      const send = (code, body, type = "application/json") => { res.writeHead(code, { "Content-Type": type + "; charset=utf-8" }); res.end(typeof body === "string" || Buffer.isBuffer(body) ? body : JSON.stringify(body)); };
      if (u.pathname === "/i18n.js") return send(200, js, "text/javascript");
      if (u.pathname === "/swaps/contabilidad") return send(200, fs.readFileSync(path.join(PANEL, "contabilidad.html"), "utf8").replace("<head>", '<head>\n<script src="/i18n.js"></script>').replace('<html lang="es"', `<html lang="${lang}"`), "text/html");
      if (/^\/[\w-]+\.(css|js)$/.test(u.pathname) && fs.existsSync(path.join(PANEL, u.pathname))) return send(200, fs.readFileSync(path.join(PANEL, u.pathname), "utf8"), u.pathname.endsWith("css") ? "text/css" : "text/javascript");
      const body = u.pathname.startsWith("/api/") ? api(u.pathname, u.searchParams, req.method, lang) : undefined;
      if (u.pathname === "/api/contabilidad") {
        asked.push(u.search);
        const pag = +(u.searchParams.get("pag") || 0), empty = u.searchParams.get("tipo") === "castigo";
        return send(200, { ...body, pages: 3, page: pag, ...(empty ? { rows: [], total: 0, pages: 1 } : {}) });
      }
      body === undefined ? send(404, {}) : send(200, body);
    }); s.listen(0, "127.0.0.1", () => ok(s)); });
    const browser = await launch();
    try {
      const base = `http://127.0.0.1:${srv.address().port}/swaps/contabilidad`;
      const page = await browser.page({ width: 1360, height: 1900 });
      await page.goto(base);
      await until(page, "document.querySelectorAll('#tbl tbody tr').length > 15");
      const txt = await page.eval("document.querySelector('main').innerText");
      // Menú: Contabilidad está y es la activa; Estadísticas ya no
      const menu = JSON.parse(await page.eval("JSON.stringify([...document.querySelectorAll('#nav a')].map(a => [a.getAttribute('href'), a.classList.contains('active')]))"));
      assert.ok(menu.some(([h, on]) => h === "/swaps/contabilidad" && on));
      assert.ok(!menu.some(([h]) => h === "/swaps/estadisticas"));
      for (const t of ["interna", "venta", "compra", "retirada", "ingreso", "deposito", "comision"]) assert.ok(txt.includes(dic.tipo[t]), "falta la fila: " + t);
      assert.ok(txt.includes(dic.nota.guess) && txt.includes(dic.nota.virtual) && txt.includes(dic.nota.pending));
      assert.ok(!/NaN|undefined|null/.test(txt), "valores sin formato");
      assert.match(await page.eval("document.querySelector('#tbl a[target=_blank]').href"), /^https?:\/\/.+\/[0-9a-f]{64}$/);
      await shot(page, `contabilidad-${lang}`);
      // Filtro: a la URL, a la API y al CSV; cambiar de filtro vuelve a la primera página
      await page.eval("document.querySelector('[data-pag=\"1\"]').click()");
      await until(page, "location.search.includes('pag=1')");
      await page.eval("(() => { const s = document.querySelector('#f-moneda'); s.value = 'xmr'; s.dispatchEvent(new Event('change', { bubbles: true })); })()");
      await until(page, "document.querySelector('#csv').href.includes('moneda=xmr')");
      assert.ok(!(await page.eval("location.search")).includes("pag="));
      assert.ok(asked.at(-1).includes("moneda=xmr") && /tz=-?\d+/.test(asked.at(-1)));
      assert.match(await page.eval("document.querySelector('#csv').getAttribute('href')"), /^\/api\/contabilidad\.csv\?p=30d&moneda=xmr&tz=/);
      // Sin filas
      await page.eval("(() => { const s = document.querySelector('#f-tipo'); s.value = 'castigo'; s.dispatchEvent(new Event('change', { bubbles: true })); })()");
      await until(page, "!!document.querySelector('.ct-empty')");
      await page.eval("document.querySelector('[data-all]').click()");
      await until(page, "location.search === '?p=todo' && document.querySelectorAll('#tbl tbody tr').length > 15");
      assert.ok((await page.eval("document.querySelector('#tbl').innerText")).includes(dic.sin_precio));
      // A medida
      await page.eval("document.querySelector('[data-p=custom]').click()");
      await until(page, "!document.querySelector('#custom').hidden && /desde=\\d{4}-\\d\\d-\\d\\d&hasta=/.test(location.search)");
      if (lang === "en") {
        const bad = spanishIn ? JSON.parse(await page.eval("JSON.stringify([document.querySelector('main').innerText])")).flatMap(t => spanishIn(t) || []) : [];
        assert.deepEqual(bad, []);
      }
      assert.deepEqual(page.logs.filter(l => l.level === "error" || /i18n: falta/.test(l.text || "")).map(l => l.text), []);
      const phone = await browser.page({ width: 390, height: 1800 });
      await phone.goto(base);
      await until(phone, "document.querySelectorAll('#tbl tbody tr').length > 15");
      assert.ok(await phone.eval("document.documentElement.scrollWidth <= innerWidth"), "se desborda en el móvil");
      await shot(phone, `contabilidad-movil-${lang}`);
    } finally { await browser.close(); srv.close(); }
  });
}
