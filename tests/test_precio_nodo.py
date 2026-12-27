"""Todos los precios desde el nodo-cripto (precios.py): lectura, orden entre sus exchanges y swaps, saltos bruscos, caída hasta
que caduca y vuelta a las fuentes propias. El nodo es un servidor local de mentira; pedir algo a un exchange hace fallar la prueba."""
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


def doc(at=NOW - 60, drop=(), **prices):
    """El ejemplo con todo recogido a la hora «at»; kraken=0.007 cambia el XMR/BTC de esa fuente (None: sin precio)."""
    d = copy.deepcopy(DOC)
    for p in [*d["prices"].values(), *d["swaps"], *(x for x in d["sources"] if x["updated"])]:
        p["updated"] = iso(at)
    d["sources"] = [x for x in d["sources"] if x["id"] not in drop]
    for x in d["sources"]:
        if x["id"] in prices:
            x["prices"] = {"xmr_btc": prices[x["id"]]} if prices[x["id"]] else {}
    return d


def by_id(rows):
    return {x["id"]: x for x in rows}


class Parse(unittest.TestCase):
    def test_document(self):
        r = PR.parse_node(DOC, NOW)
        self.assertEqual((r["connection"], r["every"], r["schema"], r["generated"], r["next"]), ("tor", 300, 1, NOW, NOW + 240))
        self.assertEqual({k: r["pairs"]["xmr_btc"][k] for k in ("price", "source", "at")}, {"price": 0.0066, "source": "kraken", "at": NOW - 60})
        self.assertEqual(r["pairs"]["xmr_btc"]["across"], {"n": 3, "max": {"price": 0.00663, "source": "nonkyc"},
                                                           "min": {"price": 0.00658, "source": "coingecko"}, "pct": 0.76})
        x = by_id(r["sources"])
        self.assertEqual((x["kraken"]["sats"], x["kraken"]["custom"], x["kraken"]["every"], x["kraken"]["priority"]), (660000, True, 120, 1))
        self.assertEqual((x["nonkyc"]["sats"], x["nonkyc"]["computed"]), (663000, True))   # XMR/USD ÷ BTC/USD
        self.assertEqual((x["wagyu"]["sats"], x["wagyu"]["swap"]), (655000, True))
        self.assertEqual([k for k, v in x.items() if not v["xmr"]], ["bitstamp", "coinbase"])
        self.assertEqual((x["bitstamp"]["error"], x["coinbase"]["active"], x["coinbase"]["at"]), ("HTTP 403", False, None))
        self.assertEqual((r["swaps"][0]["sell"], r["swaps"][0]["buy"]), (0.00655, 150.1))

    def test_missing_or_wrong_fields_are_never_zero(self):
        d = doc()
        d.update(connection="x", interval_seconds="x", next_update=None, generated=5, swaps=[{"id": "w", "sell_xmr": None}, 3, None], schema="z")
        d["prices"].update(xmr_btc={"price": None}, btc_eur=None, xmr_eur={"price": True, "updated": iso(NOW)}, raro="x")
        d["sources"] = [None, 5, {}, {"id": "<b>"}, {"id": "a", "prices": None, "pairs": None, "website": "javascript:alert(1)", "interval_minutes": -1},
                        {"id": "b", "prices": {"xmr_btc": "0.006", "btc_eur": 0}, "updated": iso(NOW + 9999)}, {"id": "b"},
                        {"id": "c", "prices": {"xmr_btc": 5}}, {"id": "d", "prices": {"xmr_btc": -1, "xmr_eur": 1e400}}]
        r = PR.parse_node(d, NOW)
        self.assertEqual((r["connection"], r["every"], r["next"], r["schema"]), (None, PR.SOURCE_EVERY, None, 1))
        self.assertFalse({"xmr_btc", "btc_eur", "xmr_eur"} & set(r["pairs"]))
        self.assertEqual([(x["id"], x["sats"], x["at"], x["web"]) for x in r["sources"]],
                         [("a", None, None, None), ("b", None, None, None), ("c", None, None, None), ("d", None, None, None)])
        self.assertEqual((len(r["swaps"]), r["swaps"][0]["sell"], r["swaps"][0]["name"]), (1, None, "w"))
        for bad in ({}, [], None, {"prices": []}):
            with self.assertRaisesRegex(PR.FetchError, "formato"):
                PR.parse_node(bad, NOW)


