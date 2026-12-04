"""Configuración: sin los proveedores de precio retirados ni mempool.space, y con maker.time_interval_price."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402

OLD = """# mi config
[bitcoin]
target_block = 1
use_mempool_space_fee_estimation = true

[maker]
min_buy_btc = 0.01
max_buy_btc = 0.2
ask_spread = 0.01  # 1 %
price_ticker_ws_url_kraken = "wss://ws.kraken.com/"
price_ticker_ws_url_bitfinex = "wss://api-pub.bitfinex.com/ws/2"
price_ticker_rest_url_exolix = "https://exolix.com/api/v2/rate"
price_ticker_source_kraken_enabled = true
price_ticker_rest_poll_interval_exolix_secs = 10
price_ticker_validity_duration_secs = 1800
developer_tip = 0.001
price_ticker_source_kucoin_enabled = false

[maker.refund_policy]
anti_spam_deposit_ratio = 0.0001
"""
NEW_EFF = {"bitcoin": {"target_block": 1}, "maker": {"min_buy_btc": 0.01, "max_buy_btc": 0.2, "ask_spread": "0.01", "get_price_url": None,
                     "time_interval_price": 900, "price_ticker_validity_duration_secs": 1800, "developer_tip": "0.001"}}


class SpecsTest(unittest.TestCase):
    def test_only_validity_survives(self):
        for k in ("maker.price_ticker_ws_url_kraken", "maker.price_ticker_source_htx_enabled", "maker.price_ticker_rest_url_hyperliquid",
                  "maker.price_ticker_source_exolix_api_key", "maker.price_ticker_rest_poll_interval_exolix_secs", "maker.price_ticker_whatever"):
            self.assertTrue(app.OBSOLETE_KEY.match(k), k)
        self.assertFalse(app.OBSOLETE_KEY.match("maker.price_ticker_validity_duration_secs"))
        self.assertTrue(app.OBSOLETE_KEY.match("bitcoin.use_mempool_space_fee_estimation"))
        self.assertFalse(app.OBSOLETE_KEY.match("bitcoin.use_mempool_space_fee_estimation_x"))
        import tomllib
        specs = app.edit_specs(NEW_EFF, tomllib.loads(OLD))
        self.assertEqual(sorted(k for k in specs if "price" in k),
                         ["maker.get_price_url", "maker.price_ticker_validity_duration_secs", "maker.time_interval_price"])
        self.assertEqual(specs["maker.time_interval_price"], ("int", 10, 86400))
        self.assertNotIn("bitcoin.use_mempool_space_fee_estimation", specs)
        self.assertNotIn("bitcoin.use_mempool_space_fee_estimation",
                         app.edit_specs({**NEW_EFF, "bitcoin": {"target_block": 1, "use_mempool_space_fee_estimation": True}},
                                        tomllib.loads(OLD)))


class CleanTest(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = d / "config.toml"
        self.cfg.write_text(OLD)
        os.chmod(self.cfg, 0o640)
        os.utime(self.cfg, (1_700_000_000, 1_700_000_000))
        self.enterContext(patch.object(app, "CONFIG_FILE", self.cfg))
        self.enterContext(patch.object(app, "HERE", d))
        self.validated = []
        self.enterContext(patch.object(app, "asb_validate", self.validated.append))

    def test_removes_with_new_asb(self):
        with patch.object(app, "effective_config", lambda: NEW_EFF):
            gone = app.clean_retired_keys()
        self.assertEqual(len(gone), 7)
        self.assertIn("bitcoin.use_mempool_space_fee_estimation", gone)
        text = self.cfg.read_text()
        self.assertNotIn("mempool", text)
        self.assertNotIn("kraken", text)
        self.assertNotIn("exolix", text)
        self.assertNotIn("kucoin", text)
        for keep in ("# mi config", "ask_spread = 0.01  # 1 %", "price_ticker_validity_duration_secs = 1800",
                     "developer_tip = 0.001", "[maker.refund_policy]", "anti_spam_deposit_ratio = 0.0001"):
            self.assertIn(keep, text)
        self.assertEqual(self.validated, [text])
        st = self.cfg.stat()
        self.assertEqual((int(st.st_mtime), st.st_mode & 0o777), (1_700_000_000, 0o640))  # el ASB no necesita reinicio
        backups = list((app.HERE / "backups").glob("config-*.toml"))
        self.assertEqual([b.read_text() for b in backups], [OLD])
        log = json.loads((app.HERE / "backups" / "cambios.log").read_text())
        self.assertIn("maker.price_ticker_ws_url_kraken", log["cambios"])
        self.assertEqual(log["cambios"]["bitcoin.use_mempool_space_fee_estimation"], {"antes": "(opción retirada)", "ahora": "(quitada)"})
        with patch.object(app, "effective_config", lambda: NEW_EFF):
            self.assertEqual(app.clean_retired_keys(), [])   # ya no queda nada

    def test_keeps_them_for_an_old_asb(self):
        import tomllib
        old_eff = tomllib.loads(OLD)
        mempool_only = {**NEW_EFF, "bitcoin": {"target_block": 1, "use_mempool_space_fee_estimation": True}}
        for eff in (old_eff, mempool_only, None):
            with patch.object(app, "effective_config", lambda: eff):
                self.assertIsNone(app.clean_retired_keys())
        self.assertEqual(self.cfg.read_text(), OLD)
        self.assertEqual(self.validated, [])

    def test_asb_rejects(self):
        def no(_text):
            raise app.EditError("no")
        with patch.object(app, "effective_config", lambda: NEW_EFF), patch.object(app, "asb_validate", no):
            self.assertIsNone(app.clean_retired_keys())
        self.assertEqual(self.cfg.read_text(), OLD)


    def test_hand_edit_during_validation_wins(self):
        def edit(_text):
            self.cfg.write_text(OLD.replace("min_buy_btc = 0.01", "min_buy_btc = 0.05"))
        with patch.object(app, "effective_config", lambda: NEW_EFF), patch.object(app, "asb_validate", edit):
            self.assertIsNone(app.clean_retired_keys())
        self.assertIn("min_buy_btc = 0.05", self.cfg.read_text())
        self.assertFalse((app.HERE / "backups" / "cambios.log").exists())


class MarketTest(unittest.TestCase):
    def test_price_loop_has_no_kraken(self):
        src = (Path(app.__file__)).read_text()
        self.assertNotIn("kraken.com", src)


if __name__ == "__main__":
    unittest.main()
