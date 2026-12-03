"""Pestaña Precios: CoinGecko por Tor, historial guardado y cálculo de XMR/BTC."""
import socket
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import datos as DB  # noqa: E402
import precios as PR  # noqa: E402

NOW = 1_800_000_000
MARKETS = [
    {"id": "bitcoin", "current_price": 50000, "price_change_percentage_24h_in_currency": -5.0, "price_change_percentage_7d_in_currency": 10.0,
     "high_24h": 52000, "low_24h": 49000, "market_cap": 1.0e12, "market_cap_rank": 1, "total_volume": 3.2e10, "ath": 107662,
     "ath_date": "2025-10-06T18:57:42.558Z", "last_updated": "2027-01-15T08:00:00.000Z"},
    {"id": "monero", "current_price": 330, "price_change_percentage_24h_in_currency": -4.0, "price_change_percentage_7d_in_currency": 21.0,
     "high_24h": 350, "low_24h": 320, "market_cap": 6.0e9, "market_cap_rank": 15, "total_volume": 6.0e7, "ath": 685.48,
     "ath_date": "2026-01-14T00:00:00.000Z"},
]


def chart(base):
    return {"prices": [[(NOW - 3600 * i) * 1000, base + i] for i in range(48)],
            "market_caps": [[(NOW - 3600 * i) * 1000, 1e9] for i in range(48)], "total_volumes": []}


class FakeFetch:
    def __init__(self):
        self.paths, self.fail = [], None

    def __call__(self, path, proxy=None):
        self.paths.append((path, proxy))
        if self.fail:
            raise self.fail
        if "/coins/markets" in path:
            return MARKETS
        return chart(50000 if "/bitcoin/" in path else 300)


class PricesTest(unittest.TestCase):
    def setUp(self):
        self.store = DB.Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "d.sqlite")
        self.addCleanup(self.store.close)
        self.f = FakeFetch()
        self.p = PR.Prices(self.store, proxy=lambda: None, fetch=self.f)

    def test_one_request_kind_per_round_then_nothing_until_due(self):
        self.assertTrue(self.p.round(now=NOW))
        self.assertEqual(len(self.f.paths), 1)                      # mercado
        self.assertTrue(self.p.round(now=NOW + 30))
        self.assertIn("days=365", self.f.paths[-1][0])              # un año de historial, una sola vez
        self.assertTrue(self.p.round(now=NOW + 60))
        self.assertIn("days=7", self.f.paths[-1][0])
        n = len(self.f.paths)
        self.assertFalse(self.p.round(now=NOW + 90))
        self.assertEqual(len(self.f.paths), n)
        self.assertTrue(self.p.round(now=NOW + PR.MARKETS_EVERY + 1))
        self.assertEqual(self.store.meta("precios_backfill"), NOW + 30)

    def test_gap_after_downtime_is_filled(self):
        for i in range(3):
            self.p.round(now=NOW + 30 * i)
        later = NOW + 20 * 86400
        p2 = PR.Prices(self.store, proxy=lambda: None, fetch=self.f)   # el panel arranca 20 días después
        p2.round(now=later)
        p2.round(now=later + 30)
        self.assertIn("days=21", self.f.paths[-1][0])
        n = len(self.f.paths)
        p3 = PR.Prices(self.store, proxy=lambda: None, fetch=self.f)   # reinicio normal: no hace falta
        p3.round(now=later + 60)
        p3.round(now=later + 90)
        self.assertFalse(any("days=21" in p or "days=365" in p for p, _ in self.f.paths[n:]))

    def test_refresh_button(self):
        self.p.round(now=NOW)
        self.assertFalse(self.p.round(force=True, now=NOW + 10) and "/coins/markets" in self.f.paths[-1][0])  # < 30 s
        n = len(self.f.paths)
        self.assertTrue(self.p.round(force=True, now=NOW + 120))
        self.assertIn("/coins/markets", self.f.paths[n][0])

    def test_rate_limit_waits(self):
        self.f.fail = PR.FetchError("CoinGecko pide esperar", retry_after=600)
        self.assertFalse(self.p.round(now=NOW))
        self.assertIn("esperar", self.p.st["error"])
        self.f.fail = None
        self.assertFalse(self.p.round(now=NOW + 300))   # aún dentro de la espera
        self.assertEqual(len(self.f.paths), 1)
        self.assertTrue(self.p.round(now=NOW + 601))
        self.assertIsNone(self.p.st["error"])

    def test_data_and_xmrbtc(self):
        self.p.round(now=NOW)
        self.p.round(now=NOW + 30)
        d = self.p.data("7d", now=NOW + 60)
        b, x, r = d["coins"]["btc"], d["coins"]["xmr"], d["coins"]["xmrbtc"]
        self.assertEqual((b["price"], b["rank"], x["rank"], b["ath_date"]), (50000, 1, 15, 1759777062))
        self.assertAlmostEqual(r["price"], 330 / 50000)
        self.assertAlmostEqual(r["ch24"], (0.96 / 0.95 - 1) * 100)
        self.assertAlmostEqual(r["ch7"], (1.21 / 1.10 - 1) * 100)
        self.assertTrue(d["series"]["btc"] and d["series"]["xmr"] and d["series"]["xmrbtc"])
        for t, v in d["series"]["xmrbtc"]:
            self.assertGreater(v, 0.005)
        self.assertLessEqual(len(d["series"]["btc"]), PR.MAX_POINTS + 1)
        self.assertEqual(d["since"], NOW - 47 * 3600)
        self.assertLessEqual(r["low24"], r["price"])
        self.assertGreaterEqual(r["high24"], r["price"])
        self.assertEqual(self.p.data("nonsense", now=NOW)["range"], "7d")

    def test_history_is_kept(self):
        self.store.save_prices("btc", [(100, 1.0, None, None), (100, 2.0, 5.0, None), (200, 3.0)])
        self.assertEqual(self.store.prices("btc", 0, 1), [[100, 2.0], [200, 3.0]])
        self.assertEqual(self.store.prices("btc", 0, 1000), [[0, 2.5]])
        self.assertEqual(self.store.save_prices("btc", [("x", 1), (1, -5), None]), 0)


