// Wallets en un navegador (Firefox sin ventana, como tests/test_i18n_paginas.cjs) con lo que solo sale al usarla: cada
// cartera elegida en «Carteras» (retirar, repartir, sus movimientos, sin clave, sin dirección), la revisión antes de
// enviar o repartir y el resultado. En inglés no puede quedar texto en español; en español, nada del diccionario inglés.
// Las revisiones y resultados se ponen a mano (WP, SP, WR, SR): no se envía nada. Si no hay Firefox, se salta.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const test = require("node:test");
const { api, WSYN } = require("./fixtures/i18n_api.cjs");
const { launch, findFirefox } = require("./firefox_bidi.cjs");
const { spanishIn, collect } = require("./i18n_detect.cjs");

const PANEL = path.join(__dirname, "../panel");
const dict = (lang) => JSON.parse(fs.readFileSync(path.join(PANEL, "i18n", lang + ".json"), "utf8"));
const flat = (tree, prefix = "", out = {}) => {
  for (const [k, v] of Object.entries(tree)) {
    if (k[0] === "_") continue;
    if (v && typeof v === "object" && !Array.isArray(v) && !("other" in v)) flat(v, prefix + k + ".", out);
    else out[prefix + k] = v;
  }
  return out;
};
function i18nJs(lang) {
  const own = dict(lang);
  const setup = { lang, locale: own._meta.locale, dict: { ...flat(dict("es")), ...flat(own) },
    langs: ["es", "en"].map(c => ({ code: c, name: dict(c)._meta.name, locale: dict(c)._meta.locale })) };
  return fs.readFileSync(path.join(PANEL, "i18n.js"), "utf8") + "\nI18N.setup(" + JSON.stringify(setup).replace(/<\//g, "<\\/") + ");\nI18N.boot();\n";
}
function serve(lang) {
  return new Promise(ok => {
    const srv = http.createServer((req, res) => {
      const u = new URL(req.url, "http://x");
      const send = (code, body, type) => { res.writeHead(code, { "Content-Type": type }); res.end(body); };
      if (u.pathname === "/i18n.js") return send(200, i18nJs(lang), "text/javascript; charset=utf-8");
      if (u.pathname === "/wallets") {
        const html = fs.readFileSync(path.join(PANEL, "wallets.html"), "utf8").replace("<head>", '<head>\n<script src="/i18n.js"></script>')
          .replace('<html lang="es" data-i18n-ready>', `<html lang="${lang}" data-i18n-ready>`);
        return send(200, html, "text/html; charset=utf-8");
      }
      if (["/style.css", "/nav.js", "/favicon.svg"].includes(u.pathname))
        return send(200, fs.readFileSync(path.join(PANEL, u.pathname.slice(1))), u.pathname.endsWith(".css") ? "text/css" : u.pathname.endsWith(".svg") ? "image/svg+xml" : "text/javascript");
      if (u.pathname.startsWith("/api/")) {
        const body = api(u.pathname, u.searchParams, req.method, lang);
        return body === undefined ? send(404, "{}", "application/json") : send(200, JSON.stringify(body), "application/json; charset=utf-8");
      }
      send(404, "", "text/plain");
    });
    srv.listen(0, "127.0.0.1", () => ok(srv));
  });
}

const wait = (ms) => new Promise(r => setTimeout(r, ms));
// Elegir una fila de «Todas las carteras» (como un clic en la tabla) y esperar a sus movimientos.
const pick = (key) => `(async () => { document.querySelector('tr[data-sel="${key}"] td:nth-child(3)').click(); await new Promise(r => setTimeout(r, 700)); return true; })()`;
const until = Date.now() + 1000 * 3600;   // a la página le basta con que no haya caducado
// Estados que la página solo enseña tras pedir al servidor revisar o enviar (aquí, puestos a mano).
const STATES = {
  "btc:m1 revisión": `(() => { WP = { wallet: "btc:m1", amount: "0.00040000", fee: "0.00000300", fee_rate: 3, vsize: 141, address: "${WSYN.book}", label: "Cold BTC",
      balance: "0.00050000", after: "0.00009700", network: "mainnet", until: ${until} }; render(LAST); return true; })()`,
  "btc:m1 revisión sin libreta": `(() => { WP = { wallet: "btc:m1", all: true, amount: null, address: "${WSYN.ext}", balance: "0.00050000", after: "0",
      network: "mainnet", until: Date.now() - 1000 }; render(LAST); return true; })()`,
  "btc:asb revisión": `(() => { SEL = "btc:asb"; WP = { wallet: "btc:asb", all: true, amount: null, address: "${WSYN.book}", label: "Cold BTC", balance: "0.00125000",
      after: "0.00000000", network: "mainnet", fee_note: ${JSON.stringify("x")}, until: ${until} }; render(LAST); return true; })()`,
  "btc:m1 enviado": `(() => { SEL = "btc:m1"; WP = null; WR = { txid: "${"ab".repeat(32)}", amount: "0.0004", fee: "0.000003", network: "mainnet" }; render(LAST); return true; })()`,
  "xmr:asb revisión": `(() => { SEL = "xmr:asb"; FT = "retirar"; WR = null; WP = { wallet: "xmr:asb", amount: "1.5", fee: "0.00003", txs: 2, address: "${WSYN.xmr2}",
      balance: "5.25", after: "3.74997", network: "mainnet", until: ${until} }; render(LAST); return true; })()`,
  "xmr:asb enviado": `(() => { WP = null; WR = { txids: ["${"cd".repeat(32)}", "${"ef".repeat(32)}"], amount: "1.5", fee: "0.00003" }; render(LAST); return true; })()`,
  "xmr:asb reparto": `(() => { WR = null; SR = null; FT = "repartir"; SP = { wallet: "xmr:asb", amount: "4", outputs: 8, parts: 4, per_part: "0.49", per_part_max: "0.51",
      fee: "0.0001", txs: 2, outputs_free: 1, outputs_locked: 2, address: "${WSYN.xmr}", after: "5.2499", until: ${until} }; render(LAST); return true; })()`,
  "xmr:asb repartido": `(() => { SP = null; SR = { wallet: "xmr:asb", amount: "4", outputs: 8, per_part: "0.5", fee: "0.0001", txids: ["${"12".repeat(32)}"] };
      render(LAST); return true; })()`,
};

const run = findFirefox() ? test : test.skip;

run("Wallets: carteras elegidas, revisiones y resultados en los dos idiomas", { timeout: 240000 }, async () => {
  const browser = await launch();
  const problems = [];
  try {
    for (const lang of ["en", "es"]) {
      const srv = await serve(lang);
      const base = `http://127.0.0.1:${srv.address().port}`;
      try {
        const page = await browser.page({ width: 1360, height: 900 });
        await page.goto(base + "/wallets#carteras");
        await wait(1500);
        const check = async (what) => {
          const items = await collect(page);
          assert.ok(items.length > 30, `${what}: la página no se ha pintado (${items.length} textos)`);
          if (lang === "en") {
            for (const it of items) {
              const hit = spanishIn(it.text);
              if (hit) problems.push(`en ${what} ${it.where}: «${hit}» en «${it.text.slice(0, 140)}»`);
            }
          } else {
            const all = items.map(i => i.text).join("\n");
            for (const en of ["Withdraw", "Balance", "Transactions", "Review", "Loading…", "Split"]) {
              if (new RegExp(`\\b${en}\\b`).test(all)) problems.push(`es ${what}: «${en}»`);
            }
          }
        };
        for (const key of ["xmr:asb", "btc:m1", "btc:m2", "btc:asb", "xmr:x2", "xmr:x3"]) {
          await page.eval(pick(key));
          await check(key);
        }
        await page.eval(pick("xmr:asb"));
        await page.eval(`(() => { document.querySelector('[data-ft="repartir"]').click(); return true; })()`);
        await check("xmr:asb repartir");
        await page.eval(pick("btc:m1"));
        await page.eval(`(() => { document.querySelector('[data-w="movall"]').click(); return true; })()`);
        await check("btc:m1 todos los movimientos");
        for (const [what, js] of Object.entries(STATES)) {
          await page.eval(js);
          await wait(1200);   // la cuenta atrás de «Enviar (… s)» / «caducado»
          await check(what);
        }
        if (lang === "en") {   // lo que no se ve en el texto: botones con cuenta atrás y avisos de confirmar
          await page.eval(STATES["xmr:asb reparto"]);
          await wait(1100);
          assert.match(await page.eval(`document.querySelector('[data-w="ssend"]').textContent`), /^Split \(\d+ s\)$/);
          assert.equal(await page.eval(`W("form.confirm", { que: "1 XMR", comision: "", direccion: "x" })`), "Last step: send 1 XMR to\nx?\n\nIt cannot be undone.");
        } else {
          await page.eval(STATES["xmr:asb reparto"]);
          await wait(1100);
          assert.match(await page.eval(`document.querySelector('[data-w="ssend"]').textContent`), /^Repartir \(\d+ s\)$/);
        }
        const errors = page.logs.filter(l => l.level === "error" || /i18n: falta/.test(l.text || "")).map(l => l.text);
        if (errors.length) problems.push(`${lang}: errores: ${errors.join(" | ")}`);
        await page.close();
      } finally {
        srv.close();
      }
    }
  } finally {
    await browser.close();
  }
  assert.deepEqual(problems, []);
});

