// Ayudante de idiomas del navegador (panel/i18n.js) y lo común de nav.js: T() con marcadores, plurales y
// español de base; nunca la clave cruda; números, euros y fechas con el formato de cada idioma; «hace …»;
// data-i18n en el HTML estático; selector de idioma del menú; fechas de los swaps («hoy»/«today»).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

process.env.TZ = "Europe/Madrid";
const SRC = fs.readFileSync(path.join(__dirname, "../panel/i18n.js"), "utf8");
const NAV = fs.readFileSync(path.join(__dirname, "../panel/nav.js"), "utf8");

const DOC = { getElementById: () => null, addEventListener() {}, querySelectorAll: () => [] };
function ctx(lang, extra = {}) {
  const warns = [];
  const c = vm.createContext({ console: { warn: (...a) => warns.push(a.join(" ")), log() {} }, Date, Intl, ...extra });
  c.window = c;
  loadI18n(c, lang);
  c.warns = warns;
  return c;
}

test("T: texto, marcadores, plurales y español de base", () => {
  const c = vm.createContext({ console: { warn() {} } });
  vm.runInContext(SRC, c);
  c.I18N.setup({ lang: "en", locale: "en-GB",
    dict: { a: { hola: "Hello {nombre}", n: { one: "{n} swap", other: "{n} swaps" } } },
    base: { a: { hola: "Hola {nombre}", solo: "Solo en español", n: { one: "{n} swap", other: "{n} swaps" }, z: { zero: "ninguno", one: "uno", other: "{n}" } } } });
  assert.equal(c.T("a.hola", { nombre: "Ana" }), "Hello Ana");
  assert.equal(c.T("a.hola"), "Hello {nombre}");               // sin valor, el marcador se queda
  assert.equal(c.T("a.solo"), "Solo en español");              // falta en inglés → español
  assert.equal(c.T("a.n", { n: 1 }), "1 swap");
  assert.equal(c.T("a.n", { n: 2 }), "2 swaps");
  assert.equal(c.T("a.n", { n: 0 }), "0 swaps");
  assert.equal(c.T("a.z", { n: 0 }), "ninguno");
  assert.equal(c.T("a.z", { n: 1 }), "uno");
  assert.equal(c.I18N.has("a.hola"), true);
  assert.equal(c.I18N.has("a.nada"), false);
});

test("una clave que no existe nunca sale tal cual (y avisa una vez en la consola)", () => {
  const c = ctx("en");
  assert.equal(c.T("nada.de.nada"), "");
  assert.equal(c.T("nada.de.nada", { n: 2 }, { def: "{n} cosas" }), "2 cosas");
  assert.equal(c.warns.length, 1);
  assert.match(c.warns[0], /nada\.de\.nada/);
});

test("números, euros y fechas con el formato del idioma", () => {
  const es = ctx("es"), en = ctx("en");
  assert.equal(es.I18N.num(12345.67), "12.345,67");
  assert.equal(en.I18N.num(12345.67), "12,345.67");
  assert.equal(en.I18N.num(1234.56), "1,234.56");
  assert.equal(es.I18N.fixed(0.5, 2), "0,50");
  assert.equal(en.I18N.fixed(0.5, 2), "0.50");
  assert.equal(es.I18N.num(null), "—");
  assert.equal(es.I18N.eur(12.5).replace(/\s/g, " "), "12,50 €");
  assert.equal(en.I18N.eur(12.5), "€12.50");
  assert.equal(en.I18N.eur(null), "");
  const t = Date.UTC(2026, 11, 18, 4, 42, 13);   // 05:42:13 en Madrid
  assert.equal(es.I18N.time(t), "5:42:13");
  assert.equal(en.I18N.time(t), "05:42:13");
  assert.equal(en.I18N.time(t / 1000), "05:42:13");              // también en segundos
  assert.equal(es.I18N.dateOnly(t, { day: "numeric", month: "short", year: "numeric" }), "18 dic 2026");
  assert.equal(en.I18N.dateOnly(t, { day: "numeric", month: "short", year: "numeric" }), "18 Dec 2026");
  assert.equal(es.I18N.month(11), "dic");
  assert.equal(en.I18N.month(0), "Jan");
  assert.equal(en.I18N.date("no es una fecha"), "");
});

test("hace cuánto, en cada idioma", () => {
  const es = ctx("es"), en = ctx("en");
  assert.equal(es.I18N.ago(20), "hace menos de 1 min");
  assert.equal(en.I18N.ago(20), "less than 1 min ago");
  assert.equal(es.I18N.ago(300), "hace 5 min");
  assert.equal(en.I18N.ago(300), "5 min ago");
  assert.equal(en.I18N.ago(3 * 3600), "3 h ago");
  assert.equal(es.I18N.ago(86400 * 2), "hace 2 días");
  assert.equal(en.I18N.ago(86400 * 2), "2 days ago");
  assert.equal(en.I18N.ago(null), "");
});

