"""La cartera del atomic_xmr no cuenta algo que la copia del panel ya ve: aviso tras varias sincronizaciones,
un solo «despertar» automático y la acción «Reescanear cartera del atomic_xmr» (pide la contraseña del panel)."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "panel"))
import panel as app  # noqa: E402

XMR = 10 ** 12


def det(missing, synced):
    return {"asb_missing": missing, "synced": synced}


class AsbGapTest(unittest.TestCase):
    def setUp(self):
        self.kicks = []
        self.gap = app.AsbGap(cycles=3, kick=lambda: self.kicks.append(1), spawn=lambda f: f())

    def test_same_sync_seen_many_times_does_not_count(self):
        for _ in range(10):
            self.assertIsNone(self.gap.observe(det(5 * XMR, 1000), now=1000))
        self.assertEqual(self.kicks, [])

    def test_stuck_after_three_copy_syncs_and_kicks_once(self):
        self.assertIsNone(self.gap.observe(det(5 * XMR, 1000), now=1000))
        self.assertIsNone(self.gap.observe(det(5 * XMR, 1120), now=1120))
        st = self.gap.observe(det(5 * XMR, 1240), now=1240)
        self.assertEqual(st, {"since": 1000, "cycles": 3, "missing": 5 * XMR})
        st = self.gap.observe(det(5 * XMR, 1360), now=1360)
        self.assertEqual(st["cycles"], 4)
        self.assertEqual(self.kicks, [1])

    def test_catching_up_resets(self):
        for t in (1000, 1120, 1240):
            self.gap.observe(det(5 * XMR, t), now=t)
        self.assertIsNone(self.gap.observe(det(0, 1360), now=1360))
        self.assertIsNone(self.gap.observe(None, now=1400))
        self.assertIsNone(self.gap.observe(det(1 * XMR, 1480), now=1480))
        self.assertEqual(len(self.kicks), 1)


class AsbXmrDetailTest(unittest.TestCase):
    def test_detail_carries_asb_stuck(self):
        st = {"balance": 405 * XMR, "unlocked": 0, "synced": 1000, "address": "4A"}
        methods = {"monero_balance": {"result": {"balance": 400 * XMR}}, "monero_address": {"result": {"address": "4A"}}}
        gap = app.AsbGap(cycles=1, kick=None)
        with patch.object(app.XP, "snapshot", return_value={"wallets": {"asb": st}}), patch.object(app, "ASB_GAP", gap):
            d = app.asb_xmr_detail(methods)
        self.assertEqual(d["asb_missing"], 5 * XMR)
        self.assertEqual(d["asb_stuck"]["missing"], 5 * XMR)


class RescanActionTest(unittest.TestCase):
    def test_needs_panel_password(self):
        self.assertTrue(app.needs_panel_password("/api/asb/xmr-rescan", {}))

    def run_action(self, answers):
        calls = []

        def rpc(method, password, params=None, timeout=15):
            calls.append((method, params))
            return answers.pop(0)

        class PF:
            @staticmethod
            def exists():
                return True

            @staticmethod
            def read_text():
                return "secreto"

        with patch.object(app, "rpc_call", rpc), patch.object(app, "PASSWORD_FILE", PF), \
                patch.object(app.XP, "sync_asb", lambda: None), patch.object(app.STATUS, "invalidate", lambda: None):
            return app.xmr_rescan_action(), calls

    def test_rescan(self):
        res, calls = self.run_action([{"result": {"balance": 405 * XMR, "wallet_height": 10, "daemon_height": 10}}])
        self.assertEqual(calls, [("refresh_monero_wallet", {"rescan": True})])
        self.assertIn("405 XMR", res["message"])
        self.assertIn("al día", res["message"])

    def test_swaps_in_progress_falls_back_to_wake(self):
        res, calls = self.run_action([{"error": '{"code":-32602,"message":"Cannot rescan the Monero wallet while swaps are in progress"}'},
                                      {"result": {"balance": 400 * XMR, "wallet_height": 8, "daemon_height": 10}}])
        self.assertEqual([c[1] for c in calls], [{"rescan": True}, {"rescan": False}])
        self.assertIn("swaps en curso", res["message"])
        self.assertIn("2 bloques", res["message"])

    def test_old_asb_without_method(self):
        with self.assertRaises(app.EditError) as cm:
            self.run_action([{"error": '{"code":-32601,"message":"Method not found"}'}])
        self.assertIn("v1.0.45", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
