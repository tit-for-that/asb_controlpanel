"""Swaps → XMR → BTC → Estadísticas (swap_stats.py y /api/swaps/estadisticas): periodo, tramos en hora local, KPIs con
el periodo anterior, precio del momento (guardado o «≈» del historial), gráficos, top de clientes y la tabla."""
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import datos as DB  # noqa: E402
import swap_stats as SST  # noqa: E402

NOW = 1_797_000_000            # 2026-12-11 14:40 UTC
H, DAY = 3600, 86400


def iso(t):
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S +00:00:00", time.gmtime(t))


def swap(sid, t, state="btc is redeemed", completed=True, btc=540_000, xmr=100_000_000_000, fee=1_000, peer="12D3KooWPeerA", dur=1800):
    """Un swap como lo da get_swaps, con su historial de estados (para la duración)."""
    hist = [{"state": "bitcoin lock transaction in mempool", "at": iso(t)}]
    if completed:
        hist.append({"state": state, "at": iso(t + dur)})
    return {"swap_id": sid, "start_date": iso(t), "state": state, "completed": completed, "btc_amount": btc, "xmr_amount": xmr,
            "exchange_rate": None, "btc_redeem_fee": fee, "peer_id": peer, "state_history": hist}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = DB.Store(self.tmp / "datos.sqlite")
        self.addCleanup(self.store.close)

    def add(self, *swaps, price=(90_000.0, 500.0)):
        self.store.save_swaps(list(swaps), now=NOW - 10)
        for s in swaps:
            if price:
                t = int(SST.PASOS.epoch(s["start_date"]))
                self.store.save_swap_price(s["swap_id"], t, price[0], price[1], t, t)

    def stats(self, **q):
        return SST.stats(self.store, {k: [str(v)] for k, v in q.items()}, now=NOW)


class OutcomeTest(unittest.TestCase):
    def test_resultados(self):
        o = SST.outcome
        self.assertEqual(o("btc is redeemed", True), "completado")
        self.assertEqual(o("btc is refunded", True), "reembolso")
        self.assertEqual(o("xmr is refunded", True), "reembolso")
        self.assertEqual(o("btc withheld", True), "reembolso")
        self.assertEqual(o("btc mercy confirmed", True), "reembolso")
        self.assertEqual(o("btc is punished", True), "castigo")
        self.assertEqual(o("btc is punishable", False), "en_curso")
        self.assertEqual(o("safely aborted", True), "abortado")
        self.assertEqual(o("xmr is locked", False), "en_curso")
        self.assertEqual(o("BtcRedeemed", True), "completado")


