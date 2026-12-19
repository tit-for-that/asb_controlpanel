// Detector de texto en español que se ve en una página (tests/test_i18n_paginas.cjs y tests/test_setup_page.cjs).
const ES_CHARS = /[áéíóúñ¿¡]/i;
const ES_WORDS = new Set(("de del la las los el en y con sin por para que una uno hace más está están son es se al lo su sus ahora cada " +
  "desde hasta todo toda nada también pero como mientras cuando donde aquí ningún ninguno ninguna días hoy ayer semana mes año " +
  "precio saldo oferta cartera nodo cobro dirección conexión conexiones actualizado datos detalle estado completados " +
  "reembolsados castigados abortados periodo últimos última último mercado tu tus").split(/\s+/).filter(Boolean));
// Textos que no son del panel o son nombres propios: se quitan antes de mirar.
const WHITELIST = [/\bEspañol\b/g, /\batomic_xmr\b/g, /\batomic_btc\b/g, /Atomic Market/g];
function spanishIn(text) {
  let t = String(text || "");
  WHITELIST.forEach(rx => { t = t.replace(rx, " "); });
  if (ES_CHARS.test(t)) return t.match(/\S*[áéíóúñ¿¡]\S*/i)[0];
  const w = t.toLowerCase().split(/[^a-záéíóúñü]+/).find(x => ES_WORDS.has(x));
  return w || null;
}

// En la página: los textos visibles (nodos de texto con caja) y los atributos que se leen, sin lo que no es del panel.
async function collect(page) {
  return page.eval(`(() => {
    const skip = (el) => el.closest(".mono, code, pre, .langsel, .logl .detail, .grid-detail, [data-no-i18n], script, style, svg");
    const out = [];
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const el = n.parentElement, txt = n.nodeValue.trim();
      if (!txt || !el || skip(el)) continue;
      const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
      if (!r.width || !r.height || cs.visibility === "hidden" || cs.display === "none") continue;
      out.push({ where: el.tagName.toLowerCase() + (el.className && typeof el.className === "string" ? "." + el.className.split(" ")[0] : ""), text: txt });
    }
    document.querySelectorAll("[title],[aria-label],[placeholder]").forEach(el => {
      if (skip(el)) return;
      for (const a of ["title", "aria-label", "placeholder"]) {
        const v = el.getAttribute(a);
        if (v && v.trim()) out.push({ where: el.tagName.toLowerCase() + "[" + a + "]", text: v.trim() });
      }
    });
    out.push({ where: "title", text: document.title });
    return out;
  })()`);
}

module.exports = { spanishIn, collect, ES_WORDS };