class Base(unittest.TestCase):
    node_only = True   # pedir algo a CoinGecko, un exchange o la URL propia hace fallar la prueba

    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store, self.file = DB.Store(d / "h.sqlite3"), d / "p.json"
        self.body, self.status, self.read, self.direct, self.events, self.new = doc(), 200, [], [], [], []
        case = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                case.read.append(self.path)
                out = case.body
                if "/history" in self.path:
                    pair = self.path.split("pair=")[1].split("&")[0]
                    out = {"series": [{"source": "kraken", "pair": pair, "points": [[(NOW - 7200) * 1000, 300], [(NOW - 3600) * 1000, 310], ["x", 1], [5]]},
                                      {"source": "kraken", "pair": "otro", "points": []}, None]}
                elif "/extremes" in self.path:
                    out = {"extremes": {"xmr_btc": [{"source": "kraken", "max": [(NOW - 60) * 1000, 0.0067], "min": [(NOW - 90) * 1000, 0.0064]},
                                                    {"source": "x", "max": None}], "xmr_eur": None}}
                self.send_response(case.status)
                self.end_headers()
                self.wfile.write(json.dumps(out).encode())
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_port}/api/prices.json"
        self.make()

    def tearDown(self):
        if self.node_only:
            self.assertEqual(self.direct, [], "con el nodo no se pide nada a nadie más")

    def make(self):
        self.p = PR.Prices(self.store, lambda: (None, "directo"), self.gecko, self.file, fetch_source=self.source, fetch_url=self.own,
                           node_url=lambda: self.url, on_node=self.on_node, on_node_new=self.new.append)

    def on_node(self, ok, st):
        self.events.append((ok, st.get("expired")))
        if not ok and "panel" not in st["sent"]:
            st["sent"].append("panel")

    def gecko(self, path, proxy=None):
        self.direct.append("coingecko")
        if "markets" not in path:
            return {"prices": []}
        return [{"id": "bitcoin", "current_price": 40000, "market_cap": 9, "last_updated": iso(self.now)},
                {"id": "monero", "current_price": 260, "market_cap": 5, "last_updated": iso(self.now)}]

    def source(self, name, proxy=None):
        self.direct.append(name)
        return 650000

    def own(self, url, proxy=None):
        self.direct.append("url")
        return {"sats_per_xmr": 640000, "observed_at": self.now}

    def turn(self, now, force=False):
        """Una vuelta como la de Prices.loop, a la hora «now»."""
        self.now, self.read = now, []
        for f in (self.p.node_round, self.p.url_round, self.p.sources_round):
            f(now=now)
        self.p.round(force, now=now)
        self.p.node_tick(now)
        return json.loads(self.file.read_text()) if self.file.exists() else None

    def src(self):
        return self.p.node_state(self.now)["src"]


