"""Globo de «Swaps» en el menú: /api/swaps/activos (swaps del maker sin terminar + compras de atomic_btc en curso),
sin llamar al RPC del atomic_xmr."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import compra_xmr as CX  # noqa: E402
import panel as app  # noqa: E402

A = "ea030832-3be9-454f-bb98-5ea9a788406b"
B = "0b2f1c6e-5f39-4a8e-9a2a-6a1d3f0c7e11"


class CompraUnfinished(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.c = CX.Compra(self.tmp / "compra", self.tmp / "panel", network=lambda: "testnet",
                           electrum_urls=lambda: [], monero_node=lambda: None, xmr_address=lambda: None)

    def _db(self, sid, state):
        d = self.tmp / "compra" / "datos" / "testnet"
        d.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(d / "sqlite")
        c.execute("create table if not exists swap_states (id integer primary key, swap_id text, entered_at text, state text)")
        c.execute("insert into swap_states (swap_id, entered_at, state) values (?, ?, ?)", (sid, "2026-12-15 10:00:00", json.dumps(state)))
        c.commit()
        c.close()

    def test_counts_unfinished_swaps_and_a_buy_without_swap_yet(self):
        self.assertEqual(self.c.unfinished(), 0)
        self._db(A, {"Bob": {"BtcLocked": {}}})
        self._db(B, {"Bob": {"Done": {"XmrRedeemed": {}}}})
        self.assertEqual(self.c.unfinished(), 1)
        self.c.st["stopped"] = [A]                       # detenido a mano: sigue sin terminar
        self.assertEqual(self.c.unfinished(), 1)
        self.c.st["job"] = {"kind": "compra", "pid": 1}  # compra lanzada, aún sin swap
        self.assertEqual(self.c.unfinished(), 2)
        self.c.st["job"]["swap_id"] = A                  # ya tiene swap: no se cuenta dos veces
        self.assertEqual(self.c.unfinished(), 1)
        self.c.st["job"] = {"kind": "saldos", "pid": 1}  # otras órdenes no son compras
        self.assertEqual(self.c.unfinished(), 1)
        self._db(A, {"Bob": {"Done": {"BtcRefunded": {}}}})
        self.assertEqual(self.c.unfinished(), 0)


class MakerCount(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(app._datos, {"unfinished": None}))
        self.enterContext(patch.object(app.DATOS, "save_swaps", return_value=[]))
        self.pw = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pw"
        self.pw.write_text("x")
        self.enterContext(patch.object(app, "PASSWORD_FILE", self.pw))

    def collect(self, rpc, db):
        with patch.object(app, "rpc_call", return_value=rpc), patch.object(app.RC, "asb_db_swaps", side_effect=db):
            app.collect_swaps()
        return app._datos["unfinished"]

    def test_rpc_and_db_union_any_non_final_state(self):
        rpc = {"result": [{"swap_id": A, "completed": False, "state": "btc is locked"},
                          {"swap_id": B, "completed": True, "state": "done"}]}
        db = lambda _p: ([{"swap_id": A, "completed": False}, {"swap_id": "c", "completed": False},   # noqa: E731
                          {"swap_id": "d", "completed": True}], {})
        self.assertEqual(self.collect(rpc, db), 2)

    def test_db_alone_when_rpc_fails_and_keeps_last_when_both_fail(self):
        db = lambda _p: ([{"swap_id": A, "completed": False}], {})   # noqa: E731
        self.assertEqual(self.collect({"error": "sin conexión"}, db), 1)

        def broken(_p):
            raise OSError("no such file")
        self.assertEqual(self.collect({"error": "sin conexión"}, broken), 1)   # no se sabe: se queda lo de antes
        self.assertEqual(self.collect({"result": []}, broken), 0)              # el RPC sí responde: ninguno


class Endpoint(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(app._cuenta, {"t": 0.0, "compra": None}))
        self.enterContext(patch.dict(app._datos, {"unfinished": 2}))
        self.rpc = self.enterContext(patch.object(app, "rpc_call"))

    def test_sums_both_and_never_calls_the_rpc(self):
        with patch.object(app.COMPRA, "unfinished", return_value=1) as u:
            self.assertEqual(app.swaps_activos(now=100.0), {"maker": 2, "compra": 1, "total": 3})
            app.swaps_activos(now=105.0)                     # en caché: no se vuelve a leer la de atomic_btc
            self.assertEqual(u.call_count, 1)
            app.swaps_activos(now=111.0)
            self.assertEqual(u.call_count, 2)
        self.rpc.assert_not_called()

    def test_before_first_collection_and_tool_errors(self):
        app._datos["unfinished"] = None
        with patch.object(app.COMPRA, "unfinished", side_effect=OSError("x")):
            self.assertEqual(app.swaps_activos(now=100.0), {"maker": None, "compra": 0, "total": 0})

    def test_route_is_registered(self):
        self.assertIn('"/api/swaps/activos": swaps_activos', (ROOT / "panel" / "panel.py").read_text())


if __name__ == "__main__":
    unittest.main()
