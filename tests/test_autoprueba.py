"""Prueba propia del .onion: protocolo contra un listener falso, caché, una a la vez, límite por visitante,
racha de fallos y avisos, textos en los 14 idiomas, página sin JavaScript y botón de la web pública."""
import http.client
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402
import autoprueba as AP  # noqa: E402
import web_publica as WP  # noqa: E402
import captcha as CAP  # noqa: E402
import datos as DB  # noqa: E402
import precios as PR  # noqa: E402
import avisos as AV  # noqa: E402


class FakeListener:
    """Un atomic_xmr de mentira: contesta multistream-select como rust-libp2p (o mal, según mode)."""

    def __init__(self, mode="ok", delay=0.0):
        self.mode, self.delay = mode, delay
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(5)
        self.port = self.srv.getsockname()[1]
        self.got = []
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self):
        self.srv.close()

    def _read(self, c):
        n, shift = 0, 0
        while True:
            b = c.recv(1)
            if not b:
                raise EOFError
            n |= (b[0] & 0x7F) << shift
            shift += 7
            if not b[0] & 0x80:
                break
        data = b""
        while len(data) < n:
            data += c.recv(n - len(data))
        return data

    def _serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            try:
                if self.mode == "close":
                    c.close()
                    continue
                if self.mode == "http":
                    c.recv(100)
                    c.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                    c.close()
                    continue
                if self.mode == "silent":
                    time.sleep(1.5)
                    c.close()
                    continue
                self.got.append(self._read(c))
                time.sleep(self.delay)
                c.sendall(AP.msg(AP.MS))
                self.got.append(self._read(c))
                c.sendall(AP.msg(b"na\n" if self.mode == "na" else AP.NOISE))
                c.recv(10)   # el panel corta aquí
            except (OSError, EOFError):
                pass
            finally:
                c.close()


def direct(listener):
    """Sustituye a la conexión SOCKS por Tor: va directa al listener falso (solo en los tests)."""
    def connect(proxy, host, port, timeout=40):
        assert host.endswith(".onion") and proxy == ("127.0.0.1", 9050)
        return socket.create_connection(("127.0.0.1", listener.port), timeout=timeout)
    return connect


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(PR, "tor_up", lambda proxy: True))

    def run_probe(self, mode, **kw):
        lst = FakeListener(mode, **kw)
        self.addCleanup(lst.close)
        with patch.object(AP, "REPLY_TIMEOUT", 0.5):
            return AP.probe("x" * 56 + ".onion", 9939, ("127.0.0.1", 9050), connect=direct(lst)), lst

    def test_varint(self):
        self.assertEqual(AP.varint(19), b"\x13")
        self.assertEqual(AP.varint(300), b"\xac\x02")
        self.assertEqual(AP.msg(AP.MS)[:1], bytes([len(AP.MS)]))

    def test_ok_with_times(self):
        r, lst = self.run_probe("ok", delay=0.2)
        self.assertTrue(r["ok"], r)
        self.assertEqual(lst.got, [b"/multistream/1.0.0\n", b"/noise\n"])
        self.assertGreaterEqual(r["first_byte_s"], 0.15)
        self.assertGreaterEqual(r["total_s"], r["first_byte_s"])
        self.assertIsNotNone(r["connect_s"])

    def test_failures(self):
        self.assertEqual(self.run_probe("na")[0]["error"], "noise")
        self.assertEqual(self.run_probe("http")[0]["error"], "proto")
        self.assertEqual(self.run_probe("close")[0]["error"], "closed")
        r = self.run_probe("silent")[0]
        self.assertEqual((r["ok"], r["error"]), (False, "timeout"))

    def test_tor_errors(self):
        def refuse(proxy, host, port, timeout=40):
            raise PR.FetchError(f"Tor no pudo llegar a {host} (SOCKS 4)")
        r = AP.probe("y" * 56 + ".onion", 9939, ("127.0.0.1", 9050), connect=refuse)
        self.assertEqual((r["ok"], r["error"]), (False, "unreachable"))
        self.assertIn("SOCKS 4", r["detail"])
        with patch.object(PR, "tor_up", lambda proxy: False):
            r = AP.probe("y" * 56 + ".onion", 9939, ("127.0.0.1", 9050), connect=refuse)
        self.assertEqual((r["ok"], r["error"]), (None, "tor_down"))
        self.assertEqual(AP.probe("y", 1, None)["ok"], None)

    def test_never_loopback(self):
        """La prueba de verdad usa el SOCKS de Tor con el nombre .onion, no una conexión a 127.0.0.1:puerto."""
        self.assertIs(AP.probe.__defaults__[0], PR.socks5_connect)
        tgt = []
        AP.SelfTest(Path(self.enterContext(tempfile.TemporaryDirectory())) / "s.json", lambda: ("z" * 56 + ".onion", 9939),
                    lambda t: None, proxy=("127.0.0.1", 9050),
                    probe=lambda h, p, proxy: tgt.append((h, p, proxy)) or {"ok": True, "total_s": 1}).run()
        self.assertEqual(tgt, [("z" * 56 + ".onion", 9939, ("127.0.0.1", 9050))])


