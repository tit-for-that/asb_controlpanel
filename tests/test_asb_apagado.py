"""Estado con el atomic_xmr apagado, y el atomic_btc (BTC → XMR) que va junto con él.

- Con el proceso parado no se llama a su RPC (nada de «Connection refused»): /api/status dice asb_running=false y
  asb_off {state: held | stopped | starting | unresponsive}, con los nodos y las carteras que el panel sabe solo.
- Detener el atomic_xmr para también el atomic_btc (con aviso si tiene swaps de compra sin terminar), y mientras
  esté apagado no se puede comprar, reanudar ni buscar makers (tampoco llamando a la API directamente).
"""
import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402

PANEL_PW = "clave-del-panel-larga"
DOWN = {"pid": None, "active": "inactive", "started": None, "down_since": None}
UP = {"pid": 4242, "active": "active", "started": None, "down_since": None}


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pw = self.root / "rpc-password"
        self.pw.write_text("x\n")
        self.held = self.root / "asb-detenido.json"
        for k, v in {"PASSWORD_FILE": self.pw, "ASB_HELD_FILE": self.held}.items():
            self.enterContext(patch.object(app, k, v))
        self.proc = dict(DOWN)
        self.enterContext(patch.object(app, "asb_proc", side_effect=lambda *a, **k: dict(self.proc)))
        self.enterContext(patch.object(app.STATUS, "invalidate"))
        app._rpc_seen.update(pid=None, since=None, ok=False)


class RpcWhileDown(Base):
    def test_rpc_is_not_called_while_the_process_is_down(self):
        with patch.object(app.urllib.request, "urlopen", side_effect=AssertionError("no debe llamar al RPC")):
            r = app.rpc_call("monero_balance", "x")
            self.assertTrue(r["down"])
            self.assertEqual(r["error"], "El atomic_xmr está apagado")
            self.assertNotIn("refused", json.dumps(r))
        self.proc = dict(UP)
        with patch.object(app.urllib.request, "urlopen", side_effect=ConnectionRefusedError(111, "Connection refused")) as u:
            self.assertIn("error", app.rpc_call("monero_balance", "x"))   # en marcha: se pregunta de verdad
            u.assert_called_once()

class ProcCache(unittest.TestCase):
    def test_process_state_is_cached_for_a_few_seconds(self):
        app.asb_proc_invalidate()
        self.addCleanup(app.asb_proc_invalidate)
        with patch.object(app.SVC, "info", return_value={"pid": None, "active": "inactive"}) as info:
            for _ in range(20):
                self.assertTrue(app.asb_down())
            self.assertEqual(info.call_count, 1)
            self.assertIsNotNone(app.asb_proc()["down_since"])
            app.asb_proc_invalidate()
            app.asb_down()
            self.assertEqual(info.call_count, 2)
        with patch.object(app.SVC, "info", return_value={"error": "supervisorctl: no responde", "pid": None}):
            app.asb_proc_invalidate()
            self.assertFalse(app.asb_down())   # si no se sabe, se prueba el RPC como antes
        with patch.object(app.SVC, "info", return_value={"pid": 7, "active": "active"}):
            app.asb_proc_invalidate()
            self.assertFalse(app.asb_down())
            self.assertIsNone(app.asb_proc()["down_since"])


