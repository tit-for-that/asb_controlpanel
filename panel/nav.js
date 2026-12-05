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
  // Contraseña de asb-controller: diálogo propio (no prompt()) con un formulario de usuario + contraseña,
  // para que el gestor de contraseñas del navegador la rellene y la guarde con el usuario «asb-controller».
  let pending = null;  // contraseña a guardar en el navegador en cuanto el servidor la acepte
  // Ajustes del panel: si la contraseña de asb-controller está desactivada para las acciones normales,
  // no se pide (se manda NO_PW); si la acción la necesita siempre, el servidor contesta need_password y se pide entonces.
  const NO_PW = "sin-contraseña";
  const ajP = location.pathname === "/login" ? Promise.resolve(null)
    : window.fetch("/api/ajustes", { cache: "no-store" }).then(r => r.ok ? r.json() : null).catch(() => null);
  ajP.then(a => {
    if (!a) return;
    if (a.asb_password === false) {
      const st = document.createElement("style");
      st.textContent = "#pw:not([name=password]){display:none}";
      document.head.appendChild(st);
    }
    if (a.login === false) nav?.querySelector(".logout")?.remove();
  });
  window.askRpcPassword = async (why = "", opts = {}) => {
    if (!opts.always) { const a = await ajP; if (a && a.asb_password === false) return NO_PW; }
    return askDialog(why);
  };
  const askDialog = (why = "") => new Promise((resolve) => {
    let dlg = document.getElementById("rpcdlg");
    if (!dlg) {
      dlg = document.createElement("dialog");
      dlg.id = "rpcdlg";
      dlg.style.cssText = "border:1px solid var(--line);border-radius:12px;background:var(--card);color:var(--text);padding:22px;width:min(380px,92vw)";
      dlg.innerHTML = `<form id="rpcform" method="post" action="#">
        <h2 style="margin:0 0 4px">Contraseña de asb-controller</h2>
        <div class="sub" id="rpcwhy"></div>
        <input type="text" name="username" value="asb-controller" autocomplete="username" readonly tabindex="-1" aria-hidden="true"
          style="position:absolute;width:1px;height:1px;opacity:0;pointer-events:none">
        <input type="password" name="password" id="rpcpw" autocomplete="current-password" required placeholder="Contraseña"
          style="font:inherit;width:100%;box-sizing:border-box;padding:9px 11px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--text);margin:14px 0 10px">
        <label class="sub" style="display:flex;gap:8px;align-items:center;cursor:pointer"><input type="checkbox" id="rpckeep"> Guardar en el navegador</label>
        <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px">
          <button type="button" class="btn" id="rpccancel">Cancelar</button><button type="submit" class="btn primary">Aceptar</button></div></form>`;
      document.body.appendChild(dlg);
      const keep = dlg.querySelector("#rpckeep");
      keep.checked = localStorage.getItem("asb_keep_rpcpw") === "1";
      keep.addEventListener("change", () => localStorage.setItem("asb_keep_rpcpw", keep.checked ? "1" : "0"));
    }
    const form = dlg.querySelector("#rpcform"), pw = dlg.querySelector("#rpcpw");
    dlg.querySelector("#rpcwhy").textContent = "La del RPC del atomic_xmr, no la de entrar al panel." + (why ? " " + why : "");
    pw.value = "";
    const done = (v) => { form.onsubmit = null; dlg.querySelector("#rpccancel").onclick = null; dlg.onclose = null; if (dlg.open) dlg.close(); resolve(v); };
    form.onsubmit = (e) => {
      e.preventDefault();
      const v = pw.value;
      if (!v) return;
      pending = dlg.querySelector("#rpckeep").checked && window.PasswordCredential && navigator.credentials ? v : null;
      done(v);
    };
    dlg.querySelector("#rpccancel").onclick = () => done(null);
    dlg.onclose = () => done(null);  // Esc
    dlg.showModal();
    pw.focus();
  });

  // Si la sesión caduca, cualquier llamada a /api/ devuelve {login:true}: se vuelve al login.
  const orig = window.fetch.bind(window);
  window.fetch = async (...args) => {
    const r = await orig(...args);
    if (r.status === 401) {
      let j = {};
      try { j = await r.clone().json(); if (j.login) location.href = "/login"; } catch (_) {}
      const b0 = args[1] && typeof args[1].body === "string" ? args[1].body : "";
      let sent = null;
      try { sent = JSON.parse(b0); } catch (_) {}
      if (j.need_password && sent && sent.password === NO_PW) {
        const pw = await askDialog("Esta acción la pide siempre.");
        if (pw) return window.fetch(args[0], { ...args[1], body: JSON.stringify({ ...sent, password: pw }) });
      }
    }
    // Guarda la contraseña de asb-controller en el navegador solo cuando el servidor la ha aceptado.
    const body = args[1] && typeof args[1].body === "string" ? args[1].body : "";
    if (r.status === 401 && body) {  // contraseña rechazada: se borra de los campos para que la próxima vez se pida otra
      try {
        const sent = JSON.parse(body).password;
        if (sent) document.querySelectorAll('input[type="password"]').forEach(i => { if (i.value === sent) i.value = ""; });
      } catch (_) {}
    }
    if (pending && body.includes(JSON.stringify(pending))) {
      const v = pending;
      if (r.ok) {
        pending = null;
        try { await navigator.credentials.store(new PasswordCredential({ id: "asb-controller", password: v, name: "asb-controller" })); } catch (_) {}
      } else if (r.status === 401) pending = null;
    }
    return r;
  };
})();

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