class SelfTestTest(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.results = []
        self.calls = 0
        self.sent = []
        self.marks = []
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "autoprueba.json"
        self.st = self.make()

    def make(self):
        def probe(host, port, proxy):
            self.calls += 1
            return dict(self.results.pop(0)) if self.results else {"ok": True, "connect_s": 3.1, "first_byte_s": 1.0, "total_s": 4.2}
        return AP.SelfTest(self.path, lambda: ("o" * 56 + ".onion", 9939), self.sent.append, proxy=("127.0.0.1", 9050),
                           probe=probe, clock=lambda: self.now, on_probe=lambda a, b: self.marks.append((a, b)))

    def test_cache_60s(self):
        r = self.st.run("web", max_age=AP.CACHE_S)
        self.assertEqual((r["ok"], r["port"], r["source"], self.calls), (True, 9939, "web", 1))
        self.now += 59
        r2 = self.st.run("web", max_age=AP.CACHE_S)
        self.assertEqual((r2["cached"], r2["t"], self.calls), (True, r["t"], 1))
        self.now += 2
        self.assertNotIn("cached", self.st.run("web", max_age=AP.CACHE_S))
        self.assertEqual(self.calls, 2)
        self.assertEqual(len(self.marks), 2)

    def test_one_at_a_time(self):
        gate, started = threading.Event(), threading.Event()

        def slow(host, port, proxy):
            self.calls += 1
            started.set()
            gate.wait(5)
            return {"ok": True, "total_s": 2.0}
        self.st.probe = slow
        out = []
        ts = [threading.Thread(target=lambda: out.append(self.st.run("web", max_age=60))) for _ in range(4)]
        ts[0].start()
        started.wait(5)
        for t in ts[1:]:
            t.start()
        time.sleep(0.2)
        self.assertTrue(self.st.summary()["running"])
        self.assertFalse(self.st.start("panel"))   # el botón del panel tampoco lanza otra
        gate.set()
        for t in ts:
            t.join(5)
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(out), 4)
        self.assertTrue(all(r["ok"] for r in out))

    def test_streak_warn_and_notify(self):
        fail = {"ok": False, "error": "unreachable", "detail": "SOCKS 4"}
        self.results = [fail, fail]
        self.st.run("auto")
        self.assertFalse(self.st.summary()["warn"])
        self.st.run("auto")
        s = self.st.summary()
        self.assertEqual((s["streak"], s["warn"], self.sent), (2, True, []))
        self.assertEqual(s["last"]["reason"], AP.REASONS["unreachable"])
        # «no se pudo probar» (Tor del panel caído, asb parado) no cuenta ni rompe la racha
        self.results = [{"ok": None, "error": "tor_down"}, fail, fail]
        self.st.run("auto")
        self.assertEqual(self.st.summary()["streak"], 2)
        self.st.run("auto")
        self.st.run("auto")
        self.assertEqual(self.st.summary()["streak"], 4)
        self.assertEqual(len(self.sent), 1)   # una vez por racha
        self.assertIn("no responde", self.sent[0])
        self.assertNotIn("SOCKS", self.sent[0])
        # se guarda en disco (600) y sobrevive a un reinicio del panel
        self.assertEqual(oct(self.path.stat().st_mode & 0o777), "0o600")
        st2 = self.make()
        self.assertEqual(st2.summary()["streak"], 4)
        st2.run("panel")
        self.assertEqual(st2.summary()["streak"], 0)
        self.assertIn("vuelve a responder", self.sent[-1])
        self.assertEqual(len(self.sent), 2)

    def test_no_onion(self):
        st = AP.SelfTest(self.path, lambda: None, self.sent.append, probe=lambda *a: self.fail("no debe probar"))
        r = st.run("auto")
        self.assertEqual((r["ok"], r["error"]), (None, "no_onion"))

    def test_visitor_limit(self):
        for _ in range(3):
            self.assertTrue(self.st.allow_visitor("a" * 32))
        self.assertFalse(self.st.allow_visitor("a" * 32))
        self.assertTrue(self.st.allow_visitor("b" * 32))
        self.now += 601
        self.assertTrue(self.st.allow_visitor("a" * 32))

    def test_public_result_hides_details(self):
        self.results = [{"ok": False, "error": "unreachable", "detail": "Tor no pudo llegar a 10.0.0.5 /var/lib/x (SOCKS 4)"}]
        self.st.run("web")
        pub = self.st.public_result()
        self.assertEqual(set(pub), {"t", "ok", "total_s", "port", "error"})
        self.assertNotIn("SOCKS", str(pub))

    def test_aviso_type_on_by_default(self):
        self.assertEqual(AV.EVENTS["onion_selftest"][1], True)


