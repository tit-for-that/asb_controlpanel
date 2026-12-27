"""Swaps → Contabilidad (contabilidad.py y /api/contabilidad): qué es cada movimiento, transferencias internas sin contar
dos veces, importes sin precio, resumen del periodo, CSV y la cartera y las compras del atomic_btc."""
import csv
import io
import json
import sqlite3
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import contabilidad as CT  # noqa: E402
import datos as DB  # noqa: E402
import i18n as I18N  # noqa: E402
import panel as app  # noqa: E402
import swap_stats as SST  # noqa: E402

NOW = 1_797_000_000            # 2026-12-11 14:40 UTC
H, DAY = 3600, 86400
ASB, TOOL, XMR, XMR2, EXT = "btc:asb:aaaa", "btc:compra:bbbb", "xmr:4Maker", "xmr:4Ahorro", "btc:bc1qcobro"
OWN, WSH = b"\x00\x14" + b"\x11" * 20, b"\x00\x20" + b"\x22" * 32
SID = "aaaaaaaa-0000-4000-8000-000000000001"


def tid(n):
    return f"{n:064x}"


def raw(vin, vout):
    """Transacción sin testigos: vin [(txid, n)], vout [(sats, script)]."""
    b = struct.pack("<i", 2) + bytes([len(vin)])
    for t, n in vin:
        b += bytes.fromhex(t)[::-1] + struct.pack("<I", n) + b"\x00" + b"\xff" * 4
    b += bytes([len(vout)])
    for v, s in vout:
        b += struct.pack("<Q", v) + bytes([len(s)]) + s
    return (b + b"\x00" * 4).hex()


def iso(t):
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S +00:00:00", time.gmtime(t))


def sale(sid, t, state="btc is redeemed", completed=True, btc=1_000_000, xmr=2 * 10 ** 12, fee=1_000, dur=1800):
    hist = [{"state": "started", "at": iso(t)}] + ([{"state": state, "at": iso(t + dur)}] if completed else [])
    return {"swap_id": sid, "start_date": iso(t), "state": state, "completed": completed, "btc_amount": btc, "xmr_amount": xmr,
            "exchange_rate": None, "btc_redeem_fee": fee, "peer_id": "P", "state_history": hist}


def buy(t, state="XmrRedeemed", done=True, btc=500_000, xmr=10 ** 12, deposit=20_000, end=None):
    return {"id": SID, "t": t, "end": end or t + 3600, "state": state, "done": done, "btc": btc, "xmr": xmr, "deposit": deposit}


class Base(unittest.TestCase):
    lang = "es"

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = DB.Store(self.tmp / "datos.sqlite")
        self.addCleanup(self.db.close)
        I18N.setup(ROOT / "panel" / "i18n", lambda: self.lang)

    def tx(self, wallet, n, d, amount, t, fee=None, status="ok"):
        self.db.save_txs(wallet, wallet[:3], [{"txid": tid(n), "direction": d, "amount": amount, "fee": fee, "time": t, "height": 1,
                                               "status": status}], now=NOW)

    def prices(self, *days, btc=80_000.0, xmr=300.0):
        for d in days:
            self.db.save_prices("btc", [[d, btc]])
            self.db.save_prices("xmr", [[d, xmr]])

    def sold(self, s, chain=(), price=(80_000.0, 380.0)):
        self.db.save_swaps([s], now=NOW)
        if price:
            t = int(SST.PASOS.epoch(s["start_date"]))
            self.db.save_swap_price(s["swap_id"], t, *price, t, t)
        self.db.save_swap_chain(s["swap_id"], [{"kind": k, "txid": tid(n)} for k, n in chain], NOW, True)

    def led(self, *compras, **kw):
        return CT.Ledger(self.db, compras, **kw)

    def kinds(self, led):
        return sorted((r["tipo"], r["coin"], r["dir"], r["amount"]) for r in led.rows if not r["virtual"])

    def report(self, led, **q):
        return CT.report(led, {k: [str(v)] for k, v in q.items()}, now=NOW)


