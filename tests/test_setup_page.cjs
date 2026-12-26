// Asistente de instalación (deploy/setup.html tal como lo sirve deploy/firstboot.py) en un Firefox sin ventana
// (tests/firefox_bidi.cjs): idioma inicial el del navegador, en inglés no queda texto en español (también lo
// plegado de «Confirmaciones…», los mensajes y los title/aria-label/placeholder), el selector cambia los textos sin
// recargar (el token del enlace ya no está en la dirección) y el alta manda el idioma elegido al servidor.
// Si no hay Firefox en la máquina, se salta.
const assert = require("node:assert/strict");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { execFileSync } = require("node:child_process");
const { launch, findFirefox } = require("./firefox_bidi.cjs");
const { spanishIn, collect } = require("./i18n_detect.cjs");

// La página la hace firstboot.page() (con un tomlkit vacío si no está instalado: aquí no hace falta).
const PAGE_PY = `
import sys, types
try:
    import tomlkit
except ImportError:
    m = types.ModuleType("tomlkit"); m.exceptions = types.SimpleNamespace(TOMLKitError=Exception); sys.modules["tomlkit"] = m
sys.path.insert(0, sys.argv[1])
import firstboot
sys.stdout.buffer.write(firstboot.page(sys.argv[2] or None))
`;
const pageFor = (acceptLanguage) => execFileSync("python3", ["-I", "-c", PAGE_PY, path.join(__dirname, "../deploy"), acceptLanguage || ""]);

function serve(state) {
  const srv = http.createServer((req, res) => {
    const send = (code, body, type, field) => { res.writeHead(code, { "Content-Type": type, ...(field ? { "X-Setup-Field": field } : {}) }); res.end(body); };
    if (req.method === "GET" && req.url === "/") {
      state.accept.push(req.headers["accept-language"] || "");
      return send(200, pageFor(state.forceAccept ?? req.headers["accept-language"]), "text/html; charset=utf-8");
    }
    if (req.method === "POST" && req.url === "/token") {
      return send(req.headers["x-setup"] === state.token ? 200 : 403, "", "text/plain");
    }
    if (req.method === "POST" && req.url === "/setup") {
      let body = "";
      req.on("data", d => { body += d; });
      req.on("end", () => {
        state.posts.push({ headers: req.headers, body: JSON.parse(body) });
        if (state.reject) return send(400, state.reject, "text/plain; charset=utf-8", state.field);
        send(200, "Configuration saved.", "text/plain; charset=utf-8");
      });
      return;
    }
    if (req.url === "/login") return send(state.loginReady ? 200 : 503, "", "text/plain");
    send(404, "", "text/plain");
  });
  return new Promise(ok => srv.listen(0, "127.0.0.1", () => ok(srv)));
}

const run = findFirefox() ? test : test.skip;

