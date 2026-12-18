// Línea de tiempo de un swap (detalle de Swaps XMR → BTC y de Comprar XMR). Los pasos los calcula el panel
// (panel/pasos.py); aquí solo se dibujan: hechos (círculo azul con ✓), el de ahora (anillo azul con su número),
// los que faltan (gris) y los que se salen del camino normal (ámbar «!» o rojo «✕»).
(function () {
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const pad = (n) => String(n).padStart(2, "0");

  // Duración en segundos → «42 s», «9 min», «1 h 05 min», «2 d 3 h».
  function dur(sec) {
    sec = Math.max(0, Math.round(sec));
    if (sec < 60) return `${sec} s`;
    const m = Math.floor(sec / 60);
    if (m < 60) return `${m} min`;
    const h = Math.floor(m / 60);
    if (h < 48) return `${h} h ${pad(m % 60)} min`;
    return `${Math.floor(h / 24)} d ${h % 24} h`;
  }
  function ago(sec, now) {
    const d = now - sec;
    return d < 10 ? "ahora mismo" : `hace ${dur(d)}`;
  }
  // Hora local HH:MM:SS; si no es de hoy, con el día delante.
  function clock(sec, now) {
    const d = new Date(sec * 1000), n = new Date(now * 1000);
    const t = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
    if (d.toDateString() === n.toDateString()) return t;
    return `${d.toLocaleDateString("es-ES", { day: "numeric", month: "short", ...(d.getFullYear() !== n.getFullYear() ? { year: "numeric" } : {}) })} ${t}`;
  }
  const full = (sec) => new Date(sec * 1000).toLocaleString("es-ES", { dateStyle: "full", timeStyle: "medium" });

  const MARK = { ok: "✓", warn: "!", bad: "✕" };

  // Confirmaciones de una transacción: «[ 3 / 10 ]» hasta llegar y «✓ 10+ conf.» después. c: {n, need, coin}.
  function conf(c) {
    if (!c || !c.need) return "";
    const coin = c.coin === "xmr" ? "XMR" : "BTC";
    if (typeof c.n !== "number") return `<span class="tl-conf unk" title="Confirmaciones de la tx ${coin}: aún no se saben">[ – / ${c.need} ]</span>`;
    if (c.n >= c.need) return `<span class="tl-conf ok" title="${c.n} confirmaciones de la tx ${coin}">✓ ${c.need}+ conf.</span>`;
    const pct = Math.round(100 * Math.max(0, c.n) / c.need);
    return `<span class="tl-conf live" style="--pct:${pct}%" title="${c.n} de ${c.need} confirmaciones de la tx ${coin}${c.n ? "" : " (en el mempool)"}">[ ${c.n} / ${c.need} ]</span>`;
  }
  const BADGE = { ok: "ok", warn: "warn", bad: "bad" };

  // tl: {steps, outcome, tone, started, ended}; now: segundos (para las pruebas).
  function html(tl, now) {
    if (!tl || !tl.steps || !tl.steps.length) return "";
    now = now || Date.now() / 1000;
    const steps = tl.steps;
    let prev = null;
    const items = steps.map((s, i) => {
      const next = steps[i + 1];
      // La línea hacia el siguiente: del color del camino recorrido si el siguiente ya se alcanzó; gris si falta.
      const line = !next ? "" : next.status === "future" ? "" : next.tone !== "ok" ? ` line-${next.tone}` : " line-ok";
      const dot = s.status === "future" ? i + 1 : s.status === "current" ? (s.tone === "ok" ? i + 1 : MARK[s.tone]) : MARK[s.tone];
      let when = "";
      if (s.at) {
        const delta = prev != null && s.at >= prev ? `<span class="tl-delta" title="Desde el paso anterior">+${dur(s.at - prev)}</span>` : "";
        when = `<div class="tl-time"><time datetime="${new Date(s.at * 1000).toISOString()}" title="${esc(full(s.at))}">${clock(s.at, now)}</time>
          <span class="tl-ago">· ${ago(s.at, now)}</span>${delta}</div>`;
        prev = s.at;
      } else if (s.status !== "future") {
        when = '<div class="tl-time"><span class="tl-ago">hora desconocida</span></div>';
      }
      const extra = [s.hint, s.note].filter(Boolean).map(t => `<div class="tl-hint">${esc(t)}</div>`).join("");
      return `<li class="tl-step ${s.status} tone-${s.tone}${line}"${s.status === "current" ? ' aria-current="step"' : ""}>
        <span class="tl-dot" aria-hidden="true">${dot}</span>
        <div class="tl-body"><div class="tl-label" title="${esc(s.state)}">${esc(s.label)}${s.conf ? " " + conf(s.conf) : ""}</div>${extra}${when}</div></li>`;
    }).join("");
    const end = tl.ended || (tl.outcome === "En curso" ? now : null);
    const total = tl.started && end && end >= tl.started
      ? `<span class="sub">${tl.ended ? "duró" : "lleva"} ${dur(end - tl.started)}</span>` : "";
    return `<div class="tl"><div class="tl-head"><span class="pill ${BADGE[tl.tone] || "ok"}">${esc(tl.outcome)}</span>${total}</div>
      <ol class="tl-steps">${items}</ol></div>`;
  }

  window.Timeline = { html, dur, clock, conf };
})();