class ClassifyTest(Base):
    def test_ingreso_retirada_y_comision(self):
        self.tx(ASB, 1, "in", 5_000, NOW - H)
        self.tx(ASB, 2, "out", 3_000, NOW - H, fee=200)
        self.tx(ASB, 3, "out", 0, NOW - H, fee=150)
        self.tx(ASB, 4, "out", 9_000, NOW - H, fee=200, status="failed")
        self.assertEqual(self.kinds(self.led()), [("comision", "btc", "out", 0), ("ingreso", "btc", "in", 5_000), ("retirada", "btc", "out", 3_000)])

    def test_venta_por_su_cadena(self):
        self.sold(sale("s1", NOW - DAY), [("redeem", 1), ("lock", 9)])
        self.tx(ASB, 1, "in", 999_000, NOW - DAY + 1800)
        r, = [r for r in self.led().rows if not r["virtual"]]
        self.assertEqual((r["tipo"], r["swap"], r["side"], r["fee"], r["guess"]), ("venta", "s1", "venta", 1_000, False))
        self.assertAlmostEqual(r["eur"], 799.2)

    def test_la_parte_que_falta_del_swap_sale_aparte(self):
        self.sold(sale("s1", NOW - DAY), [("redeem", 1)])
        self.tx(ASB, 1, "in", 999_000, NOW - DAY + 1800)
        v, = [r for r in self.led().rows if r["virtual"]]
        self.assertEqual((v["coin"], v["dir"], v["amount"], v["wallet"]), ("xmr", "out", 2 * 10 ** 12, CT.OTHER))

    def test_xmr_de_una_venta_sin_txid_guardado(self):
        self.sold(sale("s1", NOW - DAY))
        self.sold(sale("s2", NOW - 3 * DAY, state="xmr is refunded"))
        self.tx(XMR, 1, "out", 2 * 10 ** 12, NOW - DAY + 600, fee=10 ** 7)
        self.tx(XMR, 2, "out", 2 * 10 ** 12, NOW - DAY + 5 * H, fee=10 ** 7)            # terminado el swap: una retirada
        self.tx(XMR, 3, "out", 2 * 10 ** 12, NOW - 3 * DAY + 600, fee=10 ** 7)
        self.tx(XMR, 4, "in", 2 * 10 ** 12 - 10 ** 8, NOW - 3 * DAY + H)
        got = {r["txid"][-1]: (r["tipo"], r["swap"], r["guess"]) for r in self.led().rows if not r["virtual"]}
        self.assertEqual(got, {"1": ("venta", "s1", True), "2": ("retirada", None, False), "3": ("reembolso", "s2", True), "4": ("reembolso", "s2", True)})

    def test_castigo(self):
        self.sold(sale("s1", NOW - DAY, state="btc is punished"), [("punish", 1)])
        self.tx(ASB, 1, "in", 999_000, NOW - H)
        self.assertEqual(self.kinds(self.led()), [("castigo", "btc", "in", 999_000)])

    def test_compra_por_su_bloqueo_y_xmr_por_importe(self):
        t = NOW - DAY
        self.db.raw_put(tid(1), raw([(tid(90), 0)], [(500_000, WSH), (7_000, OWN)]))
        self.db.raw_put(tid(2), raw([(tid(91), 0)], [(500_000, OWN)]))     # misma cantidad, sin P2WSH: una retirada
        self.tx(TOOL, 1, "out", 500_000, t + 60, fee=300)
        self.tx(TOOL, 2, "out", 500_000, t + 30, fee=300)
        self.tx(XMR, 3, "in", 10 ** 12 - 10 ** 8, t + 3700)
        self.tx(XMR, 4, "in", 10 ** 12 - 10 ** 8, t + 5 * DAY)              # fuera de plazo
        rows = {r["txid"]: r for r in self.led(buy(t)).rows}
        self.assertEqual({k[-1]: (r["tipo"], r["guess"]) for k, r in rows.items()},
                         {"1": ("compra", False), "2": ("retirada", False), "3": ("compra", True), "4": ("ingreso", False)})
        self.assertEqual(rows[tid(3)]["fee"], 10 ** 8)

    def test_reembolso_y_deposito_de_una_compra(self):
        t = NOW - 3 * DAY
        self.db.raw_put(tid(1), raw([(tid(90), 0)], [(500_000, WSH)]))
        self.db.raw_put(tid(2), raw([(tid(1), 0)], [(499_500, WSH)]))       # cancelación
        self.db.raw_put(tid(3), raw([(tid(2), 0)], [(479_000, OWN), (20_000, WSH)]))
        self.db.raw_put(tid(4), raw([(tid(3), 1)], [(19_700, OWN)]))
        self.tx(TOOL, 1, "out", 500_000, t + 60, fee=300)
        self.tx(TOOL, 3, "in", 479_000, t + DAY)
        self.tx(TOOL, 4, "in", 19_700, t + 2 * DAY)
        led = self.led(buy(t, state="BtcReclaimConfirmed", end=t + 2 * DAY))
        self.assertEqual(self.kinds(led), [("deposito", "btc", "in", 19_700), ("reembolso", "btc", "in", 479_000), ("reembolso", "btc", "out", 500_000)])
        self.assertEqual([r for r in led.rows if r["virtual"]], [])
        refund, = [r for r in led.rows if r["tipo"] == "reembolso" and r["dir"] == "in"]
        self.assertEqual(refund["fee"], 1_000)            # 500.000 − 20.000 de depósito − 479.000

    def test_deposito_perdido(self):
        led = self.led(buy(NOW - DAY, state="BtcWithheld"))
        r, = led.rows
        self.assertEqual((r["tipo"], r["dir"], r["amount"], r["virtual"]), ("deposito", "out", 20_000, True))