class Order(Base):
    def test_first_time_the_order_of_the_node(self):
        got = self.turn(NOW)
        self.assertEqual((got["sats_per_xmr"], got["observed_at"], got["source"]), (660000, NOW - 60, "nodo"))
        self.assertEqual(self.p.node_conf(), {"order": ["kraken", "coingecko", "nonkyc", "wagyu", "changenow"], "off": [], "new": [], "saved": False})
        ns = self.p.node_sources(NOW)
        self.assertEqual([x["id"] for x in ns["list"] if x["chosen"]], ["kraken"])
        self.assertEqual([x["id"] for x in ns["others"]], ["bitstamp", "coinbase"])
        self.assertEqual((ns["median"], by_id(ns["list"])["wagyu"]["deviation"]), (660000, -0.76))

    def test_the_chosen_one_is_published_at_once(self):
        self.turn(NOW)
        self.p.set_node_conf(["nonkyc", "wagyu", "kraken", "coingecko", "changenow"], ["nonkyc"], NOW)
        got = json.loads(self.file.read_text())   # el primero está desactivado: el swap, por lo que paga por vender
        self.assertEqual((got["sats_per_xmr"], self.src(), self.p.node_state(NOW)["swap"]), (655000, "wagyu", True))
        self.make()                               # se guarda
        self.assertEqual(self.p.node_conf()["order"][:2], ["nonkyc", "wagyu"])
        self.p.set_node_conf(now=NOW)             # y se puede volver al orden del nodo
        self.assertEqual((self.src(), self.p.node_conf()["saved"]), ("kraken", False))

    def test_old_or_missing_price_goes_to_the_next(self):
        self.turn(NOW)
        d = doc(NOW + 1000)
        by_id(d["sources"])["kraken"]["updated"] = iso(NOW - 60)
        self.body = d
        self.assertEqual((self.turn(NOW + 1060)["sats_per_xmr"], self.src()), (658000, "coingecko"))
        self.body = doc(NOW + 1200, kraken=None, coingecko=None)
        self.assertEqual((self.turn(NOW + 1260)["sats_per_xmr"], self.src()), (663000, "nonkyc"))
        self.body = doc(NOW + 1400)                # vuelve la preferida
        self.turn(NOW + 1460)
        self.assertEqual((self.src(), self.events), ("kraken", []))

    def test_a_source_disabled_on_the_node_is_not_used(self):
        by_id(self.body["sources"])["kraken"]["active"] = False
        self.turn(NOW)
        self.assertEqual(self.src(), "coingecko")

    def test_a_new_source_enters_last_and_disabled(self):
        self.body = doc(drop=("coingecko",))
        self.turn(NOW)
        self.p.set_node_conf(["nonkyc", "kraken", "wagyu", "changenow"], ["wagyu"], NOW)
        self.assertEqual(self.new, [])
        self.body = doc(NOW + 200)
        self.turn(NOW + 200)
        self.turn(NOW + 400)
        c = self.p.node_conf()
        self.assertEqual((c["order"][-1], c["new"], c["off"], self.new), ("coingecko", ["coingecko"], ["coingecko", "wagyu"], [["CoinGecko"]]))
        self.p.set_node_conf(c["order"], ["wagyu"], NOW + 400)
        self.assertEqual((self.p.node_conf()["new"], self.p.node_conf()["off"]), ([], ["wagyu"]))
        self.body = doc(NOW + 600, drop=("wagyu",))   # una que se va y vuelve conserva su sitio
        self.turn(NOW + 600)
        self.p.set_node_conf(["kraken", "nonkyc", "changenow", "coingecko"], [], NOW + 600)
        self.body = doc(NOW + 800)
        self.turn(NOW + 800)
        self.assertEqual((self.p.node_conf()["order"][-1], self.p.node_conf()["off"], self.p.node_conf()["new"]), ("wagyu", ["wagyu"], []))

    def test_bad_orders_are_rejected(self):
        self.turn(NOW)
        for order, off in ((["kraken", "kraken"], []), (["otro"], []), ([], []), ("kraken", []), (["kraken"], ["wagyu"]), (["kraken"], ["kraken"]), (["kraken"], None)):
            with self.subTest(order=order), self.assertRaises(PR.SourcesError):
                self.p.set_node_conf(order, off, NOW)
        self.assertFalse(self.p.node_conf()["saved"])

    def test_node_without_details_uses_its_price(self):
        del self.body["sources"]
        got = self.turn(NOW)
        self.assertEqual((got["sats_per_xmr"], self.p.node_conf()["order"], self.p.node_ok(NOW)), (660000, [], True))
        self.assertEqual(self.p.cards(NOW)["xmr"][0]["sats"], 660000)


