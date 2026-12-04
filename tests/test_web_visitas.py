"""Red → Onion website: registro de visitas de la web pública de la .onion."""
import http.client
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402
import datos as DB  # noqa: E402
import web_publica as WP  # noqa: E402
import captcha as CAP  # noqa: E402

TOR = "Mozilla/5.0 (Windows NT 10.0; rv:128.0) Gecko/20100101 Firefox/128.0"
DATA = {"generated": 0, "online": True, "uptime": {"days": 1, "pct": 100.0, "total": 3600, "streak": 3600, "since": None},
        "onion": "x" * 56, "peer_id": "12D3", "version": "5.1.0", "price": "0.005", "min_btc": "0.001", "max_btc": "0.01"}


class HelpersTest(unittest.TestCase):
    def test_visitor_cookie(self):
        vid, new = WP.visitor("a=1; v=" + "ab" * 16 + "; b=2")
        self.assertEqual((vid, new), ("ab" * 16, False))
        for bad in (None, "", "v=zz", "v=" + "AB" * 16, "xv=" + "ab" * 16):
            vid, new = WP.visitor(bad)
            self.assertTrue(new)
            self.assertRegex(vid, r"^[0-9a-f]{32}$")
        c = WP.visitor_cookie("ab" * 16)
        self.assertIn("HttpOnly", c)
        self.assertIn("SameSite=Lax", c)

    def test_browser_info(self):
        self.assertEqual(WP.browser_info(TOR), ("Tor Browser (Firefox 128)", "oculto por Tor Browser"))
        self.assertEqual(WP.browser_info("Mozilla/5.0 (Android 10; Mobile; rv:128.0) Gecko/128.0 Firefox/128.0")[1], "Android")
        self.assertEqual(WP.browser_info("curl/8.5.0")[0], "Bot (curl)")
        self.assertEqual(WP.browser_info("")[0], "Desconocido")
        self.assertEqual(WP.browser_info("Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"), ("Firefox 133", "Linux"))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.db = DB.Visits(Path(self.enterContext(tempfile.TemporaryDirectory())) / "v.sqlite")
        self.addCleanup(self.db.close)

    def test_stats_and_pages(self):
        for i in range(6):
            self.db.save({"at": 1000 + i, "visitor": "a" * 32 if i < 4 else "b" * 32, "new": int(i in (0, 4)),
                                "method": "GET", "path": "/?lang=es", "status": 200, "lang": "es", "browser": "Tor Browser (Firefox 128)",
                                "os": "Windows", "ua": "u" * 1000})
        self.db.save({"at": 1010, "visitor": "b" * 32, "method": "POST", "path": "/contact", "status": 303, "note": "contact_sent"})
        self.db.save({"at": 1011, "visitor": "c" * 32, "new": 1, "method": "GET", "path": "/x", "status": 404, "note": "not_found"})
        st = self.db.stats(0)
        self.assertEqual((st["requests"], st["views"], st["uniques"], st["new"], st["messages"], st["errors"]), (8, 6, 2, 2, 1, 1))
        self.assertEqual(st["browser"][0][:2], ["Tor Browser (Firefox 128)", 6])
        self.assertEqual(self.db.stats(1004)["views"], 2)
        rows, total = self.db.rows(0, None, 3, 0)
        self.assertEqual((total, [r["at"] for r in rows]), (8, [1011, 1010, 1005]))
        self.assertEqual(len(rows[2]["ua"]), 300)
        self.assertEqual(oct(self.db.path.stat().st_mode & 0o777), "0o600")
        rows, total = self.db.rows(0, "b" * 32, 50, 0)
        self.assertEqual(total, 3)

    def test_cap_prunes_oldest(self):
        with patch.object(DB, "VISITS_MAX", 10):
            for i in range(2000):
                self.db.save({"at": i, "visitor": "a" * 32, "method": "GET", "status": 200})
        rows, total = self.db.rows(0, None, 1, 0)
        self.assertLess(total, 1100)
        self.assertEqual(rows[0]["at"], 1999)


