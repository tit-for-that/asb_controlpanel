"""Comprar XMR con la herramienta swap-compra (panel/compra_xmr.py), con un binario falso."""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import compra_xmr as CX  # noqa: E402

PEER = "12D3KooWQQeUXdvmB9nNjUzUqtyfdZzBJMhKXMt2NSWJ9e4P1JpN"
XMR = "4" + "A" * 94
SID = "ea030832-3be9-454f-bb98-5ea9a788406b"

# Guarda sus argumentos y contesta según el subcomando, como la herramienta de verdad (JSON en stdout, registros en stderr).
FAKE = r'''#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["FAKE_ARGS"], "a") as f:
    f.write(json.dumps(args) + "\n")
cmd = next(a for a in args if a in ("deposit-address", "balance", "list-sellers", "buy-xmr", "resume", "cancel-and-refund", "withdraw-btc"))
log = lambda msg, **kw: print(json.dumps({"timestamp": "2026-12-03T20:00:00Z", "level": kw.pop("level", "INFO"), "fields": {"message": msg, **kw}}), file=sys.stderr, flush=True)
if cmd == "deposit-address":
    print(json.dumps({"address": "tb1qj04dgrugxrpxsx6346mdxvv3t444am72cpu00j"}), flush=True)
    time.sleep(600)   # como la 5.1.0: se cuelga al cerrar la cartera Monero
elif cmd == "balance":
    log("Checked Bitcoin balance", balance="BalanceSplit { total: 1300000 SAT, spendable: 1234567 SAT, reserved: 0 SAT }")
elif cmd == "list-sellers":
    print(json.dumps([{"peer_id": "%(peer)s", "multiaddr": "/onion3/abc:9939/p2p/%(peer)s", "version": "5.1.0",
                       "price": "0.00690000 BTC", "price_sat": 690000, "min_quantity_sat": 100000, "max_quantity_sat": 2000000},
                      {"peer_id": "12D3KooWB1PfzyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "multiaddr": "/dns4/x/tcp/1/p2p/12D3KooWB1PfzyAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                       "price_sat": 680000, "min_quantity_sat": 0, "max_quantity_sat": 0}]))
elif cmd in ("buy-xmr", "resume"):
    log("Starting buy_xmr", swap_id="%(sid)s")
if cmd in ("buy-xmr", "resume", "withdraw-btc"):
    if os.environ.get("FAKE_SLEEP"):
        time.sleep(float(os.environ["FAKE_SLEEP"]))
    if os.environ.get("FAKE_FAIL"):
        log("Network error", level="ERROR")
        sys.exit(1)
''' % {"peer": PEER, "sid": SID}


class CompraTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        b = self.tmp / "bin" / "swap-compra"
        b.parent.mkdir()
        b.write_text(FAKE)
        b.chmod(0o755)
        self.args = self.tmp / "args.jsonl"
        self.env = {CX.BIN_ENV: str(b), "FAKE_ARGS": str(self.args)}
        self.old = {k: os.environ.get(k) for k in list(self.env) + ["FAKE_SLEEP", "FAKE_FAIL"]}
        os.environ.update(self.env)
        self.addCleanup(self._restore)
        self.checked, self.recorded, self.enabled, self.net, self.reserved = [], [], True, "testnet", {}
        self.c = self.new()

    def _restore(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def new(self, xmr=XMR):
        return CX.Compra(self.tmp / "compra", self.tmp / "panel", network=lambda: self.net,
                         electrum_urls=lambda: ["ssl://electrum.example:50002"], monero_node=lambda: None,
                         xmr_address=lambda: xmr, check_withdraw=lambda a, s: self.checked.append((a, s)),
                         withdraw_enabled=lambda: self.enabled, record=self.recorded.append,
                         reserve=self.reserved.__setitem__, release=lambda k: self.reserved.pop(k, None))

    def wait(self, c=None):
        c = c or self.c
        for _ in range(300):
            if not c.state()["job"]:
                return c.state()
            time.sleep(0.05)
        self.fail("la orden no terminó")

    def last_args(self):
        return json.loads(self.args.read_text().splitlines()[-1])

    def test_deposit_address_and_balance(self):
        self.c.act({"action": "direccion"})
        st = self.wait()
        self.assertEqual(st["deposit"], "tb1qj04dgrugxrpxsx6346mdxvv3t444am72cpu00j")
        a = self.last_args()
        self.assertEqual(a[:4], ["--testnet", "-d", str(self.tmp / "compra" / "datos"), "--json"])
        self.c.act({"action": "saldo"})
        st = self.wait()
        self.assertEqual((st["balance"], st["balance_total"]), (1234567, 1300000))
        # el estado se guarda: otro arranque del panel lo ve
        self.assertEqual(self.new().state()["deposit"], st["deposit"])

    def test_sellers_in_sats(self):
        self.c.act({"action": "makers"})
        st = self.wait()
        self.assertEqual(len(st["sellers"]), 2)
        s = st["sellers"][0]
        self.assertEqual((s["peer_id"], s["price"], s["min"], s["max"]), (PEER, 690000, 100000, 2000000))
        self.assertIn("--enable-tor", self.last_args())

    def test_buy_always_to_the_asb_address(self):
        self.c.act({"action": "compra", "peer_id": PEER, "multiaddr": f"/onion3/abc:9939/p2p/{PEER}", "max_price": "0.0069",
                    "receive_address": "otra"})
        st = self.wait()
        a = self.last_args()
        self.assertEqual(a[a.index("--receive-address") + 1], XMR)
        self.assertEqual(a[a.index("--max-price") + 1], "0.00690000")
        self.assertIn("--no-apollo", a)
        self.assertEqual(a[a.index("--seller") + 1], f"/onion3/abc:9939/p2p/{PEER}")
        self.assertEqual(st["last"]["swap_id"], SID)
        self.assertTrue(st["last"]["ok"])

    def test_buy_validation(self):
        bad = [{"peer_id": "nope", "max_price": "0.0069"},
               {"peer_id": PEER, "multiaddr": "/onion3/abc:9939/p2p/12D3KooWotroAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "max_price": "0.0069"},
               {"peer_id": PEER, "max_price": "abc"}, {"peer_id": PEER, "max_price": "2"}, {"peer_id": PEER, "max_price": "0"}]
        for d in bad:
            with self.subTest(d=d), self.assertRaises(CX.CompraError):
                self.c.act({"action": "compra", **d})
        with self.assertRaises(CX.CompraError):
            self.new(xmr=None).act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.assertFalse(self.args.exists())

    def test_one_order_at_a_time_and_stop(self):
        os.environ["FAKE_SLEEP"] = "30"
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        with self.assertRaises(CX.CompraError):
            self.c.act({"action": "saldo"})
        for _ in range(200):                                              # el swap_id se lee del registro en cuanto sale
            if (self.c.state()["job"] or {}).get("swap_id"):
                break
            time.sleep(0.05)
        self.assertEqual(self.c.state()["job"]["swap_id"], SID)
        self.c.act({"action": "detener"})
        st = self.wait()
        self.assertTrue(st["last"]["stopped"])
        self.assertFalse(st["last"]["ok"])
        self._db({"Bob": {"BtcLocked": {}}})
        self.assertIsNone(self.c.resume_pending(time.time() + 9999))   # detenida a propósito: no se reanuda sola
        self.assertTrue(self.c.state()["swaps"][0]["paused"])
        os.environ.pop("FAKE_SLEEP")
        self.c.act({"action": "reanudar", "swap_id": SID})                # reanudar a mano quita la marca
        self.wait()
        self.assertFalse(self.c.state()["swaps"][0]["paused"])

    def _db(self, state):
        d = self.tmp / "compra" / "datos" / "testnet"
        d.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(d / "sqlite")
        c.execute("create table if not exists swap_states (id integer primary key, swap_id text, entered_at text, state text)")
        c.execute("insert into swap_states (swap_id, entered_at, state) values (?, ?, ?)", (SID, "2026-12-03 20:00:00", json.dumps(state)))
        c.commit()
        c.close()

    def test_swaps_from_the_tool_database(self):
        self._db({"Bob": {"Started": {"btc_amount": 1}}})
        self._db({"Bob": {"BtcLocked": {"state3": {}}}})
        s = self.c.swaps()
        self.assertEqual((s[0]["swap_id"], s[0]["state"], s[0]["done"]), (SID, "BtcLocked", False))
        self._db({"Bob": {"Done": {"XmrRedeemed": {"tx_lock_id": "x"}}}})
        s = self.c.swaps()
        self.assertEqual((s[0]["state"], s[0]["done"]), ("XmrRedeemed", True))

    def test_resume_after_panel_restart(self):
        os.environ["FAKE_FAIL"] = "1"
        self._db({"Bob": {"BtcLocked": {}}})
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.wait()
        os.environ.pop("FAKE_FAIL")
        again = self.new()
        self.assertIsNone(again.resume_pending())                         # acaba de fallar: espera antes de reintentar
        self.assertTrue(again.resume_pending(time.time() + 61))
        self.wait(again)
        a = self.last_args()
        self.assertEqual(a[a.index("--swap-id") + 1], SID)
        self.assertIn("resume", a)
        self.assertNotIn(SID, again.st["retries"])                         # salió bien: sin reintentos pendientes
        os.environ["FAKE_FAIL"] = "1"
        for n in (1, 2):                                                   # cada fallo alarga la espera
            again.resume_pending(time.time() + 99999)
            self.wait(again)
            self.assertEqual(again.st["retries"][SID][0], n)
        self.assertIsNone(again.resume_pending(time.time() + 299))
        self.assertTrue(again.resume_pending(time.time() + 301))
        self.wait(again)
        self._db({"Bob": {"Done": {"XmrRedeemed": {}}}})
        self.assertIsNone(again.resume_pending(time.time() + 99999))     # ya terminado: nada que reanudar

    def test_withdraw_follows_panel_rules(self):
        A = "tb1qj04dgrugxrpxsx6346mdxvv3t444am72cpu00j"
        self.c.st["balance_sat"] = 5000
        os.environ["FAKE_SLEEP"] = "0.5"
        self.c.act({"action": "retirar", "address": A, "amount": "0.00001"})
        self.assertEqual(list(self.reserved.values()), [1000])           # mientras dura, cuenta ya para el límite
        self.wait()
        os.environ.pop("FAKE_SLEEP")
        self.assertEqual(self.reserved, {})
        self.assertIsNone(self.c.state()["balance"])                       # el saldo ha cambiado: hay que leerlo otra vez
        self.assertEqual(self.checked[-1], (A, 1000))
        a = self.last_args()
        self.assertEqual(a[a.index("--amount") + 1], "0.00001000 BTC")
        self.assertEqual(self.recorded[-1] | {"t": 0}, {"kind": "btc", "ok": True, "from": "compra-xmr", "address": A, "sats": 1000, "t": 0})
        with self.assertRaises(CX.CompraError) as e:                      # todo: hace falta un saldo reciente
            self.c.act({"action": "retirar", "address": A})
        self.assertIn("saldo", str(e.exception))
        self.c.act({"action": "saldo"})
        self.wait()
        self.c.act({"action": "retirar", "address": A})
        self.wait()
        self.assertEqual(self.checked[-1], (A, 1300000))
        self.assertNotIn("--amount", self.last_args())
        self.enabled = False
        with self.assertRaises(CX.CompraError) as e:
            self.c.act({"action": "retirar", "address": A, "amount": "0.00001"})
        self.assertIn("desactivadas", str(e.exception))
        self.enabled = True
        self.c.check_withdraw = lambda a, s: (_ for _ in ()).throw(ValueError("Solo direcciones de la libreta"))
        with self.assertRaises(CX.CompraError) as e:
            self.c.act({"action": "retirar", "address": "tb1qj04dgrugxrpxsx6346mdxvv3t444am72cpu00j", "amount": "0.00001"})
        self.assertIn("libreta", str(e.exception))

    def test_missing_tool(self):
        os.environ[CX.BIN_ENV] = str(self.tmp / "no-existe")
        c = self.new()
        c.here = self.tmp / "x" / "panel"
        self.assertFalse(c.state()["available"])
        with self.assertRaises(CX.CompraError):
            c.act({"action": "saldo"})


    def test_buy_cut_before_the_swap_is_relaunched(self):
        os.environ["FAKE_FAIL"] = "1"            # se corta esperando al precio: el swap aún no está en la base de datos
        self.c.act({"action": "compra", "peer_id": PEER, "multiaddr": f"/onion3/abc:9939/p2p/{PEER}", "max_price": "0.0069"})
        st = self.wait()
        self.assertEqual(st["order"]["fails"], 1)
        self.assertNotIn(SID, self.c.st["retries"])
        self.assertIsNone(self.c.resume_pending())                         # espera antes de volver a lanzarla
        n = len(self.args.read_text().splitlines())
        c2 = self.new()
        self.assertTrue(c2.resume_pending(time.time() + 61))              # también tras reiniciar el panel
        self.wait(c2)
        a = self.last_args()
        self.assertEqual(len(self.args.read_text().splitlines()), n + 1)
        self.assertIn("buy-xmr", a)
        self.assertEqual((a[a.index("--max-price") + 1], a[a.index("--seller") + 1]), ("0.00690000", f"/onion3/abc:9939/p2p/{PEER}"))
        c = self.new()
        self.assertEqual(c.state()["order"]["fails"], 2)
        c.act({"action": "detener"})                                      # sin orden en marcha: cancela la pendiente
        self.assertIsNone(c.state()["order"])
        self.assertIsNone(c.resume_pending(time.time() + 99999))
        os.environ.pop("FAKE_FAIL")
        c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.assertIsNone(self.wait(c)["order"])                           # salió bien: nada pendiente

    def test_gives_up_after_many_failures(self):
        os.environ["FAKE_FAIL"] = "1"
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.wait()
        for _ in range(CX.ORDER_MAX_FAILS - 1):
            self.c.resume_pending(time.time() + 99999)
            self.wait()
        self.assertIsNone(self.c.state()["order"])

    def test_network_switch(self):
        self._db({"Bob": {"BtcLocked": {}}})
        self.c.act({"action": "direccion"})
        self.wait()
        self.assertEqual(len(self.c.state()["swaps"]), 1)
        self.net = "mainnet"                                              # otra red: ni sus swaps ni su dirección
        st = self.c.state()
        self.assertEqual((st["swaps"], st["deposit"]), ([], None))
        self.assertIsNone(self.c.resume_pending(time.time() + 99999))


    def test_settings_and_history(self):
        self.assertEqual(self.c.state()["settings"], CX.SETTINGS)
        for bad in ({"margin_pct": "50"}, {"margin_pct": "x"}, {"sellers_wait": "5"}):
            with self.subTest(bad=bad), self.assertRaises(CX.CompraError):
                self.c.act({"action": "ajustes", **bad})
        self.c.act({"action": "ajustes", "auto_resume": False, "margin_pct": "1,5", "sellers_wait": "60"})
        self.assertEqual(self.new().state()["settings"], {"auto_resume": False, "margin_pct": 1.5, "sellers_wait": 60})
        self.c.act({"action": "makers"})
        self.wait()
        a = self.last_args()
        self.assertEqual(a[a.index("--wait-secs") + 1], "60")
        os.environ["FAKE_FAIL"] = "1"
        self._db({"Bob": {"BtcLocked": {}}})
        self.c.act({"action": "compra", "peer_id": PEER, "max_price": "0.0069"})
        self.wait()
        self.assertIsNone(self.c.resume_pending(time.time() + 99999))     # reanudar solo: desactivado
        h = self.c.state()["history"]
        self.assertEqual([x["kind"] for x in h], ["compra", "makers"])     # lo más reciente primero
        self.assertEqual((h[0]["ok"], h[0]["peer_id"], h[0]["max_price"]), (False, PEER, 690000))


class BinTest(unittest.TestCase):
    def test_unpacks_and_checks_sha256(self):
        import hashlib
        import lzma
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "bin").mkdir()
        data = b"#!/bin/sh\necho hola\n"
        (tmp / "bin" / "swap-compra-5.1.0.xz").write_bytes(lzma.compress(data))
        (tmp / "bin" / "swap-compra-5.1.0.sha256").write_text(hashlib.sha256(data).hexdigest() + "  swap-compra-5.1.0\n")
        got = CX.ensure_bin(tmp / "panel")
        self.assertEqual(Path(got).read_bytes(), data)
        self.assertTrue(os.access(got, os.X_OK))
        self.assertEqual(CX.ensure_bin(tmp / "panel"), got)          # ya estaba: no se toca
        (tmp / "bin" / "swap-compra-5.1.0.sha256").write_text("0" * 64)
        Path(got).unlink()
        self.assertIsNone(CX.ensure_bin(tmp / "panel"))              # sha256 distinto: no se instala
        self.assertFalse((tmp / "bin" / "swap-compra").exists())


if __name__ == "__main__":
    unittest.main()