class StatusWhileDown(Base):
    def collect(self, rpc=None, log=None, service=None):
        with patch.object(app, "service_status", return_value=service or {"active": "inactive", "sub": "dead"}), \
                patch.object(app, "rpc_all", return_value=rpc or {"configured": True, "methods": {}}) as rpc_all, \
                patch.object(app, "log_summary", return_value=log or {"recent": [], "counts_in_window": {"WARN": 0, "ERROR": 0}}), \
                patch.object(app, "electrum_check", return_value={"url": "ssl://e.example:50002", "ok": True, "ms": 80, "height": 900000, "at": 1}), \
                patch.object(app, "wallet_rows", return_value=[{"key": "xmr:asb", "kind": "xmr", "balance": 5, "at": 1}]) as rows, \
                patch.object(app, "nym_tor_route", return_value=None):
            snap, err = app._collect_status()
        return snap, err, rpc_all, rows

    def test_crashed_shows_the_reason_nodes_and_wallets_without_calling_the_rpc(self):
        self.proc["down_since"] = 1796300000
        log = {"recent": [{"timestamp": "2026-12-19T07:00:00Z", "level": "WARN", "message": "aviso"},
                          {"timestamp": "2026-12-19T06:59:00Z", "level": "ERROR", "message": "Failed to open wallet", "detail": "x"}],
               "counts_in_window": {"WARN": 1, "ERROR": 1}}
        snap, err, rpc_all, rows = self.collect(log=log)
        rpc_all.assert_not_called()
        rows.assert_called_once_with({}, refresh=False)
        self.assertIsNone(err)
        self.assertIs(snap["asb_running"], False)
        self.assertEqual(snap["asb_off"]["state"], "stopped")
        self.assertEqual(snap["asb_off"]["since"], 1796300000)
        self.assertEqual(snap["asb_off"]["last_log"]["message"], "Failed to open wallet")   # el último ERROR
        self.assertEqual(snap["rpc"], {"configured": True, "methods": {}, "down": True})
        self.assertTrue(snap["electrum_check"]["ok"])
        self.assertEqual(snap["wallets"][0]["key"], "xmr:asb")
        self.assertNotIn("refused", json.dumps(snap).lower())

    def test_held_by_hand(self):
        snap, err, rpc_all, _ = self.collect(service={"active": "inactive", "sub": "dead", "held": 1796300000})
        self.assertEqual(snap["asb_off"], {"state": "held", "since": 1796300000})
        rpc_all.assert_not_called()

    def test_starting_until_the_rpc_answers_then_unresponsive(self):
        self.proc = dict(UP)
        refused = {"configured": True, "methods": {m: {"error": "<urlopen error [Errno 111] Connection refused>"} for m in app.RPC_METHODS}}
        snap, err, _, _ = self.collect(rpc=refused, service={"active": "active", "sub": "running"})
        self.assertEqual(snap["asb_off"]["state"], "starting")
        self.assertIsNone(err)
        self.assertNotIn("refused", json.dumps(snap).lower())   # los errores crudos del RPC no llegan a la página
        ok = {"configured": True, "methods": {"peer_id": {"result": {"peer_id": "p"}}}}
        snap, _, _, _ = self.collect(rpc=ok, service={"active": "active", "sub": "running"})
        self.assertIsNone(snap["asb_off"])
        self.assertIs(snap["asb_running"], True)
        self.assertIn("peer_id", snap["rpc"]["methods"])
        snap, _, _, _ = self.collect(rpc=refused, service={"active": "active", "sub": "running"})
        self.assertEqual(snap["asb_off"]["state"], "unresponsive")
        self.proc["pid"] = 5555   # otro proceso (reiniciado): vuelve a «arrancando»
        snap, _, _, _ = self.collect(rpc=refused, service={"active": "active", "sub": "running"})
        self.assertEqual(snap["asb_off"]["state"], "starting")

    def test_without_rpc_password_the_page_stays_as_before(self):
        self.pw.unlink()
        snap, _, _, _ = self.collect(rpc={"configured": False, "methods": {}})
        self.assertIsNone(snap["asb_running"])
        self.assertIsNone(snap["asb_off"])


class WalletsAndElectrum(Base):
    def test_wallet_rows_do_not_wait_for_electrum_when_not_refreshing(self):
        with patch.object(app, "_btc_balances_refresh") as refresh, \
                patch.object(app, "all_wallets", return_value=[{"key": "btc:asb", "kind": "btc", "balance": 1, "at": 5, "label": "x"}]), \
                patch.object(app, "mined_btc", return_value=[{"address": "bc1qminada"}]), \
                patch.object(app, "btc_redeem_cached", return_value=None), \
                patch.object(app.COMPRA, "wallet_balance", return_value={"spendable": 100, "total": 150, "at": 7, "address": "bc1qcompra"}):
            rows = app.wallet_rows({}, refresh=False)
            refresh.assert_not_called()
            self.assertEqual([r["key"] for r in rows], ["btc:asb", "btc:atomic_btc"])
            self.assertEqual((rows[1]["balance"], rows[1]["available"], rows[1]["locked"], rows[1]["at"]), (150, 100, 50, 7))
            app.wallet_rows({}, refresh=True)
            refresh.assert_called_once()

    def test_electrum_check_probes_in_the_background_and_caches(self):
        app._elcheck.update(v=None, busy=False)
        probed = threading.Event()

        def probe(url, timeout=10):
            probed.set()
            return {"url": url, "ok": True, "ms": 42, "height": 900001, "error": None, "at": int(time.time())}

        with patch.object(app, "electrum_url", return_value="ssl://e.example:50002"), patch.object(app, "_electrum_probe", side_effect=probe) as p:
            first = app.electrum_check()
            self.assertIsNone(first["ok"])          # sin esperar: la primera vez aún no hay dato
            self.assertTrue(probed.wait(5))
            for _ in range(50):
                if not app._elcheck["busy"]:
                    break
                time.sleep(0.02)
            again = app.electrum_check()
            self.assertEqual((again["ok"], again["ms"], again["height"]), (True, 42, 900001))
            self.assertEqual(p.call_count, 1)       # menos de un minuto: no se vuelve a probar
        with patch.object(app, "electrum_url", return_value="tcp://abcdef.onion:50001"):
            self.assertEqual(app.electrum_check(), {"url": "tcp://abcdef.onion:50001", "onion": True, "ok": None})
        app._elcheck.update(v=None, busy=False)


