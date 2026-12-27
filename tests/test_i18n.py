"""Idiomas del panel (panel/i18n/*.json, i18n.py, /i18n.js, preferencia «lang»).

- Paridad: todas las claves de es.json están en cada idioma y al revés, con los mismos marcadores {x} y la misma
  forma (texto, plural {one, other} o lista).
- Toda clave literal que usa el código (T("…") en el navegador, I18N.tr / i18n.tr en el servidor) existe en es.json.
- El español es la base: lo que le falta a otro idioma sale en español; una clave inexistente nunca sale tal cual.
- La preferencia se guarda en ajustes.json (va en los backups), /api/ajustes {action: "lang"} la cambia y valida, y
  las páginas salen con /i18n.js y el lang del idioma elegido (solo las ya traducidas).
"""
import http.client
import json
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"
sys.path.insert(0, str(PANEL))
import i18n  # noqa: E402
import ajustes as AJ  # noqa: E402

LANGS = sorted(p.stem for p in (PANEL / "i18n").glob("*.json"))


def load(lang):
    return json.loads((PANEL / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))


def shape(v):
    return "plural" if isinstance(v, dict) else "list" if isinstance(v, list) else "text"


class Parity(unittest.TestCase):
    def test_languages_present(self):
        self.assertIn("es", LANGS)
        self.assertIn("en", LANGS)
        for lang in LANGS:
            meta = load(lang).get("_meta") or {}
            self.assertTrue(meta.get("name"), lang)
            self.assertTrue(meta.get("locale"), lang)

    def test_same_keys_shapes_and_placeholders(self):
        base = i18n.flatten(load("es"))
        self.assertGreater(len(base), 50)
        for lang in LANGS:
            if lang == "es":
                continue
            own = i18n.flatten(load(lang))
            self.assertEqual(sorted(set(base) - set(own)), [], f"faltan en {lang}.json")
            self.assertEqual(sorted(set(own) - set(base)), [], f"sobran en {lang}.json (no están en es.json)")
            for k, v in base.items():
                with self.subTest(lang=lang, key=k):
                    self.assertEqual(shape(v), shape(own[k]))
                    if isinstance(v, dict):
                        self.assertIn("other", v)
                        self.assertEqual(set(v) - {"zero"}, set(own[k]) - {"zero"})
                    if isinstance(v, list):
                        self.assertEqual(len(v), len(own[k]))
                    self.assertEqual(i18n.placeholders(v), i18n.placeholders(own[k]))

    def test_no_empty_values(self):
        for lang in LANGS:
            for k, v in i18n.flatten(load(lang)).items():
                vals = v.values() if isinstance(v, dict) else v if isinstance(v, list) else [v]
                for x in vals:
                    self.assertTrue(str(x).strip(), f"{lang}: {k} vacío")

    def test_html_only_in_html_keys(self):
        """Solo las claves *_html llevan etiquetas (el resto se escapa al pintarse y se vería «<b>»)."""
        tag = re.compile(r"<(a|b|i|code|strong|em|br|span|div|small|kbd)\b[^>]*>")
        for lang in LANGS:
            for k, v in i18n.flatten(load(lang)).items():
                vals = v.values() if isinstance(v, dict) else v if isinstance(v, list) else [v]
                if not k.endswith("_html"):
                    for x in vals:
                        self.assertIsNone(tag.search(str(x)), f"{lang}: {k} lleva HTML pero no acaba en _html")


# T("clave"…) / T(`clave`…) en el navegador y tr("clave"…) en el servidor, solo literales.
JS_KEY = re.compile(r"""(?<![\w.])(?:T|navT)\(\s*["']([a-z_][\w]*(?:\.[\w]+)+)["']""")
PY_KEY = re.compile(r"""\btr\(\s*f?["']([a-z_][\w]*(?:\.[\w]+)+)["']""")
ATTR_KEY = re.compile(r"""data-i18n(?:-html|-title|-placeholder|-aria-label)?=["']([a-z_][\w]*(?:\.[\w]+)+)["']""")