class InternalTest(Base):
    def test_no_cuenta_dos_veces(self):
        self.prices(NOW - H)
        self.tx(ASB, 1, "out", 100_000, NOW - H, fee=500)
        self.tx(TOOL, 1, "in", 100_000, NOW - H)
        d = self.report(self.led(), p="7d")
        self.assertEqual([r["tipo"] for r in d["rows"]], ["interna", "interna"])
        s = d["summary"]
        self.assertEqual((s["ingresos"]["n"], s["salidas"]["n"], s["internas"]["btc"], s["comisiones"]["btc"]), (0, 0, 100_000, 500))
        self.assertAlmostEqual(s["neto"]["eur"], -0.4)

    def test_parte_a_alguien_de_fuera(self):
        self.tx(XMR, 1, "out", 10 ** 12, NOW - H, fee=10 ** 8)
        self.tx(XMR2, 1, "in", 4 * 10 ** 11, NOW - H)
        self.assertEqual(self.kinds(self.led()), [("interna", "xmr", "in", 4 * 10 ** 11), ("interna", "xmr", "out", 4 * 10 ** 11),
                                                  ("retirada", "xmr", "out", 6 * 10 ** 11)])
        self.assertEqual(sum(r["fee"] or 0 for r in self.led().rows), 10 ** 8)

    def test_cartera_repetida(self):
        self.tx(ASB, 1, "in", 5_000, NOW - H)
        self.tx(EXT, 1, "in", 5_000, NOW - H)
        self.assertEqual(self.kinds(self.led(skip={EXT})), [("ingreso", "btc", "in", 5_000)])


class PriceTest(Base):
    def test_sin_precio_no_es_cero(self):
        self.prices(NOW - H)
        self.tx(ASB, 1, "in", 100_000, NOW - H)
        self.tx(ASB, 2, "in", 200_000, NOW - 20 * DAY)
        d = self.report(self.led(), p="30d")
        self.assertEqual([r["eur"] for r in d["rows"]], [80.0, None])
        i = d["summary"]["ingresos"]
        self.assertEqual((i["btc"], i["eur"], i["sin_precio"]), (300_000, 80.0, 1))

    def test_nada_con_precio(self):
        self.tx(ASB, 1, "in", 100_000, NOW - H)
        self.sold(sale("s1", NOW - DAY), price=None)
        s = self.report(self.led(), p="30d")["summary"]
        self.assertIsNone(s["ingresos"]["eur"])
        self.assertIsNone(s["ventas"]["margin_eur"])
        self.assertIsNone(s["neto"]["eur"])

    def test_aproximado(self):
        self.prices(NOW - 20 * H)
        self.tx(ASB, 1, "in", 100_000, NOW - H)
        self.assertTrue(self.led().rows[0]["approx"])


