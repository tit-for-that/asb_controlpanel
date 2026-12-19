// Red → Nym: el botón «Nueva ruta» de la tarjeta de estado (solo conectado o conectando) y su progreso.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

const html = fs.readFileSync(path.join(__dirname, "../panel/conexiones.html"), "utf8");
const pick = (re) => html.match(re)[0];
const nym = html.slice(html.indexOf("// ------------------------------------------------------------------- Nym ---"), html.indexOf("async function nymPost"));
const code = [pick(/const esc = .*\n/), pick(/const RH = .*\n/), pick(/const short = .*\n/), pick(/const place = .*\n/), nym].join("\n");

function load(lang = "es") {
  const ctx = vm.createContext({ location: { hash: "#nym" }, Intl, Date });
  loadI18n(ctx, lang);
  vm.runInContext(code, ctx);
  return ctx;
}
const E = "8nZ3aKk5kqbdHGWGCbmjTVrkKoDPpLz9xN4FchQFDeMh", X = "2xU4CBE6QiiYt6EyBXSALwxkNvM7gqJfjHXaMkjiFmYW";
const N3 = "MASi45ub7Qe4ZE36UT5G6cU4ud8Fhhe4deS4F3cw9KTA", N4 = "b8dLcukC7edhDQ7cn5d4gEYkbUrMWeWQLGsCmrG6dLaY";
function card(ctx, state, extra = {}) {
  ctx.NS_ = { settings: { mode: "dvpn", entry: "", exit: "" }, daemon: true, installed: true, helper: true, tun: true,
    installed_version: "2026.17.0", version: "2026.17.0", firewall: { t: 1, lockdown: true, nym: true }, asb: { ready: true, want: false },
    status: { state, entry_id: E, exit_id: X, entry_addr: "1.2.3.4", exit_addr: "5.6.7.8" }, ...extra };
  return vm.runInContext("NS = NS_; nymStatusCard()", ctx);
}

test("«Nueva ruta» junto a «Desconectar» solo conectado o conectando", () => {
  const ctx = load();
  for (const st of ["connected", "connecting"]) {
    const h = card(ctx, st);
    assert.match(h, /data-nact="disconnect"[^>]*>Desconectar<\/button>\s*<button class="btn" data-nact="new_route"[^>]*>Nueva ruta<\/button>/);
  }
  for (const st of ["disconnected", "error", "offline", "disconnecting"]) assert.doesNotMatch(card(ctx, st), /data-nact="new_route"/);
  assert.match(card(ctx, "connected", { helper: false }), /data-nact="new_route"[^>]*disabled/);
});

test("en curso: «Cambiando de ruta…» y el botón desactivado", () => {
  const ctx = load();
  const h = card(ctx, "connecting", { route: { phase: "running", t: Date.now() / 1000, elapsed: 7, message: "Cambiando de ruta…",
    to: { entry: { id: N3, name: "zurich-1", country: "CH" }, exit: { id: N4, name: "vienna-1", country: "AT" } } } });
  assert.match(h, /<b>Cambiando de ruta…<\/b>/);
  assert.match(h, /Hacia zurich-1 \(CH\) → vienna-1 \(AT\) · 7 s/);
  assert.match(h, /data-nact="new_route"[^>]*disabled[^>]*>Cambiando de ruta…<\/button>/);
});

test("hecha: la entrada → salida nuevas; fallida: el error", () => {
  const ctx = load();
  const to = { entry: { id: N3, name: "zurich-1", country: "CH" }, exit: { id: N4, name: "vienna-1", country: "AT" },
    live: { entry_id: N3, exit_id: N4, entry_addr: "9.9.9.3:51822", exit_addr: "9.9.9.4:51822" } };
  let h = card(ctx, "connected", { route: { phase: "done", t: Date.now() / 1000, to } });
  assert.match(h, /Nueva ruta: zurich-1 \(CH\) → vienna-1 \(AT\)/);
  assert.match(h, /data-nact="new_route"(?![^>]*disabled)[^>]*>Nueva ruta</);
  // volvió a la ruta de los ajustes: se enseña la que hay de verdad
  h = card(ctx, "connected", { route: { phase: "done", t: Date.now() / 1000, to: { ...to, live: { entry_id: E, exit_id: X, entry_addr: "1.2.3.4:1", exit_addr: "5.6.7.8:1" } } } });
  assert.match(h, /Nueva ruta: 1\.2\.3\.4:1 → 5\.6\.7\.8:1/);
  h = card(ctx, "connecting", { route: { phase: "error", t: Date.now() / 1000, message: "Nym no ha conectado <b>" } });
  assert.match(h, /class="msg err"[^>]*>Nym no ha conectado &lt;b&gt;/);
  // pasados 10 minutos ya no se enseña
  assert.doesNotMatch(card(ctx, "connected", { route: { phase: "done", t: Date.now() / 1000 - 700, to } }), /Nueva ruta:/);
});

test("atomic_xmr fuera de Nym: falta la tabla, reinicio pendiente y aviso de swaps", () => {
  const ctx = load();
  const asb = (a, extra = {}) => { ctx.D_ = { settings: { enabled: true }, asb: { ready: true, want: true, applied: true, running: true, direct: true, ...a }, ...extra };
    return vm.runInContext("asbTxt(D_)", ctx); };
  assert.match(asb({ report: { applied: true, nym_split: true, table: ["x/asb-direct"] } }), /pill ok">activo/);
  assert.match(asb({ report: { applied: true, nym_split: true, table: [] } }), /falta la marca de nftables/);
  assert.match(asb({ report: { applied: false, nym_split: null } }), /falta la marca de nftables/);
  assert.match(asb({ report: { applied: true, table: ["x"] }, restart: { pending: "Conectar Nym", notice: "" } }), /se reiniciará en unos segundos/);
  assert.match(asb({ report: { applied: true, table: ["x"] }, restart: { pending: "Conectar Nym", notice: "Reinicia el atomic_xmr cuando termine el swap: Tor puede quedarse atascado tras cambiar Nym." } }),
    /class="notice"[^>]*>Reinicia el atomic_xmr cuando termine el swap/);
  ctx.D_ = { settings: { enabled: false }, asb: { ready: true, want: true, applied: true, running: true, direct: true, report: {} } };
  assert.match(vm.runInContext("asbTxt(D_)", ctx), /saldrá directo al conectar Nym/);
});

test("en inglés: botones, ruta en curso y estado con los textos de red.nym.*", () => {
  const ctx = load("en");
  let h = card(ctx, "connected");
  assert.match(h, /data-nact="disconnect"[^>]*>Disconnect<\/button>\s*<button class="btn" data-nact="new_route"[^>]*>New route<\/button>/);
  assert.match(h, /pill ok">Connected</);
  assert.match(h, /<dt>Mode<\/dt><dd>dVPN · 2 hops \(WireGuard\)/);
  h = card(ctx, "connecting", { route: { phase: "running", t: Date.now() / 1000, elapsed: 7, message: "Changing route…",
    to: { entry: { id: N3, name: "zurich-1", country: "CH" }, exit: { id: N4, name: "vienna-1", country: "AT" } } } });
  assert.match(h, /<b>Changing route…<\/b>\s*<div class="sub">To zurich-1 \(CH\) → vienna-1 \(AT\) · 7 s/);
  assert.doesNotMatch(h.replace(/<[^>]+>/g, " "), /[áéíóúñ¿¡]|Cambiando|Desconectar|Hacia/);
});