class KeysUsed(unittest.TestCase):
    def test_literal_keys_exist(self):
        base = i18n.flatten(load("es"))
        missing = []
        helpers = {"i18n.js", "i18n.py"}   # sus comentarios traen ejemplos
        for f in [f for f in sorted(PANEL.glob("*.js")) + sorted(PANEL.glob("*.html")) if f.name not in helpers]:
            src = f.read_text(encoding="utf-8")
            for rx in (JS_KEY, ATTR_KEY):
                for k in rx.findall(src):
                    if k not in base:
                        missing.append(f"{f.name}: {k}")
        for f in [f for f in sorted(PANEL.glob("*.py")) if f.name not in helpers]:
            for k in PY_KEY.findall(f.read_text(encoding="utf-8")):
                if k not in base and not k.endswith("."):
                    missing.append(f"{f.name}: {k}")
        self.assertEqual(missing, [])


class Catalog(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.dir / "es.json").write_text(json.dumps({"_meta": {"name": "Español", "locale": "es-ES"},
            "a": {"hola": "Hola {nombre}", "solo_es": "Solo en español", "n": {"one": "{n} swap", "other": "{n} swaps"},
                  "z": {"zero": "ninguno", "one": "uno", "other": "{n}"}}}), encoding="utf-8")
        (self.dir / "en.json").write_text(json.dumps({"_meta": {"name": "English", "locale": "en-GB"},
            "a": {"hola": "Hello {nombre}", "n": {"one": "{n} swap", "other": "{n} swaps"}}}), encoding="utf-8")
        self.lang = "en"
        self.cat = i18n.Catalog(self.dir, lambda: self.lang)

    def test_lookup_fallback_and_placeholders(self):
        self.assertEqual(self.cat.t("a.hola", {"nombre": "Ana"}), "Hello Ana")
        self.assertEqual(self.cat.t("a.solo_es"), "Solo en español")        # falta en inglés → español
        self.assertEqual(self.cat.t("a.no_existe"), "")                      # nunca la clave cruda
        self.assertEqual(self.cat.t("a.no_existe", default="Por defecto"), "Por defecto")
        self.assertEqual(self.cat.t("a.hola"), "Hello {nombre}")             # marcador sin valor: se deja
        self.assertEqual(self.cat.t("a.hola", {"nombre": "Ana"}, lang="es"), "Hola Ana")

    def test_plurals(self):
        self.assertEqual(self.cat.t("a.n", {"n": 1}), "1 swap")
        self.assertEqual(self.cat.t("a.n", {"n": 3}), "3 swaps")
        self.assertEqual(self.cat.t("a.z", {"n": 0}, lang="es"), "ninguno")
        self.assertEqual(self.cat.t("a.z", {"n": 1}, lang="es"), "uno")

    def test_unknown_language_is_spanish(self):
        self.lang = "xx"
        self.assertEqual(self.cat.lang(), "es")
        self.assertEqual(self.cat.t("a.hola", {"nombre": "Ana"}), "Hola Ana")
        self.lang = "../es"
        self.assertEqual(self.cat.lang(), "es")

    def test_merged_and_languages(self):
        m = self.cat.merged("en")
        self.assertEqual(m["a.hola"], "Hello {nombre}")
        self.assertEqual(m["a.solo_es"], "Solo en español")
        self.assertEqual([l["code"] for l in self.cat.languages()], ["es", "en"])
        self.assertEqual(self.cat.meta("en")["locale"], "en-GB")

    def test_reload_on_change(self):
        self.assertEqual(self.cat.t("a.hola", {"nombre": "x"}), "Hello x")
        import os
        p = self.dir / "en.json"
        p.write_text(json.dumps({"a": {"hola": "Hi {nombre}"}}), encoding="utf-8")
        st = p.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000))
        self.assertEqual(self.cat.t("a.hola", {"nombre": "x"}), "Hi x")


