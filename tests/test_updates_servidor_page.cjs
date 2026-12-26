// Updates → engranaje, en un Firefox sin ventana y contra el panel y el servidor local de verdad (en 127.0.0.1, ver
// fixtures/updates_server.py): elegir, probar, guardar con la contraseña, errores y volver a GitHub. es/en, claro/oscuro y móvil.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const net = require("node:net");
const path = require("node:path");
const test = require("node:test");
const { spawn } = require("node:child_process");
const { launch, findFirefox } = require("./firefox_bidi.cjs");
const { spanishIn } = require("./i18n_detect.cjs");

const run = findFirefox() ? test : test.skip;
const SHOTS = process.env.I18N_SHOTS;
const wait = (ms) => new Promise(r => setTimeout(r, ms));
async function until(page, expr, ms = 8000) {
  for (let t = 0; t < ms; t += 100) { if (await page.eval(expr)) return; await wait(100); }
  assert.fail("no llega: " + expr + " · " + await page.eval("document.body.innerText.slice(0, 1500)"));
}
const closedPort = () => new Promise(ok => { const s = net.createServer().listen(0, "127.0.0.1", () => { const p = s.address().port; s.close(() => ok(p)); }); });

for (const [lang, pref] of [["es", 0], ["en", 1]]) {
  run(`servidor de updates (${lang})`, { timeout: 90000 }, async () => {
    const dict = JSON.parse(fs.readFileSync(path.join(__dirname, `../panel/i18n/${lang}.json`), "utf8")).updates;
    const fill = (t, p) => t.replace(/\{(\w+)\}/g, (_, k) => p[k]);
    const py = spawn("python3", [path.join(__dirname, "fixtures/updates_server.py"), lang], { stdio: ["ignore", "pipe", "inherit"] });
    const ports = await new Promise((ok, bad) => { py.stdout.once("data", d => ok(JSON.parse(d))); py.once("exit", () => bad(new Error("no arranca"))); });
    const browser = await launch({ prefs: { "layout.css.prefers-color-scheme.content-override": pref } });
    const addr = `127.0.0.1:${ports.local}`, url = `http://127.0.0.1:${ports.panel}/updates`;
    const shot = async (p, name) => { if (SHOTS) { fs.mkdirSync(SHOTS, { recursive: true }); await p.screenshot(path.join(SHOTS, `updates-${name}-${lang}.png`)); } };
    const text = (p, id) => p.eval(`document.getElementById(${JSON.stringify(id)}).innerText`);
    try {
      const page = await browser.page({ width: 1200, height: 800 }, SHOTS ? 2 : 1);
      const click = (id) => page.eval(`document.getElementById(${JSON.stringify(id)}).click()`);
      const type = (v) => page.eval(`(n => { n.value = ${JSON.stringify(v)}; n.dispatchEvent(new Event("input", { bubbles: true })); })(document.getElementById("srvaddr"))`);
      await page.goto(url);
      await until(page, "document.getElementById('origin').textContent !== ''");
      assert.equal(await text(page, "origin"), dict.origen.github);
      assert.equal(await page.eval("document.getElementById('srvopen').title"), dict.dlg.abrir);
      await shot(page, "pagina");
      await click("srvopen");
      assert.deepEqual(await page.eval("[srvdlg.open, document.getElementById('srv-github').checked, srvlocal.hidden]"), [true, true, true]);
      await click("srv-local");
      assert.equal(await page.eval("srvlocal.hidden"), false);
      for (const [value, code] of [["", "direccion"], ["8.8.8.8", "privada"], [`127.0.0.1:${await closedPort()}`, "no_responde"], [`127.0.0.1:${ports.panel}`, "no_atomic"]]) {
        await type(value); await click("srvtest");
        await until(page, "srvmsg.className === 'is-bad' && !srvtest.disabled");
        assert.equal(await text(page, "srvmsg"), dict.local[code], value);
      }
      await type(addr); await click("srvtest");
      await until(page, "srvmsg.className === 'is-ok'");
      assert.equal(await text(page, "srvmsg"), fill(dict.dlg.ofrece, { tag: "v1.0.85", mb: lang === "es" ? "48,3 MB" : "48.3 MB" }));
      if (lang === "en") assert.ok(!spanishIn(await text(page, "srvdlg")), await text(page, "srvdlg"));
      await shot(page, "ventana");
      // Guardar pide la contraseña; con una mala vuelve a pedirla.
      await click("srvsave");
      for (const [pw, bad] of [["mala", false], ["clave-buena", true]]) {
        await until(page, `document.getElementById('pwdlg')?.open && document.getElementById('pwbad').hidden === ${!bad}`);
        await page.eval(`(pwconfirm.value = ${JSON.stringify(pw)}, pwform.requestSubmit())`);
      }
      await until(page, "!srvdlg.open && document.getElementById('latest').textContent === 'v1.0.85'");
      assert.equal(await text(page, "origin"), fill(dict.origen.local, { addr }));
      assert.equal(await page.eval("document.getElementById('latesth').textContent"), dict.origen.ultima_local);
      assert.equal(await page.eval("document.getElementById('apply').hidden || document.getElementById('srvback').hidden === false"), false);
      await shot(page, "local");
      // Se cae el servidor: el error lo nombra y se puede volver a GitHub sin contraseña.
      await page.eval(`fetch("/api/updates/server", { method: "POST", headers: { "Content-Type": "application/json", "X-Panel": "1" },
        body: JSON.stringify({ action: "save", kind: "local", address: "127.0.0.1:${await closedPort()}", password: "clave-buena" }) }).then(r => r.status)`);
      await click("check");
      await until(page, "!document.getElementById('srvback').hidden");
      assert.ok((await text(page, "status")).includes(dict.local.no_responde));
      if (lang === "en") assert.ok(!spanishIn(await page.eval("document.querySelector('main').innerText")));
      await shot(page, "caido");
      await click("srvback");
      await until(page, `document.getElementById('origin').textContent === ${JSON.stringify(dict.origen.github)}`);
      assert.equal(await page.eval("document.getElementById('srvback').hidden"), true);
      assert.deepEqual(page.logs.filter(l => l.level === "error" && !/40[01]/.test(l.text)).map(l => l.text), []);

      const movil = await browser.page({ width: 390, height: 800 }, SHOTS ? 2 : 1);
      await movil.goto(url);
      await until(movil, "document.getElementById('origin').textContent !== ''");
      await movil.eval("(srvopen.click(), document.getElementById('srv-local').click())");
      assert.equal(await movil.eval("document.documentElement.scrollWidth <= innerWidth && srvdlg.scrollWidth <= srvdlg.clientWidth && srvdlg.getBoundingClientRect().right <= innerWidth"), true);
      await shot(movil, "movil");
    } finally { await browser.close(); py.kill(); }
  });
}
