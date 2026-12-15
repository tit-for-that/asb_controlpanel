// Globo de «Swaps» en el menú (nav.js): número de swaps en curso, «9+» por encima de 9, sin globo con 0,
// pregunta cada 15 s a /api/swaps/activos y no mientras la pestaña está oculta.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const src = fs.readFileSync(path.join(__dirname, "../panel/nav.js"), "utf8");

function el(tag = "div") {
  const attrs = {}, cls = new Set(), kids = [];
  return {
    tag, attrs, kids, hidden: false, textContent: "", title: "", innerHTML: "", offsetWidth: 0,
    classList: { add: c => cls.add(c), remove: c => cls.delete(c), contains: c => cls.has(c) },
    setAttribute(k, v) { attrs[k] = String(v); if (k === "title") this.title = String(v); },
    removeAttribute(k) { delete attrs[k]; if (k === "title") this.title = ""; },
    appendChild(k) { kids.push(k); }, addEventListener() {}, querySelectorAll: () => [], remove() {},
  };
}

function load({ answers, hidden = false, pathname = "/wallets" }) {
  const swaps = el("a"), nav = el("nav"), timers = [], calls = [], listeners = {};
  nav.querySelector = sel => (sel === 'a[href="/swaps"]' ? swaps : null);
  const document = {
    hidden,
    getElementById: id => (id === "nav" ? nav : null),
    createElement: tag => el(tag),
    addEventListener: (ev, fn) => { (listeners[ev] ||= []).push(fn); },
    querySelectorAll: () => [], body: { appendChild() {} },
  };
  const ctx = {
    document, location: { pathname, href: "" }, console,
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: id => { if (timers[id - 1]) timers[id - 1].cleared = true; },
  };
  ctx.window = ctx;
  ctx.fetch = async (url) => {
    calls.push(url);
    if (url === "/api/swaps/activos") {
      const body = answers.shift();
      return { ok: true, status: 200, json: async () => body };
    }
    return { ok: false, status: 404, json: async () => ({}) };
  };
  vm.createContext(ctx);
  vm.runInContext(src, ctx);
  const nb = swaps.kids[0];
  return { ctx, swaps, nb, timers, calls, document, listeners };
}
const tick = () => new Promise(r => setImmediate(r));
const pending = t => t.timers.filter(x => !x.cleared && x.ms === 15000);

test("swapsBadge: texto, 9+ y desglose", () => {
  const { ctx } = load({ answers: [] });
  const b = d => JSON.parse(JSON.stringify(ctx.swapsBadge(d)));
  assert.equal(ctx.swapsBadge({ maker: 0, compra: 0 }), null);
  assert.equal(ctx.swapsBadge({ maker: null, compra: 0 }), null);
  assert.equal(ctx.swapsBadge(null), null);
  assert.deepEqual(b({ maker: 1, compra: 0 }), { text: "1", label: "1 swap en curso" });
  assert.deepEqual(b({ maker: 2, compra: 1 }), { text: "3", label: "3 swaps en curso (2 como maker · 1 compra)" });
  assert.deepEqual(b({ maker: 0, compra: 2 }), { text: "2", label: "2 swaps en curso (compras)" });
  assert.deepEqual(b({ maker: 12, compra: 0 }), { text: "9+", label: "12 swaps en curso" });
  assert.deepEqual(b({ maker: 9, compra: 0 }), { text: "9", label: "9 swaps en curso" });
  assert.deepEqual(b({ maker: -3, compra: "4" }), null);
});

test("el globo aparece, cambia con animación y se esconde con 0", async () => {
  const t = load({ answers: [{ maker: 1, compra: 0 }, { maker: 12, compra: 0 }, { maker: 0, compra: 0 }] });
  assert.ok(t.swaps.classList.contains("has-nb"));
  assert.equal(t.nb.className, "nb");
  assert.equal(t.nb.hidden, true);
  await tick(); await tick();
  assert.equal(t.nb.hidden, false);
  assert.equal(t.nb.textContent, "1");
  assert.equal(t.swaps.title, "1 swap en curso");
  assert.equal(t.swaps.attrs["aria-label"], "Swaps: 1 swap en curso");
  assert.equal(t.nb.classList.contains("pop"), false);   // al cargar la página, sin animación
  const [next] = pending(t);
  assert.ok(next);
  next.fn(); await tick(); await tick();
  assert.equal(t.nb.textContent, "9+");
  assert.equal(t.nb.classList.contains("pop"), true);
  pending(t).at(-1).fn(); await tick(); await tick();
  assert.equal(t.nb.hidden, true);
  assert.equal(t.swaps.title, "");
  assert.equal(t.swaps.attrs["aria-label"], undefined);
  assert.equal(t.calls.filter(u => u === "/api/swaps/activos").length, 3);
});

test("pestaña oculta: no se programa la siguiente; al volver, se pregunta ya", async () => {
  const t = load({ answers: [{ maker: 2, compra: 1 }, { maker: 0, compra: 1 }] });
  await tick(); await tick();
  assert.equal(pending(t).length, 1);
  t.document.hidden = true;
  t.listeners.visibilitychange.forEach(f => f());
  assert.equal(pending(t).length, 0);
  t.document.hidden = false;
  t.listeners.visibilitychange.forEach(f => f());
  await tick(); await tick();
  assert.equal(t.nb.textContent, "1");
  assert.equal(t.swaps.title, "1 swap en curso (compra)");
  assert.equal(t.calls.filter(u => u === "/api/swaps/activos").length, 2);
});

test("en el login no se pregunta", () => {
  const t = load({ answers: [], pathname: "/login" });
  assert.equal(t.swaps.kids.length, 0);
  assert.equal(t.calls.includes("/api/swaps/activos"), false);
});