class RangeTest(unittest.TestCase):
    def test_presets_y_agrupacion_automatica(self):
        r = SST.parse_range({"p": ["24h"]}, [], NOW)
        self.assertEqual((r["hasta"] - r["desde"], r["group"]), (DAY, "hora"))
        self.assertEqual(r["prev"], (NOW - 2 * DAY, NOW - DAY))
        self.assertEqual(SST.parse_range({"p": ["7d"]}, [], NOW)["group"], "dia")
        self.assertEqual(SST.parse_range({"p": ["30d"]}, [], NOW)["group"], "dia")
        self.assertEqual(SST.parse_range({"p": ["90d"]}, [], NOW)["group"], "semana")
        self.assertEqual(SST.parse_range({"p": ["1y"]}, [], NOW)["group"], "semana")
        self.assertEqual(SST.parse_range({}, [], NOW)["p"], "30d")

    def test_todo_empieza_en_el_primer_swap_y_no_compara(self):
        rows = [{"t": NOW - 800 * DAY}, {"t": NOW - DAY}]
        r = SST.parse_range({"p": ["todo"]}, rows, NOW)
        self.assertEqual((r["desde"], r["group"], r["prev"]), (NOW - 800 * DAY, "mes", None))

    def test_rango_propio_en_hora_local(self):
        # 1–2 dic en Madrid (UTC+1): del 30 nov 23:00 UTC al 2 dic 23:00 UTC (hasta incluye todo el día)
        r = SST.parse_range({"desde": ["2026-12-01"], "hasta": ["2026-12-02"], "tz": ["60"]}, [], NOW)
        self.assertEqual(r["p"], "custom")
        self.assertEqual(r["desde"], 1_796_079_600)
        self.assertEqual(r["hasta"] - r["desde"], 2 * DAY)
        self.assertEqual(r["prev"], (r["desde"] - 2 * DAY, r["desde"]))
        with self.assertRaises(SST.BadRange):
            SST.parse_range({"desde": ["2026-12-05"], "hasta": ["2026-12-01"]}, [], NOW)
        with self.assertRaises(SST.BadRange):
            SST.parse_range({"desde": ["ayer"]}, [], NOW)
        with self.assertRaises(SST.BadRange):
            SST.parse_range({"p": ["1000d"]}, [], NOW)

    def test_demasiados_tramos_sube_de_agrupacion(self):
        r = SST.parse_range({"p": ["1y"], "g": ["hora"]}, [], NOW)
        self.assertEqual(r["group"], "dia")   # 8760 horas > 800 → días (365)
        self.assertEqual(SST.parse_range({"p": ["todo"], "g": ["dia"]}, [{"t": NOW - 1000 * DAY}], NOW)["group"], "semana")
        self.assertEqual(SST.parse_range({"p": ["7d"], "g": ["hora"]}, [], NOW)["group"], "hora")

    def test_tramos_en_hora_local(self):
        tz = 60
        t = 1_796_079_600   # 2026-12-01 00:00 en UTC+1 (30 nov 23:00 UTC)
        self.assertEqual(SST.bucket_start(t + 5 * H + 7, "dia", tz), t)
        self.assertEqual(SST.bucket_start(t + 5 * H + 7, "hora", tz), t + 5 * H)
        self.assertEqual(SST.bucket_start(t + 3 * DAY, "semana", tz), t - DAY)   # el 1 dic 2026 es martes: lunes 30 nov
        self.assertEqual(SST.bucket_start(t + 20 * DAY, "mes", tz), t)
        self.assertEqual(SST.next_bucket(t, "mes", tz), t + 31 * DAY)
        b = SST.buckets(t, t + 3 * DAY, "dia", tz)
        self.assertEqual(b, [t, t + DAY, t + 2 * DAY])


