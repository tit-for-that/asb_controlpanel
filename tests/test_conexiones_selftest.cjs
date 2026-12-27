// Red → Conexiones, tarjeta «Prueba propia del .onion»: motivo sin repetir y «Anteriores» con separadores y marcas.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

const html = fs.readFileSync(path.join(__dirname, "../panel/conexiones.html"), "utf8");
const pick = (re) => html.match(re)[0];
const card = html.slice(html.indexOf("let STX = null;"), html.indexOf("async function selftestNow"));
const code = [pick(/const esc = .*\n/), pick(/const RH = .*\n/), "function ago() { return 'hace 1 min'; }", card].join("\n");

function load(lang = "es") {
  const ctx = vm.createContext({ Intl, Date });
  loadI18n(ctx, lang);
  vm.runInContext(code, ctx);
  return ctx;
}
const T = Math.floor(new Date(2026, 11, 15, 16, 37, 10).getTime() / 1000);
const TOR_DOWN = { ok: null, error: "tor_down", source: "panel" };

test("sin Tor del panel: el motivo dice qué hacer, una sola vez", () => {
  const ctx = load();
  ctx.d = { asb: { onion: { selftest: { streak: 0, warn: false, running: false, history: [],
    last: { ...TOR_DOWN, t: T, port: 9939, reason: "el Tor del panel no está disponible",
            detail: "El Tor del panel no está instalado: actualiza el panel (Configuración → Actualizaciones)." } } } } };
  const out = vm.runInContext("selftestCard(d)", ctx);
  assert.match(out, /no se pudo probar/);
  assert.match(out, /<dt>Motivo<\/dt><dd>El Tor del panel no está instalado: actualiza el panel/);
  assert.doesNotMatch(out, /no está disponible/);
  // Estado guardado por v1.0.66: detalle igual al motivo → no se repite entre paréntesis
  ctx.d.asb.onion.selftest.last.detail = "el Tor del panel no está disponible";
  const old = vm.runInContext("selftestCard(d)", ctx);
  assert.equal(old.match(/no está disponible/g).length, 1);
  // Un fallo de verdad: motivo corto y el detalle técnico entre paréntesis
  ctx.d.asb.onion.selftest.last = { t: T, ok: false, port: 9939, error: "unreachable", reason: "Tor no llega a la .onion", detail: "SOCKS 4" };
  assert.match(vm.runInContext("selftestCard(d)", ctx), /Tor no llega a la .onion <span class="sub">\(SOCKS 4\)<\/span>/);
});

test("Anteriores: separadas por « · », con ✓ / ✗ / – y el tiempo de las que responden", () => {
  const ctx = load();
  const hist = [{ t: T + 60, ok: true, total_s: 4.2 }, { ...TOR_DOWN, t: T }, { ...TOR_DOWN, t: T - 1 },
                { t: T - 1800, ok: false, error: "timeout" }, { t: T - 3600, ok: true, total_s: 4.25 }];
  ctx.d = { asb: { onion: { selftest: { streak: 0, warn: false, running: false, history: hist, last: hist[0] } } } };
  const out = vm.runInContext("selftestCard(d)", ctx);
  const ant = out.slice(out.indexOf("Anteriores:"));
  const text = ant.replace(/<[^>]+>/g, "").replace(/\s+/g, " ");
  assert.match(text, /Anteriores: 16:37 – · 16:37 – · 16:07 ✗ · 15:37 ✓ 4,3 s/);
  assert.match(ant, /title="[^"]*no se pudo probar \(tor_down\)"/);
  assert.match(ant, /title="[^"]*no responde \(timeout\)"/);
  // la última no se repite en «Anteriores»
  ctx.d.asb.onion.selftest.history = [hist[0]];
  assert.doesNotMatch(vm.runInContext("selftestCard(d)", ctx), /Anteriores/);
});

test("en inglés: estado, tiempos y «Anteriores» con el formato del idioma", () => {
  const ctx = load("en");
  const hist = [{ t: T + 60, ok: true, total_s: 4.25, connect_s: 1.5, first_byte_s: 0.4, port: 9939, source: "panel" }, { ...TOR_DOWN, t: T }];
  ctx.d = { asb: { onion: { selftest: { streak: 0, warn: false, running: false, history: hist, last: hist[0] } } } };
  const out = vm.runInContext("selftestCard(d)", ctx);
  const text = out.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");
  assert.match(text, /\.onion self-test answers Test now/);
  assert.match(text, /Tor connection 1\.5 s · first byte 0\.4 s · total 4\.3 s/);
  assert.match(text, /\(from the panel\)/);
  assert.match(text, /Earlier: 16:37 –/);
  assert.match(out, /title="[^"]*could not test \(tor_down\)"/);
});

test("puntos de encuentro sin conexión: conectando o reintentando", () => {
  const conn = (r, lang) => {
    const ctx = load(lang);
    vm.runInContext(html.slice(html.indexOf("function rvConn"), html.indexOf("function p2pCard")), ctx);
    ctx.r = { address: "/onion3/abc:8888", connection: "Disconnected", ...r };
    return vm.runInContext("rvConn(r)", ctx);
  };
  assert.equal(conn({ dialing: true, failed_dials: 0 }), "conectando por Tor…");
  assert.equal(conn({ dialing: false, failed_dials: 1 }), "reintentando por Tor… (intento 2)");
  assert.equal(conn({ dialing: true, address: "/dns4/a.org/tcp/443/wss" }, "en"), "connecting…");
  assert.equal(conn({ dialing: true, disabled: true }), "Disconnected");
  assert.equal(conn({}), "Disconnected");   // atomic_xmr anterior
});
