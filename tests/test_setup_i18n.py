"""Asistente de instalación (deploy/firstboot.py + deploy/setup.html) y página de entrar en varios idiomas.

- Los textos del asistente son los de panel/i18n/<idioma>.json (claves «setup.*»): toda clave que usan setup.html y
  firstboot.py existe, y la página lleva dentro los textos de todos los idiomas (no carga nada de fuera).
- Idioma inicial: el del navegador (Accept-Language en* → inglés; si no, español). Los errores del servidor salen en
  el idioma elegido (cabecera X-Setup-Lang) y el idioma elegido se guarda como idioma del panel (ajustes.json → lang).
- Página de entrar: idioma de la cookie am_lang, si no el guardado en el panel, si no el del navegador; sus errores
  salen en ese idioma.
"""
import http.client
import http.server
import json
import re
import socket
import socketserver
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "deploy"))
try:
    import tomlkit  # noqa: F401
    HAVE_TOMLKIT = True
except ImportError:   # firstboot.py lo importa; para estas pruebas basta un módulo vacío
    HAVE_TOMLKIT = False
    stub = types.ModuleType("tomlkit")
    stub.exceptions = types.SimpleNamespace(TOMLKitError=type("TOMLKitError", (Exception,), {}))
    sys.modules["tomlkit"] = stub
import firstboot as FB  # noqa: E402
import i18n  # noqa: E402
import ajustes as AJ  # noqa: E402

KEY = re.compile(r"""data-i18n(?:-html|-title|-placeholder|-aria-label)?=["']([a-z_][\w]*(?:\.[\w]+)+)["']""")


def embedded(html):
    return json.loads(re.search(r'<script type="application/json" id="i18n">(.*?)</script>', html, re.S)[1])


class Keys(unittest.TestCase):
    def test_every_key_used_exists_in_es(self):
        flat = i18n.flatten(json.loads((ROOT / "panel/i18n/es.json").read_text()))
        setup_html = (ROOT / "deploy/setup.html").read_text()
        used = set(KEY.findall(setup_html)) | set(re.findall(r"key:\s*'(setup\.[\w.]+)'", setup_html))
        used |= set(re.findall(r"'(setup\.(?:msg|err|enlace)\.\w+)'", setup_html))
        used |= set(re.findall(r"T\('(setup\.[\w.]+)'", setup_html))
        used |= set(re.findall(r"'(setup\.pw\.\w+_generada)'", setup_html))
        fb = (ROOT / "deploy/firstboot.py").read_text()
        used |= {"setup." + k for k in re.findall(r'SetupError\("([\w.]+)"', fb)}
        used |= {"setup." + k for k in re.findall(r'say\(\d+, "([\w.]+)"', fb)}
        used |= {"setup." + k for k in re.findall(r'"(prueba\.\w+)"', fb)}
        used |= {"setup." + k for k in re.findall(r'"(err\.dir_\w+)"', fb)}
        self.assertGreater(len(used), 60)
        self.assertEqual(sorted(k for k in used if k not in flat), [])
        login = (ROOT / "panel/login.html").read_text()
        self.assertEqual(sorted(k for k in KEY.findall(login) + re.findall(r'T\("([\w.]+)"', login) if k not in flat), [])

    def test_no_text_outside_keys(self):
        """En setup.html todo texto visible está dentro de un data-i18n(-html): el español del HTML es solo el de partida."""
        from html.parser import HTMLParser
        html = (ROOT / "deploy/setup.html").read_text()
        loose = []

        class P(HTMLParser):
            stack = []

            def handle_starttag(self, tag, attrs):
                if tag not in ("input", "img", "meta", "link", "br", "circle", "path"):
                    self.stack.append(any(k in ("data-i18n", "data-i18n-html") for k, _ in attrs))

            def handle_endtag(self, tag):
                if tag not in ("input", "img", "meta", "link", "br", "circle", "path") and self.stack:
                    self.stack.pop()

            def handle_data(self, data):
                if data.strip() and not any(self.stack) and self.lasttag not in ("script", "style", "textarea"):
                    loose.append(data.strip())
        P().feed(html[html.index("<body>"):html.index('<script type="application/json"')])
        self.assertEqual(loose, [])


