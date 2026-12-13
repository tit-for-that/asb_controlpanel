"""Estado → Precios: pestaña Configuración (intervalos por fuente, comisión, cantidades por swap) y precio ofrecido."""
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

NOW = 1_800_000_000
CFG = """[bitcoin]
target_block = 1

[maker]
min_buy_btc = 0.001
max_buy_btc = 0.01
ask_spread = 0.02
price_ticker_validity_duration_secs = 1800
"""
EFF = {"bitcoin": {"target_block": 1}, "maker": {"min_buy_btc": 0.001, "max_buy_btc": 0.01, "ask_spread": "0.02",
                                                 "price_ticker_validity_duration_secs": 1800}}


def markets(btc=50000.0, xmr=295.0, updated="2027-01-15T08:00:00.000Z"):
    return [{"id": "bitcoin", "current_price": btc, "last_updated": updated},
            {"id": "monero", "current_price": xmr, "last_updated": updated}]


class IntervalsTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = DB.Store(root / "d.sqlite")
        self.addCleanup(self.store.close)
        self.calls = []
        self.p = PR.Prices(self.store, proxy=lambda: None, fetch=lambda path, proxy=None: markets(),
                           price_file=root / "coingecko-price.json",
                           fetch_source=lambda name, proxy: self.calls.append(name) or 588400)

    def test_defaults_and_ranges(self):
        self.assertEqual(self.p.intervals(), {"url": 900, "coingecko": 1200, "kraken": 300, "wagyu": 300, "changenow": 300})
        self.assertEqual(PR.INTERVALS["coingecko"][0], 60)   # CoinGecko nunca más de una vez por minuto
        d = self.p.sources_data(NOW)["intervals"]
        self.assertEqual(d["coingecko"], {"every": 1200, "min": 60, "max": 86400, "default": 1200})
        self.assertEqual(d["kraken"]["min"], 30)

    def test_set_persists_and_is_used(self):
        self.assertEqual(self.p.sources_round(NOW), 300)
        self.p.set_intervals({"kraken": 60, "wagyu": 600, "changenow": 120, "coingecko": 300, "url": 45})
        self.assertEqual(self.p.intervals(), {"url": 45, "coingecko": 300, "kraken": 60, "wagyu": 600, "changenow": 120})
        self.assertEqual(self.p.url_conf()["every"], 45)
        self.assertEqual(self.p.markets_every(), 300)
        self.assertEqual(self.p.stale_after("coingecko"), 1800)
        self.assertEqual(self.p.stale_after("wagyu"), 1800)
        # la próxima petición se adelanta con el intervalo nuevo
        self.assertEqual(self.p.src_st["kraken"]["next"], NOW + 60)
        self.assertEqual(self.p.src_st["wagyu"]["next"], NOW + 300)   # alargar no la retrasa: ya estaba pedida
        self.calls.clear()
        self.assertEqual(self.p.sources_round(NOW + 60), 60)
        self.assertEqual(self.calls, ["kraken"])
        rows = {r["id"]: r for r in self.p.sources_data(NOW + 60)["sources"]}
        self.assertEqual((rows["kraken"]["every"], rows["coingecko"]["every"], rows["url"]["every"]), (60, 300, 45))
        again = PR.Prices(self.store, proxy=lambda: None)   # guardado en la base de datos del panel
        self.assertEqual(again.intervals()["kraken"], 60)
        self.p.fill_days, self.p.st["charts_at"] = 0, NOW   # solo los datos de mercado
        self.assertTrue(self.p.round(now=NOW))
        self.assertFalse(self.p.round(now=NOW + 200))
        self.assertTrue(self.p.round(now=NOW + 301))

    def test_validation(self):
        for bad in ({"coingecko": 59}, {"kraken": 29}, {"wagyu": 86401}, {"kraken": "x"}, {"kraken": 60.5},
                    {"kraken": True}, {"kraken": None}, {"nope": 60}, {"url": 5}, []):
            with self.subTest(bad=bad), self.assertRaises(PR.SourcesError):
                self.p.set_intervals(bad)
        self.assertEqual(self.p.intervals()["kraken"], 300)
        self.assertEqual(PR.check_intervals({"kraken": "60", "coingecko": 60.0}), {"kraken": 60, "coingecko": 60})