class PageTest(unittest.TestCase):
    DATA = {"generated": 1_800_000_000, "online": True, "uptime": {"total_s": 3600, "since": None, "pct_30d": None},
            "onion": "a" * 56, "peer_id": "12D3KooWtest"}
    ST = {**WP.DEFAULTS, "enabled": True}

    def test_strings_in_all_languages(self):
        keys = set(WP.TEST_T["es"])
        self.assertEqual(sorted(WP.TEST_T), sorted(WP.ORDER))
        self.assertEqual(len(WP.TEST_T), 14)
        for lang in WP.ORDER:
            t = WP.T[lang]
            self.assertTrue(keys <= set(t), lang)
            self.assertIn("{s}", t["test_ok"], lang)
            self.assertIn("{port}", t["test_ok"], lang)
            self.assertIn("{why}", t["test_bad"], lang)
            self.assertIn("{time}", t["test_at"], lang)
            for code in ("unreachable", "timeout", "closed", "proto", "noise", "otro"):
                out = WP.render(self.DATA, self.ST, lang, test={"result": {"t": 1_800_000_000, "ok": False, "error": code}})
                self.assertIn("✗", out)
            out = WP.render(self.DATA, self.ST, lang, test={"result": {"t": 1_800_000_000, "ok": True, "total_s": 4.2, "port": 9939}})
            self.assertIn("9939", out)
            self.assertIn(f'action="/probar?lang={lang}#probar"', out)
            self.assertIn(t["test_btn"], out)
            self.assertNotIn("<script", out)

    def test_texts(self):
        ok = {"t": 1_800_000_000, "ok": True, "total_s": 4.21, "port": 9939}
        out = WP.render(self.DATA, self.ST, "es", test={"result": ok})
        self.assertIn("✓ El maker responde por Tor en 4,2 s (puerto 9939)", out)
        self.assertIn("Prueba de las 2027-01-15 08:00:00 UTC", out)
        self.assertIn("in 4.2 s (port 9939)", WP.render(self.DATA, self.ST, "en", test={"result": ok}))
        bad = WP.render(self.DATA, self.ST, "es", test={"result": {"t": 1_800_000_000, "ok": False, "error": "unreachable"}})
        self.assertIn("✗ No responde: Tor no llega a la .onion", bad)
        busy = WP.render(self.DATA, self.ST, "es", test={"result": ok, "notice": "test_busy"})
        self.assertIn("Demasiadas pruebas seguidas", busy)
        self.assertNotIn("4,2 s", busy)
        none = WP.render(self.DATA, self.ST, "es", test={"result": None})
        self.assertIn("Probar conexión", none)
        self.assertNotIn("class='notice", none)
        self.assertNotIn('id=probar', WP.render(self.DATA, self.ST, "es"))


