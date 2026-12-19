// Firefox sin ventana (--headless) manejado por WebDriver BiDi, sin dependencias (WebSocket de Node). Para las
// pruebas que necesitan un navegador de verdad (tests/test_i18n_paginas.cjs). Perfil temporal propio, sin salida a
// internet (proxy muerto salvo para 127.0.0.1) y se cierra al terminar: browser.close().
//   const b = await launch(); const p = await b.page({ width: 1360, height: 900 }); await p.goto(url);
//   await p.eval("document.title"); await p.screenshot("x.png"); await b.close();
// launch({ prefs: { "intl.accept_languages": "en-US, en" } }): preferencias de Firefox de más (p. ej. el idioma).
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

function findFirefox() {
  const c = [process.env.FIREFOX, "/usr/bin/firefox", "/usr/local/bin/firefox", "/snap/bin/firefox",
    "/Applications/Firefox.app/Contents/MacOS/firefox"].filter(Boolean);
  return c.find(p => { try { fs.accessSync(p, fs.constants.X_OK); return true; } catch (_) { return false; } }) || null;
}

const PREFS = {
  "network.proxy.type": 1, "network.proxy.http": "127.0.0.1", "network.proxy.http_port": 9, "network.proxy.ssl": "127.0.0.1",
  "network.proxy.ssl_port": 9, "network.proxy.share_proxy_settings": true, "network.proxy.no_proxies_on": "127.0.0.1,localhost",
  "network.proxy.allow_hijacking_localhost": false, "app.update.enabled": false, "app.update.auto": false,
  "datareporting.healthreport.uploadEnabled": false, "datareporting.policy.dataSubmissionEnabled": false,
  "toolkit.telemetry.enabled": false, "browser.shell.checkDefaultBrowser": false, "browser.startup.homepage_override.mstone": "ignore",
  "services.settings.server": "http://127.0.0.1:9/", "extensions.update.enabled": false, "browser.safebrowsing.malware.enabled": false,
  "browser.safebrowsing.phishing.enabled": false, "network.captive-portal-service.enabled": false, "network.connectivity-service.enabled": false,
  "dom.disable_open_during_load": true, "browser.download.dir": "/nonexistent", "browser.download.useDownloadDir": false,
};

async function launch(opts = {}) {
  const bin = opts.firefox || findFirefox();
  if (!bin) throw new Error("no hay Firefox");
  // El Firefox de snap solo puede escribir en su carpeta de ~/snap/firefox/common.
  const snapHome = path.join(os.homedir(), "snap/firefox/common");
  const baseDir = fs.realpathSync(bin).includes("/snap/") || fs.readFileSync(bin, "latin1").includes("snap") ? snapHome : os.tmpdir();
  fs.mkdirSync(baseDir, { recursive: true });
  const profile = fs.mkdtempSync(path.join(baseDir, "am-test-profile-"));
  fs.writeFileSync(path.join(profile, "user.js"), Object.entries({ ...PREFS, ...(opts.prefs || {}) }).map(([k, v]) => `user_pref(${JSON.stringify(k)}, ${JSON.stringify(v)});`).join("\n"));
  const proc = spawn(bin, ["--headless", "--no-remote", "--profile", profile, "--remote-debugging-port", "0"],
    { env: { ...process.env, TZ: opts.tz || process.env.TZ || "Europe/Madrid", MOZ_HEADLESS: "1" }, stdio: ["ignore", "pipe", "pipe"] });
  const cleanup = () => { try { proc.kill("SIGTERM"); } catch (_) {} try { fs.rmSync(profile, { recursive: true, force: true }); } catch (_) {} };
  const wsUrl = await new Promise((ok, bad) => {
    let buf = "";
    const timer = setTimeout(() => { cleanup(); bad(new Error("Firefox no arranca: " + buf.slice(-400))); }, 30000);
    const on = d => { buf += d; const m = /WebDriver BiDi listening on (ws:\/\/\S+)/.exec(buf); if (m) { clearTimeout(timer); ok(m[1]); } };
    proc.stdout.on("data", on); proc.stderr.on("data", on);
    proc.on("exit", c => { clearTimeout(timer); bad(new Error("Firefox se cerró (" + c + "): " + buf.slice(-400))); });
  });
  const ws = new WebSocket(wsUrl.replace(/\/?$/, "/session"));
  await new Promise((ok, bad) => { ws.onopen = ok; ws.onerror = () => bad(new Error("BiDi: no conecta")); });
  let seq = 0;
  const pending = new Map(), listeners = [];
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id != null && pending.has(m.id)) {
      const { ok, bad } = pending.get(m.id); pending.delete(m.id);
      m.type === "error" ? bad(new Error(`${m.error}: ${m.message}`)) : ok(m.result);
    } else if (m.type === "event") listeners.forEach(f => f(m));
  };
  const send = (method, params = {}) => new Promise((ok, bad) => { const id = ++seq; pending.set(id, { ok, bad }); ws.send(JSON.stringify({ id, method, params })); });
  await send("session.new", { capabilities: { alwaysMatch: { acceptInsecureCerts: true } } });
  await send("session.subscribe", { events: ["log.entryAdded"] });

  const browser = {
    async page(vp = { width: 1360, height: 900 }, dpr = 1) {
      const { context } = await send("browsingContext.create", { type: "tab" });
      await send("browsingContext.setViewport", { context, viewport: vp, devicePixelRatio: dpr });
      const logs = [];
      listeners.push(m => { if (m.method === "log.entryAdded" && m.params.source && m.params.source.context === context) logs.push(m.params); });
      return {
        logs,
        goto: (url) => send("browsingContext.navigate", { context, url, wait: "complete" }),
        // Evalúa una expresión (puede devolver una promesa) y devuelve su valor ya en JSON.
        async eval(expr) {
          const r = await send("script.evaluate", { expression: `(async () => JSON.stringify(await (${expr})))()`, target: { context }, awaitPromise: true });
          if (r.type === "exception") throw new Error("eval: " + (r.exceptionDetails && r.exceptionDetails.text));
          const v = r.result && r.result.value;
          return v === undefined ? undefined : JSON.parse(v);
        },
        async screenshot(file) {
          const r = await send("browsingContext.captureScreenshot", { context, origin: "document" });
          fs.writeFileSync(file, Buffer.from(r.data, "base64"));
        },
        close: () => send("browsingContext.close", { context }),
      };
    },
    async close() {
      try { await Promise.race([send("browser.close"), new Promise(r => setTimeout(r, 3000))]); } catch (_) {}
      try { ws.close(); } catch (_) {}
      await new Promise(r => setTimeout(r, 300));
      cleanup();
    },
  };
  return browser;
}

module.exports = { launch, findFirefox };