class Socks5Test(unittest.TestCase):
    def test_handshake_with_remote_dns(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        got = {}

        def proxy():
            c, _ = srv.accept()
            with c:
                got["greet"] = c.recv(3)
                c.sendall(b"\x05\x00")
                head = c.recv(5)
                name = c.recv(head[4])
                port = struct.unpack(">H", c.recv(2))[0]
                got["dest"] = (name.decode(), port)
                c.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6 + b"hola")
        threading.Thread(target=proxy, daemon=True).start()
        s = PR.socks5_connect(srv.getsockname(), "api.coingecko.com", 443, timeout=5)
        with s:
            self.assertEqual(s.recv(4), b"hola")
        self.assertEqual(got, {"greet": b"\x05\x01\x00", "dest": ("api.coingecko.com", 443)})

    def test_refused_by_tor(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)

        def proxy():
            c, _ = srv.accept()
            with c:
                c.recv(3)
                c.sendall(b"\x05\x00")
                c.recv(64)
                c.sendall(b"\x05\x04\x00\x01" + b"\x00" * 6)
        threading.Thread(target=proxy, daemon=True).start()
        with self.assertRaises(PR.FetchError):
            PR.socks5_connect(srv.getsockname(), "api.coingecko.com", 443, timeout=5)

    def test_route_falls_back_when_no_tor(self):
        store = DB.Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "d.sqlite")
        self.addCleanup(store.close)
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()
        f = FakeFetch()
        p = PR.Prices(store, proxy=lambda: ("127.0.0.1", port), fetch=f)
        p.round(now=NOW)
        self.assertIsNone(f.paths[0][1])
        self.assertIn("directamente", p.st["route"])


if __name__ == "__main__":
    unittest.main()
