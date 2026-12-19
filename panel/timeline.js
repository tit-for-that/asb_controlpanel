// Línea de tiempo de un swap (detalle de Swaps XMR → BTC y de Comprar XMR). Los pasos los calcula el panel
// (panel/pasos.py); aquí solo se dibujan: hechos (círculo azul con ✓), el de ahora (anillo azul con su número),
// los que faltan (gris) y los que se salen del camino normal (ámbar «!» o rojo «✕»).
// Textos: T("timeline.…") (panel/i18n.js, que el servidor carga antes en todas las páginas).
(function () {
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const pad = (n) => String(n).padStart(2, "0");

  // Duración en segundos → «42 s», «9 min», «1 h 05 min», «2 d 3 h».
  function dur(sec) {
    sec = Math.max(0, Math.round(sec));
    if (sec < 60) return T("timeline.dur.s", { n: sec });
    const m = Math.floor(sec / 60);
    if (m < 60) return T("timeline.dur.min", { n: m });
    const h = Math.floor(m / 60);
    if (h < 48) return T("timeline.dur.h_min", { h, m: pad(m % 60) });
    return T("timeline.dur.d_h", { d: Math.floor(h / 24), h: h % 24 });
  }
  function ago(sec, now) {
    const d = now - sec;
    return d < 10 ? T("timeline.ahora_mismo") : T("timeline.hace", { dur: dur(d) });
  }
  // Hora local HH:MM:SS; si no es de hoy, con el día delante.
  function clock(sec, now) {
    const d = new Date(sec * 1000), n = new Date(now * 1000);
    const t = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
    if (d.toDateString() === n.toDateString()) return t;
    return `${I18N.dateOnly(d, { day: "numeric", month: "short", ...(d.getFullYear() !== n.getFullYear() ? { year: "numeric" } : {}) })} ${t}`;
  }
  const full = (sec) => I18N.date(sec * 1000, { dateStyle: "full", timeStyle: "medium" });

  const MARK = { ok: "✓", warn: "!", bad: "✕" };

  // Confirmaciones de una transacción: «[ 3 / 10 ]» hasta llegar y «✓ 10+ conf.» después. c: {n, need, coin}.
  function conf(c) {
    if (!c || !c.need) return "";
    const coin = c.coin === "xmr" ? "XMR" : "BTC";
    if (typeof c.n !== "number") return `<span class="tl-conf unk" title="${esc(T("timeline.conf.desconocidas", { coin }))}">[ – / ${c.need} ]</span>`;
    if (c.n >= c.need) return `<span class="tl-conf ok" title="${esc(T("timeline.conf.hechas", { n: c.n, coin }))}">${esc(T("timeline.conf.ok", { need: c.need }))}</span>`;
    const pct = Math.round(100 * Math.max(0, c.n) / c.need);
    return `<span class="tl-conf live" style="--pct:${pct}%" title="${esc(T("timeline.conf.de", { n: c.n, need: c.need, coin }) + (c.n ? "" : T("timeline.conf.en_mempool")))}">[ ${c.n} / ${c.need} ]</span>`;
  }
  const BADGE = { ok: "ok", warn: "warn", bad: "bad" };

  // tl: {steps, outcome, outcome_code, tone, started, ended}; now: segundos (para las pruebas).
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
        const delta = prev != null && s.at >= prev ? `<span class="tl-delta" title="${esc(T("timeline.desde_anterior"))}">+${dur(s.at - prev)}</span>` : "";
        when = `<div class="tl-time"><time datetime="${new Date(s.at * 1000).toISOString()}" title="${esc(full(s.at))}">${clock(s.at, now)}</time>
          <span class="tl-ago">· ${ago(s.at, now)}</span>${delta}</div>`;
        prev = s.at;
      } else if (s.status !== "future") {
        when = `<div class="tl-time"><span class="tl-ago">${esc(T("timeline.hora_desconocida"))}</span></div>`;
      }
      const extra = [s.hint, s.note].filter(Boolean).map(t => `<div class="tl-hint">${esc(t)}</div>`).join("");
      return `<li class="tl-step ${s.status} tone-${s.tone}${line}"${s.status === "current" ? ' aria-current="step"' : ""}>
        <span class="tl-dot" aria-hidden="true">${dot}</span>
        <div class="tl-body"><div class="tl-label" title="${esc(s.state)}">${esc(s.label)}${s.conf ? " " + conf(s.conf) : ""}</div>${extra}${when}</div></li>`;
    }).join("");
    const end = tl.ended || (tl.outcome_code === "en_curso" ? now : null);
    const total = tl.started && end && end >= tl.started
      ? `<span class="sub">${esc(T(tl.ended ? "timeline.duro" : "timeline.lleva", { dur: dur(end - tl.started) }))}</span>` : "";
    return `<div class="tl"><div class="tl-head"><span class="pill ${BADGE[tl.tone] || "ok"}">${esc(tl.outcome)}</span>${total}</div>
      <ol class="tl-steps">${items}</ol></div>`;
  }

  window.Timeline = { html, dur, clock, conf };
})();
