const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

test("logs pause when hidden and coalesce filter changes during a slow request", async () => {
  const script = fs.readFileSync(path.join(__dirname, "../panel/logs.html"), "utf8").match(/<script>([\s\S]*?)<\/script>/)[1];
  const handlers = {}, timers = new Map(), calls = [];
  const controls = Object.fromEntries(["#auto", "#q", "#limit", "#go", "#out", "#meta"].map(id =>
    [id, { checked: true, value: "", addEventListener(type, fn) { handlers[id + type] = fn; } }]));
  const document = { hidden: false, querySelector: id => controls[id], querySelectorAll: () => [],
    addEventListener(type, fn) { handlers[type] = fn; } };
  const ctx = vm.createContext({ document, location: {}, setTimeout(fn) { timers.set(fn, true); return fn; },
    clearTimeout(id) { timers.delete(id); }, fetch(url) {
      return new Promise(resolve => calls.push({url, finish: () => resolve({json: async () => ({entries: []})})}));
    } });
  loadI18n(ctx, "en");
  vm.runInContext(script, ctx);
  assert.equal(calls.length, 1);
  controls["#q"].value = "nuevo";
  handlers["#goclick"]();
  handlers["#goclick"]();
  assert.equal(calls.length, 1);
  calls[0].finish();
  await new Promise(setImmediate);
  assert.equal(calls.length, 2);
  assert.match(calls[1].url, /q=nuevo/);
  assert.equal(timers.size, 0);
  calls[1].finish();
  await new Promise(setImmediate);
  assert.equal(timers.size, 1);
  document.hidden = true;
  handlers.visibilitychange();
  assert.equal(timers.size, 0);
  document.hidden = false;
  handlers.visibilitychange();
  assert.equal(calls.length, 3);
});
