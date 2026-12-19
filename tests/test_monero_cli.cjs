const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

// Solo el aviso de monero-wallet-cli de nav.js (sin DOM: el manejador del clic no se registra).
const src = fs.readFileSync(path.join(__dirname, "../panel/nav.js"), "utf8");
const part = src.slice(src.indexOf("// monero-wallet-cli: aviso común"), src.indexOf("// Paginación numerada"));
const ctx = vm.createContext({});
vm.runInContext(src.match(/^const navT = .*$/m)[0] + "\n" + part, ctx);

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

// Identidad → Carteras: la columna Estado de una cartera Monero minada sin archivos.
const idHtml = fs.readFileSync(path.join(__dirname, "../panel/identity.html"), "utf8");
const cardSrc = idHtml.slice(idHtml.indexOf("function walletsCard(w)"));
const card = cardSrc.slice(0, cardSrc.indexOf("\n}\n") + 3);
const idCtx = vm.createContext({});
require("./i18n_env.cjs").loadI18n(idCtx, "es");   // T() con el diccionario español
// tipH: los globos de ayuda (la explicación de dónde se guardan las carteras va en el de «Monero»).
vm.runInContext(idHtml.match(/const esc = .*\n/)[0] + "const mark = a => a;\n" + idHtml.slice(idHtml.indexOf("let TIPN = 0;"), idHtml.indexOf("// ---", idHtml.indexOf("const tipH = ")))
  + src.match(/^const navT = .*$/m)[0] + "\n" + part + card + "this.walletsCard = walletsCard;", idCtx);
const xmrRow = (x, extra = {}) => idCtx.walletsCard({ xmr: [{ id: "AXMR", label: "AXMR", address: "4AXMR", mined: true, ...x }],
  btc: [], monero_cli: true, dir: "/w", ...extra });

test("mined wallet without files: «sin archivos» + «revisar altura» while the CLI is missing", () => {
  const h = xmrRow({ files: false }, { monero_cli: false, monero_cli_setup: { found: false, auto: true, job: {} } });
  assert.match(h, />sin archivos</);
  assert.match(h, />revisar altura</);
  assert.match(h, /se crearán solos en cuanto esté instalado, sin cambiar la wallet del atomic_xmr/);
  assert.doesNotMatch(h, /al usar o aplicar/);
});

test("mined wallet without files: «creando archivos…» once the CLI is there", () => {
  const h = xmrRow({ files: false, files_pending: true });
  assert.match(h, />creando archivos…</);
  assert.doesNotMatch(h, />sin archivos</);
});

test("files created in the background: both chips gone, no fix button", () => {
  const h = xmrRow({ files: true, height_ok: true });
  assert.doesNotMatch(h, /sin archivos|creando archivos|revisar altura|Corregir altura/);
  assert.match(h, /Usar en el atomic_xmr/);
});

test("failed creation shows the error (escaped) in the chip's title", () => {
  const h = xmrRow({ files: false, files_error: 'monero-wallet-cli no creó la wallet: <x>"' });
  assert.match(h, /title="No se pudieron crear: monero-wallet-cli no creó la wallet: &lt;x&gt;&quot;">sin archivos</);
});

test("download progress from the updater is shown as is", () => {
  const h = ctx.moneroCliAction({ found: false, auto: true, job: { phase: "running",
    message: "Descargando monero-linux-x64-v0.18.4.4.tar.bz2: 68/85 MB (80 %) · 240 KB/s" } });
  assert.match(h, /instalando<\/span> Descargando monero-linux-x64-v0\.18\.4\.4\.tar\.bz2: 68\/85 MB \(80 %\) · 240 KB\/s/);
});

// Columna Estado: check verde «OK» cuando no hay ningún aviso, con lo comprobado en el title.
const okChip = h => (h.match(/<span class="pill ok chk" title="([^"]*)">OK<\/span>/) || [])[1];

test("all fine: green OK with what was checked (files + start height)", () => {
  const h = xmrRow({ files: true, height_ok: true, restore_height: 3291500 });
  assert.equal(okChip(h), "Archivos creados y altura de inicio comprobada (3291500)");
});

test("active wallet: «en uso» and the check together on one line", () => {
  const h = xmrRow({ files: true, height_ok: true, restore_height: 3291500, active: true });
  assert.match(h, /<td style="white-space:nowrap"><span class="pill ok">en uso por el atomic_xmr<\/span>\s*<span class="pill ok chk"/);
});

test("no check while files are being created or with any warning", () => {
  for (const x of [{ files: false, files_pending: true }, { files: false }, { files: false, files_error: "x" },
                   { files: true, height_ok: false }]) {
    const h = xmrRow(x);
    assert.equal(okChip(h), undefined, JSON.stringify(x));
    assert.match(h, /pill warn/);
  }
});

test("original wallet: no height claim; BTC: key saved and checked", () => {
  const orig = idCtx.walletsCard({ xmr: [{ id: "o", label: "Wallet original", address: "4o", mined: false, original: true, active: true, files: true }],
    btc: [], monero_cli: true, dir: "/w" });
  assert.equal(okChip(orig), "Wallet del atomic_xmr con sus propios archivos");
  const btc = idCtx.walletsCard({ xmr: [], btc: [{ id: "b", label: "b", address: "bc1qb", mined: true }], monero_cli: true, dir: "/w" });
  assert.equal(okChip(btc), "Clave privada guardada; al guardarla se comprobó que corresponde a la dirección");
});