class SummaryTest(Base):
    def test_margen_y_neto(self):
        # 0,01 BTC a 80.000 € = 800 € por 2 XMR a 380 € = 760 €: 40 € de margen, 0,0005 BTC
        self.sold(sale("s1", NOW - DAY), [("redeem", 1)])
        self.sold(sale("viejo", NOW - 60 * DAY))
        self.sold(sale("curso", NOW - H, state="xmr is locked", completed=False))
        self.tx(ASB, 1, "in", 999_000, NOW - DAY + 1800)
        s = self.report(self.led(), p="30d")["summary"]
        v = s["ventas"]
        self.assertEqual((v["n"], v["btc"], v["xmr"]), (1, 1_000_000, 2 * 10 ** 12))
        self.assertAlmostEqual(v["margin_eur"], 40)
        self.assertAlmostEqual(v["margin_btc"], 0.0005)
        self.assertAlmostEqual(v["margin_pct"], 40 / 760 * 100)
        self.assertAlmostEqual(s["comisiones"]["eur"], 0.8)
        self.assertAlmostEqual(s["neto"]["eur"], 39.2)
        self.assertEqual(s["ingresos"]["n"], 0)

    def test_margen_de_una_compra(self):
        self.prices(NOW - DAY, btc=80_000.0, xmr=410.0)
        s = self.report(self.led(buy(NOW - DAY)), p="30d")["summary"]
        self.assertAlmostEqual(s["compras"]["margin_eur"], 10)      # 400 € por 410 € de XMR

    def test_reembolso_no_es_ganancia_ni_perdida(self):
        self.prices(NOW - DAY)
        self.db.raw_put(tid(1), raw([(tid(90), 0)], [(500_000, WSH)]))
        self.db.raw_put(tid(3), raw([(tid(1), 0)], [(499_000, OWN)]))
        self.tx(TOOL, 1, "out", 500_000, NOW - DAY, fee=300)
        self.tx(TOOL, 3, "in", 499_000, NOW - DAY + H)
        s = self.report(self.led(buy(NOW - DAY, state="BtcEarlyRefunded", deposit=None)), p="7d")["summary"]
        self.assertEqual((s["comisiones"]["btc"], s["ingresos"]["n"], s["salidas"]["n"]), (1_300, 0, 0))
        self.assertAlmostEqual(s["neto"]["eur"], -1.04)

    def test_saldos(self):
        self.db.save_balance(ASB, "btc", 1_000, now=NOW - 10 * DAY)
        self.db.save_balance(ASB, "btc", 4_000, now=NOW - DAY)
        self.tx(ASB, 1, "in", 3_000, NOW - 2 * DAY)
        s = self.report(self.led(), p="7d")["summary"]["saldo"]
        self.assertEqual((s["btc"]["ini"], s["btc"]["fin"], s["btc"]["ini_sin"]), (1_000, 4_000, 0))
        self.assertIsNone(s["xmr"]["fin"])                          # sin carteras: desconocido, no 0
        # antes del primer saldo: deshaciendo los movimientos
        self.db.save_balance(XMR, "xmr", 700, now=NOW - DAY)
        self.tx(XMR, 2, "in", 500, NOW - 2 * DAY)
        s = self.report(self.led(), p="7d")["summary"]["saldo"]
        self.assertEqual((s["xmr"]["ini"], s["xmr"]["fin"]), (200, 700))

    def test_saldo_desconocido(self):
        self.tx(ASB, 1, "in", 3_000, NOW - 2 * DAY)
        s = self.report(self.led(), p="7d")["summary"]["saldo"]["btc"]
        self.assertEqual((s["fin"], s["fin_sin"]), (None, 1))


