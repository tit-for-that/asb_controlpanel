"""Configuración: sin los proveedores de precio retirados, sin mempool.space y sin la URL de precio (ahora del panel)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402
import datos as DB  # noqa: E402
import precios as PR  # noqa: E402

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
NEW_EFF = {"bitcoin": {"target_block": 1}, "maker": {"min_buy_btc": 0.01, "max_buy_btc": 0.2, "ask_spread": "0.01",
                     "price_ticker_validity_duration_secs": 1800, "developer_tip": "0.001"}}
# El ASB de v1.0.20 todavía conoce la URL de precio (asb config la enseña con su valor por defecto).
URL_EFF = {**NEW_EFF, "maker": {**NEW_EFF["maker"], "time_interval_price": 900}}


class SpecsTest(unittest.TestCase):
    def test_only_validity_survives(self):
        for k in ("maker.price_ticker_ws_url_kraken", "maker.price_ticker_source_htx_enabled", "maker.price_ticker_rest_url_hyperliquid",
                  "maker.price_ticker_source_exolix_api_key", "maker.price_ticker_rest_poll_interval_exolix_secs", "maker.price_ticker_whatever"):
            self.assertTrue(app.OBSOLETE_KEY.match(k), k)
        self.assertFalse(app.OBSOLETE_KEY.match("maker.price_ticker_validity_duration_secs"))
        self.assertTrue(app.OBSOLETE_KEY.match("bitcoin.use_mempool_space_fee_estimation"))
        self.assertTrue(app.OBSOLETE_KEY.match("maker.get_price_url"))
        self.assertTrue(app.OBSOLETE_KEY.match("maker.time_interval_price"))
        self.assertFalse(app.OBSOLETE_KEY.match("maker.get_price_url_x"))
        self.assertFalse(app.OBSOLETE_KEY.match("bitcoin.use_mempool_space_fee_estimation_x"))
        import tomllib
        specs = app.edit_specs(URL_EFF, tomllib.loads(OLD.replace("developer_tip = 0.001", 'developer_tip = 0.001\nget_price_url = "https://x.example/p.json"')))
        self.assertEqual(sorted(k for k in specs if "price" in k), ["maker.price_ticker_validity_duration_secs"])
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
        self.store = DB.Store(d / "d.sqlite")
        self.addCleanup(self.store.close)
        self.prices = PR.Prices(self.store, proxy=lambda: None, price_file=d / "coingecko-price.json")
        self.enterContext(patch.object(app, "DATOS", self.store))
        self.enterContext(patch.object(app, "PRECIOS", self.prices))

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
        for eff in (old_eff, mempool_only, URL_EFF, None):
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


class PriceUrlMigrationTest(CleanTest.__mro__[0]):
    """maker.get_price_url / time_interval_price: pasan al panel una vez y se quitan cuando el ASB ya no los conoce."""

    def write(self, extra):
        self.cfg.write_text(OLD.replace("developer_tip = 0.001", "developer_tip = 0.001\n" + extra))

    def test_migrated_before_cleaning_and_only_once(self):
        self.write('get_price_url = "https://precio.example/p.json"\ntime_interval_price = 120')
        with patch.object(app, "effective_config", lambda: URL_EFF):   # ASB viejo: se adopta pero no se quita
            self.assertIsNone(app.clean_retired_keys())
        self.assertEqual(self.prices.url_conf()["url"], "https://precio.example/p.json")
        self.assertEqual(self.prices.url_conf()["every"], 120)
        self.assertIn("get_price_url", self.cfg.read_text())
        self.prices.set_url_conf("", 900)   # el usuario vuelve a CoinGecko en el panel
        with patch.object(app, "effective_config", lambda: URL_EFF):
            app.clean_retired_keys()
        self.assertEqual(self.prices.url_conf()["url"], "")   # el valor viejo de config.toml no la pisa
        with patch.object(app, "effective_config", lambda: NEW_EFF):  # ASB nuevo: fuera de config.toml
            gone = app.clean_retired_keys()
        self.assertIn("maker.get_price_url", gone)
        self.assertIn("maker.time_interval_price", gone)
        self.assertNotIn("get_price_url", self.cfg.read_text())
        self.assertIn("price_ticker_validity_duration_secs = 1800", self.cfg.read_text())

    def test_interval_alone_and_bad_url(self):
        self.write("time_interval_price = 60")
        app.migrate_price_url()
        self.assertEqual((self.prices.url_conf()["url"], self.prices.url_conf()["every"]), ("", 60))
        self.write('get_price_url = "ftp://x"\ntime_interval_price = 60')
        self.assertIsNone(app.migrate_price_url())
        self.assertEqual(self.prices.url_conf()["url"], "")

    def test_action_validates_and_logs(self):
        r = app.price_url_action({"url": "https://u:secreto@precio.example/p.json?k=1", "every": 300})
        self.assertEqual(r["price_url"]["every"], 300)
        log = (app.HERE / "backups" / "cambios.log").read_text()
        self.assertIn("https://precio.example", log)
        self.assertNotIn("secreto", log)
        for bad in ({"url": "file:///etc/passwd"}, {"url": "https://x.example", "every": 5},
                    {"url": "https://x.example", "every": 90000}, {"url": "http://", "every": 60},
                    {"url": "https://x.example/a b", "every": 60}):
            with self.subTest(bad=bad), self.assertRaises(app.EditError):
                app.price_url_action(bad)


    def test_price_settings_live_in_precios(self):
        """Estado → Precios trae la URL propia y la antigüedad máxima (editable si el ASB la conoce)."""
        self.prices.set_url_conf("https://precio.example/p.json", 120)
        with patch.object(app, "effective_config", lambda: NEW_EFF):
            d = app.precio_fuentes_data()
        self.assertEqual(d["price_url"]["url"], "https://precio.example/p.json")
        self.assertEqual((d["price_url"]["every"], d["price_url"]["min"], d["price_url"]["max"]), (120, 10, 86400))
        self.assertEqual(d["validity_edit"]["in_file"], 1800)
        self.assertTrue(d["validity_edit"]["editable"])
        self.assertEqual((d["validity_edit"]["min"], d["validity_edit"]["max"]), (10, 86400))
        url_row = next(r for r in d["sources"] if r["id"] == "url")
        self.assertEqual(url_row["note"], "https://precio.example")
        self.assertNotIn("Configuración", json.dumps(d, ensure_ascii=False))
        # la respuesta de guardar la URL es la misma página, ya actualizada
        with patch.object(app, "effective_config", lambda: NEW_EFF):
            r = app.price_url_action({"url": "", "every": 900})
        self.assertIn("CoinGecko", r["message"])
        self.assertEqual(next(x for x in r["sources"] if x["id"] == "url")["note"], "sin URL")
        self.assertFalse(next(x for x in r["sources"] if x["id"] == "url")["available"])
        # sin `asb config` ni la clave en el archivo no se puede editar ahí (la página lleva al editor)
        self.cfg.write_text(OLD.replace("price_ticker_validity_duration_secs = 1800\n", ""))
        with patch.object(app, "effective_config", lambda: None):
            v = app.precio_fuentes_data()["validity_edit"]
        self.assertEqual((v["editable"], v["in_file"]), (False, None))

    def test_validity_saves_with_the_config_rules(self):
        with patch.object(app, "effective_config", lambda: NEW_EFF):
            app.save_config({"maker.price_ticker_validity_duration_secs": 600})
            self.assertIn("price_ticker_validity_duration_secs = 600", self.cfg.read_text())
            for bad in (5, 90000, "x"):
                with self.subTest(bad=bad), self.assertRaises(app.EditError):
                    app.save_config({"maker.price_ticker_validity_duration_secs": bad})

    def test_configuracion_has_no_price_card(self):
        root = Path(app.__file__).parent
        cfg = (root / "config.html").read_text()
        for gone in ("Precio del atomic_xmr", "/api/precio-url", 'id="purl"', "cgFeedCard"):
            self.assertNotIn(gone, cfg)
        pre = (root / "precios.html").read_text()
        for here in ("/api/precio-url", 'id="purl"', "data-iv=", "maker.price_ticker_validity_duration_secs", "maker.ask_spread",
                     "maker.min_buy_btc", "maker.max_buy_btc", "/api/restart",
                     '"/api/config"', "askRpcPassword"):
            self.assertIn(here, pre)
        self.assertNotIn("Configuración → Precio", pre)
        self.assertNotIn("Configuración → Precio", (root.parent / "docs" / "guia-panel.md").read_text())
        self.assertNotIn("Configuración → Precio", (root.parent / "README.md").read_text())


class MarketTest(unittest.TestCase):
    def test_price_loop_has_no_kraken(self):
        src = (Path(app.__file__)).read_text()
        self.assertNotIn("kraken.com", src)


if __name__ == "__main__":
    unittest.main()
