"""CoinGecko como fuente de precio del ASB: el panel contesta en 127.0.0.1 como la API de Exolix."""
import http.client
import json
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import datos as DB  # noqa: E402
import precios as PR  # noqa: E402

# Lo que manda el ASB 5.1 (swap-feed/src/exolix.rs, RateRequest::btc_to_xmr serializado como query).
ASB_QUERY = PR.FEED_PATH + "?coinFrom=BTC&networkFrom=BTC&coinTo=XMR&networkTo=XMR&withdrawalAmount=1&rateType=fixed"


def markets(btc=50000.0, xmr=330.0, updated="2027-01-15T08:00:00.000Z"):
    return [{"id": "bitcoin", "current_price": btc, "last_updated": updated},
            {"id": "monero", "current_price": xmr, "last_updated": updated}]


class FeedTest(unittest.TestCase):
    def setUp(self):
        self.store = DB.Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "d.sqlite")
        self.addCleanup(self.store.close)
        self.reply = markets()
        self.p = PR.Prices(self.store, proxy=lambda: None, fetch=lambda path, proxy=None: self.reply)
        self.now = 1_800_000_000  # = 2027-01-15T08:00:00Z

    def test_restart_keeps_last_price(self):
        self.p.fetch_markets(self.now)
        again = PR.Prices(self.store, proxy=lambda: None, fetch=lambda path, proxy=None: self.reply)
        self.assertEqual(again.feed_ask(self.now + 10)[0], "0.00660000")
        self.assertRaises(PR.FeedStale, again.feed_ask, self.now + PR.FEED_MAX_AGE + 1)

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

    def test_no_price_when_old_by_coingecko_time(self):
        self.assertRaises(PR.FeedStale, self.p.feed_ask, self.now)            # aún nada
        self.reply = markets(updated="2027-01-15T07:50:00.000Z")              # CoinGecko lo tenía de hace 10 min
        self.p.fetch_markets(self.now)
        with self.assertRaises(PR.FeedStale) as c:
            self.p.feed_ask(self.now)
        self.assertIn("10 min", str(c.exception))
        self.reply = markets()
        self.p.fetch_markets(self.now)
        self.p.feed_ask(self.now + PR.FEED_MAX_AGE)
        self.assertRaises(PR.FeedStale, self.p.feed_ask, self.now + PR.FEED_MAX_AGE + 1)

    def test_needs_both_coins_from_the_same_answer(self):
        self.reply = [markets()[0]]   # solo BTC
        self.p.fetch_markets(self.now)
        self.assertRaises(PR.FeedStale, self.p.feed_ask, self.now)

    def test_future_timestamp_does_not_extend_life(self):
        self.reply = markets(updated="2027-01-15T09:00:00.000Z")   # reloj de CoinGecko adelantado
        self.p.fetch_markets(self.now)
        self.assertRaises(PR.FeedStale, self.p.feed_ask, self.now + PR.FEED_MAX_AGE + 1)

    def test_markets_more_often_while_asb_reads(self):
        self.assertEqual(self.p.markets_every(self.now), PR.MARKETS_EVERY)
        self.p.feed_read_at = self.now - 10
        self.assertEqual(self.p.markets_every(self.now), PR.FEED_EVERY)
        self.assertLess(PR.FEED_EVERY + 60, PR.FEED_MAX_AGE)   # con margen para el retraso de CoinGecko
        self.assertEqual(self.p.markets_every(self.now + PR.FEED_ACTIVE), PR.MARKETS_EVERY)

    def test_http_server_answers_like_exolix(self):
        httpd = PR.serve_feed(self.p, 0)
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)
        port = httpd.server_address[1]

        def get(path):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("GET", path, headers={"api-key": PR.FEED_KEY, "Accept": "application/json"})
            r = c.getresponse()
            body = r.read().decode()
            c.close()
            return r.status, body

        st, body = get(ASB_QUERY)
        self.assertEqual(st, 503)                       # sin precio: error, el ASB no lo cuenta
        self.assertGreater(self.p.feed_read_at, 0)
        self.reply = markets(updated=time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()))
        self.p.fetch_markets(time.time())
        st, body = get(ASB_QUERY)
        self.assertEqual(st, 200)
        self.assertRegex(body, r'"fromAmount":0\.\d{8}[,}]')   # número sin exponente, como lo lee rust_decimal
        self.assertEqual(json.loads(body)["fromAmount"], 0.0066)
        self.assertEqual(get(ASB_QUERY.replace("coinTo=XMR", "coinTo=ETH"))[0], 400)
        self.assertEqual(get(ASB_QUERY.replace("withdrawalAmount=1", "withdrawalAmount=2"))[0], 400)
        self.assertEqual(get("/otra")[0], 404)
        self.assertTrue(self.p.feed_status()["reading"])

    def test_port_in_use_is_reported(self):
        a = PR.serve_feed(self.p, 0)
        self.addCleanup(a.shutdown)
        self.addCleanup(a.server_close)
        p2 = PR.Prices(self.store, proxy=lambda: None, fetch=lambda *a, **k: [])
        self.assertIsNone(PR.serve_feed(p2, a.server_address[1]))
        self.assertIn("no se pudo abrir", p2.feed_status()["error"])

    def test_loopback_check(self):
        self.assertTrue(PR._loopback("127.0.0.1"))
        self.assertTrue(PR._loopback("::1"))
        self.assertFalse(PR._loopback("192.168.1.10"))