class Page(unittest.TestCase):
    def test_browser_language(self):
        cat = FB.catalog()
        self.assertEqual(cat.browser("en-GB,en;q=0.9,es;q=0.5"), "en")
        self.assertEqual(cat.browser("en"), "en")
        self.assertEqual(cat.browser("es-ES,es;q=0.9,en;q=0.8"), "es")
        self.assertEqual(cat.browser("es;q=0.5,en-US;q=0.9"), "en")
        self.assertEqual(cat.browser("de-DE,de;q=0.9"), "es")
        self.assertEqual(cat.browser(""), "es")
        self.assertEqual(cat.browser(None), "es")
        self.assertEqual(cat.browser("*"), "es")

    def test_page_embeds_all_languages_and_starts_in_browser_language(self):
        for header, lang in (("en-US,en;q=0.9", "en"), ("es-ES", "es"), (None, "es"), ("fr-FR", "es")):
            html = FB.page(header).decode()
            self.assertIn(f'<html lang="{lang}">', html)
            data = embedded(html)
            self.assertEqual(data["lang"], lang)
            self.assertEqual([x["code"] for x in data["langs"]], ["es", "en"])
            self.assertEqual(set(data["dicts"]["es"]), set(data["dicts"]["en"]))
            self.assertTrue(all(k.startswith("setup.") for k in data["dicts"]["en"]))
            self.assertEqual(data["dicts"]["en"]["setup.titulo"], "Set up Atomic Market")
        # Sin recursos externos: ni scripts, ni hojas de estilo, ni imágenes de fuera.
        self.assertIsNone(re.search(r'(?:src|href)="(?:https?:)?//', html))
        self.assertNotIn("<link rel=\"stylesheet\"", html)

    def test_embedded_json_cannot_close_the_script(self):
        cat = FB.catalog()
        with patch.object(cat, "merged", lambda code=None: {"setup.x": "</script><b>"}):
            html = FB.page("en").decode()
        self.assertNotIn("</script><b>", html)
        self.assertEqual(embedded(html)["dicts"]["en"]["setup.x"], "</script><b>")


