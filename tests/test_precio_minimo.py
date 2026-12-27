"""Precio mínimo de venta (maker.min_ask_price_btc_per_xmr): guardarlo, cómo se enseña y el aviso cuando actúa."""
import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import avisos as AV  # noqa: E402
import datos as DB  # noqa: E402
import panel as app  # noqa: E402
import precios as PR  # noqa: E402

NOW = 1_800_000_000
KEY = "maker.min_ask_price_btc_per_xmr"
CFG = """[maker]
min_buy_btc = 0.001
max_buy_btc = 0.01
ask_spread = 0.02

[maker.refund_policy]
anti_spam_deposit_ratio = 0.0001
"""


def markets(_path, proxy=None):   # 295 / 50000 = 590000 sats/XMR; con el 2 %, 601800
    return [{"id": c, "current_price": p, "last_updated": "2027-01-15T08:00:00.000Z"} for c, p in (("bitcoin", 50000.0), ("monero", 295.0))]


class Base(unittest.TestCase):
    knows = True   # el atomic_xmr instalado conoce la clave (v1.0.89 o posterior)

    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg, self.quote, self.pending = d / "config.toml", None, False
        self.cfg.write_text(CFG)
        self.store = DB.Store(d / "d.sqlite")
        self.addCleanup(self.store.close)
        self.prices = PR.Prices(self.store, proxy=lambda: None, fetch=markets, price_file=d / "coingecko-price.json")
        for name, value in {"CONFIG_FILE": self.cfg, "HERE": d, "asb_validate": lambda text: None, "effective_config": self.effective,
                            "config_pending_restart": lambda: self.pending, "live_quote": lambda: self.quote,
                            "DATOS": self.store, "PRECIOS": self.prices}.items():
            self.enterContext(patch.object(app, name, value))
        self.enterContext(patch("time.time", lambda: NOW + 60))
        self.prices.fetch_markets(NOW)

    def effective(self):
        eff = tomllib.loads(self.cfg.read_text())
        if self.knows:
            eff["maker"].setdefault("min_ask_price_btc_per_xmr", None)   # como `asb config`: null si no está
        return eff

    def live(self, sats):
        self.quote = {"price": sats, "min_quantity": 100000, "max_quantity": 1000000}


class Save(Base):
    def test_set_change_and_remove(self):
        self.assertEqual(app.precio_fuentes_data()["asb_edit"][KEY],
                         {"editable": True, "in_file": None, "effective": None, "min": 0.0001, "max": 0.99})
        app.save_config({KEY: "0.0061"})
        self.assertEqual(tomllib.loads(self.cfg.read_text())["maker"]["min_ask_price_btc_per_xmr"], 0.0061)
        app.save_config({KEY: "0,00589193"})
        self.assertEqual(app.precio_fuentes_data()["asb_edit"][KEY]["in_file"], 0.00589193)
        app.save_config({KEY: None})
        self.assertEqual(self.cfg.read_text(), CFG)

    def test_bad_values(self):
        for bad in ("0", "-0.005", "x", "", "1", "0.005891935", True):
            with self.subTest(bad=bad), self.assertRaises(app.EditError):
                app.save_config({KEY: bad})
        self.assertEqual(self.cfg.read_text(), CFG)


class OldBinary(Base):
    knows = False

    def test_the_key_is_never_written(self):
        """Un atomic_xmr anterior no arranca con una clave que no conoce."""
        self.assertFalse(app.precio_fuentes_data()["asb_edit"][KEY]["editable"])
        with self.assertRaises(app.EditError):
            app.save_config({KEY: "0.0061"})
        self.assertEqual(self.cfg.read_text(), CFG)


