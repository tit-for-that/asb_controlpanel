"""v1.0.48: dirección de la propina configurable (maker.developer_tip_address), márgenes negativos y porcentajes."""
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402
import vanity_core as VC  # noqa: E402

MAIN = app.DEFAULT_DEVELOPER_TIP_ADDRESS["mainnet"]
STAGE = app.DEFAULT_DEVELOPER_TIP_ADDRESS["stagenet"]
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58(data):
    out = ""
    for i in range(0, len(data), 8):
        blk = data[i:i + 8]
        n, size = int.from_bytes(blk, "big"), {8: 11, 5: 7}[len(blk)]
        s = ""
        while n:
            n, r = divmod(n, 58)
            s = _B58[r] + s
        out += s.rjust(size, "1")
    return out


def variant(addr, tag, payment_id=b""):
    """La misma dirección con otro byte de red/tipo (y un payment id si es integrada), con su suma Keccak."""
    raw = app.RT._xmr_b58decode(addr)
    body = bytes([tag]) + raw[1:65] + payment_id
    return _b58(body + VC.keccak256(body)[:4])


CONFIG = """[monero]
network = "Mainnet"

[maker]
min_buy_btc = 0.001
max_buy_btc = 0.1
ask_spread = 0.015  # 1,5 %
developer_tip = 0.01
"""
NEW_EFF = {"monero": {"network": "Mainnet"},
           "maker": {"min_buy_btc": 0.001, "max_buy_btc": 0.1, "ask_spread": "0.015", "developer_tip": "0.01",
                     "developer_tip_address": None}}
OLD_EFF = {"monero": {"network": "Mainnet"},
           "maker": {"min_buy_btc": 0.001, "max_buy_btc": 0.1, "ask_spread": "0.015", "developer_tip": "0.01"}}


class AddressTest(unittest.TestCase):
    def test_helpers_build_real_addresses(self):
        self.assertEqual(variant(MAIN, 18), MAIN)
        self.assertEqual(variant(STAGE, 24), STAGE)

    def test_defaults_are_the_asb_constants(self):
        self.assertEqual(MAIN, "4A1tNBcsxhQA7NkswREXTD1QGz8mRyA7fGnCzPyTwqzKdDFMNje7iHUbGhCetfVUZa1PTuZCoPKj8gnJuRrFYJ2R2CEzqbJ")
        self.assertEqual(STAGE, "54ZYC5tgGRoKMJDLviAcJF2aHittSZGGkFZE6wCLkuAdUyHaaiQrjTxeSyfvxycn3yiexL4YNqdUmHuaReAk6JD4DQssQcF")
        src = Path(__file__).resolve().parents[2] / "asb/src/swap-env/src/defaults.rs"
        if src.exists():
            text = src.read_text()
            self.assertIn(f'DEFAULT_DEVELOPER_TIP_ADDRESS_MAINNET: &str = "{MAIN}"', text)
            self.assertIn(f'DEFAULT_DEVELOPER_TIP_ADDRESS_STAGENET: &str = "{STAGE}"', text)

    def test_standard_and_subaddress_of_the_network_are_accepted(self):
        sub_main, sub_stage = variant(MAIN, 42), variant(STAGE, 36)
        self.assertTrue(sub_main.startswith("8") and sub_stage.startswith("7"))
        for addr, net in ((MAIN, "mainnet"), (sub_main, "mainnet"), (STAGE, "stagenet"), (sub_stage, "stagenet")):
            self.assertEqual(app.validate_tip_address(f"  {addr} ", net), addr)

    def test_empty_means_the_default(self):
        self.assertIsNone(app.validate_tip_address("", "mainnet"))
        self.assertIsNone(app.validate_tip_address("   ", "stagenet"))

    def test_wrong_network_integrated_and_broken_addresses_are_rejected(self):
        integrated = variant(MAIN, 19, b"\x07" * 8)
        self.assertEqual(len(integrated), 106)
        bad = [(STAGE, "mainnet", "stagenet"), (MAIN, "stagenet", "mainnet"), (integrated, "mainnet", "integradas"),
               (MAIN[:-1] + ("A" if MAIN[-1] != "A" else "B"), "mainnet", "suma de verificación"),
               (MAIN[:94], "mainnet", "95 caracteres"), ("hola", "mainnet", "95 caracteres")]
        for addr, net, msg in bad:
            with self.assertRaises(app.EditError) as cm:
                app.validate_tip_address(addr, net)
            self.assertIn(msg, str(cm.exception))
            self.assertIn("maker.developer_tip_address", str(cm.exception))
        with self.assertRaises(app.EditError):
            app.validate_tip_address(5, "mainnet")


class SpecsTest(unittest.TestCase):
    def test_new_asb_offers_the_address_and_negative_margins(self):
        specs = app.edit_specs(NEW_EFF, tomllib.loads(CONFIG))
        self.assertEqual(specs["maker.developer_tip_address"], ("xmraddr", None, None))
        self.assertEqual(specs["maker.ask_spread"], ("float", -0.5, 1))
        self.assertEqual(specs["maker.developer_tip"], ("float", 0, 0.2))

    def test_old_asb_does_not_get_the_new_key_nor_negative_margins(self):
        specs = app.edit_specs(OLD_EFF, tomllib.loads(CONFIG))
        self.assertNotIn("maker.developer_tip_address", specs)
        self.assertEqual(specs["maker.ask_spread"], ("float", 0, 1))

    def test_offer_price_follows_the_asb_with_negative_margins(self):
        self.assertEqual(app.offer_sats(1000, "-0.005"), 995)
        self.assertEqual(app.offer_sats(1001, "-0.0015"), 1000)  # −1,5015 sat: truncado hacia el mercado, como el ASB
        self.assertEqual(app.offer_sats(1001, "0.0015"), 1002)
        self.assertEqual(app.offer_sats(1000, "-0.5"), 500)