class Server(unittest.TestCase):
    """El servidor del asistente: errores en el idioma pedido y el idioma guardado al terminar."""

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.httpd = FB.Server(("127.0.0.1", 0), token="tok")
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data.decode()

    def test_get_uses_accept_language(self):
        st, html = self.req("GET", "/", headers={"Accept-Language": "en-GB,en;q=0.8"})
        self.assertEqual(st, 200)
        self.assertEqual(embedded(html)["lang"], "en")
        st, html = self.req("GET", "/")
        self.assertEqual(embedded(html)["lang"], "es")
        self.assertIn("Configurar Atomic Market", html)   # la comprobación de tests/firstboot_smoke.py

    def test_errors_in_the_chosen_language(self):
        st, txt = self.req("POST", "/setup", b"{}", {"X-Setup": "mal", "X-Setup-Lang": "en"})
        self.assertEqual((st, txt), (403, "Open the full installation link."))
        st, txt = self.req("POST", "/setup", b"{}", {"X-Setup": "mal"})
        self.assertEqual((st, txt), (403, "Abre el enlace completo de la instalación."))
        body = json.dumps({"password": "corta"}).encode()
        st, txt = self.req("POST", "/setup", body, {"X-Setup": "tok", "X-Setup-Lang": "en"})
        self.assertEqual(st, 400)
        self.assertTrue(txt.startswith("The panel password must have"), txt)
        st, txt = self.req("POST", "/setup", b"no-json", {"X-Setup": "tok", "X-Setup-Lang": "en"})
        self.assertEqual((st, txt), (400, "Check the format of the amounts and of the form."))
        st, txt = self.req("POST", "/setup", b"{}", {"X-Setup": "tok", "X-Setup-Lang": "en"})
        self.assertEqual((st, txt), (400, "Check the form fields and that the TOML contains the Mainnet sections."))
        st, txt = self.req("POST", "/setup", b"{}", {"X-Setup": "tok", "X-Setup-Lang": "xx"})
        self.assertTrue(txt.startswith("Comprueba los campos"), txt)

    def test_token_check_and_failed_field(self):
        self.assertEqual(self.req("POST", "/token", b"", {"X-Setup": "tok"}), (200, ""))
        self.assertEqual(self.req("POST", "/token", b"", {"X-Setup": "mal"})[0], 403)
        self.assertEqual(self.req("POST", "/probar", b"{}", {"X-Setup": "mal"})[0], 403)
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        self.addCleanup(c.close)
        c.request("POST", "/setup", body=b'{"password": "corta"}', headers={"X-Setup": "tok"})
        self.assertEqual(c.getresponse().getheader("X-Setup-Field"), "password")

    def test_idle_connections_do_not_block_the_page(self):
        """El navegador abre conexiones por adelantado y las deja sin usar: la página tiene que salir igual."""
        idle = [socket.create_connection(self.httpd.server_address) for _ in range(3)]
        for s in idle:
            self.addCleanup(s.close)
        start = time.monotonic()
        self.assertEqual(self.req("GET", "/")[0], 200)
        self.assertLess(time.monotonic() - start, 4)

    def probe(self, kind, value):
        st, txt = self.req("POST", "/probar", json.dumps({"kind": kind, "value": value}).encode(), {"X-Setup": "tok"})
        self.assertEqual(st, 200)
        return json.loads(txt)

    def test_probe_monero(self):
        info = {"height": 3500000, "mainnet": True, "nettype": "mainnet", "synchronized": True}

        class Node(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = json.dumps(info).encode()
                self.send_response(200 if self.path == "/get_info" else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        node = http.server.HTTPServer(("127.0.0.1", 0), Node)
        threading.Thread(target=node.serve_forever, daemon=True).start()
        self.addCleanup(node.server_close)
        self.addCleanup(node.shutdown)
        host = f"127.0.0.1:{node.server_address[1]}"
        self.assertEqual(self.probe("monero", host), [{"ok": True, "url": host, "text": "Funciona. Bloque 3500000."}])
        # Usuario y contraseña no vuelven a la página.
        self.assertEqual(self.probe("monero", f"http://yo:secreta@{host}")[0]["url"], f"http://{host}")
        info["synchronized"] = False
        self.assertIn("sincronizando", self.probe("monero", host)[0]["text"])
        info.update(synchronized=True, nettype="stagenet", mainnet=False)
        self.assertIn("otra red", self.probe("monero", host)[0]["text"])
        info.clear()
        self.assertIn("no parece un nodo Monero", self.probe("monero", host)[0]["text"])

    def test_probe_electrum(self):
        genesis = [FB.GENESIS_BTC]

        class Node(socketserver.StreamRequestHandler):
            def handle(self):
                for line in self.rfile:
                    q = json.loads(line)
                    result = {"server.version": ["x", "1.4"], "blockchain.headers.subscribe": {"height": 900000},
                              "server.features": {"genesis_hash": genesis[0]}}[q["method"]]
                    self.wfile.write(json.dumps({"id": q["id"], "result": result}).encode() + b"\n")
        node = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Node)
        node.daemon_threads = True
        threading.Thread(target=node.serve_forever, daemon=True).start()
        self.addCleanup(node.server_close)
        self.addCleanup(node.shutdown)
        port = node.server_address[1]
        with socket.socket() as s:   # un puerto cerrado
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
        out = self.probe("electrum", f"tcp://127.0.0.1:{port}\ntcp://127.0.0.1:{closed}\n127.0.0.1:50001\ntcp://x.onion:50001")
        self.assertEqual([x["ok"] for x in out], [True, False, False, False])
        self.assertEqual(out[0]["text"], "Funciona. Bloque 900000.")
        self.assertIn("rechazada", out[1]["text"])
        self.assertIn("tcp:// o ssl://", out[2]["text"])
        self.assertIn(".onion", out[3]["text"])
        genesis[0] = "00" * 32
        self.assertIn("otra red", self.probe("electrum", f"tcp://127.0.0.1:{port}")[0]["text"])

    def test_network_errors_translated(self):
        doc = {"bitcoin": {}, "monero": {}, "tor": {}, "network": {}, "maker": {}}
        cases = [({"electrum": "nada"}, "Check the Electrum addresses: tcp:// or ssl://, name or IP, and port. For example, tcp://192.168.1.10:50001."),
                 ({"daemon": "ftp://x"}, "Check the Monero address. For example, http://192.168.1.10:18089."),
                 ({"trusted": "on"}, "Enter the URL of your Monero node to mark it as trusted."),
                 ({"intro": "99"}, "tor.hidden_service_num_intro_points must be between 1 and 20."),
                 ({"wormhole_enabled": "quizá"}, "Invalid value for wormhole_enabled."),
                 ({"get_price_url": "x"}, "Check the price URL."),
                 ({"tip": "101"}, "The tip must be between 0 and 100 percent.")]
        for fields, text in cases:
            with self.assertRaises(FB.SetupError) as cm:
                FB.configure_network(json.loads(json.dumps(doc)), fields)
            self.assertEqual(FB.tr("en", cm.exception.key, **cm.exception.params), text)
            self.assertNotEqual(FB.tr("es", cm.exception.key, **cm.exception.params), text)


class SaveLang(unittest.TestCase):
    def setUp(self):
        self.app = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(FB, "APP", self.app))

    def test_saved_as_panel_language(self):
        FB.save_lang("en")
        self.assertEqual(json.loads((self.app / "ajustes.json").read_text()), {"lang": "en"})
        self.assertEqual((self.app / "ajustes.json").stat().st_mode & 0o777, 0o600)
        s = AJ.Settings(self.app)
        self.assertEqual(s.get()["lang"], "en")
        self.assertEqual(s.saved_lang(), "en")

    def test_keeps_other_settings_and_ignores_invalid(self):
        (self.app / "ajustes.json").write_text(json.dumps({"login": False}))
        FB.save_lang("es")
        self.assertEqual(json.loads((self.app / "ajustes.json").read_text()), {"login": False, "lang": "es"})
        for bad in ("xx", "../en", None, 3, ""):
            FB.save_lang(bad)
        self.assertEqual(json.loads((self.app / "ajustes.json").read_text())["lang"], "es")
        self.assertIsNone(AJ.Settings(Path(self.enterContext(tempfile.TemporaryDirectory()))).saved_lang())

    @unittest.skipUnless(HAVE_TOMLKIT, "sin tomlkit")
    def test_configure_saves_lang_before_ready(self):
        asb, ready = self.app / "asb", self.app / "configured"
        asb.mkdir()
        seen = {}

        def fake_store(path, value, real=FB.store):
            if path == ready:
                seen["lang_at_ready"] = json.loads((self.app / "ajustes.json").read_text()).get("lang")
            real(path, value)
        for p in (patch.object(FB, "ASB", asb), patch.object(FB, "READY", ready), patch.object(FB, "store", fake_store),
                  patch.object(FB.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0))):
            self.enterContext(p)
        FB.configure({"password": "Panel-Password-1", "minimum": "0.001", "maximum": "0.01",
                      "spread": "1", "lang": "en"})
        self.assertEqual(seen["lang_at_ready"], "en")
        # La contraseña del RPC es interna: se genera y su verificador es el de rpc-auth.
        rpc = (self.app / "rpc-password").read_text().strip()
        salt, verifier = (asb / "rpc-auth").read_text().strip().split(":")
        self.assertEqual(verifier, FB.hmac.new(salt.encode(), rpc.encode(), "sha256").hexdigest())
        self.assertGreaterEqual(len(rpc), 16)
        for group in (FB.string.ascii_lowercase, FB.string.ascii_uppercase, FB.string.digits, FB.string.punctuation):
            self.assertTrue(set(rpc) & set(group))

    @unittest.skipUnless(HAVE_TOMLKIT, "sin tomlkit")
    def test_rejected_by_atomic_xmr(self):
        """El motivo que da atomic_xmr llega a la página, sin rutas, y la dirección BTC mala señala su campo."""
        asb = self.app / "asb"
        asb.mkdir()
        err = [b""]
        for p in (patch.object(FB, "ASB", asb), patch.object(FB, "READY", self.app / "configured"),
                  patch.object(FB.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=1, stderr=err[0]))):
            self.enterContext(p)
        fields = {"password": "Panel-Password-1", "minimum": "0.001", "maximum": "0.01", "spread": "1", "redeem": "bc1malo"}
        err[0] = b"Error: Failed to read config file at /x/config.toml\n\nCaused by:\n    base58 error\n"
        with self.assertRaises(FB.SetupError) as cm:
            FB.configure(fields)
        self.assertEqual((cm.exception.key, cm.exception.field), ("err.redeem", "redeem"))
        err[0] = b"Error: x\n\nCaused by:\n    invalid type for key `maker.min_buy_btc` in /x/config.toml\n"
        with self.assertRaises(FB.SetupError) as cm:
            FB.configure({**fields, "config": (ROOT / "deploy/default.toml").read_text()})
        self.assertEqual((cm.exception.key, cm.exception.field), ("err.toml", "config"))
        self.assertEqual(cm.exception.params["detalle"], "invalid type for key `maker.min_buy_btc`")
        self.assertFalse((self.app / "configured").exists())


