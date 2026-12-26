"""Logos de Atomic Market: ajuste (Configuración → Panel → General), cabecera, página de entrar, iconos y asistente."""
import http.client
import json
import re
import struct
import sys
import tempfile
import threading
import unittest
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "panel"))
import ajustes  # noqa: E402
import logos  # noqa: E402
import panel as app  # noqa: E402


class LogosTest(unittest.TestCase):
    def test_drawings_are_valid_and_follow_the_theme(self):
        for i in logos._DRAW:
            s = logos.svg(i)
            ET.fromstring(s)
            self.assertIn("var(--accent)", s)
            self.assertIn("currentColor", s)
            self.assertNotRegex(s, r"#[0-9A-Fa-f]{6}")
            f = logos.favicon(i)
            ET.fromstring(f)
            self.assertTrue(all(c in f for c in (logos.ORANGE, logos.LIGHT, logos.DARK)))
            self.assertNotRegex(f, r"var\(|currentColor")
        self.assertEqual(logos.svg("ninguno"), "")
        self.assertEqual(logos.favicon("ninguno"), (ROOT / "panel/favicon.svg").read_text())

    def test_monero_is_the_classic_icon(self):
        """El dibujo de favicon.svg con sus colores, en la cabecera y en la pestaña."""
        f = (ROOT / "panel/favicon.svg").read_text()
        self.assertEqual(logos.favicon("monero"), f)
        s = logos.svg("monero")
        self.assertTrue(s.startswith('<svg class="logo" aria-hidden="true" viewBox="-1 -1 26 26">'))
        self.assertNotRegex(s, r"<!--|\n|var\(|currentColor")
        shapes = [[(e.tag.split("}")[-1], e.attrib) for e in ET.fromstring(x)] for x in (s, f)]
        self.assertEqual(*shapes)
        self.assertEqual(len(shapes[0]), 4)
        self.assertEqual(logos.DEFAULT, "intercambio")

    def test_png_sizes(self):
        for i in logos.IDS:
            for size in (32, 180):
                b = logos.png(i, size)
                self.assertEqual(b[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(struct.unpack(">II", b[16:24]), (size, size))

    def test_brand_in_every_page(self):
        """Atomic (naranja, en el span) y Market (color del texto), con el hueco del logo y del icono."""
        for f in sorted((ROOT / "panel").glob("*.html")):
            h = f.read_text()
            self.assertEqual(h.count("<h1><!--logo--><span>Atomic</span> Market</h1>"), 1, f.name)
            self.assertEqual(h.count(app._ICON_TAG), 1, f.name)
        for p in [*(ROOT / "panel").glob("*.html"), *(ROOT / "panel/i18n").glob("*.json"), ROOT / "deploy/setup.html"]:
            self.assertNotIn("<span>Market</span>", p.read_text(), p.name)

    def test_setup_uses_the_default_logo(self):
        h = (ROOT / "deploy/setup.html").read_text()
        self.assertIn(logos.svg(logos.DEFAULT), h)
        icon = re.search(r'<link rel="icon"[^>]*href="data:image/svg\+xml,([^"]+)"', h)[1]
        self.assertEqual(urllib.parse.unquote(icon), logos.favicon(logos.DEFAULT).replace('"', "'"))

    def test_setting(self):
        ps = ajustes.Settings(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(ps.get()["logo"], "intercambio")
        ps.set({"lang": "en"})
        self.assertEqual(ps.set({"logo": "atomo"})["logo"], "atomo")
        for bad in ("otro", "", None, 3, ["atomo"], {"a": 1}):
            self.assertEqual(ps.set({"logo": bad})["logo"], "atomo")
            ps.file.write_text(json.dumps({"logo": bad}))
            self.assertEqual(ps.get()["logo"], "intercambio")
            ps.set({"logo": "atomo", "lang": "en"})
        self.assertEqual(json.loads(ps.file.read_text()), {"logo": "atomo", "lang": "en"})

    def test_saved_in_backups(self):
        import backup
        self.assertIn("ajustes.json", backup.PANEL_FILES)


class ServerTest(unittest.TestCase):
    def setUp(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        self.ps = ajustes.Settings(d)
        self.log = []
        for p in (patch.object(app, "PS", self.ps), patch.object(app, "login_password", lambda: "x"),
                  patch.object(app, "_log_change", self.log.append),
                  patch.object(app.Handler, "_session", lambda h: self.session)):
            self.enterContext(p)
        self.session = True
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def req(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=10)
        self.addCleanup(c.close)
        c.request(method, path, json.dumps(body) if body is not None else None,
                  {"Content-Type": "application/json", "X-Panel": "1"} if body is not None else {})
        r = c.getresponse()
        return r.status, r.read(), r.headers

    def test_choose_and_see_it_everywhere(self):
        for logo in ("atomo", "hexagono", "monero", "ninguno", "intercambio"):
            code, body, _ = self.req("POST", "/api/ajustes", {"action": "logo", "logo": logo})
            d = json.loads(body)
            self.assertEqual((code, d["logo"], [x["id"] for x in d["logos"]]), (200, logo, list(logos.IDS)))
            for path in app.PAGES:
                html = self.req("GET", path)[1].decode()
                self.assertIn(f"<h1>{logos.svg(logo)}<span>Atomic</span> Market</h1>", html, path)
                self.assertNotIn("<!--logo-->", html)
                self.assertEqual(html.count(f'?l={logo}"'), 3, path)
                self.assertNotIn(app._ICON_TAG, html)
        self.assertEqual(self.log[0], {"ajustes_panel": {"logo": "atomo"}})

    def test_bad_logo(self):
        for bad in ("otro", None, ["atomo"]):
            code, body, _ = self.req("POST", "/api/ajustes", {"action": "logo", "logo": bad})
            self.assertEqual(code, 400)
            self.assertIn("error", json.loads(body))
        self.assertEqual(self.log, [])

    def test_icons_without_session(self):
        self.session = False
        self.ps.set({"logo": "hexagono"})
        for path, size in app.ICONS.items():
            for q, logo, cached in (("", "hexagono", False), ("?l=atomo", "atomo", True), ("?l=../x", "hexagono", False)):
                code, body, h = self.req("GET", path + q)
                self.assertEqual(code, 200, path + q)
                self.assertEqual(body, logos.png(logo, size) if size else logos.favicon(logo).encode())
                self.assertEqual(h["Content-Type"], "image/png" if size else "image/svg+xml")
                self.assertEqual(h.get_all("Cache-Control")[-1], "max-age=86400" if cached else "no-store")
        code, _, _ = self.req("POST", "/api/ajustes", {"action": "logo", "logo": "atomo"})
        self.assertEqual((code, self.ps.get()["logo"]), (401, "hexagono"))


if __name__ == "__main__":
    unittest.main()