class StopTogether(Base):
    def setUp(self):
        super().setUp()
        self.proc = dict(UP)
        self.events = []
        self.enterContext(patch.object(app.SVC, "pid", side_effect=lambda n: self.proc["pid"]))
        self.enterContext(patch.object(app.SVC, "set_running", side_effect=lambda n, r: self.events.append(("asb", r))))
        self.enterContext(patch.object(app, "active_swaps", return_value=[]))
        self.risk = []
        self.enterContext(patch.object(app.COMPRA, "at_risk", side_effect=lambda: self.risk))
        self.enterContext(patch.object(app.COMPRA, "pause_all",
                                       side_effect=lambda: self.events.append(("btc", self.held.exists())) or {"watch": True, "job": "compra"}))

    def test_stop_warns_about_unfinished_buy_swaps_and_explains_the_timelock(self):
        self.risk = [{"swap_id": "ea030832-3be9-454f-bb98-5ea9a788406b", "state": "BtcLocked", "label": "BTC bloqueado"}]
        r = app.asb_stop()
        self.assertFalse(r["ok"])
        self.assertTrue(r["need_force"])
        self.assertEqual(r["compra"], 1)
        for txt in ("ea030832", "BTC bloqueado", "30 bloques", "144 bloques", "reembolso", "se reanudan solos"):
            self.assertIn(txt, r["message"])
        self.assertEqual(self.events, [])
        self.assertFalse(self.held.exists())

    def test_stop_halts_atomic_btc_first_and_start_wakes_it(self):
        self.risk = [{"swap_id": "ea030832-3be9-454f-bb98-5ea9a788406b", "state": "BtcLocked", "label": None}]
        r = app.asb_stop(force=True)
        self.assertTrue(r["ok"])
        self.assertEqual(self.events, [("btc", True), ("asb", False)])   # con la marca ya puesta, antes que el atomic_xmr
        self.assertIn("atomic_btc", r["message"])
        self.assertEqual(r["atomic_btc"], {"watch": True, "job": "compra"})
        self.proc = dict(DOWN)
        app.COMPRA.wake.clear()
        app.asb_start()
        self.assertTrue(app.COMPRA.wake.is_set())
        self.assertFalse(self.held.exists())
        app.COMPRA.wake.clear()

    def test_stop_without_pending_buys_asks_nothing(self):
        r = app.asb_stop()
        self.assertTrue(r["ok"])
        self.assertEqual(self.events, [("btc", True), ("asb", False)])

    def test_off_reason_and_when_to_pause(self):
        self.assertIsNone(app.compra_asb_off())
        self.held.write_text('{"t": 1}')
        self.assertIn("apagado", app.compra_asb_off())          # detenido a mano: ya desde que se pulsa «Detener»
        self.assertFalse(app.compra_asb_pause())                 # …pero aún en marcha: lo para asb_stop, no el vigilante
        self.proc = dict(DOWN)
        self.assertTrue(app.compra_asb_pause())
        self.held.unlink()
        self.proc["down_since"] = time.time() - 10               # un reinicio de unos segundos no corta nada
        self.assertIn("apagado", app.compra_asb_off())
        self.assertFalse(app.compra_asb_pause())
        self.proc["down_since"] = time.time() - app.COMPRA_PAUSE_AFTER - 1   # caído o parado en Supervisor
        self.assertTrue(app.compra_asb_pause())
        self.proc = {"pid": None, "error": "no se sabe", "down_since": None}
        self.assertIsNone(app.compra_asb_off())
        self.assertFalse(app.compra_asb_pause())


class CompraApiWhileDown(Base):
    def setUp(self):
        super().setUp()
        panel = self.root / "panel-password"
        panel.write_text(PANEL_PW + "\n")
        for p in (patch.object(app, "PANEL_PASSWORD_FILE", panel), patch.object(app.Handler, "_session", lambda h: True),
                  patch.object(app.time, "sleep", lambda s: None)):
            self.enterContext(p)
        app._fails.clear()
        self.addCleanup(app._fails.clear)
        self.httpd = app.ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def post(self, body):
        c = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        c.request("POST", "/api/compra", body=json.dumps(body).encode(), headers={"X-Panel": "1", "Content-Type": "application/json"})
        r = c.getresponse()
        data = json.loads(r.read() or b"{}")
        c.close()
        return r.status, data

    def test_the_api_rejects_buy_resume_and_search_even_when_called_directly(self):
        with patch.object(app.COMPRA, "act", return_value={"ok": True}) as act:
            for a in ("compra", "reanudar", "buscar", "makers"):
                st, j = self.post({"action": a, "password": PANEL_PW, "swap_id": "x"})
                self.assertEqual(st, 409, a)
                self.assertTrue(j["asb_off"])
                self.assertIn("atomic_xmr está apagado", j["error"])
            act.assert_not_called()
            for a in ("saldo", "saldos", "nueva_direccion", "reembolso", "parar", "detener"):   # el monedero y el reembolso, sí
                self.assertEqual(self.post({"action": a, "swap_id": "x"})[0], 200, a)
            self.assertEqual(self.post({"action": "retirar", "password": PANEL_PW, "address": "x"})[0], 200)
            self.proc = dict(UP)
            self.assertEqual(self.post({"action": "buscar"})[0], 200)     # encendido: disponible otra vez


if __name__ == "__main__":
    unittest.main()
