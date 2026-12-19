// Configuración → Avisos → pestaña «Configuración»: validación, vista previa, marcadores y filas de cada aviso.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { loadI18n } = require("./i18n_env.cjs");

const html = fs.readFileSync(path.join(__dirname, "../panel/avisos.html"), "utf8");
const pick = (re) => html.match(re)[0];
const part = html.slice(html.indexOf("const DRAFT = {}"), html.indexOf("function tRefreshRow"));
const code = [pick(/const esc = .*\n/), "let D = null;", part].join("\n");

const T = (over = {}) => ({
  key: "swap_new", group: "Swaps", name: "Swap nuevo", default: "🔄 Swap nuevo {swap}: {estado}{importes}",
  text: "🔄 Swap nuevo {swap}: {estado}{importes}", custom: false, event: "swap_new", required: ["swap"],
  vars: [{ name: "swap", help: "id", example: "3f9c1a2b" }, { name: "estado", help: "estado", example: "BTC cobrado" },
         { name: "importes", help: "importes", example: " · 0.01 BTC ↔ 0.5 XMR" }],
  preview: "", ...over,
});
const FIXED = T({ key: "asb_up", group: "atomic_xmr", name: "atomic_xmr recuperado", default: "🟢 vuelve", text: "🟢 vuelve", event: "asb", required: [], vars: [] });

function load(texts = [T(), FIXED], lang = "es") {
  const ctx = vm.createContext({});
  loadI18n(ctx, lang);
  vm.runInContext(code, ctx);
  ctx.D = { texts, texts_max: 1000, events: { swap_new: "Swap nuevo", asb: "atomic_xmr" }, settings: { events: { swap_new: true, asb: false } } };
  vm.runInContext("D = globalThis.D", ctx);
  return ctx;
}
const run = (ctx, expr) => vm.runInContext(expr, ctx);

test("validación igual que la del servidor", () => {
  const ctx = load();
  ctx.t = T();
  const chk = (s) => { ctx.s = s; return run(ctx, "tCheck(t, s)"); };
  assert.equal(chk("{swap} {estado}"), "");
  assert.equal(chk("{{literal}} {swap}"), "");
  assert.match(chk("{swap} {nada}"), /^Marcador desconocido: \{nada\}\. Este aviso admite: \{swap\}, \{estado\}, \{importes\}/);
  assert.match(chk("Swap {estado}"), /^Falta \{swap\}/);
  assert.match(chk("{swap"), /Llaves sin cerrar/);
  assert.match(chk("{swap} }"), /Llave suelta/);
  assert.match(chk("<b>{swap}</b>"), /Sin HTML/);
  assert.match(chk("{swap} &lt;"), /Sin HTML/);
  assert.equal(chk("{swap} <3 & más"), "");
  assert.match(chk("  "), /vacío/);
  assert.match(chk("{swap}" + "x".repeat(1000)), /Demasiado largo: 1006 caracteres \(máximo 1000\)/);
  ctx.t = FIXED;
  assert.match(run(ctx, "tCheck(t, '🟢 {swap}')"), /no admite marcadores/);
});

test("vista previa con los ejemplos", () => {
  const ctx = load();
  ctx.t = T();
  assert.equal(run(ctx, "tPreview(t, ' {{x}} Swap {swap}: {estado}{importes} ')"), "{x} Swap 3f9c1a2b: BTC cobrado · 0.01 BTC ↔ 0.5 XMR");
});

test("fila: marcadores como chips (obligatorio resaltado), botones y aviso desactivado", () => {
  const ctx = load();
  let row = run(ctx, "tRow(D.texts[0])");
  assert.match(row, /data-chip="swap" title="id · ejemplo: 3f9c1a2b · obligatorio"/);
  assert.match(row, /class="chip req used"/);
  assert.match(row, /<button class="btn primary" data-tsave disabled>Guardar/);   // sin cambios
  assert.match(row, /data-treset disabled/);
  assert.match(row, /🔄 Swap nuevo 3f9c1a2b: BTC cobrado · 0.01 BTC ↔ 0.5 XMR/);
  // escrito y con error: guardar y probar deshabilitados, la vista previa sigue con el texto bueno
  run(ctx, "DRAFT.swap_new = 'Swap {nada}'");
  row = run(ctx, "tRow(D.texts[0])");
  assert.match(row, /sin guardar/);
  assert.match(row, /textarea class="field bad"/);
  assert.match(row, /data-tsave disabled/);
  assert.match(row, /data-ttest disabled/);
  assert.match(row, /Marcador desconocido: \{nada\}/);
  run(ctx, "DRAFT.swap_new = 'Nuevo {swap}'");
  row = run(ctx, "tRow(D.texts[0])");
  assert.match(row, /data-tsave >Guardar/);
  assert.match(row, /Nuevo 3f9c1a2b/);
  // propio: «propio» y Restaurar activo; aviso apagado en «Qué avisar»
  row = run(ctx, "tRow(D.texts[1])");
  assert.match(row, /Sin marcadores: texto fijo/);
  assert.match(row, /este aviso está desactivado/);
  assert.match(run(ctx, "tRow({...D.texts[1], custom: true})"), /<span class="tag">propio<\/span>[\s\S]*data-treset  title/);
});

