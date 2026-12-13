const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

// Solo el aviso de monero-wallet-cli de nav.js (sin DOM: el manejador del clic no se registra).
const src = fs.readFileSync(path.join(__dirname, "../panel/nav.js"), "utf8");
const part = src.slice(src.indexOf("// monero-wallet-cli: aviso común"), src.indexOf("// Paginación numerada"));
const ctx = vm.createContext({});
vm.runInContext(part, ctx);

test("installed: no notice", () => {
  assert.equal(ctx.moneroCliAction({ found: true, auto: true }), "");
});

test("LXC package: install button, no script", () => {
  const h = ctx.moneroCliAction({ found: false, auto: true, job: {} });
  assert.match(h, /^<span class="mcli-act">/);
  assert.match(h, /<button type="button" class="btn primary" data-monero-cli="install">Instalar monero-wallet-cli<\/button>/);
  assert.match(h, /firma/);
  assert.doesNotMatch(h, /instalar-monero-cli\.sh/);
});

test("LXC package: progress while queued or running, without the button", () => {
  for (const phase of ["queued", "running"]) {
    const h = ctx.moneroCliAction({ found: false, auto: true, job: { phase, message: "Descargando monero-linux-x64 (unos 85 MB)…" } });
    assert.doesNotMatch(h, /<button/);
    assert.match(h, /instalando<\/span> Descargando monero-linux-x64/);
  }
});

test("LXC package: last error shown (escaped) with the button to retry", () => {
  const h = ctx.moneroCliAction({ found: false, auto: true, job: { phase: "error", message: "<b>sin red</b>" } });
  assert.match(h, /data-monero-cli="install"/);
  assert.match(h, /Último intento: &lt;b&gt;sin red&lt;\/b&gt;/);
});

test("plain install keeps pointing to the script; Docker to the image", () => {
  assert.match(ctx.moneroCliAction({ found: false, auto: false }), /<code>scripts\/instalar-monero-cli\.sh<\/code>/);
  assert.doesNotMatch(ctx.moneroCliAction({ found: false, auto: false }), /<button/);
  assert.match(ctx.moneroCliAction({ found: false, auto: false, docker: true }), /imagen Docker/);
  assert.match(ctx.moneroCliAction(null), /instalar-monero-cli\.sh/);
});

test("follow: polls until installed and repaints each state", async () => {
  const states = [
    { found: false, auto: true, job: { phase: "running", message: "Descargando…" } },
    { found: true, auto: true, job: { phase: "done", message: "instalado" } },
  ];
  const painted = [], waits = [];
  const end = await ctx.moneroCliFollow({ found: false, auto: true, job: { phase: "queued" } }, {
    fetch: async () => states.shift(), wait: async ms => { waits.push(ms); }, paint: s => painted.push(s.job.phase),
  });
  assert.equal(end.found, true);
  assert.deepEqual(painted, ["queued", "running", "done"]);
  assert.deepEqual(waits, [3000, 3000]);
});

test("follow: stops on error and leaves the button", async () => {
  const painted = [];
  const end = await ctx.moneroCliFollow({ found: false, auto: true, job: { phase: "queued" } }, {
    fetch: async () => ({ found: false, auto: true, job: { phase: "error", message: "firma" } }),
    wait: async () => {}, paint: s => painted.push(ctx.moneroCliAction(s)),
  });
  assert.equal(end.found, false);
  assert.match(painted.at(-1), /data-monero-cli="install"/);
});
