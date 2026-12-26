// Logo de Atomic Market en un Firefox sin ventana, con las páginas y los iconos servidos por el panel de verdad
// (tests/fixtures/logos_server.py) y el resto de la API sintética: selector de Configuración → Panel → General, cabecera,
// página de entrar y pestaña con cada logo, en modo claro, oscuro y móvil, es/en. I18N_SHOTS=<carpeta> guarda capturas.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { spawn, execFileSync } = require("node:child_process");
const { api, setPython } = require("./fixtures/i18n_api.cjs");
const { launch, findFirefox } = require("./firefox_bidi.cjs");
const { spanishIn } = require("./i18n_detect.cjs");

const run = findFirefox() ? test : test.skip;
const SHOTS = process.env.I18N_SHOTS;
const wait = (ms) => new Promise(r => setTimeout(r, ms));
async function until(page, expr, ms = 8000) {
  for (let t = 0; t < ms; t += 100) { if (await page.eval(expr)) return; await wait(100); }
  assert.fail("no llega: " + expr);
}
const LOGOS = ["atomo", "intercambio", "hexagono", "monero", "ninguno"];
const COLORS = { dark: { market: "rgb(230, 232, 236)", pref: 0 }, light: { market: "rgb(28, 31, 36)", pref: 1 } };
const HEAD = `(() => { const h = document.querySelector("h1"), s = h.querySelector("svg.logo"), b = s && s.getBoundingClientRect();
  const icon = document.querySelector('link[type="image/svg+xml"]').getAttribute("href");
  return { text: h.textContent, atomic: getComputedStyle(h.querySelector("span")).color, market: getComputedStyle(h).color,
    n: h.querySelectorAll("svg").length, w: b ? b.width : 0, h: b ? b.height : 0, left: !b || b.right <= h.querySelector("span").getBoundingClientRect().left, icon,
    stroke: s ? getComputedStyle(s.querySelector("[stroke]")).stroke : null, lines: h.getBoundingClientRect().height,
    wide: document.documentElement.scrollWidth > innerWidth }; })()`;

function check(d, logo, mode, where) {
  const w = `${where} ${logo} ${mode}`;
  assert.equal(d.text, "Atomic Market", w);
  assert.equal(d.atomic, "rgb(242, 104, 34)", w + ": Atomic en naranja");
  assert.equal(d.market, COLORS[mode].market, w + ": Market con el color del texto");
  assert.equal(d.icon, "/favicon.svg?l=" + logo, w);
  assert.equal(d.wide, false, w + ": scroll horizontal");
  assert.ok(d.lines < 45, w + ": el título ocupa una línea");
  if (logo === "ninguno") return assert.equal(d.n, 0, w);
  assert.deepEqual([d.n, d.w, d.h, d.left], [1, 30, 30, true], w);
  assert.equal(d.stroke, logo === "monero" ? "rgb(0, 0, 0)" : "rgb(242, 104, 34)", w);
}