class Shown(Base):
    def floor(self, value):
        app.save_config({KEY: value})
        return app.precio_fuentes_data()["offer"]

    def test_no_floor(self):
        d = app.precio_fuentes_data()
        self.assertIsNone(d["offer"]["floor"])
        self.assertEqual(d["btc_eur"], 50000.0)
        self.assertIsNone(app.precios_data({})["cards"]["floor"])

    def test_floor_below_the_offer_changes_nothing(self):
        self.live(601800)
        o = self.floor("0.006")
        self.assertEqual((o["offer_sats"], o["floor"]["below"], o["floor"]["active"]), (601800, False, False))
        self.assertEqual(o["notes"], [])

    def test_floor_between_market_and_offer_does_not_act(self):
        # Se compara con el precio ya con la comisión (601800), no con el mercado (590000).
        self.assertFalse(self.floor("0.00595")["floor"]["below"])

    def test_floor_above_the_offer_is_the_offer(self):
        self.live(620000)
        o = self.floor("0.0062")
        self.assertEqual((o["offer_sats"], o["offer_btc"]), (620000, "0.00620000"))
        self.assertEqual(o["floor"], {"sats": 620000, "btc": "0.00620000", "base_sats": 601800, "base_btc": "0.00601800",
                                      "below": True, "active": True})
        self.assertEqual(o["notes"], [])
        self.assertTrue(app.precios_data({})["cards"]["floor"]["below"])

    def test_not_active_until_the_restart(self):
        self.live(601800)
        self.pending = True
        o = self.floor("0.0062")
        self.assertFalse(o["floor"]["active"])
        self.assertIn("tope anteriores hasta reiniciarlo", o["notes"][0])
        self.quote = {"error": "x"}
        self.assertFalse(app.precio_fuentes_data()["offer"]["floor"]["active"])


class Notices(Base):
    def setUp(self):
        super().setUp()
        d = self.cfg.parent
        src = {"service": lambda: {"active": "active"}, "node": lambda: None, "price_floor": app.price_floor_state, "balances": dict,
               "disk_path": str(d), "gpu_expected": lambda: False, "swaps": lambda: {"swaps": []}, "vanity": list}
        self.bot = AV.Avisos(d, src)
        self.simplex = []
        self.enterContext(patch.object(self.bot, "send", self.simplex.append))
        self.feed = app.APN.PanelFeed(d, AV.EVENTS)
        self.bot.channels.append(self.feed)

    def bell(self):
        return [i["text"] for i in self.feed.items]

    def market(self, sats):
        self.enterContext(patch.object(self.prices, "cards", lambda now=None: {"offer": {"sats": sats}, "ref": None}))

    def test_once_per_episode(self):
        app.save_config({KEY: "0.0062"})
        self.live(601800)            # guardado, pero sin reiniciar: todavía no actúa
        self.bot.check()
        self.assertEqual(self.bell(), [])
        self.live(620000)
        for _ in range(3):
            self.bot.check()
        self.assertEqual(len(self.simplex), 1)
        self.assertEqual(len(self.bell()), 1)
        self.assertIn("Tope mínimo activo: el atomic_xmr ofrece a 0.00620000 BTC por XMR en vez de a 0.00601800", self.simplex[0])
        self.market(608000)          # con el 2 %, 620160: por encima del tope, pero rozándolo
        self.live(620160)
        self.bot.check()
        self.market(590000)
        self.live(620000)
        self.bot.check()
        self.assertEqual(len(self.bell()), 1)
        self.market(650000)
        self.live(663000)
        self.bot.check()
        self.assertEqual(len(self.simplex), 1)   # el final, solo en la campana
        self.assertIn("ya no actúa", self.bell()[-1])
        self.market(590000)          # otro episodio
        self.live(620000)
        self.bot.check()
        self.assertEqual((len(self.simplex), len(self.bell())), (2, 3))

    def test_unknown_or_removed(self):
        app.save_config({KEY: "0.0062"})
        self.live(620000)
        self.bot.check()
        self.quote = {"error": "no contesta"}   # sin saberlo no se da por acabado
        self.bot.check()
        self.assertTrue(self.bot.state["flags"]["price_floor"])
        app.save_config({KEY: None})
        self.bot.check()
        self.assertFalse(self.bot.state["flags"]["price_floor"])
        self.assertEqual(len(self.bell()), 1)

    def test_own_checkbox(self):
        (self.cfg.parent / "avisos.json").write_text(json.dumps({"events": {"price_floor": False}}))
        app.save_config({KEY: "0.0062"})
        self.live(620000)
        self.bot.check()
        self.assertEqual((len(self.simplex), len(self.bell())), (0, 1))


if __name__ == "__main__":
    unittest.main()
