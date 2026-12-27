// Páginas traducidas, de verdad en un navegador (Firefox sin ventana, por WebDriver BiDi: tests/firefox_bidi.cjs): se sirven las páginas
// como lo hace el panel (con /i18n.js el primero en <head> y el lang del idioma elegido) y la API con datos
// sintéticos (tests/fixtures/i18n_api.cjs). En inglés falla si queda texto visible en español (o en un title,
// aria-label o placeholder) que no pase por data-i18n / T(): acentos, ñ, ¿, ¡ o palabras típicas del español.
// Lista blanca: nombres propios y lo que no es del panel (direcciones, Peer ID, mensajes del atomic_xmr…).
// En español, las mismas páginas no pueden enseñar texto en inglés propio del diccionario (p. ej. «Status»).
// Con I18N_SHOTS=<carpeta> guarda capturas de cada página en los dos idiomas (prueba visual).
// Si no hay Firefox en la máquina, se salta.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { execFileSync } = require("node:child_process");
const { api, setPython, SWAP_OPEN } = require("./fixtures/i18n_api.cjs");

const { launch, findFirefox } = require("./firefox_bidi.cjs");

const PANEL = path.join(__dirname, "../panel");
// Página → ruta. Añade aquí cada página que se traduzca (ver panel/i18n/README.md).
const PAGINAS_TRADUCIDAS = {
  "/": "index.html",
  "/swaps": "swaps.html",
  "/swaps/estadisticas": "swaps-estadisticas.html",
  "/swaps/contabilidad": "contabilidad.html",
  "/config/panel": "panel.html",
  "/config/atomic-xmr": "config.html",
  "/config/nodo-cripto": "nodo-cripto.html",
  "/logs": "logs.html",
  "/updates": "updates.html",
  "/avisos": "avisos.html",
  "/avisos/panel": "avisos-panel.html",
  "/swaps/comprar": "compra.html",
  "/login": "login.html",
  "/mercado": "mercado.html",
  "/precios": "precios.html",
  "/nodo": "node.html",
  "/identidad": "identity.html",
  "/red": "conexiones.html",
  "/wallets": "wallets.html",
};
// Páginas con poco texto (por defecto se exigen más de 20 textos para dar la página por pintada).
const MIN_TEXTOS = { "/login": 6 };
// Lo que se abre de cada página (el #hash: un swap abierto, cada pestaña…); si no está, solo la página tal cual.
const VISTAS = { "/swaps": ["#swap=" + SWAP_OPEN], "/config/atomic-xmr": ["", "#editar", "#toml", "#backup"],
  "/config/panel": ["#general", "#explorador", "#web", "#https", "#backups", "#nas", "#restaurar"], "/avisos": ["#avisos", "#configuracion"],
  "/swaps/comprar": ["#swaps", "#xmr", "#btc", "#tx", "#ajustes"], "/mercado": ["#makers", "#precios"],
  "/precios": ["#precios", "#config"],
  "/identidad": ["#generar", "#mineria", "#guardadas", "#carteras", "#rotacion", "#copias"],
  "/red": ["", "#logs", "#onion", "#info", "#nym"],
  "/wallets": ["#general", "#carteras", "#libreta", "#exportar"] };
// Lo que se pulsa en una vista antes de mirarla (ramas que solo salen tras un botón), por «ruta#hash».
const PULSAR = { "/red#info": '[data-iact="ext"]', "/red#nym": '[data-nact="ip"]' };
const SHARED = ["/style.css", "/nav.js", "/charts.js", "/timeline.js", "/favicon.svg"];

const flat = (tree, prefix = "", out = {}) => {
  for (const [k, v] of Object.entries(tree)) {
    if (k[0] === "_") continue;
    if (v && typeof v === "object" && !Array.isArray(v) && !("other" in v)) flat(v, prefix + k + ".", out);
    else out[prefix + k] = v;
  }
  return out;
};
const dict = (lang) => JSON.parse(fs.readFileSync(path.join(PANEL, "i18n", lang + ".json"), "utf8"));