class SaveTest(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = d / "config.toml"
        self.cfg.write_text(CONFIG)
        self.validated = []
        self.enterContext(patch.object(app, "CONFIG_FILE", self.cfg))
        self.enterContext(patch.object(app, "HERE", d))
        self.enterContext(patch.object(app, "asb_validate", self.validated.append))

    def flat(self):
        return app.flatten(tomllib.loads(self.cfg.read_text()))

    def test_custom_address_is_written_and_empty_removes_it(self):
        sub = variant(MAIN, 42)
        with patch.object(app, "effective_config", lambda: NEW_EFF):
            r = app.save_config({"maker.developer_tip_address": sub})
            self.assertEqual(self.flat()["maker.developer_tip_address"], sub)
            self.assertEqual(r["changed"]["maker.developer_tip_address"]["ahora"], sub)
            app.save_config({"maker.developer_tip_address": ""})
        self.assertNotIn("maker.developer_tip_address", self.flat())
        self.assertIn("# 1,5 %", self.cfg.read_text())  # los comentarios se conservan
        self.assertEqual(len(self.validated), 2)

    def test_empty_address_when_unset_is_no_change(self):
        with patch.object(app, "effective_config", lambda: NEW_EFF), self.assertRaises(app.EditError) as cm:
            app.save_config({"maker.developer_tip_address": ""})
        self.assertIn("No hay cambios", str(cm.exception))

    def test_address_of_the_other_network_is_rejected_and_nothing_is_written(self):
        with patch.object(app, "effective_config", lambda: NEW_EFF), self.assertRaises(app.EditError) as cm:
            app.save_config({"maker.developer_tip_address": STAGE})
        self.assertIn("stagenet", str(cm.exception))
        self.assertEqual(self.cfg.read_text(), CONFIG)

    def test_stagenet_asb_takes_stagenet_addresses(self):
        eff = {**NEW_EFF, "monero": {"network": "Stagenet"}}
        self.cfg.write_text(CONFIG.replace("Mainnet", "Stagenet"))
        with patch.object(app, "effective_config", lambda: eff):
            app.save_config({"maker.developer_tip_address": variant(STAGE, 36)})
            with self.assertRaises(app.EditError):
                app.save_config({"maker.developer_tip_address": MAIN})

    def test_old_asb_cannot_get_the_key(self):
        with patch.object(app, "effective_config", lambda: OLD_EFF), self.assertRaises(app.EditError) as cm:
            app.save_config({"maker.developer_tip_address": MAIN})
        self.assertIn("no se puede editar", str(cm.exception))

    def test_percent_fields_arrive_as_exact_fractions(self):
        with patch.object(app, "effective_config", lambda: NEW_EFF):
            app.save_config({"maker.ask_spread": "0.025", "maker.developer_tip": "0.005"})
        text = self.cfg.read_text()
        self.assertIn("ask_spread = 0.025", text)
        self.assertIn("developer_tip = 0.005", text)

    def test_negative_margin_down_to_minus_fifty_percent_with_a_new_asb_only(self):
        with patch.object(app, "effective_config", lambda: NEW_EFF):
            app.save_config({"maker.ask_spread": "-0.01"})
            self.assertEqual(self.flat()["maker.ask_spread"], -0.01)
            app.save_config({"maker.ask_spread": "-0.5"})
            with self.assertRaises(app.EditError):
                app.save_config({"maker.ask_spread": "-0.51"})
        with patch.object(app, "effective_config", lambda: OLD_EFF), self.assertRaises(app.EditError) as cm:
            app.save_config({"maker.ask_spread": "-0.01"})
        self.assertIn("entre 0 y 1", str(cm.exception))

    def test_developer_tip_stays_between_0_and_20_percent(self):
        with patch.object(app, "effective_config", lambda: NEW_EFF):
            for bad in ("-0.01", "0.21"):
                with self.assertRaises(app.EditError):
                    app.save_config({"maker.developer_tip": bad})
            app.save_config({"maker.developer_tip": "0.2"})

    def test_config_data_gives_the_default_address_for_the_network(self):
        for net, eff in (("mainnet", NEW_EFF), ("stagenet", {**NEW_EFF, "monero": {"network": "Stagenet"}})):
            with patch.object(app, "effective_config", lambda eff=eff: eff), \
                    patch.object(app, "market_from_log", lambda: {}), patch.object(app, "config_pending_restart", lambda: False):
                d = app.config_data()
            self.assertEqual(d["developer_tip_default"], {"network": net, "address": app.DEFAULT_DEVELOPER_TIP_ADDRESS[net]})
            self.assertEqual(d["editable"]["maker.developer_tip_address"], ["xmraddr", None, None])


if __name__ == "__main__":
    unittest.main()
