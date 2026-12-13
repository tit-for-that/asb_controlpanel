import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app

A, B = "ssl://electrum.blockstream.info:50002", "ssl://fulcrum.example:50002"
CERT = "invalid peer certificate: UnknownIssuer"


class ElectrumServerHealthTests(unittest.TestCase):
    """Los servidores de electrum_rpc_urls que fallan una y otra vez en el log del atomic_xmr se señalan."""

    def test_repeated_certificate_failures_are_flagged(self):
        now = 10_000
        entries = [(now - 60 * i, "Electrum no responde (x): reintentando en 30s", B, CERT) for i in range(4, 0, -1)]
        entries.append((now - 30, "Electrum lento (x): 'block_headers_subscribe' tardó 1200 ms", A, ""))
        bad = app.electrum_server_health(entries, [A, B], now)
        self.assertEqual([b["url"] for b in bad], [B])
        self.assertEqual(bad[0]["failures"], 4)
        self.assertEqual(bad[0]["why"], "su certificado TLS no es de confianza")

    def test_old_failures_recovery_and_unlisted_servers_do_not_count(self):
        now = 10_000
        old = [(now - app.ELECTRUM_SERVER_WINDOW - 10 - i, "Electrum no responde (x)", B, CERT) for i in range(5)]
        self.assertEqual(app.electrum_server_health(old, [A, B], now), [])
        recovered = [(now - 100 - i, "Electrum no responde (x)", B, "timed out") for i in range(5)]
        recovered.append((now - 10, "Electrum vuelve a responder (x): reconectado", B, ""))
        self.assertEqual(app.electrum_server_health(recovered, [A, B], now), [])
        removed = [(now - i, "Electrum no responde (x)", B, "timed out") for i in range(5)]
        self.assertEqual(app.electrum_server_health(removed, [A], now), [])

    def test_slow_server_and_reasons(self):
        now = 10_000
        slow = [(now - i, "Electrum lento (x): 'estimate_fee' falló tras 15003 ms", A, "I/O error: timed out") for i in range(3)]
        self.assertEqual(app.electrum_server_health(slow, [A], now)[0]["why"], "tarda demasiado en responder")
        self.assertEqual(app.electrum_server_why("Connection refused (os error 111)"), "rechaza la conexión")
        self.assertEqual(app.electrum_server_why("failed to lookup address: Name or service not known"), "no se resuelve su nombre")

    def test_log_time_accepts_nanoseconds(self):
        self.assertEqual(app.log_time("1970-01-01T00:00:10.123456789Z"), 10.123456)
        self.assertIsNone(app.log_time("no es una hora"))


if __name__ == "__main__":
    unittest.main()