class PanelTest(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = d / "config.toml"
        self.cfg.write_text(CFG)
        os.chmod(self.cfg, 0o640)
        self.enterContext(patch.object(app, "CONFIG_FILE", self.cfg))
        self.enterContext(patch.object(app, "HERE", d))
        self.enterContext(patch.object(app, "asb_validate", lambda text: None))
        self.enterContext(patch.object(app, "effective_config", lambda: EFF))
        self.enterContext(patch.object(app, "config_pending_restart", lambda: self.pending))
        self.pending = False
        self.quote = None
        self.enterContext(patch.object(app, "live_quote", lambda: self.quote))
        self.store = DB.Store(d / "d.sqlite")
        self.addCleanup(self.store.close)
        self.prices = PR.Prices(self.store, proxy=lambda: None, fetch=lambda path, proxy=None: markets(),
                                price_file=d / "coingecko-price.json")
        self.enterContext(patch.object(app, "DATOS", self.store))
        self.enterContext(patch.object(app, "PRECIOS", self.prices))

    def log(self):
        return [json.loads(l) for l in (app.HERE / "backups" / "cambios.log").read_text().splitlines()]

    def test_ask_formula_like_the_asb(self):
        # swap-feed Rate::ask(): ask + (ask × spread) truncado a u64
        self.assertEqual(app.offer_sats(590000, app._dec("0.02")), 601800)
        self.assertEqual(app.offer_sats(590001, app._dec("0.015")), 598851)   # 8850.015 → 8850
        self.assertEqual(app.offer_sats(590000, app._dec("0")), 590000)
        self.assertEqual(app.offer_sats(590000, app._dec("1")), 1180000)

    def test_api_precios_cards_carry_ask_spread_and_offer(self):
        self.prices.fetch_markets(NOW)
        with patch("time.time", lambda: NOW + 60):
            c = app.precios_data({})["cards"]
        self.assertEqual(c["ask_spread"], "0.02")
        self.assertEqual((c["offer"]["source"], c["offer"]["sats"], c["offer"]["every"]), ("coingecko", 590000, 1200))
        self.cfg.write_text(CFG.replace("ask_spread = 0.02", "ask_spread = 7"))   # fuera de rango: sin comisión
        self.assertIsNone(app.precios_data({})["cards"]["ask_spread"])
        self.cfg.write_text(CFG.replace("ask_spread = 0.02\n", ""))              # sin la clave: la efectiva
        self.assertEqual(app.precios_data({})["cards"]["ask_spread"], "0.02")

    def test_offer_without_live_quote(self):
        self.prices.fetch_markets(NOW)
        with patch("time.time", lambda: NOW + 60):
            o = app.precio_fuentes_data()["offer"]
        self.assertEqual((o["market_sats"], o["market_btc"], o["label"]), (590000, "0.00590000", "CoinGecko"))
        self.assertEqual((o["spread"], o["spread_pct"]), ("0.02", 2.0))
        self.assertEqual((o["offer_sats"], o["offer_btc"]), (601800, "0.00601800"))
        self.assertEqual((o["min_btc"], o["max_btc"]), ("0.00100000", "0.01000000"))
        self.assertIsNone(o["live"])
        self.assertEqual(o["notes"], [])

    def test_no_price_yet(self):
        o = app.precio_fuentes_data()["offer"]
        self.assertIsNone(o["market_sats"])
        self.assertIsNone(o["offer_sats"])
        self.assertEqual(o["spread"], "0.02")

    def test_live_quote_and_notes(self):
        self.prices.fetch_markets(NOW)
        self.quote = {"price": 601800, "min_quantity": 100000, "max_quantity": 1000000}
        with patch("time.time", lambda: NOW + 60):
            o = app.precio_fuentes_data()["offer"]
        self.assertEqual(o["live"], {"price_sats": 601800, "price_btc": "0.00601800", "min_btc": "0.00100000",
                                     "max_btc": "0.01000000", "spread_pct": 2.0})
        self.assertEqual(o["notes"], [])
        # saldo corto y mínimo subido por comisiones
        self.quote = {"price": 601800, "min_quantity": 150000, "max_quantity": 400000}
        with patch("time.time", lambda: NOW + 60):
            notes = app.precio_fuentes_data()["offer"]["notes"]
        self.assertEqual(len(notes), 2)
        self.assertIn("máximo en vivo (0.00400000 BTC) es menor que el configurado (0.01000000 BTC)", notes[0])
        self.assertIn("saldo XMR libre", notes[0])
        self.assertIn("mínimo en vivo (0.00150000 BTC)", notes[1])
        # comisión cambiada sin reiniciar: la cotización en vivo es la de antes
        self.pending = True
        self.quote = {"price": 595900, "min_quantity": 100000, "max_quantity": 1000000}
        with patch("time.time", lambda: NOW + 60):
            o = app.precio_fuentes_data()["offer"]
        self.assertEqual(o["live"]["spread_pct"], 1.0)
        self.assertIn("595.900", o["notes"][0])
        self.assertIn("601.800", o["notes"][0])
        self.assertIn("reiniciarlo", o["notes"][0])
        self.pending = False
        with patch("time.time", lambda: NOW + 60):
            self.assertIn("precio anterior", app.precio_fuentes_data()["offer"]["notes"][0])
        self.quote = {"price": 601800, "min_quantity": 0, "max_quantity": 0}
        with patch("time.time", lambda: NOW + 60):
            self.assertIn("Ahora no cotiza", app.precio_fuentes_data()["offer"]["notes"][0])
        self.quote = {"error": "Contraseña RPC rechazada (401)"}
        with patch("time.time", lambda: NOW + 60):
            o = app.precio_fuentes_data()["offer"]
        self.assertEqual(o["live"], {"error": "Contraseña RPC rechazada (401)"})
        self.assertEqual(o["offer_sats"], 601800)

    def test_live_quote_reads_the_rpc(self):
        pw = app.HERE / "rpc-password"
        pw.write_text("x\n")
        with patch.object(app, "PASSWORD_FILE", pw), \
                patch.object(app, "rpc_call", lambda m, p: {"result": {"price": 601800, "min_quantity": 1, "max_quantity": 2}}):
            self.assertEqual(PanelTest.real_live_quote(), {"price": 601800, "min_quantity": 1, "max_quantity": 2})
        with patch.object(app, "PASSWORD_FILE", pw), patch.object(app, "rpc_call", lambda m, p: {"result": {"price": "1"}}):
            self.assertIn("error", PanelTest.real_live_quote())
        with patch.object(app, "PASSWORD_FILE", app.HERE / "no"):
            self.assertIsNone(PanelTest.real_live_quote())

    real_live_quote = staticmethod(app.live_quote)

    def test_asb_edit_data(self):
        d = app.precio_fuentes_data()
        e = d["asb_edit"]
        self.assertEqual(e["maker.ask_spread"], {"editable": True, "in_file": 0.02, "effective": "0.02", "min": 0, "max": 1})
        self.assertEqual((e["maker.min_buy_btc"]["in_file"], e["maker.max_buy_btc"]["in_file"]), (0.001, 0.01))
        self.assertEqual(e["maker.price_ticker_validity_duration_secs"]["in_file"], 1800)
        self.assertIn("pending_restart", d)

    def test_spread_and_amounts_save_with_the_config_rules(self):
        app.save_config({"maker.ask_spread": "0.025"})
        self.assertIn("ask_spread = 0.025\n", self.cfg.read_text())
        app.save_config({"maker.min_buy_btc": "0.002", "maker.max_buy_btc": "0.05"})
        text = self.cfg.read_text()
        self.assertIn("min_buy_btc = 0.002\n", text)
        self.assertIn("max_buy_btc = 0.05\n", text)
        self.assertTrue(list((app.HERE / "backups").glob("config-*.toml")))
        self.assertIn("maker.ask_spread", json.dumps(self.log()))
        for bad in ({"maker.ask_spread": "1.5"}, {"maker.ask_spread": "-0.01"}, {"maker.ask_spread": "x"},
                    {"maker.min_buy_btc": "0.000000001"}, {"maker.max_buy_btc": "0.123456789"},
                    {"maker.min_buy_btc": "0"}, {"maker.min_buy_btc": "0.06"},
                    {"maker.min_buy_btc": "0.2", "maker.max_buy_btc": "0.1"}):
            with self.subTest(bad=bad), self.assertRaises(app.EditError):
                app.save_config(bad)
        self.assertIn("min_buy_btc = 0.002\n", self.cfg.read_text())
        self.assertTrue(app.btc_8_decimals("0.00000001"))
        self.assertFalse(app.btc_8_decimals("0.000000015"))

    def test_sources_action_with_intervals(self):
        r = app.price_sources_action({"intervals": {"coingecko": 600, "kraken": 60}})
        self.assertEqual((r["intervals"]["coingecko"]["every"], r["intervals"]["kraken"]["every"]), (600, 60))
        entry = self.log()[-1]["precio_intervalos"]
        self.assertEqual(entry, {"antes": {"CoinGecko": 1200, "Kraken": 300}, "ahora": {"CoinGecko": 600, "Kraken": 60}})
        # todo o nada: un intervalo malo no deja guardar el orden
        order = ["coingecko", "url", "kraken", "wagyu", "changenow"]
        with self.assertRaises(app.EditError):
            app.price_sources_action({"order": order, "off": [], "intervals": {"coingecko": 10}})
        self.assertEqual(self.prices.sources_conf()["order"][0], "url")
        r = app.price_sources_action({"order": order, "off": ["wagyu"], "intervals": {"coingecko": 600}})
        self.assertEqual((r["order"][0], r["off"]), ("coingecko", ["wagyu"]))
        self.assertNotIn("precio_intervalos", self.log()[-1])   # sin cambios de intervalo, no se apuntan


if __name__ == "__main__":
    unittest.main()
