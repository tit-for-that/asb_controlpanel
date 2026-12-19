// Para las pruebas JS: carga panel/i18n.js en un contexto de vm con el diccionario de un idioma (con el español
// de base, como lo sirve el servidor). loadI18n(ctx, "en") → I18N; después ya existen ctx.T y ctx.I18N.
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const DIR = path.join(__dirname, "../panel/i18n");
const SRC = fs.readFileSync(path.join(__dirname, "../panel/i18n.js"), "utf8");
const dict = (lang) => JSON.parse(fs.readFileSync(path.join(DIR, `${lang}.json`), "utf8"));

function loadI18n(ctx, lang = "es") {
  if (!vm.isContext(ctx)) throw new Error("loadI18n: ctx debe ser un contexto de vm");
  vm.runInContext(SRC, ctx);
  const own = dict(lang), meta = own._meta || {};
  vm.runInContext(`I18N.setup(${JSON.stringify({ lang, locale: meta.locale, dict: own, base: lang === "es" ? undefined : dict("es"),
    langs: [{ code: "es", name: "Español", locale: "es-ES" }, { code: "en", name: "English", locale: "en-GB" }] })})`, ctx);
  return ctx.I18N;
}

module.exports = { loadI18n, dict, DIR };
