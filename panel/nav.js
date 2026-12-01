// Menú común y manejo de sesión caducada. Cada página tiene <nav id="nav"></nav>.
(function () {
  const items = [["/", "Estado"], ["/swaps", "Swaps"], ["/wallets", "Wallets"], ["/nodo", "Nodo"], ["/identidad", "Identidad"], ["/logs", "Logs"], ["/updates", "Updates"], ["/avisos", "Avisos"], ["/config", "Configuración"]];
  const here = location.pathname.replace(/\.html$/, "").replace(/\/index$/, "/") || "/";
  const nav = document.getElementById("nav");
  if (nav) {
    nav.innerHTML = items.map(([h, t]) => `<a href="${h}"${h === here ? ' class="active"' : ""}>${t}</a>`).join("")
      + '<a href="/logout" class="logout" title="Cerrar sesión">Salir</a>';
  }
  // Marca "Updates ●" si hay versión nueva del ASB (la comprobación está en caché en el servidor).
  if (nav && location.pathname !== "/login") {
    fetch("/api/updates", { cache: "no-store" }).then(r => r.ok ? r.json() : null).then(d => {
      const a = nav.querySelector('a[href="/updates"]');
      if (d && d.update_available && a) { a.innerHTML = 'Updates <span style="color:var(--warn)">●</span>'; a.title = "Versión nueva: " + d.newer[0].tag; }
    }).catch(() => {});
  }
  // Contraseña de asb-controller: diálogo propio (no prompt()) con un formulario de usuario + contraseña,
  // para que el gestor de contraseñas del navegador la rellene y la guarde con el usuario «asb-controller».
  let pending = null;  // contraseña a guardar en el navegador en cuanto el servidor la acepte
  window.askRpcPassword = (why = "") => new Promise((resolve) => {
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
    dlg.querySelector("#rpcwhy").textContent = "La del RPC del ASB, no la de entrar al panel." + (why ? " " + why : "");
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
      try { const j = await r.clone().json(); if (j.login) location.href = "/login"; } catch (_) {}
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
