"""Estado → «Nodo Monero»: solo cuentan como fallos del nodo los «Monero daemon RPC health check failed». Los avisos
de la wallet (prueba de reserva sin saldo desbloqueado, «Zero balance») y la wallet BTC no son del nodo, también en
líneas de log de binarios anteriores a la v1.0.47."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402


def line(level, **fields):
    ts = time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(time.time() - 60))
    return json.dumps({"timestamp": ts, "level": level, "fields": fields}) + "\n"


NODE = "Monero daemon RPC health check failed\n\nCaused by:\n    0: Failed to get block height\n    1: ChannelClosed"
RESERVE = ("Failed to generate reserve proof\n\nCaused by:\n    0: Failed to construct reserve proof\n"
           "    1: Experienced wallet error (error): `Zero balance`")


class NodeFailureCountTest(unittest.TestCase):
    def test_only_monero_daemon_failures_count(self):
        self.assertTrue(app.is_node_failure({"err": NODE}))
        self.assertFalse(app.is_node_failure({"err": RESERVE}))
        self.assertFalse(app.is_node_failure({"err": "Bitcoin wallet health check failed\n\nCaused by: Electrum"}))
        self.assertFalse(app.is_node_failure({"error": "Experienced wallet error (error): `Zero balance`"}))
        self.assertFalse(app.is_node_failure({"err": "Failed to open wallet because health check failed"}))
        self.assertFalse(app.is_node_failure({}))

    def test_log_index_counts_only_node_failures(self):
        lines = [
            line("WARN", message="Failed to make quote. We will retry again later.", err=NODE),
            # Antes también contaban: llevan «health check failed» pero no son del nodo Monero
            line("WARN", message="Failed to make quote. We will retry again later.",
                 err="Bitcoin wallet health check failed\n\nCaused by: timeout"),
            line("WARN", message="Bitcoin wallet health check failed. We will retry in 5 seconds",
                 error="Electrum health check failed"),
            # La prueba de reserva con todo el XMR bloqueado (atomic_xmr v1.0.46 y anteriores)
            line("WARN", message="Failed to generate reserve proof for quote (logged at most once every 10 minutes)",
                 err=RESERVE, suppressed=0),
            line("ERROR", message="Failed to make quote", err=RESERVE + "\nhealth check failed"),
        ]
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "swap-all.log"
            log.write_text("".join(lines))
            idx = app.LogIndex(log)
            self.assertEqual(sum(idx.health_per_hour(24)["counts"]), 1)


if __name__ == "__main__":
    unittest.main()