class ServerTest(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = WP.Settings(d / "w.json")
        self.db = DB.Visits(d / "v.sqlite")
        self.addCleanup(self.db.close)
        self.sent = []
        self.enterContext(patch.object(app, "WP_SETTINGS", self.settings))
        self.enterContext(patch.object(app, "VISITAS", self.db))
        self.enterContext(patch.object(app, "WP_INBOX", WP.Inbox(d / "m.jsonl", self.sent.append)))
        self.enterContext(patch.object(app, "public_data", return_value=DATA))
        self.enterContext(patch.object(app, "WP_CAPTCHA", CAP.Captchas()))
        self.enterContext(patch.object(CAP, "MIN_AGE", 0))
        self.enterContext(patch.object(CAP, "_random_text", lambda: "40417"))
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

    def test_disabled_still_records(self):
        # Con la web desactivada se responde «Not found», pero la visita se apunta (nota web_off) y cuenta.
        code, h, body = self.req("GET", "/?lang=es", headers={"User-Agent": TOR})
        self.assertEqual((code, body), (404, WP.NOT_FOUND))
        vid = re.match(r"v=([0-9a-f]{32});", h["Set-Cookie"]).group(1)
        code, h2, _ = self.req("GET", "/", headers={"Cookie": f"v={vid}"})
        self.assertNotIn("Set-Cookie", h2)
        self.assertEqual(self.req("POST", "/contact", b"message=hola+que+tal", {"Cookie": f"v={vid}"})[0], 404)
        self.req("GET", "/nada", headers={"Cookie": f"v={vid}"})
        rows, total = self.db.rows()
        self.assertEqual(total, 4)
        nf, post, again, first = rows
        self.assertEqual((first["status"], first["note"], first["visitor"], first["new"]), (404, "web_off", vid, 1))
        self.assertEqual((again["note"], again["new"]), ("web_off", 0))
        self.assertEqual((post["method"], post["note"]), ("POST", "web_off"))
        self.assertEqual(nf["note"], "not_found")
        st = self.db.stats(0)
        self.assertEqual((st["views"], st["uniques"], st["new"], st["errors"]), (2, 1, 1, 1))
        self.assertFalse(app.web_visits_data({})["enabled"])

    def test_not_loopback_records_nothing(self):
        with patch.object(app.PublicHandler, "setup", lambda h: (app.BaseHTTPRequestHandler.setup(h), setattr(h, "loopback", False))):
            for on in (False, True):
                self.settings.set({"enabled": on})
                code, h, _ = self.req("GET", "/")
                self.assertEqual(code, 404)
                self.assertNotIn("Set-Cookie", h)
        self.assertEqual(self.db.rows()[1], 0)

    def test_records_visits(self):
        self.settings.set({"enabled": True})
        code, h, body = self.req("GET", "/?lang=es", headers={"User-Agent": TOR, "Accept-Language": "en-US,en;q=0.5"})
        self.assertEqual(code, 200)
        vid = re.match(r"v=([0-9a-f]{32});", h["Set-Cookie"]).group(1)
        # Con la cookie ya no se pone otra y es el mismo visitante.
        code, h2, _ = self.req("GET", "/?lang=de", headers={"User-Agent": TOR, "Cookie": f"v={vid}"})
        self.assertNotIn("Set-Cookie", h2)
        self.req("GET", "/nada", headers={"Cookie": f"v={vid}"})
        cid = re.search(rb'name=c value="([^"]+)"', body).group(1).decode()
        form = f"message=Hola+maker+que+tal&contact=x&c={cid}&answer=40417".encode()
        code, _, _ = self.req("POST", "/contact?lang=es", form, {"Cookie": f"v={vid}"})
        self.assertEqual(code, 303)
        rows, total = self.db.rows()
        self.assertEqual(total, 4)
        post, nf, de, es = rows
        self.assertEqual((es["visitor"], es["new"], es["lang"], es["browser"], es["accept_language"]),
                         (vid, 1, "es", "Tor Browser (Firefox 128)", "en-US,en;q=0.5"))
        self.assertEqual((de["visitor"], de["new"], de["lang"]), (vid, 0, "de"))
        self.assertEqual((nf["status"], nf["note"]), (404, "not_found"))
        self.assertEqual((post["method"], post["status"], post["note"]), ("POST", 303, "contact_sent"))
        st = self.db.stats(0)
        self.assertEqual((st["views"], st["uniques"], st["new"], st["messages"]), (2, 1, 1, 1))

    def test_library_errors_are_recorded(self):
        import socket
        self.settings.set({"enabled": True})
        self.assertEqual(self.req("OPTIONS", "/")[0], 501)
        with socket.create_connection(("127.0.0.1", self.httpd.server_address[1]), timeout=5) as sock:
            sock.sendall(b"BASURA\r\n\r\n")
            got = b""
            while chunk := sock.recv(4096):   # hasta que el servidor cierra: para entonces ya lo ha apuntado
                got += chunk
            self.assertIn(b" 400 ", got)
        rows, total = self.db.rows()
        self.assertEqual(sorted(r["status"] for r in rows), [400, 501])
        self.assertEqual(self.db.stats(0)["errors"], 2)

    def test_api(self):
        self.settings.set({"enabled": True})
        for _ in range(3):
            self.req("GET", "/")
        d = app.web_visits_data({"period": ["999"], "per": ["7"], "page": ["x"], "visitor": ["<script>"]})
        self.assertEqual((d["enabled"], d["period"], d["per"], d["page"], d["visitor"]), (True, 7 * 86400, 50, 0, None))
        self.assertEqual((d["total"], d["stats"]["uniques"]), (3, 3))
        vid = d["rows"][0]["visitor"]
        d = app.web_visits_data({"period": ["0"], "visitor": [vid]})
        self.assertEqual(d["total"], 1)
        self.assertEqual(app.web_visits_data({"solo": ["estado"]}), {"enabled": True})


if __name__ == "__main__":
    unittest.main()
