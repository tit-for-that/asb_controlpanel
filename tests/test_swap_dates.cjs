// Fechas de los swaps (nav.js): «hoy 05:42», «ayer 23:10», «18 dic 2026, 05:42» en hora local, ISO con segundos en el
// globo, y qué avisos de la campana suenan (bellToPlay).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

process.env.TZ = "Europe/Madrid";
const src = fs.readFileSync(path.join(__dirname, "../panel/nav.js"), "utf8");
const ctx = { console, Date, Math, String, Number, isNaN, parseFloat, encodeURIComponent, location: { pathname: "/login", href: "" },
  document: { getElementById: () => null, addEventListener() {} }, fetch: async () => ({ ok: false }) };
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(src, ctx);   // sin document: solo se definen las funciones

const NOW = Date.UTC(2026, 11, 18, 4, 50, 0);   // 18 dic 2026, 05:50 en Madrid

test("parseSwapDate: formato del atomic_xmr, ISO, segundos y zonas", () => {
  const p = ctx.parseSwapDate;
  assert.equal(p("2026-12-18 4:42:13.5 +00:00:00"), Date.UTC(2026, 11, 18, 4, 42, 13, 500));
  assert.equal(p("2026-12-18T05:42:13+01:00"), Date.UTC(2026, 11, 18, 4, 42, 13));
  assert.equal(p("2026-12-18 05:42:13 +0130"), Date.UTC(2026, 11, 18, 4, 12, 13));
  assert.equal(p("2026-12-18 04:42:13"), Date.UTC(2026, 11, 18, 4, 42, 13));   // sin zona: UTC
  assert.equal(p("2026-12-18 04:42:13Z"), Date.UTC(2026, 11, 18, 4, 42, 13));
  assert.equal(p(1797569533), 1797569533000);
  assert.equal(p("1797569533"), 1797569533000);
  for (const bad of [null, "", "ayer", true, 0, -5]) assert.equal(p(bad), null);
});

test("swapDate: hoy, ayer y fecha con mes en castellano", () => {
  const f = v => ctx.swapDate(v, NOW);
  assert.equal(f("2026-12-18 4:42:13.5 +00:00:00").text, "hoy 05:42");
  assert.equal(f("2026-12-18 4:42:13.5 +00:00:00").title, "2026-12-18T05:42:13+01:00");
  assert.equal(f("2026-12-18 4:42:13 +00:00:00").long, "18 dic 2026, 05:42:13");
  assert.equal(f("2026-12-17 22:10:00").text, "ayer 23:10");
  assert.equal(f("2026-12-17 23:30:00").text, "hoy 00:30");       // ya es el 18 en Madrid
  assert.equal(f("2026-12-16 10:00:00").text, "16 dic 2026, 11:00");
  assert.equal(f("2026-07-01 09:05:00").text, "1 jul 2026, 11:05");   // verano: UTC+2
  assert.equal(f("2026-07-01 09:05:00").title, "2026-07-01T11:05:00+02:00");
  assert.equal(f("no es una fecha"), null);
});

test("swapDateHtml: <time> con globo y data-ms; lo que no se entiende, escapado", () => {
  const h = ctx.swapDateHtml("2026-12-16 10:00:00");
  assert.match(h, /^<time datetime="2026-12-16T10:00:00.000Z" title="2026-12-16T11:00:00\+01:00" data-ms="\d+">16 dic 2026, 11:00<\/time>$/);
  assert.equal(ctx.swapDateHtml(null), "—");
  assert.equal(ctx.swapDateHtml("<b>x</b>"), "&lt;b&gt;x&lt;/b&gt;");
});

test("bellToPlay: nunca los viejos al cargar, sí los nuevos al preguntar", () => {
  const items = [{ id: 7, t: 1000 }, { id: 5, t: 990 }, { id: 6, t: 800 }];
  const ids = (a) => JSON.stringify(a.map(i => i.id));
  assert.equal(ids(ctx.bellToPlay(items, null, 1000, true)), "[]");              // primera vez en este navegador
  assert.equal(ids(ctx.bellToPlay(items, 5, 1000, true)), "[7]"); // al cargar: solo los de < 90 s
  assert.equal(ids(ctx.bellToPlay(items, 5, 1000, false)), "[6,7]");
  assert.equal(ids(ctx.bellToPlay(items, 7, 1000, false)), "[]");               // ya sonaron (otra pestaña)
});