class ServerTest(unittest.TestCase):
    """POST /probar de la web pública: redirige con el resultado, caché, límite por cookie «v»."""

    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = WP.Settings(d / "w.json")
        self.settings.set({"enabled": True})
        self.enterContext(patch.object(app, "WP_SETTINGS", self.settings))
        db = DB.Visits(d / "v.sqlite")
        self.addCleanup(db.close)
        self.db = db
        self.enterContext(patch.object(app, "VISITAS", db))
        self.enterContext(patch.object(app, "public_data", return_value=PageTest.DATA))
        self.enterContext(patch.object(app, "WP_CAPTCHA", CAP.Captchas()))
        self.calls = 0

        def probe(host, port, proxy):
            self.calls += 1
            return {"ok": False, "error": "unreachable", "detail": "Tor no pudo llegar a /home/secreto 192.168.1.9 (SOCKS 4)"}
        self.st = AP.SelfTest(d / "a.json", lambda: ("o" * 56 + ".onion", 9939), lambda t: None, proxy=("127.0.0.1", 9050), probe=probe)
        self.enterContext(patch.object(app, "SELFTEST", self.st))
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.PublicHandler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=5)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        c.close()
        return out

    def test_button(self):
        code, h, body = self.req("GET", "/?lang=es")
        self.assertIn(b'<form method=post action="/probar?lang=es#probar">', body)
        cookie = {"Cookie": re.match(r"(v=[0-9a-f]{32})", h["Set-Cookie"]).group(1)}
        code, h, _ = self.req("POST", "/probar?lang=es", b"", cookie)
        self.assertEqual((code, h["Location"]), (303, "/?lang=es&p=t#probar"))
        body = self.req("GET", "/?lang=es&p=t", headers=cookie)[2].decode()
        self.assertIn("✗ No responde: Tor no llega a la .onion", body)
        self.assertIn("Prueba de las", body)
        for leak in ("SOCKS", "secreto", "192.168", "/home"):
            self.assertNotIn(leak, body)
        # Otro visitante dentro de los 60 s: el mismo resultado, sin probar otra vez
        self.assertEqual(self.req("POST", "/probar?lang=en", b"")[1]["Location"], "/?lang=en&p=t#probar")
        self.assertEqual(self.calls, 1)
        # Límite por visitante: 3 cada 10 min
        self.req("POST", "/probar?lang=es", b"", cookie)
        self.req("POST", "/probar?lang=es", b"", cookie)
        code, h, _ = self.req("POST", "/probar?lang=es", b"", cookie)
        self.assertEqual(h["Location"], "/?lang=es&p=busy#probar")
        self.assertIn("Demasiadas pruebas seguidas", self.req("GET", "/?lang=es&p=busy")[2].decode())
        notes = [r["note"] for r in self.db.rows(0, None, 50, 0)[0]]
        self.assertIn("test_fail", notes)
        self.assertIn("test_cached", notes)
        self.assertIn("test_busy", notes)

    def test_disabled_web(self):
        self.settings.set({"enabled": False})
        self.assertEqual(self.req("POST", "/probar", b"")[0], 404)
        self.assertEqual(self.calls, 0)


class TorCountTest(unittest.TestCase):
    """El corte que deja la prueba propia en el log del atomic_xmr no cuenta como entrante cortada."""

    def test_selftest_failure_not_counted(self):
        line = (b'{"timestamp":"2027-01-15T08:00:05.1Z","level":"DEBUG","fields":{"message":"Incoming connection failed",'
                b'"error":"Select(ProtocolError(IoError(EndReceived)))"}}')
        t = app._iso_epoch(line)
        with app._tin_lock:
            app._tin["inc_fail"].clear()
            app._selftest_marks.clear()
        app.selftest_mark(t - 3, t + 1)
        with app._tin_lock:
            app._libp2p_line(line)
            app._libp2p_line(line)   # la marca vale para un solo corte
            fails = list(app._tin["inc_fail"])
            cats = [e[1] for e in app._tin["conn"] if e[0] == t]
        self.assertEqual(fails, [t])
        self.assertIn("self_test", cats)
        self.assertIn("in_fail", cats)
        self.assertIn("self_test", [c[0] for c in app.CONN_CATS])


if __name__ == "__main__":
    unittest.main()
