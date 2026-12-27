// Menú común y manejo de sesión caducada. Cada página tiene <nav id="nav"></nav>.
// Fechas de los swaps. Llegan como «2026-12-03 9:05:03.123 +00:00:00» (atomic_xmr / atomic_btc, la hora puede venir
// sin cero delante), ISO o segundos desde 1970; sin zona se toman como UTC (como pasos.epoch en el servidor).
// parseSwapDate → milisegundos o null. swapDate → {text: «hoy 05:42» | «ayer 23:10» | «18 dic 2026, 05:42»,
// title: «2026-12-18T05:42:13+01:00» (hora local con segundos), ms} o null; `now` (ms) solo para las pruebas.
// Los textos van por T() (i18n.js): «hoy 05:42» / «today 05:42», meses cortos del idioma elegido.
const MESES_CORTOS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"];
const navMonth = (i) => (typeof I18N !== "undefined" && I18N.month ? I18N.month(i) : MESES_CORTOS[i]);
const navT = (k, p, def) => (typeof T === "function" ? T(k, p, { def }) : String(def).replace(/\{(\w+)\}/g, (m, x) => (p && x in p ? p[x] : m)));
function parseSwapDate(v) {
  if (v == null || v === "" || typeof v === "boolean") return null;
  if (typeof v === "number") return v > 0 ? (v < 1e11 ? v * 1000 : v) : null;
  const m = /(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{1,2}):(\d{1,2})(\.\d+)?\s*(Z|[+-]\d{1,2}(?::?\d{2}(?::?\d{2})?)?)?/i.exec(String(v));
  if (!m) {
    if (/^\d+(\.\d+)?$/.test(String(v).trim())) return parseSwapDate(Number(v));
    return null;
  }
  let t = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]);
  if (m[7]) t += Math.round(parseFloat(m[7]) * 1000);
  const z = m[8];
  if (z && z.toUpperCase() !== "Z") {
    let p = z.slice(1).split(":").map(Number);
    if (p.length === 1 && z.length === 5) p = [Math.floor(p[0] / 100), p[0] % 100];   // «+0130»
    const off = ((p[0] || 0) * 3600 + (p[1] || 0) * 60 + (p[2] || 0)) * 1000;
    t -= z[0] === "+" ? off : -off;
  }
  return isNaN(t) ? null : t;
}
function swapDate(v, now) {
  const ms = parseSwapDate(v);
  if (ms == null) return null;
  const d = new Date(ms), n = new Date(now == null ? Date.now() : now), p2 = x => String(x).padStart(2, "0");
  const hm = `${p2(d.getHours())}:${p2(d.getMinutes())}`;
  const day = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(n) - day(d)) / 86400000);   // días de calendario (Math.round: cambios de hora)
  const text = diff === 0 ? navT("comun.hoy", { hora: hm }, "hoy {hora}") : diff === 1 ? navT("comun.ayer", { hora: hm }, "ayer {hora}")
    : `${d.getDate()} ${navMonth(d.getMonth())} ${d.getFullYear()}, ${hm}`;
  const o = -d.getTimezoneOffset(), oa = Math.abs(o);
  const title = `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}T${hm}:${p2(d.getSeconds())}`
    + (o === 0 ? "Z" : `${o > 0 ? "+" : "-"}${p2(Math.floor(oa / 60))}:${p2(oa % 60)}`);
  return { text, title, ms, long: `${d.getDate()} ${navMonth(d.getMonth())} ${d.getFullYear()}, ${hm}:${p2(d.getSeconds())}` };
}
// <time> listo para la tabla: texto corto, ISO con segundos en el globo y data-ms para ordenar.
function swapDateHtml(v, long) {
  const f = swapDate(v);
  const esc = t => String(t ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  if (!f) return v == null || v === "" ? "—" : esc(v);
  return `<time datetime="${new Date(f.ms).toISOString()}" title="${esc(f.title)}" data-ms="${f.ms}">${esc(long ? f.long : f.text)}</time>`;
}

// ---------------------------------------------------------------- avisos del panel: campana, sonido y escritorio
// Los mismos avisos que van a SimpleX (con sus propias casillas en Configuración → Avisos del panel). El servidor
// guarda los últimos 50; aquí se pregunta cada 15 s por los nuevos (no con la pestaña oculta, salvo si están
// activadas las notificaciones del escritorio: entonces cada 60 s) y suena una vez por aviso nuevo. Al cargar una
// página no suenan los viejos: solo los que llegaron hace menos de 90 s y ninguna pestaña había hecho sonar
// (localStorage «am-avisos-sonado»). Los navegadores no dejan sonar hasta que se pulsa algo en la página: el primer
// clic o tecla activa el audio; si antes llega un aviso, la campana lo dice.
const BELL_HTML = () => `<div class="bell"><button type="button" class="bell-btn" aria-haspopup="true" aria-expanded="false" aria-label="${navT("nav.campana.titulo", null, "Avisos del panel")}" title="${navT("nav.campana.titulo", null, "Avisos del panel")}">
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/></svg>
  <span class="nb" hidden aria-hidden="true"></span></button><div class="bell-hint" hidden></div><div class="bell-menu" hidden role="dialog" aria-label="${navT("nav.campana.ultimos", null, "Últimos avisos")}"></div></div>`;

// Sonidos hechos con WebAudio (sin archivos). tone: campana | doble | suave; volume: 0–100.
const PanelSound = (() => {
  let ctx = null;
  const AC = typeof window !== "undefined" ? (window.AudioContext || window.webkitAudioContext) : null;
  const unlock = () => {
    if (!AC) return null;
    try {
      if (!ctx) ctx = new AC();
      if (ctx.state === "suspended") ctx.resume();
    } catch (_) { return null; }
    return ctx;
  };
  const ready = () => !!(ctx && ctx.state === "running");
  // Una nota: frecuencia, forma, inicio (s), ataque, caída y volumen relativo.
  const note = (out, f, type, at, attack, decay, g) => {
    const o = ctx.createOscillator(), v = ctx.createGain(), t = ctx.currentTime + at;
    o.type = type; o.frequency.value = f;
    v.gain.setValueAtTime(0.0001, t);
    v.gain.exponentialRampToValueAtTime(Math.max(g, 0.0002), t + attack);
    v.gain.exponentialRampToValueAtTime(0.0001, t + attack + decay);
    o.connect(v); v.connect(out);
    o.start(t); o.stop(t + attack + decay + 0.05);
  };
  const TONES = {
    campana: out => { [[880, 1], [880 * 2.76, 0.35], [880 * 5.4, 0.12]].forEach(([f, g]) => note(out, f, "sine", 0, 0.005, 1.6, g)); },
    doble: out => { note(out, 659.25, "triangle", 0, 0.01, 0.35, 0.9); note(out, 987.77, "triangle", 0.18, 0.01, 0.55, 0.9); },
    suave: out => { note(out, 523.25, "sine", 0, 0.06, 0.9, 0.9); note(out, 1046.5, "sine", 0, 0.06, 0.6, 0.18); note(out, 783.99, "sine", 0.12, 0.06, 0.9, 0.5); },
  };
  const play = (tone = "campana", volume = 70) => {
    if (!ready()) return false;
    const master = ctx.createGain();
    master.gain.value = Math.pow(Math.min(Math.max(+volume || 0, 0), 100) / 100, 2) * 0.6;
    master.connect(ctx.destination);
    (TONES[tone] || TONES.campana)(master);
    return true;
  };
  return { unlock, ready, play, tones: Object.keys(TONES) };
})();
if (typeof window !== "undefined") window.PanelSound = PanelSound;

// Notificaciones del escritorio: cada navegador las permite por su cuenta, así que se guardan en localStorage.
const bellStore = {
  get(k) { try { return window.localStorage.getItem(k); } catch (_) { return null; } },
  set(k, v) { try { window.localStorage.setItem(k, String(v)); } catch (_) {} },
};
function panelDesktopOn() {
  return bellStore.get("am-avisos-escritorio") === "1" && typeof Notification !== "undefined" && Notification.permission === "granted";
}

// Qué avisos nuevos tienen que sonar. items: los nuevos del servidor; played: el último que ya sonó (o null si este
// navegador nunca ha cargado la campana); now: hora del servidor. Al cargar (initial) solo los recientes.
function bellToPlay(items, played, now, initial) {
  if (played == null) return [];
  return (items || []).filter(i => i.id > played && (!initial || now - i.t <= 90)).sort((a, b) => a.id - b.id);
}

function bellWhen(t, now) {
  const f = typeof swapDate === "function" ? swapDate(t, now != null ? now * 1000 : undefined) : null;
  return f ? f.text : "";
}

function panelBell(bell) {
  const btn = bell.querySelector(".bell-btn"), nb = bell.querySelector(".nb"), hint = bell.querySelector(".bell-hint");
  const menu = bell.querySelector(".bell-menu");
  const esc = t => String(t ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  let lastId = null, unread = 0, sound = { on: true, volume: 70, tone: "campana" }, timer = null, busy = false, list = null, now = 0;
  const paint = () => {
    nb.hidden = !unread;
    nb.textContent = unread > 99 ? "99+" : String(unread);
    btn.setAttribute("aria-label", unread ? navT("nav.campana.sin_leer_aria", { n: unread }, "Avisos del panel: {n} sin leer") : navT("nav.campana.titulo", null, "Avisos del panel"));
    btn.title = unread ? navT("nav.campana.sin_leer", { n: unread }, `${unread} aviso${unread === 1 ? "" : "s"} sin leer`) : navT("nav.campana.titulo", null, "Avisos del panel");
  };
  const showHint = (on) => {
    hint.hidden = !on;
    if (on) hint.textContent = navT("nav.campana.pulsa_sonido", null, "🔇 Pulsa en cualquier sitio de la página para activar el sonido de los avisos");
  };
  const ring = () => { bell.classList.remove("ring"); void bell.offsetWidth; bell.classList.add("ring"); };
  const announce = (items) => {
    if (!items.length) return;
    ring();
    if (sound.on) {
      if (PanelSound.ready()) items.slice(0, 3).forEach((_, k) => setTimeout(() => PanelSound.play(sound.tone, sound.volume), k * 900));
      else showHint(true);
    }
    const hidden = document.hidden || (typeof document.hasFocus === "function" && !document.hasFocus());
    if (hidden && panelDesktopOn()) {
      items.slice(-3).forEach(i => {
        try { new Notification(i.label ? "atomic_xmr · " + i.label : "atomic_xmr", { body: i.text, tag: "am-aviso-" + i.id }); } catch (_) {}
      });
    }
    bellStore.set("am-avisos-sonado", items[items.length - 1].id);
  };
  const schedule = () => {
    clearTimeout(timer);
    if (!document.hidden) timer = setTimeout(load, 15000);
    else if (panelDesktopOn()) timer = setTimeout(load, 60000);
  };
  const load = (initial) => {
    if (busy) return;
    busy = true;
    const storedRaw = bellStore.get("am-avisos-sonado"), stored = storedRaw == null || storedRaw === "" ? null : +storedRaw;
    const after = lastId != null ? lastId : stored != null ? stored : 1e15;
    fetch("/api/avisos/feed?after=" + encodeURIComponent(after), { cache: "no-store" }).then(r => r.ok ? r.json() : null).then(d => {
      if (!d) return;
      now = d.now; unread = d.unread || 0; sound = d.sound || sound;
      let played = stored;
      if (played != null && played > d.last_id) played = null;   // el panel empezó de cero (otro equipo, restaurado)
      if (played == null) bellStore.set("am-avisos-sonado", d.last_id);
      const fresh = bellToPlay(d.items, played, d.now, initial === true);
      lastId = d.last_id;
      paint();
      announce(fresh);
      if ((d.items || []).length && !menu.hidden) openMenu(true);
      document.dispatchEvent(new CustomEvent("panel-avisos", { detail: d }));
    }).catch(() => {}).finally(() => { busy = false; schedule(); });
  };
  const item = (i) => `<button type="button" class="bell-item${i.read ? "" : " unread"}" data-aviso="${i.id}"><i aria-hidden="true"></i>
    <span><span class="bt">${esc(bellWhen(i.t, now))}${i.label ? " · " + esc(i.label) : ""}${i.test ? " · " + esc(navT("nav.campana.prueba", null, "prueba")) : ""}</span><span class="bx">${esc(i.text)}</span></span></button>`;
  const drawMenu = () => {
    const items = list || [];
    menu.innerHTML = `<div class="bell-head"><b>${esc(navT("nav.campana.avisos", null, "Avisos"))}</b><button type="button" data-bell="all" ${unread ? "" : "disabled"}>${esc(navT("nav.campana.marcar_leido", null, "Marcar todo como leído"))}</button></div>
      ${!sound.on ? "" : PanelSound.ready() ? "" : `<div class="bell-foot" style="border-bottom:1px solid var(--line)">${esc(navT("nav.campana.sonido_pulsar", null, "🔇 El sonido se activa al pulsar en la página."))}</div>`}
      <div class="bell-list">${items.length ? items.map(item).join("") : `<div class="bell-empty">${esc(navT("nav.campana.vacio", null, "Todavía no hay avisos."))}</div>`}</div>
      <div class="bell-foot"><span>${esc(navT("nav.campana.ultimos_de", { n: items.length }, "Últimos {n} de 50"))}</span><a href="/avisos/panel">${esc(navT("nav.campana.ajustes", null, "Ajustes de los avisos"))}</a></div>`;
  };
  const openMenu = (refresh) => {
    if (!refresh) { menu.hidden = false; btn.setAttribute("aria-expanded", "true"); bell.classList.add("open"); drawMenu(); }
    fetch("/api/avisos/feed?full=1", { cache: "no-store" }).then(r => r.ok ? r.json() : null).then(d => {
      if (!d) return;
      list = d.items; unread = d.unread || 0; now = d.now; paint();
      if (!menu.hidden) drawMenu();
    }).catch(() => {});
  };
  const closeMenu = () => { menu.hidden = true; btn.setAttribute("aria-expanded", "false"); bell.classList.remove("open"); };
  const markRead = (ids) => fetch("/api/avisos/panel", { method: "POST", headers: { "Content-Type": "application/json", "X-Panel": "1" },
    body: JSON.stringify(ids ? { action: "read", ids } : { action: "read" }) }).then(() => openMenu(true)).catch(() => {});
  btn.addEventListener("click", () => { showHint(false); menu.hidden ? openMenu() : closeMenu(); });
  menu.addEventListener("click", e => {
    const a = e.target.closest("[data-bell]"), it = e.target.closest("[data-aviso]");
    if (a) { unread = 0; paint(); return markRead(null); }
    if (it && it.classList.contains("unread")) { it.classList.remove("unread"); unread = Math.max(0, unread - 1); paint(); markRead([+it.dataset.aviso]); }
  });
  document.addEventListener("click", e => { if (!bell.contains(e.target)) closeMenu(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !menu.hidden) { closeMenu(); btn.focus(); } });
  // Desbloquear el audio con el primer gesto del usuario (los navegadores no dejan sonar antes).
  const unlock = () => {
    const c = PanelSound.unlock();
    if (c && typeof c.resume === "function") Promise.resolve(c.resume()).then(() => { if (PanelSound.ready()) showHint(false); }).catch(() => {});
    if (PanelSound.ready()) showHint(false);
  };
  ["pointerdown", "keydown"].forEach(ev => document.addEventListener(ev, unlock, { capture: true, passive: true }));
  document.addEventListener("visibilitychange", () => { if (document.hidden) schedule(); else { clearTimeout(timer); load(); } });
  document.addEventListener("panel-avisos-refresh", () => { clearTimeout(timer); load(); });
  paint();
  load(true);
}

// Selector de idioma del menú: <select> compacto con el nombre de cada idioma (Español, English…). Se guarda en el
// servidor (Configuración del panel, va en los backups) y se recarga la página.
function langSelectHtml() {
  const I = typeof I18N !== "undefined" ? I18N : null;
  if (!I || !I.langs || I.langs.length < 2) return "";
  const e = (t) => String(t ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const lbl = navT("nav.idioma", null, "Idioma");
  return `<label class="langsel" title="${e(lbl)}"><span class="sr-only">${e(lbl)}</span><select data-lang-select aria-label="${e(lbl)}">`
    + I.langs.map(l => `<option value="${e(l.code)}" lang="${e(l.code)}"${l.code === I.lang ? " selected" : ""}>${e(l.name)}</option>`).join("")
    + "</select></label>";
}

(function () {
  // Grupos: la página principal de cada uno es el enlace; la flecha abre el resto. Sin items, enlace suelto.
  const n = (k, def) => navT("nav." + k, null, def);
  const groups = [
    { main: ["/", n("estado", "Estado")], items: [["/nodo", n("nodo", "Nodo")], ["/precios", n("precios", "Precios")], ["/identidad", n("identidad", "Identidad")]] },
    { main: ["/swaps", n("swaps", "Swaps")], items: [["/swaps", n("swaps_xmr_btc", "XMR → BTC")], ["/swaps/comprar", n("swaps_btc_xmr", "BTC → XMR")], ["/swaps/contabilidad", n("swaps_conta", "Contabilidad")]] },
    { main: ["/mercado", n("mercado", "Mercado")], items: [] },
    { main: ["/wallets", n("wallets", "Wallets")], items: [] },
    { main: ["/red", n("red", "Red")], items: [] },  // Conexiones, Logs, Onion website, Información: pestañas dentro de /red
    { main: ["/config/panel", n("config", "Configuración")], items: [["/avisos", n("avisos", "Avisos")], ["/updates", n("updates", "Updates")], ["/logs", n("logs", "Logs")]] },
  ];
  // Secciones con pestañas propias arriba: en el menú son una sola entrada.
  const here = (location.pathname.replace(/\.html$/, "").replace(/\/index$/, "/") || "/")
    .replace(/^\/(config(\/.*)?|panel)$/, "/config/panel").replace(/^\/avisos\/panel$/, "/avisos")
    .replace(/^\/swaps\/estadisticas$/, "/swaps");
  const nav = document.getElementById("nav");
  if (nav) {
    const link = ([h, t], cls) => `<a href="${h}" class="${cls}${h === here ? " active" : ""}"${h === here ? ' aria-current="page"' : ""}>${t}</a>`;
    nav.innerHTML = groups.map((g, i) => {
      const on = [g.main, ...g.items].some(([h]) => h === here || (h !== "/" && here.startsWith(h + "/")));
      if (!g.items.length) return `<div class="ng${on ? " active" : ""}">${link(g.main, "ng-main")}</div>`;
      return `<div class="ng${on ? " active" : ""}">
        ${link(g.main, "ng-main")}<button type="button" class="ng-tog" aria-expanded="false" aria-controls="ngm${i}" aria-label="${navT("nav.mas_paginas", { grupo: g.main[1] }, "Más páginas de {grupo}")}">▾</button>
        <div class="ng-menu" id="ngm${i}">${g.items.map(it => link(it, "")).join("")}</div></div>`;
    }).join("") + (here === "/login" ? "" : langSelectHtml() + BELL_HTML()) + `<a href="/logout" class="logout" title="${n("cerrar_sesion", "Cerrar sesión")}">${n("salir", "Salir")}</a>`;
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
    nav.addEventListener("change", e => {
      const sel = e.target.closest && e.target.closest("[data-lang-select]");
      if (!sel || typeof I18N === "undefined") return;
      sel.disabled = true;
      I18N.choose(sel.value).catch(err => { sel.disabled = false; sel.value = I18N.lang; alert(navT("nav.idioma_error", { error: err.message }, "No se pudo cambiar el idioma: {error}")); });
    });
  }
  // Marca "Updates ●" (y el grupo Configuración) si hay versión nueva de Atomic Market (la comprobación está en caché en el servidor).
  if (nav && location.pathname !== "/login") {
    fetch("/api/updates", { cache: "no-store" }).then(r => r.ok ? r.json() : null).then(d => {
      const a = nav.querySelector('a[href="/updates"]'), m = nav.querySelector('a[href="/config/panel"]');
      if (d && d.update_available && a) {
        const dot = ` <span style="color:var(--warn)" aria-label="${n("version_nueva", "versión nueva")}">●</span>`;
        a.innerHTML = n("updates", "Updates") + dot; a.title = navT("nav.version_nueva_tag", { tag: d.latest.tag }, "Versión nueva: {tag}");
        if (m) { m.innerHTML = n("config", "Configuración") + dot; m.title = a.title; }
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
        sa.setAttribute("aria-label", navT("nav.swaps_aria", { label: b.label }, "Swaps: {label}"));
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
  // Campana de los avisos del panel (Configuración → Avisos del panel): ver panelBell, más abajo.
  const bell = nav && location.pathname !== "/login" ? nav.querySelector(".bell") : null;
  if (bell && typeof setTimeout === "function") panelBell(bell);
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
        <h2 style="margin:0 0 4px">${navT("nav.pw.titulo", null, "Confirma la contraseña del panel")}</h2>
        <div class="sub" id="pwwhy"></div>
        <div class="sub" id="pwbad" style="color:var(--bad);margin-top:6px" hidden>${navT("nav.pw.incorrecta", null, "Contraseña incorrecta.")}</div>
        <input type="text" name="username" value="panel-asb" autocomplete="username" readonly tabindex="-1" aria-hidden="true"
          style="position:absolute;width:1px;height:1px;opacity:0;pointer-events:none">
        <input type="password" name="password" id="pwconfirm" autocomplete="current-password" required placeholder="${navT("nav.pw.placeholder", null, "Contraseña del panel")}"
          style="font:inherit;width:100%;box-sizing:border-box;padding:9px 11px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--text);margin:14px 0 10px">
        <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:14px">
          <button type="button" class="btn" id="pwcancel">${navT("nav.pw.cancelar", null, "Cancelar")}</button><button type="submit" class="btn primary">${navT("nav.pw.aceptar", null, "Aceptar")}</button></div></form>`;
      document.body.appendChild(dlg);
    }
    const form = dlg.querySelector("#pwform"), pw = dlg.querySelector("#pwconfirm");
    dlg.querySelector("#pwwhy").textContent = navT("nav.pw.misma", null, "La misma con la que entras al panel.") + (why ? " " + why : "");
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
      const pw = await askDialog(navT("nav.pw.siempre", null, "Esta acción la pide siempre."), !!j.wrong);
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
  let label = navT("nav.swaps_en_curso", { n: total }, total === 1 ? "1 swap en curso" : "{n} swaps en curso");
  if (maker && compra) label += " (" + navT("nav.swaps_como_maker", { maker, compras: navT("nav.compras", { n: compra }, compra === 1 ? "{n} compra" : "{n} compras") }, "{maker} como maker · {compras}") + ")";
  else if (compra) label += compra === 1 ? navT("nav.solo_compra", null, " (compra)") : navT("nav.solo_compras", null, " (compras)");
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
      ? `<span class="pill warn">${esc(navT("nav.mcli.instalando", null, "instalando"))}</span> ${esc(j.message || navT("nav.mcli.instalando_msg", null, "Instalando monero-wallet-cli…"))}`
      : `<button type="button" class="btn primary" data-monero-cli="install">${esc(navT("nav.mcli.instalar", null, "Instalar monero-wallet-cli"))}</button>
         <span class="sub">${esc(navT("nav.mcli.oficial", null, "Paquete oficial de getmonero.org, con su firma y su SHA-256 comprobados (unos 85 MB)."))}</span>`
        + (j.phase === "error" ? ` <span class="msg-bad">${esc(navT("nav.mcli.ultimo", { msg: j.message }, "Último intento: {msg}"))}</span>` : "");
  } else if (s.docker) {
    body = esc(navT("nav.mcli.docker", null, "La imagen Docker lo instala al construirse: vuelve a construirla con conexión a internet."));
  } else {
    body = navT("nav.mcli.script_html", null, "Instálalo con <code>scripts/instalar-monero-cli.sh</code> (no hace falta reiniciar el panel).");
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
      if (!r.ok) throw new Error(j.error || navT("nav.mcli.no_pedir", null, "No se pudo pedir la instalación"));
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
  return `<nav class="pager" aria-label="${opts.label || navT("nav.pager.paginas", null, "Páginas")}">`
    + btn(page - 1, navT("nav.pager.anterior", null, "« anterior"), navT("nav.pager.pag_anterior", null, "Página anterior"), page === 0)
    + pagerWindow(page, pages).map(p => p == null ? '<span class="gap" aria-hidden="true">…</span>'
      : p === page ? `<button type="button" class="on" data-${attr}="${p}" aria-current="page" aria-label="${navT("nav.pager.pagina_actual", { n: nf(p) }, "Página {n}, actual")}">${nf(p)}</button>`
      : btn(p, nf(p), navT("nav.pager.pagina", { n: nf(p) }, "Página {n}")))
    .join("")
    + btn(page + 1, navT("nav.pager.siguiente", null, "siguiente »"), navT("nav.pager.pag_siguiente", null, "Página siguiente"), page === pages - 1)
    + (opts.note ? `<span class="pager-note">${opts.note}</span>` : "") + "</nav>";
}
