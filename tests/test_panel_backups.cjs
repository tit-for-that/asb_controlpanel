// Configuración → Panel → Backups en un navegador de verdad (Firefox sin ventana, como tests/test_i18n_paginas.cjs):
// el submenú Copias (#backups) · Copia en NAS (#nas) · Restaurar (#restaurar) con sus direcciones (también al recargar),
// «Restaurar…» de la lista del NAS lleva a Restaurar con esa copia elegida, el progreso de la bajada desde el NAS, el
// formulario del NAS que no pierde lo escrito al volver a pintar la página, el estado vacío sin NAS, el móvil (sin
// scroll horizontal) y los modos claro y oscuro. Con I18N_SHOTS=<carpeta> guarda capturas (es/en, claro/oscuro, móvil).
// Si no hay Firefox en la máquina, se salta.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { api, NOW } = require("./fixtures/i18n_api.cjs");
const { launch, findFirefox } = require("./firefox_bidi.cjs");

const PANEL = path.join(__dirname, "../panel");
const SHARED = ["/style.css", "/nav.js", "/favicon.svg"];
const flat = (tree, prefix = "", out = {}) => {
  for (const [k, v] of Object.entries(tree)) {
    if (k[0] === "_") continue;
    if (v && typeof v === "object" && !Array.isArray(v) && !("other" in v)) flat(v, prefix + k + ".", out);
    else out[prefix + k] = v;
  }
  return out;
};
const dict = (lang) => JSON.parse(fs.readFileSync(path.join(PANEL, "i18n", lang + ".json"), "utf8"));
function i18nJs(lang) {
  const own = dict(lang);
  const setup = { lang, locale: own._meta.locale, dict: { ...flat(dict("es")), ...flat(own) },
    langs: ["es", "en"].map(c => ({ code: c, name: dict(c)._meta.name, locale: dict(c)._meta.locale })) };
  return fs.readFileSync(path.join(PANEL, "i18n.js"), "utf8") + "\nI18N.setup(" + JSON.stringify(setup).replace(/<\//g, "<\\/") + ");\nI18N.boot();\n";
}
const pageHtml = (lang) => fs.readFileSync(path.join(PANEL, "panel.html"), "utf8")
  .replace("<head>", '<head>\n<script src="/i18n.js"></script>').replace('<html lang="es" data-i18n-ready>', `<html lang="${lang}" data-i18n-ready>`);

// El NAS de la prueba: el de los datos sintéticos, sin copia en marcha; o sin configurar. «restore» tarda y, mientras,
// GET /api/nas enseña el progreso de la bajada.
const OWN = "atomicmarket-backup-asb-20261219-033000.tar.bz2.enc";
function serve(lang, state) {
  const nasView = () => {
    const n = { ...api("/api/nas", new URLSearchParams(), "GET", lang), progress: null, restore: state.restore || null };
    if (state.unconfigured) Object.assign(n, { configured: false, has_password: false, has_backup_password: false, last: null, history: [], remote: null,
      next_run: null, target: null, fingerprint: null, settings: { protocol: "smb", host: "", port: null, user: "", share: "", dir: "", auto: false, mode: "daily", every_hours: 24, at: "03:30", keep: 14, hostkey: null } });
    return n;
  };
  const srv = http.createServer((req, res) => {
    const u = new URL(req.url, "http://x");
    const send = (code, body, type = "application/json; charset=utf-8") => { res.writeHead(code, { "Content-Type": type }); res.end(typeof body === "string" ? body : JSON.stringify(body)); };
    if (u.pathname === "/i18n.js") return send(200, i18nJs(lang), "text/javascript; charset=utf-8");
    if (u.pathname === "/panel") return send(200, pageHtml(lang), "text/html; charset=utf-8");
    if (SHARED.includes(u.pathname)) return send(200, fs.readFileSync(path.join(PANEL, u.pathname.slice(1)), "utf8"), u.pathname.endsWith(".css") ? "text/css" : u.pathname.endsWith(".svg") ? "image/svg+xml" : "text/javascript");
    if (u.pathname === "/api/nas" && req.method === "POST") {
      let raw = ""; req.on("data", d => raw += d);
      return req.on("end", () => {
        const body = JSON.parse(raw || "{}");
        state.posts.push(body.action);
        if (body.action !== "restore") return send(200, nasView());
        state.restore = { name: body.name, phase: "download", done: 20 * 1048576, total: 48 * 1048576, started: Math.floor(Date.now() / 1000) - 3 };
        setTimeout(() => {
          state.restore = null;
          send(200, { token: "tok", files: 812, host: "asb", created: NOW - 86400, btc_network: "mainnet", xmr_network: "mainnet", peer_id: "12D3KooWAbc",
            xmr_address: "4Abc", mined_btc: 0, mined_xmr: 0, has: { simplex: true },
            current: { host: "asb", btc_network: "mainnet", xmr_network: "mainnet", peer_id: "12D3KooWAbc", xmr_address: "4Abc", swaps: 0 } });
        }, 2500);
      });
    }
    if (u.pathname === "/api/nas") return send(200, nasView());
    if (u.pathname.startsWith("/api/")) {
      const body = api(u.pathname, u.searchParams, req.method, lang);
      return body === undefined ? send(404, {}) : send(200, body);
    }
    send(404, "", "text/plain");
  });
  return new Promise(ok => srv.listen(0, "127.0.0.1", () => ok(srv)));
}
const wait = (ms) => new Promise(r => setTimeout(r, ms));
async function until(page, expr, ms = 6000) {
  for (let t = 0; t < ms; t += 150) { if (await page.eval(expr)) return true; await wait(150); }
  assert.fail("no llega: " + expr);
}
const VIS = `[...document.querySelectorAll("[data-bksec]")].filter(s => !s.hidden && s.offsetParent !== null).map(s => s.dataset.bksec)`;
const SIDE_ON = `[...document.querySelectorAll("#bkside a.on")].map(a => a.getAttribute("href"))`;
const TAB_ON = `[...document.querySelectorAll(".tabs a.on")].map(a => a.getAttribute("href"))`;

const run = findFirefox() ? test : test.skip;

run("Backups: submenú con direcciones propias, restaurar desde la lista del NAS, formulario y móvil", { timeout: 240000 }, async () => {
  const shots = process.env.I18N_SHOTS;
  if (shots) fs.mkdirSync(shots, { recursive: true });
  const browser = await launch();
  try {
    for (const lang of ["es", "en"]) {
      const state = { posts: [] };
      const srv = await serve(lang, state);
      const base = `http://127.0.0.1:${srv.address().port}/panel`;
      try {
        const page = await browser.page({ width: 1360, height: 900 });
        // Cada dirección abre su sección, también al recargar; la pestaña de arriba sigue en Backups.
        for (const [hash, sec] of [["#backups", "backups"], ["#nas", "nas"], ["#restaurar", "restaurar"]]) {
          await page.goto(base + hash);
          await until(page, `document.querySelector("#bkside a")`);
          assert.deepEqual(await page.eval(VIS), [sec], hash);
          assert.deepEqual(await page.eval(SIDE_ON), [hash], hash);
          assert.deepEqual(await page.eval(TAB_ON), ["#backups"], hash);
          assert.equal(await page.eval(`document.querySelector('[data-pane="backups"]').hidden`), false);
        }
        // Los nombres del submenú, en el idioma.
        const names = await page.eval(`[...document.querySelectorAll("#bkside a")].map(a => a.textContent.trim())`);
        assert.deepEqual(names, lang === "es" ? ["Copias", "Copia en NAS", "Restaurar"] : ["Backups", "NAS backup", "Restore backup"]);
        // Pulsar en el submenú cambia la dirección y la sección; otra pestaña la esconde.
        await page.eval(`document.querySelector('#bkside a[href="#nas"]').click()`);
        await until(page, `location.hash === "#nas"`);
        assert.deepEqual(await page.eval(VIS), ["nas"]);
        await page.eval(`document.querySelector('.tabs a[href="#general"]').click()`);
        await until(page, `document.querySelector('[data-pane="backups"]').hidden`);
        await page.eval(`history.back()`);
        await until(page, `location.hash === "#nas" && !document.querySelector('[data-pane="backups"]').hidden`);

        // NAS: estado arriba con «Copia ahora», lista como tabla y las tres tarjetas.
        await until(page, `document.querySelector("#nasrun")`);
        for (const id of ["#nasst .nastiles", "#naslst table.naslist", "#nascon", "#nascif", "#nasprog", "#nassave", "#nastest"])
          assert.ok(await page.eval(`!!document.querySelector(${JSON.stringify(id)})`), id);
        assert.equal(await page.eval(`document.querySelectorAll("#naslst tbody tr").length`), 2);
        // Lo que se escribe no se pierde cuando la página se vuelve a pintar (antes se borraba) y se marca «sin guardar».
        await page.eval(`(() => { const i = document.querySelector("#nashost"); i.value = "nas.lan"; i.dispatchEvent(new Event("input", { bubbles: true })); })()`);
        assert.equal(await page.eval(`document.querySelector("#nassave").classList.contains("dirty")`), true);
        assert.equal(await page.eval(`document.querySelector("#nasdiscard").hidden`), false);
        await page.eval(`render()`);
        assert.equal(await page.eval(`document.querySelector("#nashost").value`), "nas.lan");
        await page.eval(`document.querySelector("#nasdiscard").click()`);
        assert.equal(await page.eval(`document.querySelector("#nashost").value`), "192.168.1.60");
        assert.equal(await page.eval(`document.querySelector("#nassave").classList.contains("dirty")`), false);
        // Contraseñas de las copias distintas: se dice antes de mandar nada.
        await page.eval(`(() => { for (const [id, v] of [["nasbpw", "una-contrasena-larga"], ["nasbpw2", "otra-distinta-larga"]]) { const i = document.querySelector("#" + id); i.value = v; i.dispatchEvent(new Event("input", { bubbles: true })); } document.querySelector("#nassave button[type=submit]").click(); })()`);
        await until(page, `document.querySelector("#m-nas .bad")`);
        assert.equal(state.posts.includes("save"), false);
        await page.eval(`document.querySelector("#nasdiscard").click()`);
        if (shots) await page.screenshot(path.join(shots, `backups-nas-${lang}.png`));

        // «Restaurar…» en la lista → Restaurar con esa copia elegida; bajada con progreso y luego la revisión.
        await page.eval(`document.querySelector('[data-nasrs="${OWN}"]').click()`);
        await until(page, `location.hash === "#restaurar"`);
        assert.deepEqual(await page.eval(VIS), ["restaurar"]);
        assert.equal(await page.eval(`document.querySelector("#rsnassel").value`), OWN);
        await page.eval(`document.querySelector("#rsnasgo").click()`);
        await until(page, `document.querySelector("#m-rsnas .bad")`);   // sin la contraseña de las copias
        await page.eval(`(() => { document.querySelector("#rsnaspw").value = "una-contrasena-larga"; document.querySelector("#rsnasgo").click(); })()`);
        await until(page, `document.querySelector("#rs-nasprog .nasbar") && /41/.test(document.querySelector("#rs-nasprog").textContent)`);
        if (shots) await page.screenshot(path.join(shots, `backups-restaurar-bajando-${lang}.png`));
        await until(page, `document.querySelector("#rsgo")`, 8000);
        assert.match(await page.eval(`document.querySelector("#rs").textContent`), new RegExp("NAS · " + OWN.replace(/\./g, "\\.")));
        assert.equal(await page.eval(`document.querySelector(".rssteps li.on").textContent.includes("2")`), true);
        assert.ok(await page.eval(`!!document.querySelector('#bkside a[href="#restaurar"] .dot')`));
        if (shots) await page.screenshot(path.join(shots, `backups-restaurar-revisar-${lang}.png`));
        await page.close();

        // Sin NAS: estado vacío con los tres pasos, y Restaurar lleva a configurarlo.
        state.unconfigured = true;
        const p2 = await browser.page({ width: 1360, height: 900 });
        await p2.goto(base + "#nas");
        await until(p2, `document.querySelector("#nasst .nasempty")`);
        assert.equal(await p2.eval(`document.querySelectorAll("#nasst .nasempty li").length`), 3);
        assert.equal(await p2.eval(`document.querySelector("#naslst").hidden`), true);
        assert.equal(await p2.eval(`!!document.querySelector("#nasforget")`), false);
        await p2.goto(base + "#restaurar");
        await until(p2, `document.querySelector('#rsnas a[href="#nas"]')`);
        await p2.close();
        state.unconfigured = false;

        // Móvil: el submenú va en fila arriba y nada se sale por la derecha.
        const p3 = await browser.page({ width: 390, height: 844 }, shots ? 2 : 1);
        for (const hash of ["#backups", "#nas", "#restaurar"]) {
          await p3.goto(base + hash);
          await until(p3, `document.querySelector("#bkside a") && (${hash !== "#nas"} || document.querySelector("#nasrun"))`);
          assert.equal(await p3.eval(`getComputedStyle(document.querySelector("#bkside")).display`), "flex", hash);
          const over = await p3.eval(`document.documentElement.scrollWidth - window.innerWidth`);
          assert.ok(over <= 1, `${hash}: se sale ${over}px por la derecha`);
          if (shots) await p3.screenshot(path.join(shots, `backups-movil${hash.replace("#", "-")}-${lang}.png`));
        }
        await p3.close();
        assert.deepEqual(page.logs.filter(l => l.level === "error").map(l => l.text), []);
      } finally {
        srv.close();
      }
    }
  } finally {
    await browser.close();
  }
});

// Claro y oscuro: los colores salen de las variables del tema (las tarjetas cambian de fondo y el texto se lee).
run("Backups: modo claro y oscuro", { timeout: 120000 }, async () => {
  const shots = process.env.I18N_SHOTS;
  const bg = {};
  for (const [mode, v] of [["oscuro", 0], ["claro", 1]]) {
    const browser = await launch({ prefs: { "layout.css.prefers-color-scheme.content-override": v } });
    const state = { posts: [] };
    const srv = await serve("es", state);
    try {
      const page = await browser.page({ width: 1360, height: 900 });
      for (const hash of ["#nas", "#restaurar"]) {
        await page.goto(`http://127.0.0.1:${srv.address().port}/panel${hash}`);
        await until(page, `document.querySelector("#bkside a") && document.querySelector(${JSON.stringify(hash === "#nas" ? "#nasrun" : "#rsnasgo")})`);
        bg[mode] = await page.eval(`getComputedStyle(document.querySelector("#nasst")).backgroundColor`);
        const [card, text] = await page.eval(`[getComputedStyle(document.querySelector(".nastile")).backgroundColor, getComputedStyle(document.querySelector(".nastile .val")).color]`);
        assert.notEqual(card, text, `${mode} ${hash}`);
        if (shots) await page.screenshot(path.join(shots, `backups${hash.replace("#", "-")}-${mode}.png`));
      }
    } finally {
      srv.close();
      await browser.close();
    }
  }
  assert.notEqual(bg.claro, bg.oscuro);
});