test("data-i18n rellena texto, HTML y atributos; lo que no existe se queda como está", () => {
  const c = ctx("en");
  const node = (attrs) => ({ attrs: { ...attrs }, textContent: "orig", innerHTML: "orig",
    getAttribute(k) { return this.attrs[k] ?? null; }, setAttribute(k, v) { this.attrs[k] = v; } });
  const a = node({ "data-i18n": "nav.estado" }), b = node({ "data-i18n-title": "nav.cerrar_sesion", "data-i18n-aria-label": "nav.idioma" });
  const h = node({ "data-i18n-html": "nav.mcli.script_html" }), x = node({ "data-i18n": "no.existe" }), p = node({ "data-i18n-placeholder": "nav.pw.placeholder" });
  const root = { getAttribute: () => null, querySelectorAll: () => [a, b, h, x, p] };
  c.I18N.apply(root);
  assert.equal(a.textContent, "Status");
  assert.equal(b.attrs.title, "Log out");
  assert.equal(b.attrs["aria-label"], "Language");
  assert.match(h.innerHTML, /^Install it with <code>/);
  assert.equal(x.textContent, "orig");
  assert.equal(p.attrs.placeholder, "Panel password");
});

test("boot oculta solo las páginas traducidas y solo fuera del español", () => {
  for (const [lang, ready, hidden] of [["en", true, true], ["en", false, false], ["es", true, false]]) {
    const cls = new Set(), added = [];
    const html = { hasAttribute: (k) => k === "data-i18n-ready" && ready, classList: { add: c => cls.add(c), remove: c => cls.delete(c) },
      getAttribute: () => null, querySelectorAll: () => [], appendChild: (n) => added.push(n) };
    const document = { documentElement: html, head: html, readyState: "loading", addEventListener() {}, createElement: () => ({}) };
    const c = vm.createContext({ console, document, setTimeout() {} });
    c.window = c;
    loadI18n(c, lang);
    c.I18N.boot();
    assert.equal(cls.has("i18n-wait"), hidden, `${lang} ready=${ready}`);
  }
});

test("nav.js: selector de idioma, menú y fechas de los swaps en inglés", () => {
  const c = ctx("en", { location: { pathname: "/login" }, document: DOC, fetch: async () => ({ ok: false }) });
  vm.runInContext(NAV, c);
  const sel = vm.runInContext("langSelectHtml()", c);
  assert.match(sel, /<select data-lang-select aria-label="Language">/);
  assert.match(sel, /<option value="es" lang="es">Español<\/option>/);
  assert.match(sel, /<option value="en" lang="en" selected>English<\/option>/);
  const now = Date.UTC(2026, 11, 18, 12, 0, 0);
  assert.equal(c.swapDate("2026-12-18 04:42:13 +00:00:00", now).text, "today 05:42");
  assert.equal(c.swapDate("2026-12-17 22:10:00 +00:00:00", now).text, "yesterday 23:10");
  assert.equal(c.swapDate("2026-11-30 10:00:00 +00:00:00", now).text, "30 Nov 2026, 11:00");
  assert.equal(c.swapsBadge({ maker: 2, compra: 1 }).label, "3 swaps in progress (2 as maker · 1 purchase)");
  assert.equal(c.swapsBadge({ maker: 1, compra: 0 }).label, "1 swap in progress");
  assert.match(c.pagerHtml(1, 3), /« previous.*Page 1.*Page 2, current.*next »/);
});

test("nav.js sigue igual en español (y sin i18n.js, con sus textos de siempre)", () => {
  const now = Date.UTC(2026, 11, 18, 12, 0, 0);
  for (const withI18n of [true, false]) {
    const env = { location: { pathname: "/login" }, document: DOC, fetch: async () => ({ ok: false }) };
    const c = withI18n ? ctx("es", env) : vm.createContext({ console, Date, ...env });
    c.window = c;
    vm.runInContext(NAV, c);
    assert.equal(c.swapDate("2026-12-18 04:42:13 +00:00:00", now).text, "hoy 05:42");
    assert.equal(c.swapDate("2026-11-30 10:00:00 +00:00:00", now).text, "30 nov 2026, 11:00");
    assert.equal(c.swapsBadge({ maker: 2, compra: 1 }).label, "3 swaps en curso (2 como maker · 1 compra)");
    assert.equal(c.swapsBadge({ maker: 0, compra: 2 }).label, "2 swaps en curso (compras)");
    assert.match(c.pagerHtml(0, 2), /« anterior.*Página 1, actual.*siguiente »/);
    assert.equal(vm.runInContext("langSelectHtml()", c), withI18n ? vm.runInContext("langSelectHtml()", c) : "");
  }
});

test("I18N.choose guarda el idioma en el servidor y recarga", async () => {
  const calls = [];
  let reloaded = false;
  const c = vm.createContext({ console, localStorage: { setItem() {} }, location: { reload: () => { reloaded = true; } },
    fetch: async (url, init) => { calls.push([url, JSON.parse(init.body)]); return { ok: true, json: async () => ({}) }; } });
  c.window = c;
  loadI18n(c, "es");
  await c.I18N.choose("en");
  assert.deepEqual(calls, [["/api/ajustes", { action: "lang", lang: "en" }]]);
  assert.equal(reloaded, true);
});
