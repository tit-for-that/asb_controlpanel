// Menú común y manejo de sesión caducada. Cada página tiene <nav id="nav"></nav>.
(function () {
  // Grupos: la página principal de cada uno es el enlace; la flecha abre el resto. Sin items, enlace suelto.
  const groups = [
    { main: ["/", "Estado"], items: [["/nodo", "Nodo"], ["/precios", "Precios"], ["/identidad", "Identidad"]] },
    { main: ["/swaps", "Swaps"], items: [] },
    { main: ["/mercado", "Mercado"], items: [] },
    { main: ["/wallets", "Wallets"], items: [] },
    { main: ["/red", "Red"], items: [] },  // Conexiones, Logs, Onion website, Información: pestañas dentro de /red
    { main: ["/config", "Configuración"], items: [["/panel", "Panel"], ["/avisos", "Avisos"], ["/updates", "Updates"], ["/logs", "Logs"]] },
  ];
  const here = location.pathname.replace(/\.html$/, "").replace(/\/index$/, "/") || "/";
  const nav = document.getElementById("nav");
  if (nav) {
    const link = ([h, t], cls) => `<a href="${h}" class="${cls}${h === here ? " active" : ""}"${h === here ? ' aria-current="page"' : ""}>${t}</a>`;
    nav.innerHTML = groups.map((g, i) => {
      const on = [g.main, ...g.items].some(([h]) => h === here || (h !== "/" && here.startsWith(h + "/")));
      if (!g.items.length) return `<div class="ng${on ? " active" : ""}">${link(g.main, "ng-main")}</div>`;
      return `<div class="ng${on ? " active" : ""}">
        ${link(g.main, "ng-main")}<button type="button" class="ng-tog" aria-expanded="false" aria-controls="ngm${i}" aria-label="Más páginas de ${g.main[1]}">▾</button>
        <div class="ng-menu" id="ngm${i}">${g.items.map(it => link(it, "")).join("")}</div></div>`;
    }).join("") + '<a href="/logout" class="logout" title="Cerrar sesión">Salir</a>';
    const close = except => nav.querySelectorAll(".ng.open").forEach(g => {
      if (g !== except) { g.classList.remove("open"); g.querySelector(".ng-tog").setAttribute("aria-expanded", "false"); }
    });
    nav.addEventListener("click", e => {
      const b = e.target.closest(".ng-tog");
      if (!b) return;
      const g = b.parentElement, open = !g.classList.contains("open");
      close(g);
      g.classList.toggle("open", open);
      b.setAttribute("aria-expanded", String(open));
      if (open) g.querySelector(".ng-menu a")?.focus({ preventScroll: true });
    });
    document.addEventListener("click", e => { if (!nav.contains(e.target)) close(); });
    document.addEventListener("keydown", e => {
      if (e.key !== "Escape") return;
      const g = nav.querySelector(".ng.open");
      if (g) { close(); g.querySelector(".ng-tog").focus(); }
    });
    nav.addEventListener("focusout", e => { if (!nav.contains(e.relatedTarget)) close(); });
  }
  // Marca "Updates ●" (y el grupo Configuración) si hay versión nueva de Atomic Market (la comprobación está en caché en el servidor).
  if (nav && location.pathname !== "/login") {
    fetch("/api/updates", { cache: "no-store" }).then(r => r.ok ? r.json() : null).then(d => {
      const a = nav.querySelector('a[href="/updates"]'), m = nav.querySelector('a[href="/config"]');
      if (d && d.update_available && a) {
        const dot = ' <span style="color:var(--warn)" aria-label="versión nueva">●</span>';
        a.innerHTML = "Updates" + dot; a.title = "Versión nueva: " + d.latest.tag;
        if (m) { m.innerHTML = "Configuración" + dot; m.title = a.title; }
      }
    }).catch(() => {});
  }
  // Globo rojo con el número de swaps en curso sobre «Swaps» (swapsBadge, más abajo). Se pregunta cada 15 s y no
  // mientras la pestaña está oculta; el servidor no toca el RPC del atomic_xmr (usa lo que ya recogió).
  const sa = nav && location.pathname !== "/login" ? nav.querySelector('a[href="/swaps"]') : null;
  if (sa && typeof setTimeout === "function") {
    sa.classList.add("has-nb");
    const nb = document.createElement("span");
    nb.className = "nb";
    nb.hidden = true;
    nb.setAttribute("aria-hidden", "true");
    sa.appendChild(nb);
    let timer = null, last = null, busy = false;   // last: texto del globo la última vez ("" sin globo; null aún nada)
    const paint = d => {
      const b = swapsBadge(d);
      nb.hidden = !b;
      if (b) {
        if (last !== null && b.text !== last) {   // cambia el número (no al cargar la página)
          nb.classList.remove("pop"); void nb.offsetWidth; nb.classList.add("pop");
        }
        nb.textContent = b.text;
        sa.title = b.label;
        sa.setAttribute("aria-label", "Swaps: " + b.label);
      } else {
        nb.textContent = "";
        sa.removeAttribute("title");
        sa.removeAttribute("aria-label");
      }
      last = b ? b.text : "";
    };
    const schedule = () => { clearTimeout(timer); if (!document.hidden) timer = setTimeout(load, 15000); };
    const load = () => {
      if (busy) return;
      busy = true;
      fetch("/api/swaps/activos", { cache: "no-store" }).then(r => r.ok ? r.json() : null)
        .then(d => { if (d) paint(d); }).catch(() => {})
        .finally(() => { busy = false; schedule(); });
    };
    document.addEventListener("visibilitychange", () => { if (document.hidden) clearTimeout(timer); else load(); });
    load();
  }
  // Una sola contraseña: la del panel. Las acciones normales bastan con la sesión (se manda NO_PW).
  // Las críticas (mover fondos, cambiar a dónde van, ver o exportar claves, backups…) las marca el servidor:
  // contesta 401 con need_password y aquí se pide confirmar la contraseña del panel y se repite la petición.
  // Diálogo propio (no prompt()) con usuario «panel-asb», el mismo que el login, para que el gestor de
  // contraseñas del navegador la rellene.
  const NO_PW = "sin-contraseña";
  const ajP = location.pathname === "/login" ? Promise.resolve(null)
    : window.fetch("/api/ajustes", { cache: "no-store" }).then(r => r.ok ? r.json() : null).catch(() => null);
  ajP.then(a => { if (a && a.login === false) nav?.querySelector(".logout")?.remove(); });
  // Compatibilidad con las páginas: ya no hay contraseña que pedir de antemano.
  window.askRpcPassword = async () => NO_PW;
  const askDialog = (why = "", wrong = false) => new Promise((resolve) => {
    let dlg = document.getElementById("pwdlg");
    if (!dlg) {
      dlg = document.createElement("dialog");
      dlg.id = "pwdlg";
      dlg.style.cssText = "border:1px solid var(--line);border-radius:12px;background:var(--card);color:var(--text);padding:22px;width:min(380px,92vw)";
      dlg.innerHTML = `<form id="pwform" method="post" action="#">
        <h2 style="margin:0 0 4px">Confirma la contraseña del panel</h2>
        <div class="sub" id="pwwhy"></div>
        <div class="sub" id="pwbad" style="color:var(--bad);margin-top:6px" hidden>Contraseña incorrecta.</div>
        <input type="text" name="username" value="panel-asb" autocomplete="username" readonly tabindex="-1" aria-hidden="true"
          style="position:absolute;width:1px;height:1px;opacity:0;pointer-events:none">
        <input type="password" name="password" id="pwconfirm" autocomplete="current-password" required placeholder="Contraseña del panel"
          style="font:inherit;width:100%;box-sizing:border-box;padding:9px 11px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--text);margin:14px 0 10px">
        <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px">
          <button type="button" class="btn" id="pwcancel">Cancelar</button><button type="submit" class="btn primary">Aceptar</button></div></form>`;
      document.body.appendChild(dlg);
    }
    const form = dlg.querySelector("#pwform"), pw = dlg.querySelector("#pwconfirm");
    dlg.querySelector("#pwwhy").textContent = "La misma con la que entras al panel." + (why ? " " + why : "");
    dlg.querySelector("#pwbad").hidden = !wrong;
    pw.value = "";
    const done = (v) => { form.onsubmit = null; dlg.querySelector("#pwcancel").onclick = null; dlg.onclose = null; if (dlg.open) dlg.close(); resolve(v); };
    form.onsubmit = (e) => {
      e.preventDefault();
      if (pw.value) done(pw.value);
    };
    dlg.querySelector("#pwcancel").onclick = () => done(null);
    dlg.onclose = () => done(null);  // Esc
    dlg.showModal();
    pw.focus();
  });
  // Para lo que no va por fetch con JSON (la subida del backup): pide la confirmación directamente.
  window.askPanelPassword = (why = "", wrong = false) => askDialog(why, wrong);

  // Si la sesión caduca, cualquier llamada a /api/ devuelve {login:true}: se vuelve al login.
  // Si la acción pide confirmar la contraseña del panel ({need_password}), se pide y se repite la petición.
  const orig = window.fetch.bind(window);
  window.fetch = async (...args) => {
    let r = await orig(...args);
    const init = args[1] || {};
    let sent = null;
    try { sent = typeof init.body === "string" ? JSON.parse(init.body) : null; } catch (_) {}
    while (r.status === 401) {
      let j = {};
      try { j = await r.clone().json(); } catch (_) {}
      if (j.login) { location.href = "/login"; break; }
      if (!j.need_password || !sent || typeof sent !== "object") break;
      const pw = await askDialog("Esta acción la pide siempre.", !!j.wrong);
      if (!pw) break;
      r = await orig(args[0], { ...init, body: JSON.stringify({ ...sent, password: pw }) });
    }
    return r;
  };
})();

