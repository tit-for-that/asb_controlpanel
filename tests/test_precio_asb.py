import json
import sys
import tempfile
import unittest
import unittest.mock
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import datos as DB  # noqa: E402
import precios as PR  # noqa: E402

def markets(btc=50000.0, xmr=330.0, updated="2027-01-15T08:00:00.000Z"):
    return [{"id": "bitcoin", "current_price": btc, "last_updated": updated},
            {"id": "monero", "current_price": xmr, "last_updated": updated}]


class FeedTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = DB.Store(self.root / "d.sqlite")
        self.addCleanup(self.store.close)
        self.reply = markets()
        self.file = self.root / "coingecko-price.json"
        self.p = PR.Prices(self.store, proxy=lambda: None, fetch=lambda path, proxy=None: self.reply, price_file=self.file)
        self.now = 1_800_000_000  # = 2027-01-15T08:00:00Z

    def test_restart_keeps_last_price(self):
        self.p.fetch_markets(self.now)
        again = PR.Prices(self.store, proxy=lambda: None, fetch=lambda path, proxy=None: self.reply)
        self.assertEqual(again.feed_ask(self.now + 10)[0], "0.00660000")

    def test_no_price_says_why(self):
        self.p.st["error"] = "CoinGecko pide esperar"
        with self.assertRaises(PR.FeedStale) as cm:
            self.p.feed_ask(self.now)
        self.assertIn("CoinGecko pide esperar", str(cm.exception))

    def test_ask_is_xmr_over_btc_in_sats(self):
        self.p.fetch_markets(self.now)
        ask, age = self.p.feed_ask(self.now + 10)
        self.assertEqual(ask, "0.00660000")
        self.assertEqual(age, 10)
        self.reply = markets(btc=84123.45, xmr=387.21)
        self.p.fetch_markets(self.now)
        ask, _ = self.p.feed_ask(self.now)
        self.assertEqual(Decimal(ask), (Decimal("387.21") / Decimal("84123.45")).quantize(Decimal("0.00000001")))
        self.assertEqual(len(ask.split(".")[1]), 8)   # el ASB no acepta más de 8 decimales

    def test_old_price_is_still_given(self):
        # ismael (2026-12-03): al ASB siempre el último precio, aunque sea viejo, para que esta fuente no falle.
        self.assertRaises(PR.FeedStale, self.p.feed_ask, self.now)            # aún nada: lo único que da error
        self.reply = markets(updated="2027-01-15T07:00:00.000Z")              # CoinGecko lo tenía de hace 1 h
        self.p.fetch_markets(self.now)
        ask, age = self.p.feed_ask(self.now + 86400)
        self.assertEqual(ask, "0.00660000")
        self.assertEqual(age, 3600 + 86400)

    def test_coingecko_every_20_min(self):
        self.assertEqual(self.p.markets_every(self.now), 1200)
        self.assertEqual(self.p.markets_every(self.now), 1200)

    def test_needs_both_coins_from_the_same_answer(self):
        self.reply = [markets()[0]]   # solo BTC
        self.p.fetch_markets(self.now)
        self.assertRaises(PR.FeedStale, self.p.feed_ask, self.now)

    def test_private_file_preserves_observation_time(self):
        self.p.fetch_markets(self.now)
        self.assertEqual(json.loads(self.file.read_text()), {"sats_per_xmr": 660000, "observed_at": self.now,
                                                             "source": "coingecko"})
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        for response in ([markets()[0]], markets(updated=""), markets(updated="2099-01-01T00:00:00Z")):
            self.reply = response
            self.p.fetch_markets(self.now + 30)
            self.assertEqual(json.loads(self.file.read_text())["observed_at"], self.now)

