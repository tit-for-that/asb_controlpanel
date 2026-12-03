"""/saldo del bot de SimpleX: con dirección de cobro externa, su saldo va aparte del de la wallet interna."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import avisos as AV  # noqa: E402
import panel as app  # noqa: E402


class Saldo(unittest.TestCase):
    def bot(self, sources):
        b = AV.Avisos(Path(self.enterContext(tempfile.TemporaryDirectory())), sources)
        self.enterContext(patch.object(b, "settings", return_value={"detail": True}))
        return b

    def test_internal_only(self):
        b = self.bot({"balances": lambda: {"btc": 0, "xmr": 2_500_000_000_000}, "btc_redeem": lambda: None})
        self.assertEqual(b._saldo(), "Bitcoin: 0 BTC\nMonero: 2.5 XMR")

    def test_external_redeem_address(self):
        ext = {"address": "bc1qmonerooo000000000000000000000000xyz9", "confirmed": 1_234_000, "unconfirmed": 50_000, "error": None}
        b = self.bot({"balances": lambda: {"btc": 0, "xmr": 10**12}, "btc_redeem": lambda: ext})
        out = b._saldo()
        self.assertIn("dirección de cobro bc1qmo…xyz9: 0.01234 BTC (+0.0005 BTC sin confirmar)", out)
        self.assertIn("wallet interna del ASB: 0 BTC", out)
        ext.update(confirmed=None, error="Electrum no responde")
        self.assertIn("no disponible (Electrum no responde)", b._saldo())

    def test_source_reads_redeem_address(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "pw").write_text("x")
        self.enterContext(patch.object(app, "PASSWORD_FILE", root / "pw"))
        self.enterContext(patch.object(app, "_btcbal", {}))
        self.enterContext(patch.object(app, "rpc_call", return_value={"result": {"address": "bc1qabc"}}))
        self.enterContext(patch.object(app.BS, "balance", return_value={"confirmed": 7, "unconfirmed": 0}))
        self.enterContext(patch.object(app, "electrum_url", return_value="ssl://e:50002"))
        self.assertEqual(app.btc_redeem_balance(), {"address": "bc1qabc", "confirmed": 7, "unconfirmed": 0, "error": None})
        with patch.object(app, "rpc_call", return_value={"result": {"address": None}}):
            self.assertIsNone(app.btc_redeem_balance())


if __name__ == "__main__":
    unittest.main()