class StatsTest(Base):
    def test_kpis_y_comparacion_con_el_periodo_anterior(self):
        self.add(swap("a1", NOW - 2 * DAY, peer="P1", dur=1200),
                 swap("a2", NOW - 3 * DAY, peer="P2", xmr=200_000_000_000, btc=1_090_000, dur=2400),
                 swap("a3", NOW - 4 * DAY, state="btc is refunded", peer="P1"),
                 swap("a4", NOW - 5 * DAY, state="btc is punished", peer="P3"),
                 swap("a5", NOW - 3600, state="xmr is locked", completed=False, peer="P4"),
                 swap("old", NOW - 10 * DAY, peer="P1"))
        d = self.stats(p="7d")
        k = d["kpis"]
        self.assertEqual((k["total"], k["n_completado"], k["n_reembolso"], k["n_castigo"], k["n_en_curso"]), (5, 2, 1, 1, 1))
        self.assertEqual(k["xmr"], 300_000_000_000)
        self.assertEqual(k["btc_net"], 540_000 + 1_090_000 - 2_000)
        self.assertAlmostEqual(k["success"], 50.0)
        self.assertEqual(k["clients"], 4)
        self.assertAlmostEqual(k["eur"], 0.3 * 500)
        # beneficio: BTC recibido en € − XMR en €
        self.assertAlmostEqual(k["profit"], (1_628_000 / 1e8) * 90_000 - 0.3 * 500, places=6)
        self.assertAlmostEqual(k["spread"], ((1_630_000 / 1e8 * 90_000) / (0.3 * 500) - 1) * 100, places=6)
        self.assertEqual((k["dur_mean"], k["dur_median"]), (1800, 1800))
        self.assertFalse(k["approx"])
        self.assertEqual(d["prev"]["n_completado"], 1)   # «old», en los 7 días anteriores
        self.assertEqual(d["range"]["group"], "dia")
        self.assertEqual([s["swap_id"] for s in d["swaps"]], ["a5", "a1", "a2", "a3", "a4"])
        self.assertEqual(d["all_swaps"], 6)

    def test_precio_aproximado_del_historial_y_sin_precio(self):
        self.add(swap("s1", NOW - DAY), price=None)
        self.store.save_prices("btc", [(NOW - DAY + 300, 80_000.0)])
        self.store.save_prices("xmr", [(NOW - DAY + 300, 400.0)])
        self.add(swap("s2", NOW - 20 * DAY), price=None)   # sin historial cerca: sin €
        k = self.stats(p="30d")["kpis"]
        self.assertTrue(k["approx"])
        self.assertAlmostEqual(k["eur"], 0.1 * 400)
        self.assertEqual((k["eur_swaps"], k["eur_missing"]), (1, 1))

    def test_series_graficos_y_top(self):
        self.add(swap("b1", NOW - 2 * DAY, peer="P1"), swap("b2", NOW - 2 * DAY + 60, peer="P1", xmr=300_000_000_000, btc=1_650_000),
                 swap("b3", NOW - DAY, state="safely aborted", peer="P2"), swap("b4", NOW - DAY, peer="P2", dur=30 * H))
        self.store.save_prices("btc", [(NOW - 2 * DAY, 90_000.0), (NOW - DAY, 92_000.0)])
        self.store.save_prices("xmr", [(NOW - 2 * DAY, 480.0), (NOW - DAY, 500.0)])
        d = self.stats(p="7d", tz=0)
        S = d["series"]
        self.assertEqual(len(S), 8)   # 7 días que empiezan a media tarde: 8 días de calendario
        day = next(b for b in S if b["n"]["completado"] == 2)
        self.assertEqual(day["xmr"], 400_000_000_000)
        self.assertAlmostEqual(day["rate"], (540_000 + 1_650_000) / 1e8 / 0.4)
        self.assertAlmostEqual(day["market_swaps"], 500 / 90_000)
        self.assertEqual(sum(b["n"]["abortado"] for b in S), 1)
        mk = dict((t, v) for t, v in d["market"] if v is not None)
        self.assertAlmostEqual(mk[SST.bucket_start(NOW - 2 * DAY, "dia", 0)], 480 / 90_000)
        self.assertEqual(sum(b["n"] for b in d["sizes"]), 3)
        self.assertEqual(sum(sum(b["n"].values()) for b in d["durations"]), 4)
        self.assertEqual(d["durations"][-1]["hi"], None)   # el de 30 h: «más de 1 día»
        self.assertEqual(sum(map(sum, d["heatmap"])), 4)
        self.assertEqual([c["peer"] for c in d["top"]], ["P1", "P2"])
        self.assertEqual((d["top"][0]["done"], d["top"][0]["xmr"]), (2, 400_000_000_000))
        self.assertEqual((d["top"][1]["n"], d["top"][1]["done"]), (2, 1))

    def test_periodo_vacio(self):
        d = self.stats(p="24h")
        self.assertEqual(d["kpis"]["total"], 0)
        self.assertIsNone(d["kpis"]["success"])
        self.assertEqual((d["sizes"], d["sizes_btc"], d["top"], d["swaps"]), ([], [], [], []))
        self.assertEqual(len(d["series"]), 25)
        self.assertEqual(d["prev"]["total"], 0)

    def test_precio_medio_en_xmr_por_btc_ponderado_por_volumen(self):
        # Uno pequeño caro y uno grande barato: la media ponderada (total XMR ÷ total BTC) no es la media de los precios.
        self.add(swap("w1", NOW - 2 * DAY, xmr=100_000_000_000, btc=600_000),        # 0,1 XMR por 0,006 BTC → 16,6667
                 swap("w2", NOW - 3 * DAY, xmr=900_000_000_000, btc=4_500_000),      # 0,9 XMR por 0,045 BTC → 20
                 swap("w3", NOW - DAY, state="btc is refunded", xmr=5_000_000_000_000, btc=1),   # no completado: fuera
                 swap("o1", NOW - 10 * DAY, xmr=1_000_000_000_000, btc=5_000_000))   # periodo anterior: 20
        d = self.stats(p="7d")
        k = d["kpis"]
        self.assertAlmostEqual(k["xmr_per_btc"], 1.0 / 0.051)
        self.assertNotAlmostEqual(k["xmr_per_btc"], (1 / 0.06 + 1 / 0.05) / 2)
        self.assertAlmostEqual(k["xmr_per_btc"] * k["rate"], 1.0)
        self.assertAlmostEqual(d["prev"]["xmr_per_btc"], 20.0)
        self.assertIsNone(self.stats(p="24h")["kpis"]["xmr_per_btc"])
        self.assertIsNone(SST.kpis([SST.swap_row(swap("z", NOW, btc=0), None)])["xmr_per_btc"])

    def test_tamanos_en_btc(self):
        self.add(swap("s1", NOW - DAY, btc=540_000), swap("s2", NOW - DAY, btc=1_650_000), swap("s3", NOW - DAY, btc=4_000_000),
                 swap("s4", NOW - DAY, state="safely aborted", btc=90_000_000))
        b = self.stats(p="7d")["sizes_btc"]
        self.assertEqual(sum(x["n"] for x in b), 3)                     # solo los completados
        self.assertTrue(b[0]["lo"] <= 0.0054 < b[0]["hi"])            # en BTC, no en satoshis
        self.assertTrue(b[-1]["lo"] <= 0.04 < b[-1]["hi"])
        step = b[0]["hi"] - b[0]["lo"]
        self.assertAlmostEqual(step, 0.005)                             # (0,04 − 0,0054) / 8 → paso redondo 0,005
        for x in b:                                                     # rangos seguidos y sin decimales raros
            self.assertAlmostEqual(x["hi"] - x["lo"], step)
            self.assertEqual(round(x["lo"] / step, 9) % 1, 0)
        self.assertEqual(SST.sizes([SST.swap_row(swap("x", NOW, btc=300_000), None)], coin="btc")[0]["n"], 1)
        self.assertEqual(SST.sizes([], coin="btc"), [])

    def test_tamanos_un_solo_valor(self):
        rows = [SST.swap_row(swap("x", NOW, xmr=500_000_000_000), None)]
        b = SST.sizes(rows)
        self.assertEqual(sum(x["n"] for x in b), 1)
        self.assertTrue(b[0]["lo"] <= 0.5 < b[0]["hi"])


