// Una sola contraseña (la del panel): nav.js ya no pide nada de antemano y, cuando el servidor contesta
// 401 {need_password}, abre el diálogo «Confirma la contraseña del panel» y repite la petición con ella.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const src = fs.readFileSync(path.join(__dirname, "../panel/nav.js"), "utf8");

function fakeEl() {
  const kids = {};
  return {
    style: {}, hidden: false, value: "", textContent: "", innerHTML: "", open: false, checked: false,
    querySelector(sel) { return (kids[sel] ||= fakeEl()); },
    appendChild() {}, focus() {}, remove() {},
    showModal() { this.open = true; this.onShow(this); },
    close() { this.open = false; },
    onShow() {},
  };
}

const res = (status, body) => ({
  status, ok: status >= 200 && status < 300,
  json: async () => body, clone() { return res(status, body); },
});

// answers: lista de lo que se teclea en cada diálogo (null = Cancelar).
function load(server, answers = []) {
  const calls = [], dialogs = [];
  let dlg = null;
  const document = {
    getElementById: (id) => (id === "pwdlg" ? dlg : null),
    createElement: () => {
      dlg = fakeEl();
      dlg.onShow = (d) => {
        dialogs.push({ why: d.querySelector("#pwwhy").textContent, wrong: !d.querySelector("#pwbad").hidden });
        const v = answers.shift();
        setImmediate(() => {
          if (v == null) return d.querySelector("#pwcancel").onclick();
          d.querySelector("#pwconfirm").value = v;
          d.querySelector("#pwform").onsubmit({ preventDefault() {} });
        });
      };
      return dlg;
    },
    body: { appendChild() {} }, head: { appendChild() {} },
    querySelectorAll: () => [],
    addEventListener() {},
  };
  const ctx = {
    document, location: { pathname: "/config", href: "" }, localStorage: { getItem() {}, setItem() {} },
    setImmediate, console,
  };
  ctx.window = ctx;
  ctx.fetch = async (url, init = {}) => {
    calls.push({ url, body: init.body ? JSON.parse(init.body) : null });
    if (url === "/api/ajustes" && !init.method) return res(200, { login: true });
    return server(url, init.body ? JSON.parse(init.body) : null);
  };
  vm.createContext(ctx);
  vm.runInContext(src, ctx);
  const post = (url, body) => ctx.window.fetch(url, { method: "POST", headers: {}, body: JSON.stringify(body) });
  return { ctx, calls: () => calls.filter(c => c.body), dialogs, post };
}

const PANEL = "clave-del-panel";
// Servidor de prueba: /api/withdraw es crítica; /api/restart, normal.
const server = (url, body) => {
  if (url === "/api/restart") return res(200, { ok: true });
  if (url === "/api/withdraw") {
    if (!body.password || body.password === "sin-contraseña") return res(401, { error: "Esta acción pide confirmar la contraseña del panel", need_password: true });
    if (body.password !== PANEL) return res(401, { error: "Contraseña del panel incorrecta", need_password: true, wrong: true });
    return res(200, { ok: true, sent: body.action });
  }
  return res(404, {});
};

test("askRpcPassword no pide nada: devuelve sin-contraseña", async () => {
  const t = load(server);
  assert.equal(await t.ctx.askRpcPassword("lo que sea", { always: true }), "sin-contraseña");
  assert.equal(t.dialogs.length, 0);
});

test("acción normal: una sola petición y ningún diálogo", async () => {
  const t = load(server);
  const r = await t.post("/api/restart", {});
  assert.equal(r.status, 200);
  assert.equal(t.calls().length, 1);
  assert.equal(t.dialogs.length, 0);
});

test("acción crítica: pide la contraseña del panel y repite la petición con ella", async () => {
  const t = load(server, [PANEL]);
  const r = await t.post("/api/withdraw", { action: "send", amount: "0.1" });
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { ok: true, sent: "send" });
  assert.equal(t.dialogs.length, 1);
  assert.match(t.dialogs[0].why, /La misma con la que entras al panel/);
  assert.equal(t.dialogs[0].wrong, false);
  const sent = t.calls();
  assert.equal(sent.length, 2);
  assert.deepEqual(sent[1].body, { action: "send", amount: "0.1", password: PANEL });
});

test("contraseña incorrecta: lo dice y la vuelve a pedir", async () => {
  const t = load(server, ["mala", PANEL]);
  const r = await t.post("/api/withdraw", { action: "send" });
  assert.equal(r.status, 200);
  assert.deepEqual(t.dialogs.map(d => d.wrong), [false, true]);
  assert.deepEqual(t.calls().map(c => c.body.password), [undefined, "mala", PANEL]);
});

test("Cancelar: la página recibe el 401 y no se repite nada", async () => {
  const t = load(server, [null]);
  const r = await t.post("/api/withdraw", { action: "send" });
  assert.equal(r.status, 401);
  assert.equal(t.calls().length, 1);
});

test("sesión caducada: vuelve al login sin pedir contraseña", async () => {
  const t = load(() => res(401, { error: "Sesión caducada", login: true }));
  const r = await t.post("/api/withdraw", { action: "send" });
  assert.equal(r.status, 401);
  assert.equal(t.ctx.location.href, "/login");
  assert.equal(t.dialogs.length, 0);
});

test("ninguna página pide ya la contraseña de asb-controller", () => {
  const dir = path.join(__dirname, "../panel");
  for (const f of fs.readdirSync(dir).filter(f => /\.(html|js)$/.test(f))) {
    const s = fs.readFileSync(path.join(dir, f), "utf8");
    assert.doesNotMatch(s, /[Cc]ontraseña de asb-controller/, f);
    assert.doesNotMatch(s, /askRpcPassword\([^)]*always/, f);
  }
});
