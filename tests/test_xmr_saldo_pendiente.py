"""Saldo XMR con varias entradas pendientes: se suman todas (bloqueadas y en el mempool), ninguna pisa a otra."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "panel"))
import panel as app  # noqa: E402
import xmr_retiro as XR  # noqa: E402

FIX = json.loads((HERE / "fixtures" / "xmr_transfers_dos_bloqueadas.json").read_text())
TOTAL = FIX["balance"]["balance"]   # 1 desbloqueado + 1.5 + 1.6 bloqueados + 0.5 en el mempool


class PendingSummaryTest(unittest.TestCase):
    def test_two_locked_deposits_and_one_in_pool_are_all_listed(self):
        ps = XR.pending_summary(FIX["transfers"])
        self.assertEqual(ps["pool"], 500000000000)
        self.assertEqual([t["txid"] for t in ps["incoming"]], ["bb02", "cc03"])   # primero el que antes se desbloquea
        self.assertEqual([t["blocks_left"] for t in ps["incoming"]], [3, 7])
        self.assertEqual(sum(t["amount"] for t in ps["incoming"]), 3100000000000)

    def test_without_locked_flag_confirmations_decide(self):
        tr = {"in": [{"txid": "x", "amount": 5, "confirmations": 9}, {"txid": "y", "amount": 6, "confirmations": 10}]}
        self.assertEqual([t["txid"] for t in XR.pending_summary(tr)["incoming"]], ["x"])
        self.assertEqual(XR.pending_summary(None), {"pool": 0, "incoming": []})


class RefreshStoresPendingTest(unittest.TestCase):
    def test_refresh_keeps_every_pending_entry(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pool = XR.Pool(root / "sync", lambda: {})
        seen = []
        pool.on_refresh = lambda wid, st, tr: seen.append(tr)

        def call(method, params=None, timeout=60):
            return {"get_balance": FIX["balance"], "get_height": {"height": FIX["height"]},
                    "get_transfers": FIX["transfers"]}.get(method, {})
        with patch.object(pool, "call", side_effect=call):
            pool._refresh("asb")
        st = pool.state["asb"]
        self.assertEqual((st["balance"], st["unlocked"], st["pool"]), (TOTAL, 1000000000000, 500000000000))
        self.assertEqual(len(st["incoming"]), 2)
        self.assertEqual(seen, [FIX["transfers"]])

    def test_without_transfers_nothing_stale_is_kept(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        pool = XR.Pool(root / "sync", lambda: {})
        pool.state["asb"] = {"pool": 9, "incoming": [{"txid": "viejo"}]}

        def call(method, params=None, timeout=60):
            if method == "get_transfers":
                raise XR.XmrError("timeout")
            return {"get_balance": FIX["balance"], "get_height": {"height": 1}}.get(method, {})
        with patch.object(pool, "call", side_effect=call):
            pool._refresh("asb")
        self.assertIsNone(pool.state["asb"]["pool"])
        self.assertIsNone(pool.state["asb"]["incoming"])


class DetailTest(unittest.TestCase):
    def state(self):
        ps = XR.pending_summary(FIX["transfers"])
        return {"address": "4ASB", "balance": TOTAL, "unlocked": 1000000000000, "synced": 1000,
                "pool": ps["pool"], "incoming": ps["incoming"]}

    def test_total_is_the_sum_and_the_breakdown_adds_up(self):
        d = app.xmr_detail(TOTAL, self.state(), "4ASB", now=1060)
        self.assertEqual(d["unlocked"], 1000000000000)
        self.assertEqual(d["locked"], 3100000000000)          # 1.5 + 1.6, no solo la última
        self.assertEqual(d["pool"], 500000000000)
        self.assertEqual(d["unlocked"] + d["locked"] + d["pool"], TOTAL)
        self.assertEqual((d["next_unlock_blocks"], d["last_unlock_blocks"]), (3, 7))
        self.assertEqual((d["next_unlock_at"], d["last_unlock_at"]), (1000 + 3 * 120, 1000 + 7 * 120))
        self.assertEqual([t["unlock_at"] for t in d["incoming"]], [1360, 1840])
        self.assertEqual((d["asb_missing"], d["age"]), (0, 60))

    def test_asb_behind_the_copy_is_reported(self):
        d = app.xmr_detail(1500000000000, self.state(), "4ASB", now=1000)
        self.assertEqual(d["asb_missing"], TOTAL - 1500000000000)

    def test_copy_of_another_wallet_or_without_balance_is_not_used(self):
        self.assertIsNone(app.xmr_detail(TOTAL, self.state(), "4OTRA"))
        self.assertIsNone(app.xmr_detail(TOTAL, {"address": "4ASB", "syncing": True}, "4ASB"))
        self.assertIsNone(app.xmr_detail(TOTAL, None, "4ASB"))

    def test_asb_detail_reads_the_rpc_answer(self):
        methods = {"monero_balance": {"result": {"balance": TOTAL}}, "monero_address": {"result": {"address": "4ASB"}}}
        with patch.object(app.XP, "snapshot", return_value={"wallets": {"asb": self.state()}}):
            d = app.asb_xmr_detail(methods)
        self.assertEqual(d["locked"], 3100000000000)

    def test_carteras_row_shows_locked_and_mempool(self):
        rpc = {"monero_balance": {"result": {"balance": TOTAL}}, "bitcoin_balance": {"result": {"balance": 0}}}
        with patch.object(app.XP, "snapshot", return_value={"wallets": {"asb": self.state()}}), \
             patch.object(app, "xmr_sources", return_value={"asb": {"address": "4ASB", "label": "Wallet del atomic_xmr"}}), \
             patch.object(app, "mined_btc", return_value=[]), patch.object(app, "btc_balances", return_value={}):
            row = next(r for r in app.all_wallets(rpc) if r["key"] == "xmr:asb")
        self.assertEqual((row["balance"], row["available"], row["locked"], row["pending"], row["incoming"]),
                         (TOTAL, 1000000000000, 3100000000000, 500000000000, 2))


class MovimientosConfTest(unittest.TestCase):
    """Wallets → Movimientos: cada entrada XMR con sus confirmaciones (N/10, 0/10 en el mempool, ✓ desbloqueada)."""
    def state(self):
        ps = XR.pending_summary(FIX["transfers"])
        return {"address": "4ASB", "balance": TOTAL, "unlocked": 1000000000000, "synced": 1000, "height": FIX["height"],
                "pool": ps["pool"], "incoming": ps["incoming"]}

    def test_each_incoming_gets_its_confirmations(self):
        txs = app.xmr_tx_confs(app.DB.xmr_transfers(FIX["transfers"]), self.state(), now=1060)
        by = {(t["txid"], t["direction"]): t for t in txs}
        self.assertEqual((by["aa01", "in"]["conf"], by["aa01", "in"].get("unlocked")), (1000, True))
        self.assertEqual((by["bb02", "in"]["conf"], by["bb02", "in"]["blocks_left"], by["bb02", "in"]["unlock_at"]), (7, 3, 1360))
        self.assertEqual((by["cc03", "in"]["conf"], by["cc03", "in"]["blocks_left"], by["cc03", "in"]["unlock_at"]), (3, 7, 1840))
        self.assertEqual((by["ee05", "in"]["conf"], by["ee05", "in"]["mempool"]), (0, True))
        self.assertNotIn("conf", by["dd04", "out"])   # las salidas no cambian

    def test_locked_beyond_the_stored_list_uses_the_height(self):
        st = {**self.state(), "incoming": []}
        txs = app.xmr_tx_confs([{"txid": "ff", "direction": "in", "status": "ok", "height": FIX["height"] - 4}], st)
        self.assertEqual((txs[0]["conf"], txs[0]["blocks_left"], txs[0]["unlock_at"]), (4, 6, 1000 + 6 * 120))

    def test_without_a_synced_copy_only_the_mempool_is_known(self):
        txs = app.xmr_tx_confs([{"txid": "a", "direction": "in", "status": "ok", "height": 5},
                                {"txid": "b", "direction": "in", "status": "pool"}], None)
        self.assertNotIn("conf", txs[0])
        self.assertEqual(txs[1]["conf"], 0)

    def test_movimientos_api_adds_them_for_xmr_wallets(self):
        rows = app.DB.xmr_transfers(FIX["transfers"])
        with patch.object(app, "wallet_db_key", return_value="xmr:4ASB"), \
             patch.object(app.DATOS, "txs", return_value=rows), patch.object(app.DATOS, "balances", return_value=[]), \
             patch.object(app.XP, "snapshot", return_value={"wallets": {"asb": self.state()}}):
            d = app.movimientos_data({"wallet": ["xmr:asb"]})
        self.assertEqual(sorted(t["conf"] for t in d["txs"] if "conf" in t), [0, 3, 7, 1000])


if __name__ == "__main__":
    unittest.main()
