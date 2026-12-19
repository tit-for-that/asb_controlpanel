const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

// Solo las funciones de paginación de nav.js (el resto necesita el DOM).
const src = fs.readFileSync(path.join(__dirname, "../panel/nav.js"), "utf8");
const ctx = vm.createContext({});
vm.runInContext(src.match(/^const navT = .*$/m)[0] + "\n" + src.slice(src.indexOf("// Paginación numerada")), ctx);
const win = (p, n) => ctx.pagerWindow(p, n).map(x => x == null ? "…" : x + 1).join(" ");

test("window of 5 pages around the current one, plus first and last", () => {
  assert.equal(win(0, 1), "");
  assert.equal(win(0, 2), "1 2");
  assert.equal(win(0, 7), "1 2 3 4 5 … 7");
  assert.equal(win(3, 7), "1 2 3 4 5 6 7");
  assert.equal(win(6, 7), "1 … 3 4 5 6 7");
  assert.equal(win(0, 12726), "1 2 3 4 5 … 12726");
  assert.equal(win(3, 12726), "1 2 3 4 5 6 … 12726");
  assert.equal(win(4, 12726), "1 … 3 4 5 6 7 … 12726");
  assert.equal(win(12725, 12726), "1 … 12722 12723 12724 12725 12726");
  assert.equal(win(50, 10), "1 … 6 7 8 9 10");
});

test("pager markup: current page, disabled ends, hidden with one page", () => {
  assert.equal(ctx.pagerHtml(0, 1), "");
  const h = ctx.pagerHtml(0, 12726, { attr: "mpage", note: "19 makers" });
  assert.match(h, /<button type="button" data-mpage="-1" aria-label="Página anterior" disabled>/);
  assert.match(h, /class="on" data-mpage="0" aria-current="page"/);
  assert.match(h, /data-mpage="12725" aria-label="Página 12726">12726</);
  assert.match(h, /<span class="pager-note">19 makers<\/span>/);
  assert.equal((h.match(/aria-current/g) || []).length, 1);
  assert.match(ctx.pagerHtml(1, 2), /data-page="2" aria-label="Página siguiente" disabled/);
});
