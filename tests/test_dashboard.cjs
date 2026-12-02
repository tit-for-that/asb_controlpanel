const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const html = fs.readFileSync(path.join(__dirname, "../panel/index.html"), "utf8");
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1]
  .replace(/\nload\(\);\nloadDetails\(\);\s*$/, "");

test("the dashboard keeps its snapshot and schedules each poll after the previous one", async () => {
  const timers = new Map(), pending = [], rendered = [];
  const meta = { textContent: "" };
  const ctx = vm.createContext({
    AbortController,
    document: {
      addEventListener() {},
      querySelector: () => meta,
    },
    window: { addEventListener() {} },
    fetch: url => new Promise(resolve => pending.push({ url, resolve })),
    setTimeout: (callback, delay) => {
      const id = Symbol();
      timers.set(id, { callback, delay });
      return id;
    },
    clearTimeout: id => timers.delete(id),
    rendered,
  });
  vm.runInContext(script + "\nrender = snapshot => rendered.push(snapshot);", ctx);
  const next = () => {
    assert.equal(timers.size, 1);
    const [id, timer] = timers.entries().next().value;
    assert.notEqual(timer.delay, 12000);
    timers.delete(id);
    return timer;
  };
  const respond = async (data, request, ok = true) => {
    assert.equal(pending.length, 1);
    const { url, resolve } = pending.shift();
    assert.equal(url, "/api/status");
    assert.deepEqual([...timers.values()].map(t => t.delay), [12000]);
    resolve({ ok, status: ok ? 200 : 503, json: async () => data });
    await request;
  };

  await respond({ refreshing: true }, vm.runInContext("load()", ctx));
  assert.match(meta.textContent, /Actualizando/);
  assert.equal(rendered.length, 0);
  let timer = next();
  assert.equal(timer.delay, 2000);

  const first = { generated_at: "2026-12-02T13:00:00+01:00" };
  await respond(first, timer.callback());
  assert.equal(rendered.length, 1);
  assert.match(meta.textContent, /Datos del/);
  const timestampLabel = meta.textContent;

  timer = next();
  assert.equal(timer.delay, 15000);
  await respond({ ...first, refresh_error: "No se pudo consultar el RPC del ASB" }, timer.callback());
  assert.equal(rendered.length, 1);
  assert.ok(meta.textContent.startsWith(timestampLabel));
  assert.match(meta.textContent, /últimos datos disponibles/);

  await respond(null, next().callback(), false);
  assert.equal(rendered.length, 1);
  assert.ok(meta.textContent.startsWith(timestampLabel));
  assert.match(meta.textContent, /No se pudo contactar con el panel/);

  const recovered = { generated_at: "2026-12-02T13:01:00+01:00" };
  await respond(recovered, next().callback());
  assert.deepEqual(rendered, [first, recovered]);
  assert.doesNotMatch(meta.textContent, /No se pudo|últimos datos disponibles/);
});