class PanelConfigTest(unittest.TestCase):
    """El botón de Configuración guarda las dos claves con save_config, y se reconoce si está activado."""
    CONFIG = """[data]
dir = "/home/atomic/asb/data"

[bitcoin]
network = "Mainnet"

[monero]
network = "Mainnet"

[maker]
min_buy_btc = 0.001
max_buy_btc = 0.05
"""
    # `asb config` saca también las opcionales sin valor (null), como la clave de Exolix.
    EFF = {"maker": {"price_ticker_rest_url_exolix": "https://exolix.com/api/v2/rate", "price_ticker_source_exolix_api_key": None,
                     "price_ticker_rest_poll_interval_exolix_secs": 10, "price_ticker_validity_duration_secs": 600}}

    def setUp(self):
        from unittest.mock import patch
        import panel as app
        self.app = app
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = self.root / "config.toml"
        self.cfg.write_text(self.CONFIG)
        self.enterContext(patch.object(app, "CONFIG_FILE", self.cfg))
        self.enterContext(patch.object(app, "HERE", self.root))
        self.enterContext(patch.object(app, "asb_validate"))
        self.enterContext(patch.object(app, "effective_config", return_value=self.EFF))

    def state(self):
        import tomllib
        return self.app.coingecko_feed_config(self.EFF, tomllib.loads(self.cfg.read_text()))

    def test_enable_and_disable(self):
        app = self.app
        st = self.state()
        self.assertTrue(st["known"] and st["available"])
        self.assertFalse(st["on"] or st["other_exolix"])
        app.save_config({st["url_key"]: st["url"], st["api_key"]: st["key"]})
        text = self.cfg.read_text()
        self.assertIn(f'price_ticker_rest_url_exolix = "{app.FEED_URL}"', text)
        self.assertIn('price_ticker_source_exolix_api_key = "coingecko-panel"', text)
        self.assertTrue(self.state()["on"])
        app.save_config({st["url_key"]: None, st["api_key"]: None})
        self.assertNotIn("exolix", self.cfg.read_text())
        self.assertFalse(self.state()["on"])

    def test_own_exolix_key_is_not_taken_over(self):
        self.cfg.write_text(self.CONFIG + 'price_ticker_source_exolix_api_key = "mi-clave"\n')
        st = self.state()
        self.assertFalse(st["on"])
        self.assertTrue(st["other_exolix"])


if __name__ == "__main__":
    unittest.main()