class Preference(unittest.TestCase):
    def test_saved_in_ajustes_json(self):
        with tempfile.TemporaryDirectory() as d:
            s = AJ.Settings(d)
            self.assertEqual(s.get()["lang"], "es")                    # por defecto
            self.assertEqual(s.set({"lang": "en"})["lang"], "en")
            self.assertEqual(json.loads((Path(d) / "ajustes.json").read_text())["lang"], "en")
            self.assertEqual(AJ.Settings(d).get()["lang"], "en")       # tras reiniciar el panel
            s.set({"lang": "../../etc"})                               # no válido: no cambia
            self.assertEqual(s.get()["lang"], "en")
            s.set({"login": False})                                    # otros ajustes no lo tocan
            self.assertEqual(s.get()["lang"], "en")

    def test_ajustes_json_goes_in_backups(self):
        import backup
        self.assertIn("ajustes.json", backup.PANEL_FILES)


import panel as app  # noqa: E402


class Server(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "PS", AJ.Settings(self.root)))
        self.enterContext(patch.object(app.Handler, "_session", lambda h: True))
        app.I18N.setup(PANEL / "i18n", lambda: app.PS.get()["lang"])
        self.addCleanup(app.I18N.setup, PANEL / "i18n", lambda: app.PS.get()["lang"])
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        h = {"X-Panel": "1", "Content-Type": "application/json"}
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_change_language(self):
        st, data = self.req("POST", "/api/ajustes", {"action": "lang", "lang": "en"})
        self.assertEqual(st, 200, data)
        self.assertEqual(json.loads(data)["lang"], "en")
        self.assertEqual(app.PS.get()["lang"], "en")
        self.assertEqual(json.loads((self.root / "ajustes.json").read_text())["lang"], "en")
        st, data = self.req("POST", "/api/ajustes", {"action": "lang", "lang": "xx"})
        self.assertNotEqual(st, 200)
        self.assertEqual(app.PS.get()["lang"], "en")
        st, data = self.req("POST", "/api/ajustes", {"action": "lang", "lang": "../i18n/es"})
        self.assertNotEqual(st, 200)

    def test_i18n_js_carries_the_chosen_dictionary(self):
        st, js = self.req("GET", "/i18n.js")
        self.assertEqual(st, 200)
        js = js.decode()
        self.assertIn("I18N.setup(", js)
        self.assertIn('"lang": "es"', js)
        self.assertIn('"nav.estado": "Estado"', js)
        app.PS.set({"lang": "en"})
        js = self.req("GET", "/i18n.js")[1].decode()
        self.assertIn('"lang": "en"', js)
        self.assertIn('"locale": "en-GB"', js)
        self.assertIn('"nav.estado": "Status"', js)
        self.assertNotIn("</script", js.lower())

    def test_i18n_js_is_public(self):
        self.assertIn("/i18n.js", app.PUBLIC)

    def test_pages_get_the_helper_and_lang(self):
        app.PS.set({"lang": "en"})
        for path in ("/", "/swaps", "/swaps/estadisticas", "/swaps/contabilidad", "/wallets", "/config/atomic-xmr", "/config/panel", "/config/nodo-cripto"):
            with self.subTest(path=path):
                st, html = self.req("GET", path)
                self.assertEqual(st, 200)
                html = html.decode()
                head = html[:html.index("</head>")]
                self.assertIn('<script src="/i18n.js"></script>', head)
                self.assertLess(head.index("/i18n.js"), head.index("/style.css") if "/style.css" in head else len(head))
                if "data-i18n-ready" in html:
                    self.assertIn('<html lang="en" data-i18n-ready>', html)
                else:
                    self.assertIn('<html lang="es">', html)   # sin traducir: sigue en español


if __name__ == "__main__":
    unittest.main()