class SwapWay(Base):
    ORDER = ["wagyu", "changenow", "kraken", "coingecko", "nonkyc"]

    def quote(self, d, k, **change):
        """Cambia lo que trae un swap: sell/buy en «swaps» y sus pares en «sources»; None lo quita."""
        w, x = by_id(d["swaps"])[k], by_id(d["sources"])[k]
        for way, v in change.items():
            field, sub, pair = {"sell": ("sell_xmr", "btc_per_xmr", "xmr_btc"), "buy": ("buy_xmr", "xmr_per_btc", "btc_xmr")}[way]
            w[field] = {sub: v} if v else None
            x["prices"][pair] = v
        return d

    def test_both_ways(self):
        self.turn(NOW)
        self.p.set_node_conf(self.ORDER, [], NOW)
        st = self.p.node_state(NOW)
        self.assertEqual((self.p.swap_dir(), st["sats"], st["way"], st["from"]), ("sell", 655000, "sell", "Wagyu · 1 XMR → BTC"))   # como hasta ahora
        self.p.set_swap_dir("buy", NOW)
        got, st = json.loads(self.file.read_text()), self.p.node_state(NOW)
        self.assertEqual((got["sats_per_xmr"], got["observed_at"]), (666223, NOW - 60))   # 1 ÷ 150,1
        self.assertEqual((st["ok"], st["way"], self.p.offer_timing(NOW)["label"]), (True, "buy", "Wagyu · 1 BTC → XMR (nodo-cripto)"))
        ns = self.p.node_sources(NOW)
        w, c = (by_id(ns["list"])[k] for k in ("wagyu", "changenow"))
        self.assertEqual((ns["swap_dir"], w["chosen"], w["sats"], c["sats"], w["deviation"]), ("buy", True, 666223, 670241, 0.94))   # vale para todos
        self.assertEqual(w["ways"], {"sell": {"sats": 655000, "btc": "0.00655000", "raw": 0.00655}, "buy": {"sats": 666223, "btc": "0.00666223", "raw": 150.1}})
        self.assertNotIn("way", by_id(ns["list"])["kraken"])
        self.assertIn("1 BTC → XMR", by_id(self.p.cards(NOW)["xmr"])["wagyu"]["note"])
        self.make()                                # se guarda en la base de datos del panel, que va en los backups
        self.assertEqual((self.p.swap_dir(), self.p.node_ok(NOW)), ("buy", True))
        self.p.set_node_conf(now=NOW)              # volver al orden del nodo no la cambia
        self.assertEqual(self.p.swap_dir(), "buy")

    def test_a_missing_way_is_not_replaced_by_the_other(self):
        self.quote(self.body, "wagyu", buy=None)
        self.turn(NOW)
        self.p.set_node_conf(self.ORDER, [], NOW, "buy")
        self.assertEqual((self.p.node_state(NOW)["sats"], self.src()), (670241, "changenow"))
        w = by_id(self.p.node_sources(NOW)["list"])["wagyu"]
        self.assertEqual((w["sats"], w["btc"], w["fresh"], w["recent"], w["ways"]["sell"]["sats"]), (None, None, False, True, 655000))
        for bad in (None, 0, -5, "150", 1e-320, 1e9):
            d = doc(NOW + 100)
            by_id(d["swaps"])["wagyu"]["buy_xmr"] = {"xmr_per_btc": bad}
            by_id(d["swaps"])["changenow"]["buy_xmr"] = {}
            self.body = d
            with self.subTest(bad=bad):
                self.p.node_st["next"] = 0
                self.assertEqual((self.turn(NOW + 100)["sats_per_xmr"], self.src()), (660000, "kraken"))
        self.body = self.quote(doc(NOW + 200), "wagyu", sell=None)   # y al revés
        self.p.set_swap_dir("sell", NOW + 100)
        self.p.node_st["next"] = 0
        self.turn(NOW + 200)
        self.assertEqual((self.p.node_state(NOW + 200)["sats"], self.src()), (652000, "changenow"))

    def test_only_swaps_without_that_way(self):
        for k in ("wagyu", "changenow"):
            self.quote(self.body, k, buy=None)
        self.turn(NOW)
        self.p.set_node_conf(self.ORDER, ["kraken", "coingecko", "nonkyc"], NOW)
        self.p.set_swap_dir("buy", NOW)
        self.turn(NOW)                             # sin otra fuente: el último, que es de la otra dirección, no cuenta como válido
        st = self.p.node_state(NOW)
        self.assertEqual((st["ok"], st["way"], st["sats"], self.events), (False, "sell", 655000, [(False, False)]))
        self.assertFalse(any(x["chosen"] for x in self.p.node_sources(NOW)["list"]))

    def test_what_the_previous_version_saved(self):
        self.turn(NOW)
        self.p.set_node_conf(self.ORDER, [], NOW)
        old = {k: v for k, v in self.p.node_sample.items() if k != "way"}
        self.store.set_meta("precio_nodo", old)
        self.make()
        self.assertEqual((self.p.node_ok(NOW), self.p.node_state(NOW)["way"]), (True, "sell"))
        del self.body["swaps"]                     # sin «swaps»: los mismos precios, por pares
        self.p.set_swap_dir("buy", NOW)
        self.turn(NOW)
        self.assertEqual(self.p.node_state(NOW)["sats"], 666223)

    def test_history_and_extremes_follow_the_way(self):
        asked = []
        self.p.fetch_history = lambda url, pair, rng, src: asked.append(pair) or {src: [[NOW - 60, 150.0 if pair == "btc_xmr" else 0.0065]]}
        self.p.fetch_extremes = lambda url, r: {"xmr_btc": {"wagyu": {"max": [1, 0.0066], "min": [2, 0.0064]}, "kraken": {"max": [1, 0.0067], "min": [2, 0.0063]}},
                                                "btc_xmr": {"wagyu": {"max": [3, 160.0], "min": [4, 125.0]}}}
        self.turn(NOW)
        self.assertEqual(self.p.node_history("wagyu", "7d")["points"], [[NOW - 60, 0.0065]])
        self.p.set_swap_dir("buy", NOW)
        self.assertEqual(self.p.node_history("wagyu", "7d")["points"], [[NOW - 60, 1 / 150]])
        self.assertEqual(self.p.node_history("kraken", "7d")["points"], [[NOW - 60, 0.0065]])
        self.assertEqual([p for p in asked if p.startswith(("xmr_btc", "btc_xmr"))], ["xmr_btc", "btc_xmr", "xmr_btc"])
        ex = self.p.node_sources(NOW)["extremes"]["24h"]
        self.assertEqual((ex["wagyu"], ex["kraken"]["max"]), ({"max": [4, 0.008], "min": [3, 0.00625]}, [1, 0.0067]))

    def test_unknown_way_changes_nothing(self):
        self.turn(NOW)
        for bad in ("x", "", 5, [], {}):
            with self.subTest(bad=bad):
                with self.assertRaises(PR.SourcesError):
                    self.p.set_swap_dir(bad, NOW)
                with self.assertRaises(PR.SourcesError):
                    self.p.set_node_conf(self.ORDER, [], NOW, bad)
        self.assertEqual((self.p.swap_dir(), self.p.node_conf()["saved"]), ("sell", False))