run("asistente de instalación: idioma del navegador, nada en español en inglés, selector y alta con el idioma", { timeout: 180000 }, async () => {
  const state = { token: "token-de-prueba", accept: [], posts: [], forceAccept: null, reject: null, loginReady: false };
  const srv = await serve(state);
  const base = `http://127.0.0.1:${srv.address().port}`;
  const browser = await launch();
  const problems = [];
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const check = async (page, lang, what, min = 40) => {
    assert.equal(await page.eval("document.documentElement.lang"), lang, what + ": <html lang>");
    const items = await collect(page);
    assert.ok(items.length > min, `${what}: la página no se ha pintado (${items.length} textos)`);
    for (const it of items) {
      if (lang === "en") {
        const hit = spanishIn(it.text);
        if (hit) problems.push(`${what} ${it.where}: «${hit}» en «${it.text.slice(0, 140)}»`);
      } else if (/\b(Passwords|Generate|Initial offer|Save and open)\b/.test(it.text)) {
        problems.push(`${what} ${it.where}: inglés en «${it.text}»`);
      }
    }
  };
  try {
    // 1) Navegador en inglés (Accept-Language en-US): sale en inglés.
    state.forceAccept = "en-US,en;q=0.5";
    let page = await browser.page({ width: 1200, height: 2400 });
    await page.goto(base + "/#token-de-prueba");
    await page.eval("document.querySelector('details').open = true");
    assert.equal(await page.eval("document.title"), "Set up Atomic Market");
    assert.equal(await page.eval("location.hash"), "");
    assert.equal(await page.eval("getComputedStyle(document.querySelector('.lang')).display !== 'none'"), true, "selector visible");
    assert.deepEqual(await page.eval("[...document.querySelectorAll('#lang option')].map(o => o.value + ':' + o.textContent)"),
      ["es:Español", "en:English"]);
    assert.equal(await page.eval("document.getElementById('lang').value"), "en");
    // Mensajes de la página: «generada» y luego un error del servidor (en inglés, con el idioma en la cabecera).
    await page.eval("document.querySelector('.generate[aria-controls=password]').click()");
    assert.equal(await page.eval("document.getElementById('msg').textContent"), "Password generated. Copy it and store it before you continue.");
    await check(page, "en", "en");
    const errores = page.logs.filter(l => l.level === "error").map(l => l.text);
    assert.deepEqual(errores, []);

    // 2) Cambiar a español sin recargar: todo en español, y el mensaje también.
    await page.eval("(s => { s.value = 'es'; s.dispatchEvent(new Event('change')); })(document.getElementById('lang'))");
    assert.equal(await page.eval("document.title"), "Configurar Atomic Market");
    assert.equal(await page.eval("document.getElementById('msg').textContent"), "Contraseña generada. Cópiala y guárdala antes de seguir.");
    assert.equal(state.accept.length, 1, "cambiar de idioma no recarga la página");
    await check(page, "es", "es");

    // 3) De vuelta a inglés y alta: el servidor recibe lang=en (cuerpo y cabecera) y su error sale tal cual.
    await page.eval("(s => { s.value = 'en'; s.dispatchEvent(new Event('change')); })(document.getElementById('lang'))");
    // La contraseña generada queda a la vista y repetida. Con otra distinta no se envía nada y el error va en su campo.
    assert.equal(await page.eval("document.getElementById('password').type"), "text");
    await page.eval("(window.good = pw2.value, pw2.value = 'otra')");
    await page.eval("document.querySelector('#save').click()");
    assert.equal(await page.eval("document.getElementById('err-password2').textContent"), "The two passwords do not match.");
    assert.equal(state.posts.length, 0);
    await page.eval("pw2.value = good");
    state.field = "password";
    state.reject = "The panel password must have between 12 and 256 printable characters.";
    await page.eval("document.querySelector('#save').click()");
    for (let i = 0; i < 50 && !state.posts.length; i++) await sleep(100);
    await sleep(300);
    assert.equal(state.posts.length, 1);
    assert.equal(state.posts[0].body.lang, "en");
    assert.equal(state.posts[0].headers["x-setup-lang"], "en");
    assert.equal(state.posts[0].headers["x-setup"], "token-de-prueba");
    assert.equal(await page.eval("document.getElementById('err-password').textContent"), state.reject);
    assert.equal("rpc" in state.posts[0].body, false);
    state.reject = null;
    state.loginReady = false;
    await page.eval("document.querySelector('#save').click()");
    for (let i = 0; i < 50 && state.posts.length < 2; i++) await sleep(100);
    await sleep(300);
    assert.equal(await page.eval("document.getElementById('donemsg').textContent"), "Starting the panel. It will open by itself in a few seconds…");
    assert.equal(await page.eval("document.getElementById('setup').hidden && !document.getElementById('done').hidden"), true);
    await page.close();

    // Sin token, o con uno que no vale: se explica cómo sacar el enlace y se puede pegar. Al recargar no se pierde.
    page = await browser.page({ width: 390, height: 1600 });
    await page.goto(base + "/#caducado");
    await sleep(300);
    assert.equal(await page.eval("document.getElementById('setup').hidden && !document.getElementById('nolink').hidden"), true);
    assert.equal(await page.eval("document.getElementById('linkmsg').textContent"), "That link is not valid. Copy it in full from the installer.");
    await check(page, "en", "en sin enlace", 10);
    await page.eval("(document.getElementById('link').value = 'https://192.168.1.5:8443/#token-de-prueba', document.querySelector('#linkform [type=submit]').click())");
    await sleep(300);
    assert.equal(await page.eval("document.getElementById('setup').hidden"), false);
    await page.goto(base + "/");
    await sleep(300);
    assert.equal(await page.eval("document.getElementById('setup').hidden"), false, "recargar no pierde el token");
    assert.equal(await page.eval("document.documentElement.scrollWidth <= innerWidth"), true, "sin scroll horizontal en el móvil");
    // Con config.toml se esconde lo demás.
    await page.eval("document.querySelector('[name=modo][value=toml]').click()");
    assert.equal(await page.eval("getComputedStyle(document.getElementById('limits')).display"), "none");
    await page.close();

    // 4) Navegador en español (o en otro idioma que no sea inglés): sale en español.
    for (const al of ["es-ES,es;q=0.9", "de-DE"]) {
      state.forceAccept = al;
      page = await browser.page({ width: 1200, height: 2400 });
      await page.goto(base + "/#token-de-prueba");
      await sleep(300);
      await page.eval("document.querySelector('details').open = true");
      await check(page, "es", "es (" + al + ")");
      await page.close();
    }
  } finally {
    await browser.close();
    srv.close();
  }
  assert.deepEqual(problems, []);
});