class ApiTest(Base):
    def test_ruta_pagina_y_errores(self):
        import panel as app
        src = (ROOT / "panel" / "panel.py").read_text()
        self.assertIn('"/api/swaps/estadisticas": lambda: swaps_estadisticas(qs)', src)
        self.assertEqual(app.PAGES["/swaps/estadisticas"], "swaps-estadisticas.html")
        self.assertTrue((ROOT / "panel" / "swaps-estadisticas.html").exists())
        self.add(swap("c1", NOW - DAY))
        with patch.object(app, "DATOS", self.store):
            self.assertEqual(app.swaps_estadisticas({"p": ["7d"]}, now=NOW)["kpis"]["n_completado"], 1)
            self.assertIn("error", app.swaps_estadisticas({"desde": ["mañana"]}, now=NOW))

    def test_nada_de_recursos_externos(self):
        html = (ROOT / "panel" / "swaps-estadisticas.html").read_text()
        self.assertNotRegex(html, r'(src|href)="(https?:)?//')
        self.assertIn('src="/charts.js"', html)

    def test_instalador_lleva_los_archivos_nuevos(self):
        inst = (ROOT / "deploy" / "install.sh").read_text()
        for f in ("swap_stats.py", "swaps-estadisticas.html", "charts.js"):
            self.assertTrue(re.search(r"files=\"[^\"]*\bpanel/" + f.replace(".", r"\.") + r"\b", inst), f)
            self.assertTrue(re.search(r"[0-9a-f]{64}  panel/" + f.replace(".", r"\.") + r"\n", inst), f)
            self.assertTrue(re.search(r"for file in [^;]*\b" + f.replace(".", r"\.") + r"\b", inst), f)


if __name__ == "__main__":
    unittest.main()
