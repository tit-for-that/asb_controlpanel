// Página Updates: un solo clic en «Actualizar ahora» lanza la actualización, la barra de progreso sigue los pasos de
// deploy/update.py (status.json) y la página sobrevive al reinicio del panel (sigue preguntando y se recarga al volver).
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

const script = fs.readFileSync(path.join(__dirname, "../panel/updates.html"), "utf8").match(/<script>([\s\S]*?)<\/script>/)[1];

function fakeEl() {
  const attrs = {}, classes = new Set();
  return {
    hidden: false, disabled: false, textContent: "", innerHTML: "", className: "", style: {}, onclick: null,
    classList: { toggle(c, on) { on ? classes.add(c) : classes.delete(c); }, contains: c => classes.has(c) },
    setAttribute(k, v) { attrs[k] = v; }, removeAttribute(k) { delete attrs[k]; }, getAttribute: k => attrs[k],
  };
}

function page(server) {
  const els = {}, timers = [], calls = [];
  const location = { assigned: null, reloaded: 0, assign(u) { this.assigned = u; }, reload() { this.reloaded++; } };
  const ctx = {
    document: { getElementById: id => (els[id] ||= fakeEl()) },
    location, Date, Math, String, JSON, Error, Number,
    setTimeout(fn) { timers.push(fn); return timers.length; }, clearTimeout() {},
    fetch: async (url, opts = {}) => {
      calls.push({ url, method: opts.method || "GET", body: opts.body });
      const [status, body] = server(url, opts);
      if (status === 0) throw new TypeError("Failed to fetch");
      return { status, ok: status >= 200 && status < 300, json: async () => body };
    },
  };
  vm.createContext(ctx);
  loadI18n(ctx, process.env.UPD_LANG || "es");
  vm.runInContext(script, ctx);
  const tick = async () => { const fn = timers.shift(); if (fn) fn(); await new Promise(setImmediate); };
  return { els, calls, location, tick, settle: () => new Promise(setImmediate) };
}

const base = { installed: "v1.0.71", latest: { tag: "v1.0.72", ready: true, notes: "## Cambios\n- **Nuevo** `x`\n<script>" },
  update_available: true, native: true, can_update: true, checked: 1, job: {} };

test("un clic en «Actualizar ahora» lanza la actualización sin un segundo botón", async () => {
  let job = {};
  const p = page((url, opts) => {
    if (url === "/api/updates/apply") return [202, { message: "Actualización solicitada." }];
    return [200, { ...base, job, can_update: !job.phase }];
  });
  await p.settle();
  assert.equal(p.els.apply.hidden, false);
  assert.equal(p.els.apply.textContent, "Actualizar ahora a v1.0.72");
  assert.doesNotMatch(p.els.notes.innerHTML, /<script>/);
  assert.match(p.els.notes.innerHTML, /<strong>Nuevo<\/strong> <code>x<\/code>/);
  p.els.apply.onclick();
  await p.settle();
  const post = p.calls.find(c => c.method === "POST");
  assert.equal(post.url, "/api/updates/apply");
  assert.deepEqual(JSON.parse(post.body), { tag: "v1.0.72" });
  assert.equal(p.els.progress.hidden, false);

  job = { tag: "v1.0.72", phase: "downloading", step: "download", percent: 20, bytes: 12.3e6, total: 40e6, bps: 1.2e6 };
  await p.tick();
  assert.equal(p.els.pct.textContent, "20 %");
  assert.equal(p.els.detail.textContent, "Descargando paquete… 12,3 MB / 40,0 MB · 1,2 MB/s");
  assert.match(p.els.steps.innerHTML, /class="done".*Comprobando la publicación/);
  assert.match(p.els.steps.innerHTML, /class="cur" aria-current="step">.*Descargando el paquete/);
  assert.equal(p.els.check.disabled, true);
  assert.equal(p.els.actions.hidden, true);   // mientras actualiza, solo la barra
});

