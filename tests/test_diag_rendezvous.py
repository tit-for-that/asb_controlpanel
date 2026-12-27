"""Diagnóstico de los puntos de encuentro (panel/diag_rendezvous.py), con servidores locales."""
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import diag_rendezvous as DR  # noqa: E402

PEER = "12D3KooWQQeUXdvmB9nNjUzUqtyfdZzBJMhKXMt2NSWJ9e4P1JpN"
WEB, ONION = f"/dns4/rv.example.org/tcp/443/wss/p2p/{PEER}", f"/onion3/{'a' * 56}:8888/p2p/{PEER}"
OK, BAD = {"ok": True, "ms": 1, "error": None}, {"ok": False, "ms": 1, "error": "x"}


class DiagTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(DR.parse(WEB), {"host": "rv.example.org", "port": 443, "onion": False, "name": True, "tls": True})
        self.assertEqual(DR.parse(ONION), {"host": "a" * 56 + ".onion", "port": 8888, "onion": True, "tls": False, "name": False})
        self.assertFalse(DR.parse("/ip4/1.2.3.4/tcp/80/ws")["tls"])
        self.assertIsNone(DR.parse("nada"))

    def server(self):
        s = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(s.close)

        def serve():
            while True:
                try:
                    c, _ = s.accept()
                except OSError:
                    return
                c.close()
        threading.Thread(target=serve, daemon=True).start()
        return s.getsockname()[1]

    def test_stops_at_the_step_that_fails(self):
        port = self.server()
        self.assertEqual({k: v["ok"] for k, v in DR.direct(DR.parse(f"/dns4/localhost/tcp/{port}/wss")).items()},
                         {"dns": True, "tcp": True, "tls": False})
        self.assertEqual({k: v["ok"] for k, v in DR.direct(DR.parse(f"/ip4/127.0.0.1/tcp/{port}")).items()}, {"tcp": True})
        with patch.object(DR.socket, "getaddrinfo", side_effect=socket.gaierror(-2, "Name or service not known")):
            r = DR.direct(DR.parse(WEB))
        self.assertEqual((list(r), r["dns"]["error"]), (["dns"], "Name or service not known"))

    def test_nothing_goes_direct_when_not_allowed(self):
        with patch.object(DR, "direct", side_effect=AssertionError), patch.object(DR.PR, "tor_up", return_value=True), \
                patch.object(DR, "by_tor", return_value={"tor": OK}) as tor:
            r = DR.run([WEB, ONION, "nada"], False, ("127.0.0.1", 1))
        self.assertEqual((len(r["rows"]), tor.call_count, r["verdict"]), (2, 2, "bien"))
        with patch.object(DR, "direct", return_value={"dns": OK}) as d, patch.object(DR.PR, "tor_up", return_value=False):
            r = DR.run([WEB, ONION], True, None)
        self.assertEqual((d.call_count, r["rows"][1]["direct"], r["verdict"]), (1, None, "tor_panel"))    # el .onion, nunca directo

    def test_verdict(self):
        def v(direct, tor, proxy=True):
            return DR.verdict([{"direct": direct, "tor": tor}], True, proxy)
        good = {"dns": OK, "tcp": OK, "tls": OK}
        self.assertEqual(v(good, {"tor": OK, "tls": OK}), "bien")
        self.assertEqual(v(good, {"tor": BAD}), "tor")
        self.assertEqual(v({"dns": BAD}, {"tor": BAD}), "dns")
        self.assertEqual(v({"dns": OK, "tcp": BAD}, {"tor": BAD}), "red")
        self.assertEqual(v({"dns": OK, "tcp": OK, "tls": BAD}, {"tor": BAD}), "tls")
        self.assertEqual(v(None, {"tor": BAD}), "sin_directo")
        self.assertEqual(v(good, None, proxy=False), "tor_panel")


if __name__ == "__main__":
    unittest.main()
