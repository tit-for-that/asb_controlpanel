const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync(path.join(__dirname, "../panel/wallets.html"), "utf8").match(/<script>([\s\S]*?)<\/script>/)[1];
const settle = () => new Promise(setImmediate);

test("Wallets pauses polling, preserves edits and loads only the visible wallet history", async () => {
  const calls = [], timers = new Map(), handlers = {}, location = {hash: ""};
  const document = { hidden: true, querySelector: () => null, querySelectorAll: () => [],
    addEventListener(type, fn) { handlers[type] = fn; } };
  const ctx = vm.createContext({document, window: document, location,
    setTimeout(fn, delay) { timers.set(fn, delay); return fn; }, clearTimeout(id) { timers.delete(id); },
    fetch(url) { return new Promise(resolve => calls.push({url, finish: d => resolve({ok: true, json: async () => d})})); }
  });
  const run = code => vm.runInContext(code, ctx);
  run(script);
  assert.equal(calls.length, 0);
  assert.equal(timers.size, 0);
  run('render = d => { LAST = d; loadMov(); }; SEL = "xmr:1"');
  document.hidden = false;
  handlers.visibilitychange();
  run("refresh()");
  assert.deepEqual(calls.map(c => c.url), ["/api/wallets"]);
  calls[0].finish({all: [{syncing: true}]});
  await settle();
  assert.deepEqual([...timers.values()], [5000]);
  run("refresh(); formBusy = true");
  calls[1].finish({all: []});
  await settle();
  assert.equal(run("LAST.all[0].syncing"), true);
  assert.deepEqual([...timers.values()], [30000]);
  location.hash = "#carteras";
  handlers.hashchange();
  run("refresh()");
  assert.deepEqual(calls.slice(2).map(c => c.url), ["/api/movimientos?wallet=xmr%3A1"]);
  calls[2].finish({txs: []});
  await settle();
  document.hidden = true;
  handlers.visibilitychange();
  assert.equal(timers.size, 0);
  run("refresh(); loadMov(true)");
  assert.equal(calls.length, 3);
  document.hidden = false;
  handlers.visibilitychange();
  assert.match(calls[3].url, /movimientos/);
  location.hash = "#exportar";
  handlers.hashchange();
  assert.equal(calls[4].url, "/api/wallets/export");
  calls[3].finish({});
  calls[4].finish({});
  await settle();
  run("refresh()");
  assert.equal(calls.length, 5);
});