test("durante el reinicio sigue preguntando y recarga la página cuando el panel vuelve", async () => {
  let mode = "applying";
  const p = page(url => {
    if (mode === "down") return [0];
    return [200, { ...base, can_update: false, job: { tag: "v1.0.72", phase: "applying", step: "install", percent: 69 } }];
  });
  await p.settle();
  assert.match(p.els.detail.textContent, /Instalando|^$/);
  mode = "down";
  await p.tick();
  assert.match(p.els.detail.textContent, /Reiniciando el panel/);
  assert.equal(p.els.progress.hidden, false);
  await p.tick();   // sigue caído: sigue preguntando
  assert.equal(p.location.reloaded, 0);
  mode = "up";
  await p.tick();
  assert.equal(p.location.reloaded, 1);
});

test("tras el reinicio sin sesión vuelve a Updates después de entrar", async () => {
  let mode = "applying";
  const p = page(() => mode === "down" ? [0] : mode === "401" ? [401, { login: true }]
    : [200, { ...base, can_update: false, job: { tag: "v1.0.72", phase: "applying", step: "restart", percent: 73 } }]);
  await p.settle();
  mode = "down"; await p.tick();
  mode = "401"; await p.tick();
  assert.equal(p.location.assigned, "/login?next=/updates");
});

test("un error dice en qué paso falló y deja reintentar", async () => {
  const p = page(() => [200, { ...base, job: { tag: "v1.0.72", phase: "error", step: "swaps", percent: 65, t: Date.now() / 1000,
    message: "Hay swaps en curso o el atomic_xmr no ha podido confirmar su estado." } }]);
  await p.settle();
  assert.equal(p.els.detail.className, "is-bad");
  assert.match(p.els.detail.textContent, /Error en «Comprobando que no hay swaps en curso»: Hay swaps/);
  assert.match(p.els.steps.innerHTML, /class="fail"><span class="ic" aria-hidden="true">✕<\/span>Comprobando que no hay swaps/);
  assert.match(p.els.bar.className, /failed/);
  assert.equal(p.els.apply.textContent, "Reintentar la actualización");
});

test("si el panel rechaza la solicitud (swaps en curso), lo dice junto al botón", async () => {
  const p = page(url => url === "/api/updates/apply" ? [400, { error: "Hay 1 swap(s) que podrían estar en curso. No se cambia nada." }]
    : [200, base]);
  await p.settle();
  p.els.apply.onclick();
  await p.settle();
  assert.equal(p.els.err.hidden, false);
  assert.match(p.els.err.textContent, /swap/);
  assert.equal(p.els.progress.hidden, true);
  assert.equal(p.els.apply.disabled, false);
});

test("los estados de los actualizadores anteriores (sin step) también se pintan", async () => {
  const { view } = (() => { const m = { exports: {} }, c = vm.createContext({ module: m, document: { getElementById: () => fakeEl() } });
    loadI18n(c, "es"); vm.runInContext(script, c); return m.exports; })();
  assert.equal(view({ phase: "downloading", message: "Descargando y verificando el paquete…" }).pct, null);
  assert.equal(view({ phase: "downloading" }).step, "download");
  assert.equal(view({ phase: "applying" }).step, "restart");
  assert.equal(view({ phase: "done", tag: "v1.0.72" }).pct, 100);
  assert.equal(view({ phase: "queued" }).pct, 0);
});

test("al terminar, 100 % y la versión instalada", async () => {
  const p = page(() => [200, { ...base, installed: "v1.0.72", update_available: false, can_update: false,
    job: { tag: "v1.0.72", phase: "done", percent: 100, t: Date.now() / 1000, message: "Actualización a v1.0.72 instalada." } }]);
  await p.settle();
  assert.equal(p.els.pct.textContent, "100 %");
  assert.equal(p.els.detail.textContent, "Actualización a v1.0.72 instalada.");
  assert.match(p.els.bar.className, /done/);
  assert.equal(p.els.state.textContent, "Al día");
  assert.match(p.els.steps.innerHTML, /Actualización a v1.0.72 instalada/);
});

// En inglés: los mensajes de status.json los escribe deploy/update.py en español (también el actualizador instalado,
// que es el de la versión anterior): la página los traduce por el texto exacto o por el paso.
function pageEn(server) {
  process.env.UPD_LANG = "en";
  try { return page(server); } finally { delete process.env.UPD_LANG; }
}