class Everything(Base):
    def test_market_and_cards_come_from_the_node(self):
        self.p.set_url_conf("https://precio.example/x", 900)
        self.turn(NOW, force=True)
        d = self.p.data("7d", now=NOW)
        self.assertEqual((d["coins"]["xmr"]["price"], d["coins"]["btc"]["price"]), (330.25, 50000.5))
        self.assertNotIn("market_cap", d["coins"]["xmr"])
        self.assertEqual((d["coins"]["xmrbtc"]["high24"], d["coins"]["xmrbtc"]["low30"]), (0.0067, 0.0064))
        self.assertGreaterEqual(len(d["series"]["xmr"]), 2)      # con lo que tenía guardado el nodo
        c = d["cards"]
        self.assertEqual([x["id"] for x in c["xmr"]], ["kraken", "coingecko", "nonkyc", "wagyu", "changenow"])
        self.assertEqual((c["offer"]["label"], c["chosen"]), ("Kraken (nodo-cripto)", "kraken"))
        s = self.p.sources_data(NOW)
        self.assertEqual((s["sources"], s["chosen"]), ([], "nodo"))   # las propias, ni se enseñan
        self.assertEqual(self.p.node_history("kraken", "7d")["points"], [[NOW - 7200, 300], [NOW - 3600, 310]])
        for bad in (("otro", "7d"), ("kraken", "5y")):
            with self.assertRaises(PR.SourcesError):
                self.p.node_history(*bad)

    def test_down_until_it_expires_then_back(self):
        self.turn(NOW)
        self.status = 500
        self.turn(NOW + 600)
        self.assertEqual((self.p.node_ok(NOW + 600), self.events), (True, []))
        got = self.turn(NOW + 1200)                # ya no es reciente: se avisa, pero se sigue con él
        st = self.p.node_state(NOW + 1200)
        self.assertEqual((got["sats_per_xmr"], got["observed_at"], st["ok"], st["expired"], st["expires"]), (660000, NOW - 60, False, False, NOW + 3540))
        self.assertEqual(self.events, [(False, False)])
        self.make()                                # el panel se reinicia: ni pierde la cuenta ni repite el aviso
        self.assertEqual(self.p.node_down, {"since": NOW + 1200, "sent": ["panel"]})
        got = self.turn(NOW + 4000)                # caducado: el atomic_xmr lo rechaza por su hora
        self.assertEqual((got["observed_at"], self.p.node_state(NOW + 4000)["expired"]), (NOW - 60, True))
        self.status, self.body = 200, doc(NOW + 4100)
        got = self.turn(NOW + 4160)
        self.assertEqual((got["observed_at"], self.events[-1], self.p.node_down), (NOW + 4100, (True, None), None))

    def test_price_collection_off_says_so(self):
        self.turn(NOW)
        self.body = {**doc(), "connection": "off"}
        self.turn(NOW + 2000)
        self.assertIn("apagada", self.p.node_state(NOW + 2000)["error"])

    def test_never_read(self):
        self.status = 404
        self.assertIsNone(self.turn(NOW))
        d = self.p.data("7d", now=NOW)
        self.assertEqual((d["cards"]["xmr"], d["node"]["expired"], d["node"]["expires"]), ([], True, None))
        self.assertIsNone(self.p.sources_data(NOW)["node_sources"])


