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
  "/panel": "panel.html",
  "/config": "config.html",
  "/logs": "logs.html",
  "/updates": "updates.html",
  "/avisos": "avisos.html",
  "/avisos/panel": "avisos-panel.html",
  "/swaps/comprar": "compra.html",
};
// Lo que se abre de cada página (el #hash: un swap abierto, cada pestaña…); si no está, solo la página tal cual.
const VISTAS = { "/swaps": ["#swap=" + SWAP_OPEN], "/config": ["", "#editar", "#toml", "#backup"],
  "/panel": ["#general", "#explorador", "#web", "#https", "#backups"], "/avisos": ["#avisos", "#configuracion"],
  "/swaps/comprar": ["#swaps", "#xmr", "#btc", "#tx", "#ajustes"] };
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

// ---------------------------------------------------------------- detector de español
const ES_CHARS = /[áéíóúñ¿¡]/i;
const ES_WORDS = new Set(("de del la las los el en y con sin por para que una uno hace más está están son es se al lo su sus ahora cada " +
  "desde hasta todo toda nada también pero como mientras cuando donde aquí ningún ninguno ninguna días hoy ayer semana mes año " +
  "precio saldo oferta cartera nodo cobro dirección conexión conexiones actualizado datos detalle estado completados " +
  "reembolsados castigados abortados periodo últimos última último mercado tu tus").split(/\s+/).filter(Boolean));
// Textos que no son del panel o son nombres propios: se quitan antes de mirar.
const WHITELIST = [/\bEspañol\b/g, /\batomic_xmr\b/g, /\batomic_btc\b/g, /Atomic Market/g];
function spanishIn(text) {
  let t = String(text || "");
  WHITELIST.forEach(rx => { t = t.replace(rx, " "); });
  if (ES_CHARS.test(t)) return t.match(/\S*[áéíóúñ¿¡]\S*/i)[0];
  const w = t.toLowerCase().split(/[^a-záéíóúñü]+/).find(x => ES_WORDS.has(x));
  return w || null;
}

// En la página: los textos visibles (nodos de texto con caja) y los atributos que se leen, sin lo que no es del panel.
async function collect(page) {
  return page.eval(`(() => {
    const skip = (el) => el.closest(".mono, code, pre, .langsel, .logl .detail, .grid-detail, [data-no-i18n], script, style, svg");
    const out = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const el = n.parentElement, txt = n.nodeValue.trim();
      if (!txt || !el || skip(el)) continue;
      const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
      if (!r.width || !r.height || cs.visibility === "hidden" || cs.display === "none") continue;
      out.push({ where: el.tagName.toLowerCase() + (el.className && typeof el.className === "string" ? "." + el.className.split(" ")[0] : ""), text: txt });
    }
    document.querySelectorAll("[title],[aria-label],[placeholder]").forEach(el => {
      if (skip(el)) return;
      for (const a of ["title", "aria-label", "placeholder"]) {
        const v = el.getAttribute(a);
        if (v && v.trim()) out.push({ where: el.tagName.toLowerCase() + "[" + a + "]", text: v.trim() });
      }
    });
    out.push({ where: "title", text: document.title });
    return out;
  })()`);
}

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
            assert.equal(await page.eval("document.documentElement.lang"), lang, `${file}: <html lang>`);
            assert.equal(await page.eval("document.documentElement.classList.contains('i18n-wait')"), false);
            const errors = page.logs.filter(l => l.level === "error" || /i18n: falta/.test(l.text || "")).map(l => l.text);
            if (errors.length) problems.push(`${lang} ${file}: errores: ${errors.join(" | ")}`);
            const items = await collect(page);
            assert.ok(items.length > 20, `${file}: la página no se ha pintado`);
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