for (const [lang, mode] of [["es", "dark"], ["en", "light"]]) {
  run(`logos (${lang}, ${mode})`, { timeout: 180000 }, async () => {
    setPython(lang, JSON.parse(execFileSync("python3", [path.join(__dirname, "fixtures/i18n_api_py.py"), lang], { encoding: "utf8", maxBuffer: 1 << 26 })));
    const py = spawn("python3", [path.join(__dirname, "fixtures/logos_server.py"), lang], { stdio: ["ignore", "pipe", "inherit"] });
    const port = await new Promise((ok, bad) => { py.stdout.once("data", d => ok(+d)); py.once("exit", () => bad(new Error("no arranca el panel"))); });
    const state = { logo: "intercambio", logos: [], fail: false };
    state.logos = JSON.parse(execFileSync("python3", ["-c", "import sys,json; sys.path.insert(0,sys.argv[1]); import logos; print(json.dumps(logos.choices()))", path.join(__dirname, "../panel")]));
    const srv = http.createServer((req, res) => {
      const u = new URL(req.url, "http://x");
      const json = (code, b) => { res.writeHead(code, { "Content-Type": "application/json; charset=utf-8" }); res.end(JSON.stringify(b)); };
      if (u.pathname.startsWith("/api/") && !(u.pathname === "/api/ajustes" && req.method === "POST")) {
        const b = api(u.pathname, u.searchParams, req.method, lang);
        return b === undefined ? json(404, {}) : json(200, u.pathname === "/api/ajustes" ? { ...b, logo: state.logo, logos: state.logos } : b);
      }
      if (req.method === "POST" && state.fail) { req.resume(); return json(400, { error: "<b>no</b>" }); }
      const up = http.request({ port, host: "127.0.0.1", path: req.url, method: req.method, headers: req.headers }, r => {
        const parts = []; r.on("data", d => parts.push(d)); r.on("end", () => {
          const b = Buffer.concat(parts);
          if (req.method === "POST" && r.statusCode === 200) state.logo = JSON.parse(b).logo;
          res.writeHead(r.statusCode, r.headers); res.end(b);
        });
      });
      req.pipe(up);
    });
    await new Promise(ok => srv.listen(0, "127.0.0.1", ok));
    const base = `http://127.0.0.1:${srv.address().port}`;
    const browser = await launch({ prefs: { "layout.css.prefers-color-scheme.content-override": COLORS[mode].pref } });
    const shot = (page, name) => SHOTS && (fs.mkdirSync(SHOTS, { recursive: true }), page.screenshot(path.join(SHOTS, `logo-${name}-${lang}-${mode}.png`)));
    try {
      const page = await browser.page({ width: 1360, height: 900 }, SHOTS ? 2 : 1);
      await page.goto(base + "/panel#general");
      await until(page, "document.querySelectorAll('input[name=logo]').length === 5");
      assert.equal(await page.eval("document.querySelector('input[name=logo]:checked').value"), "intercambio");
      check(await page.eval(HEAD), "intercambio", mode, "panel");
      const names = await page.eval("[...document.querySelectorAll('.logos label')].map(l => l.innerText.trim())");
      assert.deepEqual(names, lang === "es" ? ["Átomo", "Intercambio", "Hexágono", "Monero (clásico)", "—\nSin logo"] : ["Atom", "Swap", "Hexagon", "Monero (classic)", "—\nNo logo"]);
      const card = await page.eval("document.querySelector('.logos').closest('.card').innerText");
      if (lang === "en") assert.ok(!spanishIn(card), card);
      for (const logo of LOGOS) {
        // En Configuración cambia al momento, sin recargar.
        await page.eval(`document.querySelector('input[name=logo][value=${logo}]').click()`);
        await until(page, `document.querySelector('link[type="image/svg+xml"]').getAttribute("href") === "/favicon.svg?l=${logo}" && !document.querySelector('input[name=logo]').disabled`);
        assert.equal(state.logo, logo);
        check(await page.eval(HEAD), logo, mode, "panel");
        await shot(page, "panel-" + logo);
        const links = await page.eval("[...document.querySelectorAll('link[rel*=icon]')].map(l => l.getAttribute('href'))");
        assert.equal(links.length, 3);
        // El icono se decodifica en el navegador y no está vacío ni a 16 px.
        for (const l of links) assert.ok(await page.eval(`(async () => { const i = new Image(); i.src = ${JSON.stringify(l)}; await i.decode();
          const c = document.createElement("canvas"); c.width = c.height = 16; const x = c.getContext("2d"); x.drawImage(i, 0, 0, 16, 16);
          const p = x.getImageData(0, 0, 16, 16).data; let n = 0; for (let k = 0; k < p.length; k += 4) if (p[k] > 180 && p[k + 2] < 90) n++; return n > 15; })()`), l);
        for (const [route, vp] of [["/login", { width: 1000, height: 600 }], ["/login", { width: 390, height: 700 }], ["/", { width: 1360, height: 900 }], ["/panel", { width: 390, height: 900 }]]) {
          const p = await browser.page(vp, SHOTS ? 2 : 1);
          await p.goto(base + route);
          await wait(route === "/login" ? 100 : 700);
          check(await p.eval(HEAD), logo, mode, `${route} ${vp.width}`);
          await shot(p, `${route.slice(1) || "estado"}-${vp.width}-${logo}`);
          await p.close();
        }
      }
      // Si el servidor lo rechaza, vuelve al que estaba y el error sale como texto.
      state.fail = true;
      await page.eval("document.querySelector('input[name=logo][value=atomo]').click()");
      await until(page, "document.querySelector('#m-logo').textContent === '<b>no</b>'");
      assert.equal(await page.eval("document.querySelector('input[name=logo]:checked').value"), "ninguno");
      check(await page.eval(HEAD), "ninguno", mode, "panel tras error");
    } finally { await browser.close(); srv.close(); py.kill(); }
  });
}
