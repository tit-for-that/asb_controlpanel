// Idiomas del panel (ver panel/i18n/README.md). El servidor sirve /i18n.js con este archivo y, al final,
// I18N.setup({...}) con el idioma elegido y su diccionario (las claves que le falten, ya rellenas con el español).
// Va el primero en <head> (el servidor lo añade a todas las páginas), así que T() existe antes que nav.js y que el
// código de cada página.
//
//   T("estado.oferta.titulo")                 → «Tu oferta» / «Your offer»
//   T("swaps.n_swaps", { n: 3 })               → plural («one»/«other») y marcadores {n}
//   I18N.num(1234.5, { maximumFractionDigits: 2 }) → «1234,5» / «1,234.5» (Intl con el locale del idioma)
//   I18N.ago(300)                              → «hace 5 min» / «5 min ago»
//   HTML estático: data-i18n="clave" (texto), data-i18n-html (HTML de confianza del propio diccionario),
//   data-i18n-title, data-i18n-placeholder, data-i18n-aria-label; I18N.apply(raíz) los rellena (se hace solo al cargar).
// T() devuelve texto sin escapar: quien lo mete en innerHTML lo escapa como cualquier otro texto (las claves *_html
// son HTML del diccionario y no se escapan). Una clave que no existe nunca sale tal cual: se avisa en la consola
// y se devuelve opts.def o "".
(function (root) {
  const I18N = {
    lang: "es", locale: "es-ES", langs: [{ code: "es", name: "Español", locale: "es-ES" }], dict: {}, missing: new Set(),
  };
  const PH = /\{(\w+)\}/g;
  const fill = (s, p) => String(s).replace(PH, (m, k) => (p && Object.prototype.hasOwnProperty.call(p, k) ? String(p[k]) : m));
  let rules = null;
  const pluralForm = (n) => {
    try {
      if (!rules || rules.locale !== I18N.locale) rules = { locale: I18N.locale, pr: new Intl.PluralRules(I18N.locale) };
      const f = rules.pr.select(Math.abs(Number(n)) || 0);
      return f === "one" ? "one" : "other";
    } catch (_) { return Number(n) === 1 ? "one" : "other"; }
  };

  // {"a": {"b": "x"}} → {"a.b": "x"} (un objeto con «other» es un plural y se deja entero). Para las pruebas y por
  // si se carga un JSON sin aplanar.
  I18N.flatten = function flatten(tree, prefix = "", out = {}) {
    Object.keys(tree || {}).forEach(k => {
      if (k[0] === "_") return;
      const v = tree[k], key = prefix + k;
      if (v && typeof v === "object" && !Array.isArray(v) && !("other" in v)) flatten(v, key + ".", out);
      else out[key] = v;
    });
    return out;
  };

  I18N.setup = function (o) {
    o = o || {};
    if (o.lang) I18N.lang = o.lang;
    if (o.locale) I18N.locale = o.locale;
    if (Array.isArray(o.langs) && o.langs.length) I18N.langs = o.langs;
    if (o.dict) I18N.dict = I18N.flatten(o.dict);   // ya plano (lo que manda el servidor) se queda igual
    if (o.base) I18N.dict = Object.assign({}, I18N.flatten(o.base), I18N.dict);   // base española: solo en pruebas
    rules = null;
    return I18N;
  };

  I18N.has = (key) => Object.prototype.hasOwnProperty.call(I18N.dict, key);

  // Texto de una clave. params: marcadores; params.n elige el plural. opts.def: texto si la clave no existe.
  function T(key, params, opts) {
    let v = I18N.dict[key];
    if (v == null) {
      if (!I18N.missing.has(key)) {
        I18N.missing.add(key);
        if (root.console && console.warn) console.warn("i18n: falta la clave", key);
      }
      return opts && opts.def != null ? fill(opts.def, params) : "";
    }
    if (Array.isArray(v)) return v;
    if (typeof v === "object") {
      const n = params && params.n != null ? params.n : 0;
      v = Number(n) === 0 && v.zero != null ? v.zero : (v[pluralForm(n)] != null ? v[pluralForm(n)] : v.other);
    }
    return fill(v == null ? "" : v, params);
  }
  I18N.t = T;

  // ---- números y fechas con el formato del idioma (es: 1.234,56 · en: 1,234.56)
  I18N.num = (x, opts) => {
    const n = Number(x);
    if (x == null || x === "" || !isFinite(n)) return "—";
    return n.toLocaleString(I18N.locale, opts);
  };
  // Decimales fijos: I18N.fixed(0.5, 2) → «0,50» / «0.50».
  I18N.fixed = (x, d) => I18N.num(x, { minimumFractionDigits: d, maximumFractionDigits: d });
  I18N.eur = (x, opts) => (x == null || !isFinite(x) ? "" : Number(x).toLocaleString(I18N.locale,
    Object.assign({ style: "currency", currency: "EUR", maximumFractionDigits: Math.abs(x) < 100 ? 2 : 0 }, opts || {})));
  const asDate = (v) => (v instanceof Date ? v : new Date(typeof v === "number" && v < 1e11 ? v * 1000 : v));
  I18N.date = (v, opts) => { const d = asDate(v); return isNaN(d) ? "" : d.toLocaleString(I18N.locale, opts); };
  I18N.dateOnly = (v, opts) => { const d = asDate(v); return isNaN(d) ? "" : d.toLocaleDateString(I18N.locale, opts); };
  I18N.time = (v, opts) => { const d = asDate(v); return isNaN(d) ? "" : d.toLocaleTimeString(I18N.locale, opts); };
  // Mes corto (0–11): «dic» / «Dec».
  I18N.month = (i) => {
    const l = I18N.dict["comun.meses_cortos"];
    if (Array.isArray(l) && l[i]) return l[i];
    try { return new Date(2000, i, 1).toLocaleString(I18N.locale, { month: "short" }).replace(/\.$/, ""); } catch (_) { return String(i + 1); }
  };
  // Hace cuánto (segundos): «hace menos de 1 min», «hace 5 min», «hace 3 h», «hace 2 días» (y en inglés «5 min ago»…).
  I18N.ago = (sec) => {
    if (sec == null || !isFinite(sec)) return "";
    const m = Math.max(0, Math.floor(sec / 60));
    return m < 1 ? T("comun.ago.menos_1_min") : m < 120 ? T("comun.ago.min", { n: m })
      : m < 2880 ? T("comun.ago.h", { n: Math.floor(m / 60) }) : T("comun.ago.dias", { n: Math.floor(m / 1440) });
  };

  // ---- HTML estático
  const ATTRS = [["data-i18n-title", "title"], ["data-i18n-placeholder", "placeholder"], ["data-i18n-aria-label", "aria-label"]];
  I18N.apply = function (el) {
    el = el || (root.document && root.document.documentElement);
    if (!el || !el.querySelectorAll) return;
    const all = [el, ...el.querySelectorAll("[data-i18n],[data-i18n-html],[data-i18n-title],[data-i18n-placeholder],[data-i18n-aria-label]")];
    all.forEach(n => {
      if (!n.getAttribute) return;
      const k = n.getAttribute("data-i18n"), h = n.getAttribute("data-i18n-html");
      if (k && I18N.has(k)) n.textContent = T(k);
      if (h && I18N.has(h)) n.innerHTML = T(h);
      ATTRS.forEach(([a, to]) => { const key = n.getAttribute(a); if (key && I18N.has(key)) n.setAttribute(to, T(key)); });
    });
  };

  // Idioma de este navegador (cookie am_lang, no es secreta): la página de entrar sale en él (panel.py → login_lang).
  I18N.remember = function (code) {
    try {
      const secure = root.location && root.location.protocol === "https:" ? "; Secure" : "";
      root.document.cookie = "am_lang=" + encodeURIComponent(code) + "; Path=/; Max-Age=31536000; SameSite=Strict" + secure;
    } catch (_) {}
  };

  // ---- cambiar de idioma (selector del menú): se guarda en el servidor y se recarga la página
  I18N.choose = async function (code) {
    try { root.localStorage && root.localStorage.setItem("am-lang", code); } catch (_) {}
    const r = await fetch("/api/ajustes", { method: "POST", headers: { "Content-Type": "application/json", "X-Panel": "1" },
      body: JSON.stringify({ action: "lang", lang: code }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "HTTP " + r.status);
    I18N.remember(code);
    root.location.reload();
  };

  root.I18N = I18N;
  root.T = T;

  // Lo llama el servidor tras setup(). Las páginas ya traducidas (<html data-i18n-ready>) se ocultan hasta rellenar
  // sus textos, para que no se vea el español un instante. Las demás siguen en español y se enseñan tal cual.
  I18N.boot = function () {
    const doc = root.document;
    if (!doc || !doc.documentElement || typeof doc.addEventListener !== "function") return;
    const html = doc.documentElement;
    const done = () => { I18N.apply(); html.classList.remove("i18n-wait"); };
    if (I18N.lang !== "es" && html.hasAttribute && html.hasAttribute("data-i18n-ready")) {
      html.classList.add("i18n-wait");
      const st = doc.createElement("style");
      st.textContent = "html.i18n-wait body{visibility:hidden}";
      (doc.head || html).appendChild(st);
      setTimeout(() => html.classList.remove("i18n-wait"), 1500);   // por si algo falla: nunca una página en blanco
    }
    if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", done);
    else done();
  };
})(typeof window !== "undefined" ? window : globalThis);