// Globo de «Swaps» en el menú. d = /api/swaps/activos: {maker, compra, total}. → null (sin globo) o
// {text: «3» | «9+», label: «3 swaps en curso (2 como maker · 1 compra)»}.
function swapsBadge(d) {
  const n = v => (Number.isInteger(v) && v > 0 ? v : 0);
  const maker = n(d && d.maker), compra = n(d && d.compra), total = maker + compra;
  if (!total) return null;
  let label = total === 1 ? "1 swap en curso" : `${total} swaps en curso`;
  if (maker && compra) label += ` (${maker} como maker · ${compra} ${compra === 1 ? "compra" : "compras"})`;
  else if (compra) label += compra === 1 ? " (compra)" : " (compras)";
  return { text: total > 9 ? "9+" : String(total), label };
}

// monero-wallet-cli: aviso común de Identidad y Wallets cuando falta. En el paquete LXC (s.auto) un botón pide
// al actualizador (root) que instale el paquete oficial con la firma comprobada; en Docker va en la imagen; en
// una instalación normal, scripts/instalar-monero-cli.sh. `s` es monero_cli_setup del servidor.
function moneroCliAction(s) {
  s = s || {};
  if (s.found) return "";
  const esc = t => String(t ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const j = s.job || {};
  let body;
  if (s.auto) {
    body = j.phase === "queued" || j.phase === "running"
      ? `<span class="pill warn">instalando</span> ${esc(j.message || "Instalando monero-wallet-cli…")}`
      : `<button type="button" class="btn primary" data-monero-cli="install">Instalar monero-wallet-cli</button>
         <span class="sub">Paquete oficial de getmonero.org, con su firma y su SHA-256 comprobados (unos 85 MB).</span>`
        + (j.phase === "error" ? ` <span class="msg-bad">Último intento: ${esc(j.message)}</span>` : "");
  } else if (s.docker) {
    body = "La imagen Docker lo instala al construirse: vuelve a construirla con conexión a internet.";
  } else {
    body = "Instálalo con <code>scripts/instalar-monero-cli.sh</code> (no hace falta reiniciar el panel).";
  }
  return `<span class="mcli-act">${body}</span>`;
}

// Pulsar el botón: se pide la instalación y se sigue su estado; al terminar, la página vuelve a cargar sus datos
// (evento «monero-cli-ready»), sin reiniciar el panel.
async function moneroCliFollow(s, opts = {}) {
  const get = opts.fetch || (() => fetch("/api/monero-cli", { cache: "no-store" }).then(r => r.json()));
  const wait = opts.wait || (ms => new Promise(r => setTimeout(r, ms)));
  const paint = opts.paint || (st => document.querySelectorAll(".mcli-act").forEach(el => { el.outerHTML = moneroCliAction(st); }));
  for (let i = 0; i < 600; i++) {
    paint(s);
    const phase = (s.job || {}).phase;
    if (s.found || !(phase === "queued" || phase === "running")) break;
    await wait(3000);
    try { s = await get(); } catch (_) { /* se reintenta */ }
  }
  if (s.found && !opts.paint) document.dispatchEvent(new CustomEvent("monero-cli-ready"));
  return s;
}
if (typeof document !== "undefined") {
  document.addEventListener("click", async e => {
    const b = e.target.closest?.("[data-monero-cli]");
    if (!b) return;
    b.disabled = true;
    try {
      const r = await fetch("/api/monero-cli", { method: "POST", headers: { "Content-Type": "application/json", "X-Panel": "1" }, body: "{}" });
      const j = await r.json();
      if (!r.ok) throw new Error(j.error || "No se pudo pedir la instalación");
      await moneroCliFollow(j.setup || {});
    } catch (err) {
      b.disabled = false;
      const m = document.createElement("span");
      m.className = "msg-bad";
      m.textContent = " " + err.message;
      b.after(m);
    }
  });
}

// Paginación numerada común. `page` empieza en 0; se muestran hasta 5 números alrededor de la
// página actual (pegados a los extremos), siempre la primera y la última, y «…» solo si se salta alguna.
// pagerWindow(4, 12726) → [0, null, 2, 3, 4, 5, 6, null, 12725]  (null = «…»)
function pagerWindow(page, pages) {
  if (!(pages > 1)) return [];
  page = Math.min(Math.max(0, page | 0), pages - 1);
  const start = Math.max(0, Math.min(page - 2, pages - 5)), end = Math.min(pages - 1, start + 4), out = [];
  if (start > 0) out.push(0);
  if (start > 1) out.push(null);
  for (let i = start; i <= end; i++) out.push(i);
  if (end < pages - 2) out.push(null);
  if (end < pages - 1) out.push(pages - 1);
  return out;
}
// Botones con data-<attr>="índice de página" (opts.attr, por defecto "page"); opts.note: texto al lado
// (p. ej. «19 makers», ya escapado). Con una sola página no devuelve nada.
function pagerHtml(page, pages, opts = {}) {
  if (!(pages > 1)) return "";
  const attr = opts.attr || "page", nf = n => String(n + 1);
  page = Math.min(Math.max(0, page | 0), pages - 1);
  const btn = (p, text, label, dis) => `<button type="button" data-${attr}="${p}" aria-label="${label}"${dis ? " disabled" : ""}>${text}</button>`;
  return `<nav class="pager" aria-label="${opts.label || "Páginas"}">`
    + btn(page - 1, "« anterior", "Página anterior", page === 0)
    + pagerWindow(page, pages).map(p => p == null ? '<span class="gap" aria-hidden="true">…</span>'
      : p === page ? `<button type="button" class="on" data-${attr}="${p}" aria-current="page" aria-label="Página ${nf(p)}, actual">${nf(p)}</button>`
      : btn(p, nf(p), "Página " + nf(p)))
    .join("")
    + btn(page + 1, "siguiente »", "Página siguiente", page === pages - 1)
    + (opts.note ? `<span class="pager-note">${opts.note}</span>` : "") + "</nav>";
}
