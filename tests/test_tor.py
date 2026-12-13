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
    def scan(self, lines, now, started=None):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "tracing-libp2p.2026-12-02-05.log").write_text("\n".join(lines) + "\n")
            app._tin.update(pos={}, ok=app.deque(), fail=app.deque(), inc_fail=app.deque(), rtt=app.deque(), conn=app.deque(), t=0,
                            open={}, since=None, latest={})
            with patch.object(app, "LOG_DIR", Path(d)), patch.object(app.time, "time", return_value=now), \
                    patch.object(app.SVC, "started", return_value=started):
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

    def test_distingue_peticion_p2p_timeout_y_ultimo_arranque(self):
        now = 1796190000
        lines = [line(now - 100, "Connection established", peer="peer",
                      endpoint=f"Listener {{ local_addr: {ONION}, send_back_addr: {ONION} }}"),
                 line(now - 10, "P2P quote request received"),
                 line(now - 8, "Computed quote"),
                 line(now - 7, "Rendezvous handshake timed out, dropping it"),
                 line(now - 5, "Other", detail="P2P quote request received")]
        result = self.scan(lines, now)
        self.assertEqual(result["latest"]["accepted"]["t"], now - 100)
        self.assertEqual(result["latest"]["quote"]["t"], now - 10)
        self.assertEqual(result["latest"]["failed"], {"t": now - 7, "reason": "tiempo agotado al abrir el circuito Tor"})
        self.assertEqual(result["rend_fail"], 1)
        self.assertEqual(self.scan(lines, now, started=now - 3)["latest"], {})

    def test_ping_normal(self):
        now = 1796190000
        r = self.scan([line(now - 10, "ping succeeded", rtt="450.1ms")], now)
        self.assertEqual(r["rtt_med"], 0.45)
        self.assertFalse(r["rtt_slow"])
        self.assertEqual(r["inc_fail"], 0)

    def test_logs_de_conexion(self):
        now = 1796190000
        lines = [line(now - 100, "Incoming connection failed: Transport(Select(ProtocolError(IoError(EndReceived(MISC)))))"),
                 line(now - 90, "Problem while accepting rendezvous request: Could not connect rendezvous circuit."),
                 line(now - 80, "Dial error: Transport(Left(Client(Error { detail: ObtainHsCircuit { hsid: HsId([…]wyd.onion), "
                                "cause: DescriptorDownload(RetryError { errors: [CircTimeout(None)] }) } })))"),
                 line(now - 70, "Connection attempt to peer failed with Transport([(/dns4/rendezvous.example.org/tcp/443/wss, ResolveError)])"),
                 line(now - 60, "Connection established", peer="12D3KooWabcdefgh",
                      endpoint=f"Listener {{ local_addr: {ONION}, send_back_addr: {ONION} }}"),
                 line(now - 50, "ping succeeded", rtt="2.5s")]
        self.scan(lines, now)
        with patch.object(app.time, "time", return_value=now), patch.object(app, "_tor_scan"), \
                patch.object(app, "_libp2p_scan"):
            d = app.conn_logs_data({"hours": ["1"]})
        tot = {c["key"]: c["total"] for c in d["cats"]}
        self.assertEqual((tot["in_fail"], tot["rend_fail"], tot["hs_dial_fail"], tot["dial_fail"], tot["in_ok"]), (1, 1, 1, 1, 1))
        why = {c["key"]: dict(c["reasons"]) for c in d["cats"]}
        self.assertIn("negociando protocolo · el cliente cerró", why["in_fail"])
        self.assertIn("no se pudo bajar la descripción (circuitos lentos)", why["hs_dial_fail"])
        self.assertIn("el DNS no encuentra el nombre", why["dial_fail"])
        hs = [e for e in d["events"] if e["cat"] == "hs_dial_fail"][0]
        self.assertEqual(hs["who"], "…wyd.onion")
        self.assertEqual([b["rtt"] for b in d["buckets"] if b["rtt"]], [2.5])


class OnionWorking(unittest.TestCase):
    """arti dice «Bootstrapping» al renovar su publicación, pero los clientes siguen entrando: la tarjeta
    debe decir «En marcha» (caso de LXC 117: entrada aceptada 16:18:11, fallo 16:18:04 «saludo cifrado · el cliente cerró»)."""

    def track(self, state, lines, now, reachable=False):
        res = {"state": state, "reachable": reachable, "problem": None}
        with tempfile.TemporaryDirectory() as d:
            Path(d, "tracing-libp2p.2026-12-13-15.log").write_text("\n".join(lines) + "\n")
            app._tin.update(pos={}, ok=app.deque(), fail=app.deque(), inc_fail=app.deque(), rtt=app.deque(), conn=app.deque(), t=0,
                            open={}, since=None, latest={})
            with patch.object(app, "LOG_DIR", Path(d)), patch.object(app.time, "time", return_value=now), \
                    patch.object(app.SVC, "started", return_value=None):
                app.track_onion({"result": res})
        return res

    def test_bootstrapping_con_entradas_recientes(self):
        now = 1796220000
        lines = [line(now - 9, "Incoming connection failed: Transport(Apply(Right(Io(Custom { kind: Other, error: EndReceived(MISC) }))))"),
                 line(now - 2, "Connection established", peer="12D3KooWtaker",
                      endpoint=f"Listener {{ local_addr: {ONION}, send_back_addr: {ONION} }}")]
        res = self.track("Bootstrapping", lines, now)
        self.assertEqual(res["incoming"]["latest"]["failed"]["reason"], "saludo cifrado · el cliente cerró")
        self.assertEqual(res["incoming"]["latest"]["accepted"]["t"], now - 2)
        self.assertTrue(res["working"])

    def test_bootstrapping_sin_entradas_recientes(self):
        now = 1796220000
        lines = [line(now - 3600 + 60, "Connection established", peer="12D3KooWtaker",
                      endpoint=f"Listener {{ local_addr: {ONION}, send_back_addr: {ONION} }}")]
        self.assertFalse(self.track("Bootstrapping", lines, now)["working"])

    def test_broken_nunca_cuenta_como_en_marcha(self):
        now = 1796220000
        lines = [line(now - 2, "Connection established", peer="12D3KooWtaker",
                      endpoint=f"Listener {{ local_addr: {ONION}, send_back_addr: {ONION} }}")]
        self.assertFalse(self.track("Broken", lines, now)["working"])

    def test_running_alcanzable(self):
        self.assertTrue(app.onion_working({"state": "Running", "reachable": True, "problem": None}))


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