test("grupos, búsqueda y «solo los cambiados»", () => {
  const ctx = load([T(), FIXED, { ...FIXED, key: "asb_down", name: "atomic_xmr parado", text: "🔴 parado", custom: true }]);
  let out = run(ctx, "configPane(D)");
  assert.match(out, /data-group="Swaps" open/);
  assert.match(out, /data-group="atomic_xmr" ><summary>atomic_xmr\s*<span class="tag">2<\/span><span class="tag">1 propio<\/span>/);
  assert.match(out, /Solo los cambiados \(1\)/);
  run(ctx, "TONLY = true");
  out = run(ctx, "configPane(D)");
  assert.doesNotMatch(out, /data-key="swap_new"/);
  assert.match(out, /data-key="asb_down"/);
  run(ctx, "TONLY = false; TQ = 'nuevo'");
  out = run(ctx, "configPane(D)");
  assert.match(out, /data-key="swap_new"/);
  assert.doesNotMatch(out, /data-key="asb_down"/);
  run(ctx, "TQ = 'zzz'");
  assert.match(run(ctx, "configPane(D)"), /Ningún aviso coincide/);
});

test("los textos se escapan (nada de HTML del usuario en la página)", () => {
  const ctx = load([T({ text: "{swap} \"><img src=x onerror=alert(1)>", custom: true })]);
  const row = run(ctx, "tRow(D.texts[0])");
  assert.doesNotMatch(row, /<img/);
  assert.match(row, /&lt;img src=x/);
});

test("idioma de los avisos y «Restaurar textos por defecto»", () => {
  // Panel en español: el selector con «Igual que el panel (Español)», Español y English; sin textos propios, el botón apagado
  let ctx = load();
  let out = run(ctx, "configPane(D)");
  assert.match(out, /Idioma de los avisos/);
  assert.match(out, /<option value="panel" selected>Igual que el panel \(Español\)<\/option><option value="es">Español<\/option><option value="en">English<\/option>/);
  assert.match(out, /id="tresetall" disabled title="No hay textos propios/);
  assert.match(out, /Tus textos propios no cambian/);
  // Con un texto propio y los avisos en inglés: el botón explica qué hace y la confirmación también
  ctx = load([T(), { ...FIXED, custom: true, text: "🟢 propio" }]);
  run(ctx, "D.settings.lang = 'en'; D.texts_lang = 'en'");
  out = run(ctx, "configPane(D)");
  assert.match(out, /<option value="en" selected>English/);
  assert.match(out, /id="tresetall"  title="Borra tus textos propios: todos los avisos vuelven a los de fábrica en English">Restaurar textos por defecto/);
  assert.equal(run(ctx, "T('avisos.tx.confirm_restaurar_todos', { n: 1, idioma: langName(D.texts_lang) })"),
    "Se borrará tu texto propio y todos los avisos volverán a los textos de fábrica en English. No se puede deshacer. ¿Seguir?");
  // Interfaz en inglés
  ctx = load([T(), { ...FIXED, custom: true }, { ...FIXED, key: "asb_down", custom: true }], "en");
  run(ctx, "D.texts_lang = 'en'");
  out = run(ctx, "configPane(D)");
  assert.match(out, /Alert language/);
  assert.match(out, /<option value="panel" selected>Same as the panel \(English\)<\/option>/);
  assert.match(out, />Restore default texts</);
  assert.equal(run(ctx, "T('avisos.tx.confirm_restaurar_todos', { n: 2, idioma: langName(D.texts_lang) })"),
    "Your 2 custom texts will be deleted and every alert will go back to the default texts in English. This cannot be undone. Continue?");
  // el mensaje tras guardar el idioma
  run(ctx, "TLMSG = { t: T('avisos.tx.idioma_guardado'), ok: true }");
  assert.match(run(ctx, "configPane(D)"), /<span id="tlmsg" class="msg-ok"[^>]*>Alert language saved ✓/);
});

test("la página manda las acciones del idioma y de restaurar", () => {
  assert.match(html, /action: "texts_lang", lang/);
  assert.match(html, /action: "texts_reset"/);
  assert.match(html, /confirm\(T\("avisos\.tx\.confirm_restaurar_todos"/);
});
