"""Nodo-cripto como fuente principal de precios (precios.py): lectura, respaldo, saltos bruscos y vuelta. El nodo es un
servidor local de mentira; a los exchanges no se les pide nada."""
import copy
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import datos as DB  # noqa: E402
import precios as PR  # noqa: E402

NOW = 1_800_000_000  # = 2027-01-15T08:00:00Z
DOC = json.loads((ROOT / "tests/fixtures/cripto_precios.json").read_text())


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def doc(price=0.0066, at=NOW - 60, **top):
    d = copy.deepcopy(DOC)
    d["prices"]["xmr_btc"]["price"] = price
    for p in d["prices"].values():
        p["updated"] = iso(at)
    d["swaps"][0]["updated"] = iso(at)
    d.update(top)
    return d


class Parse(unittest.TestCase):
    def test_document(self):
        r = PR.parse_node(DOC, NOW)
        self.assertEqual((r["sats"], r["at"], r["eur"], r["from"], r["every"], r["schema"]),
                         (660000, NOW - 60, {"btc": 50000.5, "xmr": 330.25}, "Kraken", 300, 1))
        self.assertEqual(r["swaps"], [{"name": "Wagyu", "sell": 655000, "buy": 666000, "at": NOW - 120}])

    def test_missing_pairs_are_never_zero(self):
        d = doc()
        del d["prices"]["btc_eur"]
        d["prices"]["xmr_eur"]["price"] = None
        d["swaps"][0]["sell_xmr"] = None
        r = PR.parse_node(d, NOW)
        self.assertEqual((r["eur"], r["swaps"][0]["sell"]), ({}, None))

    def test_bad_ones_say_why(self):
        no_pair = doc()
        del no_pair["prices"]["xmr_btc"]
        for d, why in ((no_pair, "XMR/BTC"), ({}, "XMR/BTC"), ([], "XMR/BTC"), ({"prices": []}, "XMR/BTC"), (doc(None), "numérico"),
                       (doc(True), "numérico"), (doc(0), "rango"), (doc(-1), "rango"), (doc(5), "rango"), (doc(at=NOW + 4000), "reloj")):
            with self.subTest(why=why), self.assertRaisesRegex(PR.FetchError, why):
                PR.parse_node(d, NOW)
        self.assertEqual(PR.parse_node(doc(at=NOW + 100), NOW)["at"], NOW)   # poco adelantado: es ahora
        self.assertEqual(PR.parse_node(doc(swaps="x", interval_seconds="x", schema=2), NOW)["schema"], 2)


class Base(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store, self.file = DB.Store(d / "h.sqlite3"), d / "p.json"
        self.body, self.status, self.asked, self.events = doc(), 200, [], []
        self.others = {"kraken": 658000, "wagyu": 650000, "changenow": 652000}
        self.gecko_ok = True
        case = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                case.asked.append(self.path)
                self.send_response(case.status)
                self.end_headers()
                self.wfile.write(json.dumps(case.body).encode())
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_port}/api/prices.json"
        self.make()

    def make(self):
        self.p = PR.Prices(self.store, lambda: (None, "directo"), self.gecko, self.file, fetch_source=self.source,
                           node_url=lambda: self.url, on_node=self.on_node)

    def on_node(self, ok, st):
        self.events.append((ok, st.get("using")))
        if not ok and "panel" not in st["sent"]:
            st["sent"].append("panel")

    def gecko(self, path, proxy=None):
        self.asked.append("coingecko")
        if not self.gecko_ok:
            raise PR.FetchError("sin CoinGecko")
        if "markets" not in path:
            return {"prices": []}
        return [{"id": "bitcoin", "current_price": 40000, "market_cap": 9, "last_updated": iso(self.now)},
                {"id": "monero", "current_price": 260, "market_cap": 5, "last_updated": iso(self.now)}]

    def source(self, name, proxy=None):
        self.asked.append(name)
        if self.others[name] is None:
            raise PR.FetchError("caído")
        return self.others[name]

    def turn(self, now):
        """Una vuelta como la de Prices.loop, a la hora «now»."""
        self.now, self.asked = now, []
        for f in (self.p.node_round, self.p.url_round, self.p.sources_round, self.p.node_confirm):
            f(now=now)
        self.p.round(now=now)
        self.p.node_tick(now)
        return json.loads(self.file.read_text()) if self.file.exists() else None


