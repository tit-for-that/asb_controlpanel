"""Estado → Precios: fuentes extra (Kraken, Wagyu, ChangeNOW), respaldo automático y precios viejos."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import datos as DB  # noqa: E402
import precios as PR  # noqa: E402

NOW = 1_800_000_000  # = 2027-01-15T08:00:00Z


def markets(btc=50000.0, xmr=330.0, updated="2027-01-15T08:00:00.000Z"):
    return [{"id": "bitcoin", "current_price": btc, "last_updated": updated},
            {"id": "monero", "current_price": xmr, "last_updated": updated}]


# Respuestas reales (recortadas) de cada API, 2026-12-05.
KRAKEN = {"result": {"XXMRXXBT": {"a": ["0.00588400", "1", "1.000"], "b": ["0.00586400", "2", "2.000"],
                                  "c": ["0.00588400", "0.01324756"], "o": "0.00616600"}}, "error": []}
WAGYU = {"toAmount": "570682", "fromAmount": "1000000000000", "fromAmountUsd": "250.25", "fromSymbol": "XMR",
         "toAmountUsd": "247.59", "toSymbol": "BTC", "feeFraction": 0, "integratorFee": None, "minDepositUsd": 25,
         "isXmrInput": True, "isXmrOutput": False}
CHANGENOW = {"estimatedAmount": 0.0058034, "transactionSpeedForecast": "1-15", "warningMessage": None}


class ParserTest(unittest.TestCase):
    def test_real_answers(self):
        self.assertEqual(PR.parse_kraken(KRAKEN), 588400)
        self.assertEqual(PR.parse_wagyu(WAGYU), 570682)
        self.assertEqual(PR.parse_changenow(CHANGENOW), 580340)
        self.assertEqual(PR.parse_changenow({"estimatedAmount": "0.0058034"}), 580340)

    def test_errors_say_why(self):
        cases = [
            (PR.parse_kraken, {"error": ["EQuery:Unknown asset pair"], "result": {}}, "Unknown asset pair"),
            (PR.parse_kraken, {"error": [], "result": {}}, "región"),
            (PR.parse_kraken, {"error": [], "result": {"X": {"a": []}}}, "último precio"),
            (PR.parse_kraken, [], "inesperada"),
            (PR.parse_wagyu, {"code": "not_found", "error": "Not found"}, "Not found"),
            (PR.parse_wagyu, {**WAGYU, "toSymbol": "ETH"}, "otro par"),
            (PR.parse_wagyu, {**WAGYU, "fromAmount": "1000"}, "otra cantidad"),
            (PR.parse_wagyu, {**WAGYU, "toAmount": "1.5"}, "toAmount"),
            (PR.parse_changenow, {"error": "pair_is_inactive", "message": "Pair is inactive"}, "inactive"),
            (PR.parse_changenow, {"estimatedAmount": None}, "estimatedAmount"),
            (PR.parse_changenow, {"estimatedAmount": True}, "estimatedAmount"),
            (PR.parse_changenow, {"estimatedAmount": "NaN"}, "numérico"),
            (PR.parse_changenow, {"estimatedAmount": 2}, "fuera de rango"),
            (PR.parse_kraken, {"error": [], "result": {"X": {"c": ["0", "1"]}}}, "fuera de rango"),
        ]
        for parse, answer, why in cases:
            with self.subTest(answer=answer), self.assertRaises(PR.FetchError) as cm:
                parse(answer)
            self.assertIn(why, str(cm.exception))

    def test_requests(self):
        seen = []

        def fake(host, path, proxy=None, method="GET", body=None, **kw):
            seen.append((host, path, method, body, proxy))
            return {"api.kraken.com": KRAKEN, "api.wagyu.xyz": WAGYU, "api.changenow.io": CHANGENOW}[host]

        with patch.object(PR, "https_json", fake):
            got = {k: PR.fetch_source(k, ("127.0.0.1", 9050)) for k in PR.SOURCES}
        self.assertEqual(got, {"kraken": 588400, "wagyu": 570682, "changenow": 580340})
        self.assertEqual(seen[0][:3], ("api.kraken.com", "/0/public/Ticker?pair=XMRXBT,XBTEUR,XMREUR", "GET"))
        self.assertEqual(seen[1][:3], ("api.wagyu.xyz", "/v2/swaps/quote", "POST"))
        self.assertEqual(seen[1][3]["fromAmount"], "1000000000000")
        self.assertEqual(seen[2][:3], ("api.changenow.io", "/v1/exchange-amount/1/xmr_btc", "GET"))
        self.assertTrue(all(s[4] == ("127.0.0.1", 9050) for s in seen))
        self.assertNotIn("api_key", json.dumps(seen))   # ninguna pide clave


    def test_kraken_euros_in_the_same_request(self):
        full = {"error": [], "result": {"XXBTZEUR": {"c": ["43500.00000", "0.01"]}, **KRAKEN["result"],
                                        "XXMRZEUR": {"c": ["319.21000", "0.5"]}}}
        self.assertEqual(PR.parse_kraken(full), 588400)   # el par XMR/BTC, aunque no venga el primero
        self.assertEqual(PR.parse_kraken_eur(full), {"btc": 43500.0, "xmr": 319.21})
        self.assertEqual(PR.parse_kraken_eur(KRAKEN), {})
        self.assertEqual(PR.parse_kraken_eur({"result": {"XXBTZEUR": {"c": ["nan"]}}}), {})
        seen = []

        def fake(host, path, proxy=None, method="GET", body=None, **kw):
            seen.append(path)
            return {"api.kraken.com": full, "api.wagyu.xyz": WAGYU, "api.changenow.io": CHANGENOW}[host]

        with patch.object(PR, "https_json", fake):
            self.assertEqual(PR.fetch_quote("kraken"), {"sats": 588400, "eur": {"btc": 43500.0, "xmr": 319.21}})
            self.assertEqual(PR.fetch_quote("wagyu"), {"sats": 570682, "eur": {}})
        self.assertEqual(len(seen), 2)   # una sola petición a Kraken

        def picky(host, path, proxy=None, method="GET", body=None, **kw):   # Kraken sin algún par en euros
            seen.append(path)
            return KRAKEN if path.endswith("=XMRXBT") else {"error": ["EQuery:Unknown asset pair"], "result": {}}

        seen.clear()
        with patch.object(PR, "https_json", picky):
            self.assertEqual(PR.fetch_quote("kraken"), {"sats": 588400, "eur": {}})
        self.assertEqual(seen, ["/0/public/Ticker?pair=XMRXBT,XBTEUR,XMREUR", "/0/public/Ticker?pair=XMRXBT"])


class FallbackTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = DB.Store(self.root / "d.sqlite")
        self.addCleanup(self.store.close)
        self.file = self.root / "coingecko-price.json"
        self.answers = {"kraken": 588400, "wagyu": 570682, "changenow": 580340}
        self.calls = []
        self.validity = 3600
        self.p = PR.Prices(self.store, proxy=lambda: None, fetch=lambda path, proxy=None: self.cg,
                           price_file=self.file, fetch_source=self.fetch, validity=lambda: self.validity)
        self.cg = markets(btc=50000.0, xmr=295.0)   # 590000 sats/XMR

    def fetch(self, name, proxy):
        self.calls.append(name)
        a = self.answers[name]
        if isinstance(a, Exception):
            raise a
        return a

    def published(self):
        return json.loads(self.file.read_text())

    def test_default_is_coingecko_then_the_rest(self):
        self.assertEqual(self.p.sources_conf()["order"], ["url", "coingecko", "kraken", "wagyu", "changenow"])
        self.assertEqual(self.p.sources_round(NOW), PR.SOURCE_EVERY)
        self.assertEqual(sorted(self.calls), ["changenow", "kraken", "wagyu"])
        self.assertEqual(self.published()["source"], "kraken")   # aún sin CoinGecko: la siguiente con precio
        self.p.fetch_markets(NOW)
        self.assertEqual(self.published(), {"sats_per_xmr": 590000, "observed_at": NOW, "source": "coingecko"})
        self.assertEqual(self.p.feed_ask(NOW + 5), ("0.00590000", 5))
        self.assertEqual(self.p.sources_round(NOW + 60), PR.SOURCE_EVERY - 60)   # aún no toca
        self.assertEqual(len(self.calls), 3)

    def test_stale_coingecko_falls_back_and_comes_back(self):
        self.p.fetch_markets(NOW)
        self.p.sources_round(NOW + 1700)
        self.assertEqual(self.published()["source"], "coingecko")    # 28 min: aún vale (cada 20 min: hasta 40)
        self.p.sources_round(NOW + 2500)
        self.assertEqual(self.published(), {"sats_per_xmr": 588400, "observed_at": NOW + 2500, "source": "kraken"})
        self.assertEqual(self.p.feed_status(NOW + 2500)["label"], "Kraken")
        self.answers["kraken"] = PR.FetchError("Kraken respondió 503")
        self.p.sources_round(NOW + 2800)
        self.p.sources_round(NOW + 4400)   # Kraken viejo (más de 30 min) y fallando: Wagyu
        self.assertEqual(self.published()["source"], "wagyu")
        self.cg = markets(btc=50000.0, xmr=295.0, updated="2027-01-15T09:14:10Z")   # NOW + 4450
        self.p.fetch_markets(NOW + 4460)
        self.assertEqual(self.published(), {"sats_per_xmr": 590000, "observed_at": NOW + 4450, "source": "coingecko"})

    def test_order_and_disabled_sources(self):
        self.p.fetch_markets(NOW)
        self.p.set_sources_conf(["changenow", "kraken", "coingecko", "url", "wagyu"], ["kraken", "wagyu"])
        self.p.sources_round(NOW)
        self.assertEqual(self.calls, ["changenow"])   # solo se piden las activadas
        self.assertEqual(self.published()["source"], "changenow")
        self.answers["changenow"] = PR.FetchError("ChangeNOW respondió 500")
        self.p.sources_round(NOW + 2500)
        self.assertEqual(self.published()["source"], "changenow")   # viejo, pero CoinGecko también
        self.cg = markets(btc=50000.0, xmr=295.0, updated="2027-01-15T08:41:40Z")   # NOW + 2500
        self.p.fetch_markets(NOW + 2500)
        self.assertEqual(self.published()["source"], "coingecko")
        self.p.set_sources_conf(off=[])                             # Kraken vuelve: se pide ya
        self.p.sources_round(NOW + 2510)
        self.assertEqual(self.published()["source"], "kraken")

    def test_nothing_fresh_keeps_the_first_and_says_so(self):
        self.p.fetch_markets(NOW)
        d = self.p.sources_data(NOW + 7200)
        self.assertEqual(d["chosen"], "coingecko")
        self.assertIn("ninguna fuente tiene un precio reciente", d["why"])
        self.assertTrue(d["sources"][1]["stale"])

    def test_asb_validity_caps_staleness(self):
        self.validity = 300
        self.p.fetch_markets(NOW)
        self.p.sources_round(NOW + 400)
        self.assertEqual(self.published()["source"], "kraken")   # CoinGecko de hace 400 s no le vale al atomic_xmr

    def test_url_source_first_when_set(self):
        self.p.fetch_url = lambda url, proxy: {"sats_per_xmr": 600000, "observed_at": NOW}
        self.p.fetch_markets(NOW)
        self.p.set_url_conf("https://precio.example/p.json", 60)
        self.p.url_round(NOW)
        self.assertEqual(self.published()["source"], "https://precio.example")
        self.p.set_sources_conf(["coingecko", "url", "kraken", "wagyu", "changenow"])
        self.assertEqual(self.published()["source"], "coingecko")

    def test_spread_and_warning(self):
        self.p.fetch_markets(NOW)
        self.p.sources_round(NOW)
        d = self.p.sources_data(NOW)
        by = {r["id"]: r for r in d["sources"]}
        self.assertEqual(d["median_sats"], (580340 + 588400) / 2)
        self.assertAlmostEqual(by["coingecko"]["deviation"], round((590000 / d["median_sats"] - 1) * 100, 2))
        self.assertIsNone(by["url"]["deviation"])
        self.assertIsNone(d["warning"])
        self.cg = markets(btc=50000.0, xmr=330.0)   # 660000: un 12 % por encima
        self.p.fetch_markets(NOW + 10)
        d = self.p.sources_data(NOW + 10)
        self.assertIn("CoinGecko", d["warning"])
        self.assertIn("mediana", d["warning"])
        self.assertEqual(d["sources"][1]["btc_per_xmr"], "0.00660000")

    def test_samples_survive_a_restart(self):
        self.p.sources_round(NOW)
        again = PR.Prices(self.store, proxy=lambda: None, price_file=self.file)
        self.assertEqual(again.sample("kraken"), {"sats": 588400, "at": NOW})
        self.file.unlink()
        again.publish_price(NOW + 10)   # al arrancar el panel se vuelve a escribir el archivo
        self.assertEqual(self.published()["source"], "kraken")

    def test_cards_for_the_balance_cards(self):
        self.answers["kraken"] = {"sats": 588400, "eur": {"btc": 50200.0, "xmr": 296.0}}
        self.p.fetch_markets(NOW)
        self.p.sources_round(NOW)
        c = self.p.cards(NOW + 60)
        self.assertEqual([r["id"] for r in c["xmr"]], ["coingecko", "kraken", "wagyu", "changenow"])   # sin URL: no sale
        x = {r["id"]: r for r in c["xmr"]}
        self.assertEqual((x["coingecko"]["eur"], x["coingecko"]["btc"], x["coingecko"]["eur_direct"]), (295.0, "0.00590000", True))
        self.assertEqual((x["kraken"]["eur"], x["kraken"]["eur_direct"]), (296.0, True))
        self.assertEqual((x["wagyu"]["eur"], x["wagyu"]["eur_direct"]), (round(0.00570682 * 50000, 2), False))
        self.assertTrue(x["coingecko"]["chosen"])
        self.assertFalse(any(r["chosen"] for r in c["xmr"][1:]))
        self.assertEqual(x["wagyu"]["age"], 60)
        self.assertFalse(x["wagyu"]["stale"])
        self.assertEqual([(r["id"], r["eur"]) for r in c["btc"]], [("coingecko", 50000.0), ("kraken", 50200.0)])
        self.assertEqual(c["ref"]["source"], "coingecko")
        # Desactivadas: no salen; con error y sin muestra: «sin datos» (eur None) y el error
        self.p.set_sources_conf(off=["wagyu", "kraken"])
        self.answers["changenow"] = PR.FetchError("ChangeNOW respondió 500")
        self.p.samples.pop("changenow")
        self.p.sources_round(NOW + 400)
        c = self.p.cards(NOW + 400)
        self.assertEqual([r["id"] for r in c["xmr"]], ["coingecko", "changenow"])
        self.assertEqual([r["id"] for r in c["btc"]], ["coingecko"])
        cn = c["xmr"][1]
        self.assertEqual((cn["eur"], cn["btc"], cn["error"]), (None, None, "ChangeNOW respondió 500"))
        # Viejo: CoinGecko de hace 2 h, y el atomic_xmr ya no lo usa si hay otra fuente reciente
        c = self.p.cards(NOW + 7200)
        self.assertTrue(c["xmr"][0]["stale"])
        self.assertTrue(c["btc"][0]["stale"])
        self.assertEqual(c["ref"]["source"], "coingecko")   # el único BTC/EUR que hay, aunque viejo
        self.assertIn("cards", self.p.data("24h", NOW))

    def test_offer_timing_for_tu_oferta(self):
        """«Tu oferta»: fecha del precio que lee el atomic_xmr (observed_at del archivo), cuándo se escribió, cada
        cuánto se pide su fuente y cuánto falta."""
        self.assertIsNone(self.p.cards(NOW)["offer"])   # sin ningún precio
        self.p.fetch_markets(NOW + 30)                  # CoinGecko: last_updated = NOW, pedido a NOW + 30
        o = self.p.cards(NOW + 90)["offer"]
        self.assertEqual(self.published()["observed_at"], NOW)
        self.assertEqual({k: o[k] for k in ("source", "label", "sats", "observed_at", "age", "published_at",
                                            "fetched_at", "every", "next_at", "next_in", "validity")},
                         {"source": "coingecko", "label": "CoinGecko", "sats": 590000, "observed_at": NOW, "age": 90,
                          "published_at": NOW + 30, "fetched_at": NOW + 30, "every": 1200, "next_at": NOW + 1230,
                          "next_in": 1140, "validity": 3600})
        self.assertEqual(self.p.cards(NOW + 1300)["offer"]["next_in"], -70)   # se pasó: «pendiente»
        # CoinGecko pidió esperar más que su intervalo: manda la espera
        self.p.st["retry_at"] = NOW + 2000
        self.assertEqual(self.p.cards(NOW + 90)["offer"]["next_at"], NOW + 2000)
        self.p.st["retry_at"] = 0
        # Kraken primero en la lista: el archivo pasa a Kraken, con su intervalo
        self.p.set_intervals({"kraken": 120})
        self.p.set_sources_conf(order=["kraken", "url", "coingecko", "wagyu", "changenow"])
        self.p.sources_round(NOW + 100)
        o = self.p.cards(NOW + 130)["offer"]
        self.assertEqual((o["source"], o["observed_at"], o["published_at"], o["every"], o["next_at"], o["next_in"]),
                         ("kraken", NOW + 100, NOW + 100, 120, NOW + 220, 90))
        # Panel recién arrancado (nada escrito todavía en este proceso): la fuente que se publicaría
        again = PR.Prices(self.store, proxy=lambda: None, price_file=None)
        o = again.cards(NOW + 130)["offer"]
        self.assertEqual((o["source"], o["observed_at"], o["published_at"], o["next_at"], o["next_in"]),
                         ("kraken", NOW + 100, None, None, None))

    def test_cards_kraken_without_euros_and_url(self):
        self.p.fetch_url = lambda url, proxy: {"sats_per_xmr": 600000, "observed_at": NOW}
        self.p.set_url_conf("https://precio.example/p.json", 60)
        self.p.url_round(NOW)
        self.p.sources_round(NOW)   # Kraken da solo el par XMR/BTC
        c = self.p.cards(NOW)
        self.assertEqual(c["btc"], [{"id": "coingecko", "label": "CoinGecko", "eur": None, "error": None, "at": None,
                                     "age": None, "stale_after": self.p.stale_after("coingecko"), "stale": False}])
        self.assertIsNone(c["ref"])
        x = {r["id"]: r for r in c["xmr"]}
        self.assertEqual(x["url"]["label"], "https://precio.example")
        self.assertTrue(x["url"]["chosen"])
        o = c["offer"]   # la URL propia: su etiqueta, su intervalo y su próxima consulta
        self.assertEqual((o["source"], o["label"], o["every"], o["next_at"], o["observed_at"]),
                         ("url", "https://precio.example", 60, NOW + 60, NOW))
        self.assertIsNone(x["url"]["eur"])   # sin BTC/EUR de referencia no hay euros
        self.assertEqual(x["kraken"]["btc"], "0.00588400")
        self.p.fetch_markets(NOW)
        self.assertEqual(self.p.cards(NOW)["xmr"][0]["eur"], 300.0)   # 0,006 × 50000 (de CoinGecko)

    def test_bad_conf(self):
        for order, off in ((["kraken"], None), (PR.ALL_SOURCES + ["kraken"], None), (None, ["coingecko"]),
                           (None, ["binance"]), ("kraken", None)):
            with self.subTest(order=order, off=off), self.assertRaises(PR.SourcesError):
                self.p.set_sources_conf(order, off)


class ActionTest(unittest.TestCase):
    def test_action_saves_and_logs(self):
        import panel as app
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = DB.Store(d / "d.sqlite")
        self.addCleanup(store.close)
        prices = PR.Prices(store, proxy=lambda: None, price_file=d / "coingecko-price.json")
        self.enterContext(patch.object(app, "HERE", d))
        self.enterContext(patch.object(app, "PRECIOS", prices))
        r = app.price_sources_action({"order": ["kraken", "url", "coingecko", "wagyu", "changenow"], "off": ["wagyu"]})
        self.assertIn("Kraken", r["message"])
        self.assertEqual(prices.sources_conf()["off"], ["wagyu"])
        self.assertIn("Wagyu (desactivada)", (d / "backups" / "cambios.log").read_text())
        with self.assertRaises(app.EditError):
            app.price_sources_action({"off": ["coingecko"]})

    def test_page_is_in_estado(self):
        root = Path(__file__).resolve().parents[1] / "panel"
        self.assertIn('["/precios", n("precios", "Precios")]', (root / "nav.js").read_text())
        import panel as app
        self.assertEqual(app.PAGES["/precios"], "precios.html")
        self.assertTrue((root / "precios.html").exists())


if __name__ == "__main__":
    unittest.main()