class Jump(Base):
    def test_a_wrong_source_is_skipped(self):
        self.turn(NOW)
        self.body = doc(NOW + 200, kraken=0.0040)   # un 40 % menos solo en una: sería vender barato
        got = self.turn(NOW + 200)
        self.assertEqual((got["sats_per_xmr"], self.src()), (658000, "coingecko"))
        self.assertTrue(by_id(self.p.node_sources(NOW + 200)["list"])["kraken"]["jump"])

    def test_the_whole_market_moves(self):
        self.turn(NOW)
        self.body = doc(NOW + 200, kraken=0.0050, coingecko=0.00501, nonkyc=0.00499)
        self.assertEqual((self.turn(NOW + 200)["sats_per_xmr"], self.p.node_hold), (500000, None))

    def test_alone_it_needs_several_readings(self):
        off = ("coingecko", "nonkyc", "wagyu", "changenow")
        self.body = doc(drop=off)
        self.turn(NOW)
        for i, held in ((1, True), (2, True), (3, False)):
            self.body = doc(NOW + 200 * i, off, kraken=0.0050)
            got = self.turn(NOW + 200 * i)
            self.assertEqual((bool(self.p.node_hold), got["sats_per_xmr"]), (held, 660000 if held else 500000), i)

    def test_a_glitch_goes_away(self):
        self.body = doc(drop=("coingecko", "nonkyc", "wagyu", "changenow"))
        self.turn(NOW)
        self.body = doc(NOW + 200, ("coingecko", "nonkyc", "wagyu", "changenow"), kraken=0.0040)
        self.turn(NOW + 200)
        self.assertIsNotNone(self.p.node_hold)
        self.body = doc(NOW + 400, kraken=0.0065)
        self.assertEqual((self.turn(NOW + 400)["sats_per_xmr"], self.p.node_hold), (650000, None))

    def test_disagreeing_forever_does_not_get_stuck(self):
        self.turn(NOW)
        for i in range(1, 25):
            self.body = doc(NOW + 200 * i, ("nonkyc", "wagyu", "changenow"), kraken=0.0050, coingecko=0.0080)
            got = self.turn(NOW + 200 * i)
            if NOW + 200 * i - (NOW - 60) <= 3600:
                self.assertEqual(got["sats_per_xmr"], 660000)
        self.assertEqual(got["sats_per_xmr"], 500000)