class Primary(Base):
    def test_node_first_and_the_exchanges_are_not_asked(self):
        got = self.turn(NOW)
        self.assertEqual((got["sats_per_xmr"], got["observed_at"]), (660000, NOW - 60))
        self.assertEqual(self.p.choose(NOW)[0], "nodo")
        self.assertFalse(set(self.asked) & set(PR.SOURCES))
        # Euros, historial y Mercado: del nodo; la capitalización, de CoinGecko.
        self.assertEqual(self.store.price_latest("xmr"), (NOW - 60, 330.25))
        d = self.p.data("7d", now=NOW)
        self.assertEqual((d["coins"]["xmr"]["price"], d["coins"]["btc"]["price"], d["coins"]["xmr"]["market_cap"]), (330.25, 50000.5, 5))
        self.assertEqual(self.p.node_state(NOW)["from"], "Kraken")
        self.assertEqual([e for e in self.events if not e[0]], [])

    def test_down_then_backup_then_back(self):
        self.turn(NOW)
        self.status = 500
        self.turn(NOW + 200)                       # falla, pero su precio aún vale
        self.assertEqual(self.p.choose(NOW + 200)[0], "nodo")
        self.assertFalse(set(self.asked) & set(PR.SOURCES))
        got = self.turn(NOW + 900)                 # caducado: respaldo
        self.assertIn("kraken", self.asked)
        self.assertNotEqual(self.p.choose(NOW + 900)[0], "nodo")
        self.assertNotEqual(got["sats_per_xmr"], 660000)
        self.assertEqual(self.events[-1][0], False)
        st = self.p.node_state(NOW + 900)
        self.assertFalse(st["ok"])
        self.assertTrue(st["using"])
        self.assertEqual(self.p.backup["sent"], ["panel"])
        self.make()                                # el panel se reinicia: ni pierde la cuenta ni repite el aviso
        self.assertEqual(self.p.backup, {"since": NOW + 900, "sent": ["panel"]})
        self.status, self.body = 200, doc(at=NOW + 950)
        got = self.turn(NOW + 960)
        self.assertEqual((got["sats_per_xmr"], self.events[-1]), (660000, (True, None)))
        self.assertIsNone(self.p.backup)
        self.turn(NOW + 1300)
        self.assertFalse(set(self.asked) & set(PR.SOURCES))   # en cuanto vuelve, se deja de preguntar

    def test_a_node_stuck_on_an_old_price_expires(self):
        self.turn(NOW)
        self.turn(NOW + 1000)
        self.assertEqual(self.status, 200)
        self.assertNotEqual(self.p.choose(NOW + 1000)[0], "nodo")

    def test_order_of_the_backup(self):
        self.p.set_sources_conf(["wagyu", "kraken", "url", "coingecko", "changenow"], ["kraken"])
        self.assertEqual(self.p.sources_conf()["order"][:2], ["nodo", "wagyu"])
        self.status = 404
        self.turn(NOW)
        self.assertEqual(self.p.choose(NOW)[0], "wagyu")
        self.assertNotIn("kraken", self.asked)

    def test_everything_down_gives_no_fresh_price(self):
        self.turn(NOW)
        self.status, self.gecko_ok, self.others = 500, False, dict.fromkeys(self.others)
        got = self.turn(NOW + 4000)
        self.assertEqual(got["observed_at"], NOW - 60)   # viejo: el atomic_xmr lo rechaza por su validez
        self.assertFalse(self.p.node_ok(NOW + 4000))


class Jump(Base):
    def test_not_used_until_a_backup_agrees(self):
        self.turn(NOW)
        self.body = doc(0.0040, NOW + 200)          # un 40 % menos: sería vender barato
        got = self.turn(NOW + 200)
        self.assertGreater(got["sats_per_xmr"], 640000)
        self.assertIsNotNone(self.p.node_hold)
        self.assertIn("kraken", self.asked)
        self.assertNotEqual(self.p.choose(NOW + 200)[0], "nodo")
        # Repetirlo no basta mientras haya respaldo que diga otra cosa.
        for i in range(2, 8):
            self.body = doc(0.0040, NOW + 200 * i)
            self.turn(NOW + 200 * i)
        self.assertIsNotNone(self.p.node_hold)
        # El mercado sí ha caído: el respaldo coincide y se acepta.
        self.others = {k: 401000 for k in self.others}
        for s in self.p.src_st.values():
            s["next"] = 0
        self.p.st["markets_at"] = 0
        self.p.feed = {}
        self.body = doc(0.0040, NOW + 1800)
        self.p.node_st["next"] = 0
        got = self.turn(NOW + 1800)
        self.assertIsNone(self.p.node_hold)
        self.assertEqual(got["sats_per_xmr"], 400000)

    def test_without_backup_it_needs_several_readings(self):
        self.gecko_ok, self.others = False, dict.fromkeys(self.others)
        self.turn(NOW)
        for i, held in ((1, True), (2, True), (3, False)):
            self.body = doc(0.0050, NOW + 200 * i)
            self.turn(NOW + 200 * i)
            self.assertEqual(bool(self.p.node_hold), held, i)
        self.assertEqual(self.p.sample("nodo")["sats"], 500000)

    def test_a_glitch_goes_away(self):
        self.turn(NOW)
        self.body = doc(0.0040, NOW + 200)
        self.turn(NOW + 200)
        self.body = doc(0.0065, NOW + 400)
        got = self.turn(NOW + 400)
        self.assertEqual((got["sats_per_xmr"], self.p.node_hold), (650000, None))


class Off(Base):
    def test_without_node_nothing_changes(self):
        self.url = None
        self.turn(NOW)
        self.assertEqual(self.p.sources_conf()["order"], PR.ALL_SOURCES)
        self.assertNotIn("nodo", self.p.intervals())
        self.assertIsNone(self.p.node_state(NOW))
        self.assertTrue(set(self.asked) >= set(PR.SOURCES))
        self.assertEqual(self.events, [])

    def test_can_be_turned_off_and_is_always_first(self):
        self.p.set_sources_conf([*PR.ALL_SOURCES, "nodo"], ["nodo"])
        self.assertEqual(self.p.sources_conf()["order"][0], "nodo")
        self.turn(NOW)
        self.assertNotIn("/api/prices.json", self.asked)
        self.assertNotEqual(self.p.choose(NOW)[0], "nodo")
        self.assertEqual(self.events, [])

    def test_another_node_does_not_use_the_old_price(self):
        self.turn(NOW)
        self.url = self.url.replace("127.0.0.1", "localhost")
        self.assertIsNone(self.p.sample("nodo"))
        self.assertFalse(self.p.node_ok(NOW))


if __name__ == "__main__":
    unittest.main()
