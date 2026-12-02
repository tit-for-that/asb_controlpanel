"""Tarjeta de Tor: ping con los clientes y entrantes fallidas leídos de tracing-libp2p*.log."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
sys.path.insert(0, str(ROOT / "panel" / "lib"))
import panel as app  # noqa: E402

ONION = "/onion3/" + "a" * 56 + ":9939"


def line(ts, msg, **extra):
    import json
    return json.dumps({"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(ts)), "level": "DEBUG",
                       "fields": {"message": msg, **extra}}, separators=(",", ":"))


class TorIncoming(unittest.TestCase):
    def scan(self, lines, now):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "tracing-libp2p.2026-12-02-05.log").write_text("\n".join(lines) + "\n")
            app._tin.update(pos={}, ok=app.deque(), fail=app.deque(), inc_fail=app.deque(), rtt=app.deque(), t=0,
                            open={}, since=None)
            with patch.object(app, "LOG_DIR", Path(d)), patch.object(app.time, "time", return_value=now), \
                    patch.object(app.SVC, "started", return_value=None):
                return app.tor_incoming()

    def test_ping_lento_y_fallos(self):
        now = 1796190000
        lines = [line(now - 30, "ping succeeded", rtt="4.606268879s"),
                 line(now - 20, "ping succeeded", rtt="6.9s"),
                 line(now - 10, "ping succeeded", rtt="508.7ms"),
                 line(now - 900, "ping succeeded", rtt="20ms"),  # fuera de los 10 min
                 line(now - 5, "Incoming connection failed: Transport(EndReceived)"),
                 line(now - 4, "Connection established", peer="12D3KooWabc",
                      endpoint=f"Listener {{ local_addr: {ONION}, send_back_addr: {ONION} }}")]
        r = self.scan(lines, now)
        self.assertEqual(r["count"], 1)
        self.assertEqual(r["inc_fail"], 1)
        self.assertEqual(r["rtt_n"], 3)
        self.assertEqual(r["rtt_med"], 4.61)
        self.assertTrue(r["rtt_slow"])

    def test_ping_normal(self):
        now = 1796190000
        r = self.scan([line(now - 10, "ping succeeded", rtt="450.1ms")], now)
        self.assertEqual(r["rtt_med"], 0.45)
        self.assertFalse(r["rtt_slow"])
        self.assertEqual(r["inc_fail"], 0)


class XmrWalletFiles(unittest.TestCase):
    def test_altura_como_argumento_y_confirmada(self):
        """monero-wallet-cli sin conexión pregunta «Still apply restore height?» con una altura reciente;
        sin respuesta la deja en 0. La altura va como argumento y se contesta «y»."""
        seen = {}

        def fake_run(cmd, input, **kw):
            seen.update(cmd=cmd, input=input)
            gen = Path(cmd[cmd.index("--generate-from-spend-key") + 1])
            gen.with_suffix(".keys").write_text("k")
            gen.write_text("c")
            return app.subprocess.CompletedProcess(cmd, 0, "", "")

        with tempfile.TemporaryDirectory() as d, patch.object(app, "monero_cli", return_value=__file__), \
                patch.object(app.subprocess, "run", side_effect=fake_run):
            app.xmr_wallet_files(Path(d), "ab" * 32, 3818000)
            self.assertTrue(Path(d, "asb-wallet.keys").exists())
        cmd = seen["cmd"]
        self.assertEqual(cmd[cmd.index("--restore-height") + 1], "3818000")
        self.assertEqual(seen["input"], "ab" * 32 + "\ny\n")


if __name__ == "__main__":
    unittest.main()