// Lo mismo que panel.py: i18n_js() y page_html().
function i18nJs(lang) {
  const own = dict(lang), meta = own._meta;
  const merged = { ...flat(dict("es")), ...flat(own) };
  const setup = { lang, locale: meta.locale, dict: merged,
    langs: ["es", "en"].map(c => ({ code: c, name: dict(c)._meta.name, locale: dict(c)._meta.locale })) };
  return fs.readFileSync(path.join(PANEL, "i18n.js"), "utf8") + "\nI18N.setup(" + JSON.stringify(setup).replace(/<\//g, "<\\/") + ");\nI18N.boot();\n";
}
function pageHtml(file, lang) {
  let html = fs.readFileSync(path.join(PANEL, file), "utf8");
  if (!html.includes('<script src="/i18n.js"></script>')) html = html.replace("<head>", '<head>\n<script src="/i18n.js"></script>');
  return html.replace('<html lang="es" data-i18n-ready>', `<html lang="${lang}" data-i18n-ready>`);
}

function serve(lang) {
  const srv = http.createServer((req, res) => {
    const u = new URL(req.url, "http://x");
    const send = (code, body, type) => { res.writeHead(code, { "Content-Type": type }); res.end(body); };
    if (u.pathname === "/i18n.js") return send(200, i18nJs(lang), "text/javascript; charset=utf-8");
    if (PAGINAS_TRADUCIDAS[u.pathname]) return send(200, pageHtml(PAGINAS_TRADUCIDAS[u.pathname], lang), "text/html; charset=utf-8");
    if (SHARED.includes(u.pathname)) {
      const type = u.pathname.endsWith(".css") ? "text/css" : u.pathname.endsWith(".svg") ? "image/svg+xml" : "text/javascript";
      return send(200, fs.readFileSync(path.join(PANEL, u.pathname.slice(1))), type + "; charset=utf-8");
    }
    if (u.pathname.startsWith("/api/")) {
      const body = api(u.pathname, u.searchParams, req.method, lang);
      return body === undefined ? send(404, "{}", "application/json") : send(200, JSON.stringify(body), "application/json; charset=utf-8");
    }
    send(404, "", "text/plain");
  });
  return new Promise(ok => srv.listen(0, "127.0.0.1", () => ok(srv)));
}

const { spanishIn, collect } = require("./i18n_detect.cjs");

// Todas las páginas del panel (PAGES de panel/panel.py) están traducidas: en la lista de arriba y con data-i18n-ready.
test("todas las páginas del panel están traducidas", () => {
  const src = fs.readFileSync(path.join(PANEL, "panel.py"), "utf8");
  const block = src.match(/^PAGES = \{([\s\S]*?)\}/m)[1];
  const pages = {};
  for (const m of block.matchAll(/"([^"]+)":\s*"([^"]+\.html)"/g)) pages[m[1]] = m[2];
  assert.ok(Object.keys(pages).length >= 15, "no se ha leído PAGES de panel.py");
  const files = new Set(Object.values(PAGINAS_TRADUCIDAS));
  const missing = Object.entries(pages).filter(([r, f]) => !PAGINAS_TRADUCIDAS[r] && !files.has(f)).map(([r]) => r);
  assert.deepEqual(missing, [], "páginas sin traducir (añádelas a PAGINAS_TRADUCIDAS)");
  const notReady = [...new Set(Object.values(pages))].filter(f => !fs.readFileSync(path.join(PANEL, f), "utf8").includes('<html lang="es" data-i18n-ready>'));
  assert.deepEqual(notReady, [], "páginas sin data-i18n-ready");
});

const run = findFirefox() ? test : test.skip;

run("páginas traducidas: en inglés no queda texto en español, en español sale el español", { timeout: 300000 }, async () => {
  for (const lang of ["en", "es"])   // /api/swaps y estadísticas: hechos por el panel (Python) en ese idioma
    setPython(lang, JSON.parse(execFileSync("python3", [path.join(__dirname, "fixtures/i18n_api_py.py"), lang], { encoding: "utf8", maxBuffer: 1 << 26 })));
  const browser = await launch();
  const shots = process.env.I18N_SHOTS;
  if (shots) fs.mkdirSync(shots, { recursive: true });
  const problems = [];
  try {
    for (const lang of ["en", "es"]) {
      const srv = await serve(lang);
      const base = `http://127.0.0.1:${srv.address().port}`;
      try {
        for (const [route] of Object.entries(PAGINAS_TRADUCIDAS).filter(([r]) => !process.env.I18N_PAGES || process.env.I18N_PAGES.split(",").includes(r))) {
          for (const hash of VISTAS[route] || [""]) {
            const file = PAGINAS_TRADUCIDAS[route] + hash.replace(/=.*/, "");
            const page = await browser.page({ width: 1360, height: 900 }, shots ? 2 : 1);
            await page.goto(base + route + hash);
            await new Promise(r => setTimeout(r, 2000));
            if (PULSAR[route + hash]) {
              await page.eval(`document.querySelector(${JSON.stringify(PULSAR[route + hash])}).click()`);
              await new Promise(r => setTimeout(r, 800));
            }
            assert.equal(await page.eval("document.documentElement.lang"), lang, `${file}: <html lang>`);
            assert.equal(await page.eval("document.documentElement.classList.contains('i18n-wait')"), false);
            const errors = page.logs.filter(l => l.level === "error" || /i18n: falta/.test(l.text || "")).map(l => l.text);
            if (errors.length) problems.push(`${lang} ${file}: errores: ${errors.join(" | ")}`);
            const items = await collect(page);
            assert.ok(items.length > (MIN_TEXTOS[route] || 20), `${file}: la página no se ha pintado (${items.length} textos)`);
            if (lang === "en") {
              for (const it of items) {
                const hit = spanishIn(it.text);
                if (hit) problems.push(`en ${file} ${it.where}: «${hit}» en «${it.text.slice(0, 140)}»`);
              }
            } else {
              const all = items.map(i => i.text).join("\n");
              for (const en of ["Status", "Your offer", "Settings", "in progress", "Loading…"]) {
                if (all.includes(en)) problems.push(`es ${file}: texto en inglés «${en}»`);
              }
            }
            if (shots) await page.screenshot(path.join(shots, `${file.replace(".html", "").replace("#", "-")}-${lang}.png`));
            await page.close();
          }
        }
      } finally {
        srv.close();
      }
    }
  } finally {
    await browser.close();
  }
  assert.deepEqual(problems, []);
});
