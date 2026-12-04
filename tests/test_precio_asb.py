import json
import sys
import tempfile
import unittest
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
        self.assertEqual(json.loads(self.file.read_text()), {"sats_per_xmr": 660000, "observed_at": self.now})
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        for response in ([markets()[0]], markets(updated=""), markets(updated="2099-01-01T00:00:00Z")):
            self.reply = response
            self.p.fetch_markets(self.now + 30)
            self.assertEqual(json.loads(self.file.read_text())["observed_at"], self.now)