test("en inglés, los pasos, la descarga y el error de un status.json en español salen traducidos", async () => {
  let job = { tag: "v1.0.72", phase: "downloading", step: "download", percent: 20, bytes: 12.3e6, total: 40e6, bps: 1.2e6,
    message: "Descargando el paquete… 12,3 MB / 40,0 MB · 1,2 MB/s" };
  const p = pageEn(() => [200, { ...base, can_update: false, job }]);
  await p.settle();
  assert.equal(p.els.detail.textContent, "Downloading package… 12.3 MB / 40.0 MB · 1.2 MB/s");
  assert.match(p.els.steps.innerHTML, /class="done".*Checking the release on GitHub/);
  assert.equal(p.els.state.textContent, "Updating…");
  job = { tag: "v1.0.72", phase: "applying", step: "probe", percent: 90, message: "Comprobando que el panel y atomic_xmr responden… (7 s)" };
  await p.tick();
  assert.equal(p.els.detail.textContent, "Checking the panel and atomic_xmr respond… (7 s)");
  job = { tag: "v1.0.72", phase: "applying", step: "extras", percent: 95, message: "Preparando componentes: Comprobando simplex-chat (bot de avisos)…" };
  await p.tick();
  assert.equal(p.els.detail.textContent, "Preparing components: simplex-chat (alerts bot)…");
  job = { tag: "v1.0.72", phase: "applying", step: "extras", percent: 96, message: "Preparando componentes: Descargando monero-wallet-cli 0.18… 3 MB" };
  await p.tick();
  assert.equal(p.els.detail.textContent, "Preparing components: monero-wallet-cli…");
  job = { tag: "v1.0.72", phase: "applying", step: "install", percent: 70, message: "Un texto nuevo que esta página no conoce…" };
  await p.tick();
  assert.equal(p.els.detail.textContent, "Installing the panel and atomic_xmr…");
});

test("en inglés, un error conocido de update.py y el resultado final", async () => {
  const p = pageEn(() => [200, { ...base, job: { tag: "v1.0.72", phase: "error", step: "swaps", percent: 65, t: Date.now() / 1000,
    message: "Hay swaps en curso o el atomic_xmr no ha podido confirmar su estado." } }]);
  await p.settle();
  assert.equal(p.els.detail.textContent, "Error at “Checking there are no swaps in progress”: There are swaps in progress or atomic_xmr could not confirm their state.");
  assert.equal(p.els.apply.textContent, "Retry the update");
  assert.equal(p.els.state.textContent, "The update failed");
  const q = pageEn(() => [200, { ...base, installed: "v1.0.72", update_available: false, can_update: false,
    job: { tag: "v1.0.72", phase: "done", percent: 100, t: Date.now() / 1000, message: "Actualización a v1.0.72 instalada." } }]);
  await q.settle();
  assert.equal(q.els.detail.textContent, "Update to v1.0.72 installed.");
  assert.equal(q.els.state.textContent, "Up to date");
  assert.equal(q.els.status.textContent, "You have the latest version available for this installation.");
});

test("todos los mensajes fijos de deploy/update.py tienen traducción en la página", () => {
  const src = fs.readFileSync(path.join(__dirname, "../deploy/update.py"), "utf8").split("def apply(tag):")[1];
  const fixed = [...src.matchAll(/(?:step\(tag, "\w+", |raise (?:ValueError|RuntimeError)\()"([^"{]+)"/g)].map(m => m[1]);
  assert.ok(fixed.length >= 15, fixed.join(" | "));
  const m = { exports: {} }, c = vm.createContext({ module: m, document: { getElementById: () => fakeEl() } });
  loadI18n(c, "en");
  vm.runInContext(script, c);
  for (const t of fixed) {
    const out = m.exports.msgText(t, "install");
    assert.doesNotMatch(out, /[áéíóúñ¿¡]|Comprobando|Instalando/, `${t} → ${out}`);
    assert.notEqual(out, c.T("updates.paso.install") + "…", `sin traducción propia: ${t}`);
  }
});