class ListTest(Base):
    def test_periodos(self):
        self.tx(ASB, 1, "in", 1, NOW - 400 * DAY)
        led = self.led()
        r = lambda **q: CT.parse_range({k: [str(v)] for k, v in q.items()}, led, NOW)  # noqa: E731
        self.assertEqual(r(p="hoy")["desde"], NOW - NOW % DAY)
        self.assertEqual(r(p="hoy", tz=60)["desde"], NOW - NOW % DAY - H)
        self.assertEqual(r(p="todo")["desde"], NOW - 400 * DAY)
        c = r(desde="2026-12-01", hasta="2026-12-02", tz=60)
        self.assertEqual((c["desde"], c["hasta"]), (1_796_079_600, 1_796_079_600 + 2 * DAY))
        for q in ({"p": "nada"}, {"desde": "2026-12-05", "hasta": "2026-12-01"}, {"desde": "ayer"}):
            with self.assertRaises(SST.BadRange):
                r(**q)

    def test_filtros_y_paginas(self):
        for n in range(1, 121):
            self.tx(ASB if n % 2 else XMR, n, "in" if n % 3 else "out", 1_000 + n, NOW - n * 60)
        led = self.led()
        d = self.report(led, p="7d", pag=2)
        self.assertEqual((d["total"], d["pages"], d["page"], len(d["rows"])), (120, 3, 2, 20))
        self.assertEqual(self.report(led, p="7d", pag=99)["page"], 2)
        self.assertEqual({r["coin"] for r in self.report(led, p="7d", moneda="xmr")["rows"]}, {"xmr"})
        self.assertEqual(self.report(led, p="7d", cartera=ASB, tipo="retirada")["total"], 20)
        self.assertEqual(self.report(led, p="7d", moneda="xmr")["summary"], d["summary"])   # el resumen no se filtra


class CsvTest(Base):
    def table(self, led, delim, **q):
        text = CT.to_csv(led, {k: [str(v)] for k, v in q.items()}, now=NOW)
        self.assertTrue(text.startswith("\ufeff"))
        return list(csv.reader(io.StringIO(text[1:]), delimiter=delim))

    def fill(self):
        self.prices(NOW - H)
        self.tx(ASB, 1, "out", 123_456, NOW - H, fee=500)
        self.tx(ASB, 2, "in", 5_000, NOW - 20 * DAY)

    def test_español(self):
        self.fill()
        t = self.table(self.led(labels={ASB: "=1+1"}), ";", p="30d", tz=60)
        self.assertEqual(t[0][0], "Fecha (UTC+01:00)")
        self.assertEqual(t[1][:8], ["2026-12-11 14:40:00", "Retirada", "'=1+1", "BTC", "-0,00123456", "0,00000500", "80000,00", "-98,76"])
        self.assertEqual(t[2][6:8], ["sin precio", "sin precio"])
        self.assertEqual(len(self.table(self.led(), ";", p="30d", tipo="ingreso")), 2)

    def test_ingles(self):
        self.lang = "en"
        self.fill()
        t = self.table(self.led(), ",", p="7d")
        self.assertEqual((t[0][0], t[1][1], t[1][4]), ("Date (UTC+00:00)", "Withdrawal", "-0.00123456"))