class Own(Base):
    node_only = False

    def test_without_node_nothing_changes(self):
        self.url = None
        self.turn(NOW)
        self.assertEqual(self.p.sources_conf()["order"], PR.ALL_SOURCES)
        self.assertNotIn("nodo", self.p.intervals())
        self.assertIsNone(self.p.node_state(NOW))
        self.assertTrue(set(self.direct) >= set(PR.SOURCES) | {"coingecko"})
        self.assertEqual((self.events, len(self.p.sources_data(NOW)["sources"])), ([], len(PR.ALL_SOURCES)))

    def test_turning_the_node_off_brings_back_the_own_sources_as_they_were(self):
        url, self.url = self.url, None
        mine = ["wagyu", "kraken", "url", "coingecko", "changenow"]
        self.p.set_sources_conf(mine, ["changenow"])
        self.p.set_url_conf("https://precio.example/x", 900)
        self.url = url
        self.turn(NOW)
        self.p.set_node_conf(["nonkyc", "kraken", "coingecko", "wagyu", "changenow"], [], NOW)
        self.assertEqual(self.direct, [])
        self.p.set_node(False)
        self.turn(NOW + 60)
        self.assertEqual(self.p.sources_conf(), {"order": mine, "off": ["changenow"]})
        self.assertEqual((self.p.url_conf()["url"], self.p.choose(NOW + 60)[0], self.read), ("https://precio.example/x", "wagyu", []))
        self.assertNotIn("changenow", self.direct)
        self.assertEqual(json.loads(self.file.read_text())["source"], "wagyu")
        self.p.set_sources_conf(["kraken", "wagyu", "url", "coingecko", "changenow"], [])   # guardar las propias no enciende el nodo
        self.assertIsNone(self.p.node_on())
        self.p.set_node(True)
        self.direct.clear()
        self.turn(NOW + 300)
        self.assertEqual((self.direct, self.src(), self.p.sources_conf()["order"][0]), ([], "nonkyc", "kraken"))

    def test_another_node_does_not_use_the_old_price(self):
        self.turn(NOW)
        self.url = self.url.replace("127.0.0.1", "localhost")
        self.assertIsNone(self.p.sample("nodo"))
        self.assertFalse(self.p.node_ok(NOW))


if __name__ == "__main__":
    unittest.main()
