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
  // Si la sesión caduca, cualquier llamada a /api/ devuelve {login:true}: se vuelve al login.
  const orig = window.fetch.bind(window);
  window.fetch = async (...args) => {
    const r = await orig(...args);
    if (r.status === 401) {
      try { const j = await r.clone().json(); if (j.login) location.href = "/login"; } catch (_) {}
    }
    return r;
  };
})();