class Login(unittest.TestCase):
    """GET /login y POST /login del panel: idioma de la cookie, del panel o del navegador."""

    @classmethod
    def setUpClass(cls):
        import panel as app
        cls.app = app

    def setUp(self):
        app = self.app
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pw = self.root / "panel-password"
        pw.write_text("clave-del-panel-larga\n")
        self.ps = AJ.Settings(self.root)
        for p in (patch.object(app, "PANEL_PASSWORD_FILE", pw), patch.object(app, "PS", self.ps),
                  patch.object(app.time, "sleep", lambda s: None)):
            self.enterContext(p)
        app._fails.clear()
        self.addCleanup(app._fails.clear)
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data.decode()

    def lang_of_login(self, headers):
        st, html = self.req("GET", "/login", headers=headers)
        self.assertEqual(st, 200)
        m = re.search(r'<html lang="(\w+)" data-i18n-ready>', html)
        src = re.search(r'<script src="/i18n.js\?lang=(\w+)"></script>', html)
        self.assertEqual(m[1], src[1])
        return m[1]

    def test_login_language_order(self):
        self.assertEqual(self.lang_of_login({}), "es")
        self.assertEqual(self.lang_of_login({"Accept-Language": "en-GB,en;q=0.9"}), "en")
        self.ps.set({"lang": "es"})   # guardado en el asistente o en el panel: manda sobre el navegador
        self.assertEqual(self.lang_of_login({"Accept-Language": "en-GB,en;q=0.9"}), "es")
        self.assertEqual(self.lang_of_login({"Accept-Language": "en", "Cookie": "a=b; am_lang=en"}), "en")
        self.assertEqual(self.lang_of_login({"Cookie": "am_lang=../x"}), "es")

    def test_i18n_js_with_lang(self):
        st, js = self.req("GET", "/i18n.js?lang=en")
        self.assertEqual(st, 200)
        self.assertIn('"lang": "en"', js)
        self.assertIn('"login.entrar": "Sign in"', js)
        st, js = self.req("GET", "/i18n.js?lang=zz")
        self.assertIn('"lang": "es"', js)

    def test_login_errors_in_login_language(self):
        h = {"X-Panel": "1", "Content-Type": "application/json", "Cookie": "am_lang=en"}
        st, txt = self.req("POST", "/login", json.dumps({"password": "mala"}).encode(), h)
        self.assertEqual((st, json.loads(txt)["error"]), (401, "Wrong password"))
        h.pop("Cookie")
        st, txt = self.req("POST", "/login", json.dumps({"password": "mala"}).encode(), h)
        self.assertEqual(json.loads(txt)["error"], "Contraseña incorrecta")


if __name__ == "__main__":
    unittest.main()