class PriceUrlTest(unittest.TestCase):
    """URL de precio propia: la consulta el panel y escribe el archivo del ASB en lugar de CoinGecko."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = DB.Store(self.root / "d.sqlite")
        self.addCleanup(self.store.close)
        self.file = self.root / "coingecko-price.json"
        self.calls, self.answer = [], {"sats_per_xmr": 650000, "observed_at": 1_800_000_000}
        self.p = PR.Prices(self.store, proxy=lambda: ("127.0.0.1", 9050), fetch=lambda path, proxy=None: markets(),
                           price_file=self.file, fetch_url=self.fetch_url)
        self.tor = True
        self.enterContext(unittest.mock.patch.object(PR, "tor_up", lambda proxy: self.tor))
        self.now = 1_800_000_000

    def fetch_url(self, url, proxy):
        self.calls.append((url, proxy))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def test_defaults_and_no_url_means_coingecko(self):
        self.assertEqual(self.p.url_conf(), {"url": "", "every": 900, "migrated": False})
        self.assertIsNone(self.p.url_round(self.now))
        self.p.fetch_markets(self.now)
        self.assertEqual(json.loads(self.file.read_text())["source"], "coingecko")

    def test_url_replaces_coingecko_in_the_file_and_in_the_ask(self):
        self.p.set_url_conf("https://precio.example:8443/p.json?token=x", 120)
        self.assertEqual(self.p.url_round(self.now), 120)
        self.assertEqual(self.calls, [("https://precio.example:8443/p.json?token=x", ("127.0.0.1", 9050))])
        self.assertEqual(json.loads(self.file.read_text()),
                         {"sats_per_xmr": 650000, "observed_at": self.now, "source": "https://precio.example:8443"})
        self.assertEqual(self.p.feed_ask(self.now + 5), ("0.00650000", 5))
        self.p.fetch_markets(self.now + 10)   # CoinGecko sigue para la página, pero no pisa el archivo
        self.assertEqual(json.loads(self.file.read_text())["sats_per_xmr"], 650000)
        self.assertEqual(self.p.url_round(self.now + 60), 60)   # aún no toca
        self.assertEqual(len(self.calls), 1)
        st = self.p.feed_status(self.now + 5)
        self.assertEqual((st["source"], st["every"], st["url_error"]), ("https://precio.example:8443", 120, None))
        self.assertNotIn("token", json.dumps(st))

    def test_retry_after_30_s_and_keep_last_price(self):
        self.p.set_url_conf("https://precio.example/p.json", 900)
        self.p.url_round(self.now)
        self.answer = PR.FetchError("La URL de precio respondió 502")
        self.assertEqual(self.p.url_round(self.now + 900), 30)
        self.assertIn("502", self.p.feed_status(self.now + 900)["url_error"])
        self.assertEqual(json.loads(self.file.read_text())["sats_per_xmr"], 650000)
        self.answer = {"sats_per_xmr": 640000, "observed_at": self.now + 930}
        self.assertEqual(self.p.url_round(self.now + 930), 900)
        self.assertEqual(json.loads(self.file.read_text())["sats_per_xmr"], 640000)

    def test_lan_goes_direct_and_onion_needs_tor(self):
        self.p.set_url_conf("http://192.168.1.20:8080/p.json", 60)
        self.p.url_round(self.now)
        self.assertEqual(self.calls[-1][1], None)
        self.tor = False
        self.p.set_url_conf("http://abcdefghijklmnopqrstuvwxyz234567abcdefghijklmnopqrstuv.onion/p.json", 60)
        self.p.url_round(self.now)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("Tor", self.p.url_st["error"])
        self.p.set_url_conf("https://precio.example/p.json", 60)   # sin Tor: directa, como CoinGecko
        self.p.url_round(self.now)
        self.assertEqual(self.calls[-1], ("https://precio.example/p.json", None))

    def test_back_to_coingecko_rewrites_the_file(self):
        self.p.fetch_markets(self.now)
        self.p.set_url_conf("https://precio.example/p.json", 60)
        self.p.url_round(self.now)
        self.p.set_url_conf("", 60)
        self.assertEqual(json.loads(self.file.read_text())["source"], "coingecko")
        self.assertEqual(self.p.feed_ask(self.now)[0], "0.00660000")

    def test_no_sample_yet(self):
        self.p.set_url_conf("https://precio.example/p.json", 60)
        with self.assertRaises(PR.FeedStale):
            self.p.feed_ask(self.now)


class GetPriceUrlTest(unittest.TestCase):
    """get_price_url contra un servidor HTTP local de verdad: formato, tamaño y sin redirecciones."""

    def serve(self, status, body, headers=()):
        import http.server
        import threading
        seen = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen["path"], seen["auth"] = self.path, self.headers.get("Authorization")
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://u:p%40ss@127.0.0.1:{srv.server_address[1]}/precio.json?x=1", seen

    def test_ok(self):
        url, seen = self.serve(200, b'{"sats_per_xmr": 650000, "observed_at": 1800000000, "extra": 1}')
        self.assertEqual(PR.get_price_url(url), {"sats_per_xmr": 650000, "observed_at": 1800000000})
        self.assertEqual(seen["path"], "/precio.json?x=1")
        import base64
        self.assertEqual(seen["auth"], "Basic " + base64.b64encode(b"u:p@ss").decode())

    def test_rejects(self):
        for status, body, headers in ((302, b"", (("Location", "http://evil/"),)), (200, b"x" * 5000, ()),
                                      (200, b'{"sats_per_xmr": "650000", "observed_at": 1}', ()),
                                      (200, b'{"sats_per_xmr": 0, "observed_at": 1}', ()), (200, b"[]", ())):
            url, _ = self.serve(status, body, headers)
            with self.subTest(status=status, body=body[:30]), self.assertRaises(PR.FetchError):
                PR.get_price_url(url)


if __name__ == "__main__":
    unittest.main()
