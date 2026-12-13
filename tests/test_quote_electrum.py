import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app

DNS = ("Failed to compute quote: Bitcoin wallet health check failed: Bitcoin wallet failed to reach the Electrum backend: "
       "All Electrum nodes failed: tcp://electrum.example:50001: IOError: [Errno -3] Temporary failure in name resolution")


class QuoteReasonElectrumTests(unittest.TestCase):
    """El aviso «sin precio» del bot nombra a Electrum cuando es él, con la causa en corto (como Estado)."""

    def test_electrum_dns_failure_is_named_as_electrum(self):
        r = app._quote_reason(DNS)
        self.assertTrue(r.startswith("Electrum (BTC) no responde (DNS no resuelve)"), r)
        self.assertNotIn("Errno", r)

    def test_other_electrum_causes(self):
        self.assertIn("tiempo agotado", app._quote_reason("Bitcoin wallet health check failed: timed out"))
        self.assertIn("Broken pipe", app._quote_reason("Failed to subscribe to header notifications: Broken pipe (os error 32)"))
        self.assertIn("comisión de red", app._quote_reason("Failed to get the swap fee rate: Failed to fetch fee rate from Electrum"))

    def test_fee_rejection_and_other_causes_are_not_electrum(self):
        self.assertNotIn("Electrum", app._quote_reason("Proposed swap fee rate 900 sat/kvB is outside local limits 1000..=9000 sat/kvB"))
        self.assertEqual(app._quote_reason("Failed to get latest rate: stale"), "no hay una cotización reciente de la fuente configurada")
        self.assertIn("nodo Monero", app._quote_reason("Monero daemon: ChannelClosed"))


if __name__ == "__main__":
    unittest.main()