class ToolTest(Base):
    def bdk(self):
        p = self.tmp / "wallet-db.sqlite"
        c = sqlite3.connect(p)
        c.executescript("""create table bdk_descriptor_derived_spks (descriptor_id text, spk_index integer, spk blob);
            create table bdk_descriptor_last_revealed (descriptor_id text, last_revealed integer);
            create table bdk_txs (txid text, raw_tx blob, last_seen integer, last_evicted integer, first_seen integer);
            create table bdk_txouts (txid text, vout integer, value integer, script blob);
            create table bdk_anchors (txid text, block_height integer, block_hash text, confirmation_time integer);""")
        c.execute("insert into bdk_descriptor_derived_spks values ('D', 0, ?)", (OWN,))
        for n, r, seen, gone in ((1, raw([(tid(90), 0)], [(600_000, OWN)]), 5, None), (2, raw([(tid(1), 0)], [(500_000, WSH), (99_500, OWN)]), 6, None),
                                 (3, raw([(tid(1), 0)], [(1_000, WSH)]), 5, 9)):      # expulsada del mempool
            c.execute("insert into bdk_txs values (?, ?, ?, ?, null)", (tid(n), bytes.fromhex(r), seen, gone))
        c.execute("insert into bdk_anchors values (?, 800, 'h', ?)", (tid(1), NOW - DAY))
        c.commit()
        c.close()
        return p

    def test_cartera_del_atomic_btc(self):
        balance, txs, raws = CT.bdk_txs(self.bdk())
        self.assertEqual(balance, 99_500)
        by = {t["txid"][-1]: t for t in txs}
        self.assertEqual(sorted(by), ["1", "2"])
        self.assertEqual([(by[n]["direction"], by[n]["amount"], by[n]["fee"], by[n]["status"]) for n in "12"],
                         [("in", 600_000, None, "ok"), ("out", 500_000, 500, "pool")])
        self.assertEqual(sorted(raws), [tid(1), tid(2)])

    def swaps_db(self):
        p = self.tmp / "sqlite"
        c = sqlite3.connect(p)
        c.execute("create table swap_states (id integer primary key, swap_id text, entered_at text, state text)")
        state3 = {"xmr": 10 ** 12, "s_b": "CLAVE-SECRETA", "btc_amnesty_amount": 20_000}
        for at, st in ((iso(NOW - DAY), {"Bob": {"Started": {"btc_amount": 500_000, "tx_lock_fee": 1}}}),
                       (iso(NOW - DAY + 60), {"Bob": {"BtcLocked": {"state3": state3}}}),
                       (iso(NOW - DAY + 3600), {"Bob": {"Done": "XmrRedeemed"}})):
            c.execute("insert into swap_states (swap_id, entered_at, state) values (?, ?, ?)", (SID, at, json.dumps(st)))
        c.commit()
        c.close()
        return p

    def test_compras_sin_claves(self):
        s, = CT.bob_swaps(self.swaps_db())
        self.assertEqual({k: s[k] for k in ("id", "state", "done", "btc", "xmr", "deposit")},
                         {"id": SID, "state": "XmrRedeemed", "done": True, "btc": 500_000, "xmr": 10 ** 12, "deposit": 20_000})
        self.assertEqual(s["end"] - s["t"], 3600)
        self.assertNotIn("SECRETA", json.dumps(s))

    def test_api(self):
        dbs = ([self.swaps_db()], [self.bdk()])
        c = sqlite3.connect(dbs[1][0])
        c.execute("insert into bdk_anchors values (?, 801, 'h', ?)", (tid(2), NOW - DAY + 60))
        c.commit()
        c.close()
        for target, name, value in ((app, "DATOS", self.db), (app, "BTC_DB", self.tmp / "no.sqlite"), (app, "mined_btc", list),
                                    (app, "xmr_sources", dict), (app.COMPRA, "ledger_dbs", lambda: dbs), (app.EXPLORERS, "get", dict),
                                    (app, "btc_network", lambda: "mainnet")):
            self.enterContext(patch.object(target, name, value))
        self.enterContext(patch.dict(app._extaddr, {"v": None}))
        d = app.contabilidad_data({"p": ["7d"]}, now=NOW)
        self.assertIsNone(d["compra_error"])
        self.assertEqual(sorted((r["tipo"], r["amount"]) for r in d["rows"] if r["coin"] == "btc"), [("compra", 500_000), ("ingreso", 600_000)])
        self.assertEqual(d["summary"]["saldo"]["btc"]["fin"], 99_500)
        self.assertNotIn("SECRETA", json.dumps(d))
        self.assertIn("error", app.contabilidad_data({"p": ["x"]}, now=NOW))

    def test_direccion_repetida(self):
        import btc_spend as BS
        self.enterContext(patch.object(app, "BTC_DB", self.bdk()))
        self.enterContext(patch.object(app.COMPRA, "ledger_dbs", lambda: ([], [])))
        self.enterContext(patch.object(BS, "script_for", lambda a, n: OWN if a == "bc1qcobro" else b"x"))
        self.enterContext(patch.object(app, "btc_network", lambda: "mainnet"))
        for w in (EXT, "btc:bc1qotra", "btc:asb", ASB):
            self.tx(w, 1, "in", 5, NOW)
        self.assertEqual(app._repeated_wallets(self.db.all_txs()), {EXT, "btc:asb"})


class PageTest(unittest.TestCase):
    def test_pagina_y_menu(self):
        self.assertEqual(app.PAGES["/swaps/contabilidad"], "contabilidad.html")
        self.assertEqual(app.PAGES["/swaps/estadisticas"], "swaps-estadisticas.html")      # sigue, desde Swaps → XMR → BTC
        nav = (ROOT / "panel" / "nav.js").read_text()
        self.assertIn('["/swaps/contabilidad"', nav)
        self.assertNotIn('["/swaps/estadisticas"', nav)
        self.assertIn("/swaps/estadisticas", (ROOT / "panel" / "swaps.html").read_text())


if __name__ == "__main__":
    unittest.main()
