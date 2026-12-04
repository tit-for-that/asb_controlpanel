"""Cambiar la cartera Monero del ASB: el panel no puede seguir enseñando ni usando los saldos de la anterior."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import datos as DB  # noqa: E402
import panel as app  # noqa: E402
import withdrawals as W  # noqa: E402
import xmr_retiro as XR  # noqa: E402


class PoolWalletChangeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.root / "live"
        self.src.mkdir()
        (self.src / "asb-wallet.keys").write_bytes(b"old-keys")
        (self.src / "asb-wallet").write_bytes(b"old-cache")
        self.pool = XR.Pool(self.root / "sync", lambda: {"asb": {"dir": self.src}})
        self.addr = "OLD"
        self.calls = []

        def call(method, params=None, timeout=60):
            self.calls.append(method)
            return {"address": self.addr} if method == "get_address" else {}
        self.enterContext(patch.object(self.pool, "call", side_effect=call))

    def test_new_keys_drop_old_balances_and_cache(self):
        self.pool._open("asb", self.src)
        self.pool.state["asb"].update(balance=7, unlocked=7)
        # el ASB pasa a otra cartera (otras claves, sin caché)
        (self.src / "asb-wallet.keys").write_bytes(b"new-keys")
        (self.src / "asb-wallet").unlink()
        self.addr = "NEW"
        self.pool._open("asb", self.src)        # ya estaba abierta, pero con las claves viejas: se reabre
        self.assertEqual(self.pool.state["asb"], {"address": "NEW"})
        self.assertEqual((self.root / "sync" / "w" / "asb.keys").read_bytes(), b"new-keys")
        self.assertFalse((self.root / "sync" / "w" / "asb").exists())
        self.assertIn("close_wallet", self.calls)

    def test_address_mismatch_drops_state(self):
        self.pool.state["asb"] = {"balance": 7, "unlocked": 7, "address": "OLD"}
        self.addr = "NEW"
        self.pool._open("asb", self.src)
        self.assertEqual(self.pool.state["asb"], {"address": "NEW"})

    def test_forget(self):
        self.pool.state["asb"] = {"balance": 7}
        self.pool.prepared = {"id": "asb", "revision": "r", "metas": ["m"], "until": 9e9}
        with patch.object(self.pool, "restart") as r:
            self.pool.forget("asb")
        self.assertEqual(self.pool.state["asb"], {})
        self.assertIsNone(self.pool.prepared)    # lo revisado con la cartera anterior no se puede enviar
        r.assert_called_once()

    def test_state_saved_without_address_is_dropped(self):
        self.pool.state["asb"] = {"balance": 7, "unlocked": 7}    # estado.json de antes de guardar la dirección
        self.pool._open("asb", self.src)
        self.assertEqual(self.pool.state["asb"], {"address": "OLD"})

    def test_relay_refuses_if_wallet_changed_since_review(self):
        self.pool._open("asb", self.src)
        self.pool.prepared = {"id": "asb", "revision": "r", "metas": ["m"], "until": 9e9, "address": "OLD"}
        (self.src / "asb-wallet.keys").write_bytes(b"new-keys")
        self.addr = "NEW"
        with patch.object(self.pool, "_ensure_rpc"):
            with self.assertRaises(XR.XmrError):
                self.pool.relay("asb", "r")
        self.assertNotIn("relay_tx", self.calls)


class WalletRowsTest(unittest.TestCase):
    def test_stale_state_is_not_shown_for_the_new_address(self):
        pool = XR.Pool(Path(self.enterContext(tempfile.TemporaryDirectory())), dict)
        pool.state["asb"] = {"balance": 7, "unlocked": 7, "address": "OLD"}
        self.enterContext(patch.object(app, "XP", pool))
        self.enterContext(patch.object(app, "xmr_sources", lambda: {"asb": {"dir": "/x", "address": "NEW", "label": "Wallet del atomic_xmr"}}))
        self.enterContext(patch.object(app, "mined_btc", list))
        self.enterContext(patch.object(app, "btc_balances", lambda a: {}))
        self.enterContext(patch.object(app, "DATOS", DB.Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "d.sqlite")))
        row = next(r for r in app.all_wallets({}) if r["key"] == "xmr:asb")
        self.assertEqual((row["balance"], row["available"], row["syncing"]), (None, None, True))
        pool.state["asb"]["address"] = "NEW"
        row = next(r for r in app.all_wallets({}) if r["key"] == "xmr:asb")
        self.assertEqual((row["balance"], row["available"]), (7, 7))

    def test_mismatch_error_is_not_hidden(self):
        pool = XR.Pool(Path(self.enterContext(tempfile.TemporaryDirectory())), dict)
        pool.state["m1"] = {"address": "REAL", "error": "La copia no corresponde a la dirección esperada"}
        self.enterContext(patch.object(app, "XP", pool))
        self.enterContext(patch.object(app, "xmr_sources", lambda: {"m1": {"dir": "/x", "address": "INFO", "label": "m1"}}))
        self.enterContext(patch.object(app, "mined_btc", list))
        self.enterContext(patch.object(app, "btc_balances", lambda a: {}))
        self.enterContext(patch.object(app, "DATOS", DB.Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "d.sqlite")))
        row = next(r for r in app.all_wallets({}) if r["key"] == "xmr:m1")
        self.assertEqual((row["syncing"], row["balance"]), (False, None))
        self.assertIn("no corresponde", row["error"])

    def test_log_balance_before_wallet_change_is_ignored(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        line = '{"timestamp":"%s","fields":{"message":"Refresh done, balance (all accounts): %s, unlocked: %s"}}\n'
        (d / "tracing-monero-wallet.log").write_text(line % ("2026-12-01T10:00:00.1Z", "5.0", "5.0"))
        self.enterContext(patch.object(app, "LOG_DIR", d))
        changed = app._ts_epoch("2026-12-02T10:00:00")
        self.assertEqual(app.xmr_from_logs()["refresh"]["unlocked"], "5.0")
        self.assertNotIn("refresh", app.xmr_from_logs(changed))
        with open(d / "tracing-monero-wallet.log", "a") as f:
            f.write(line % ("2026-12-02T11:00:00.1Z", "0.0", "0.0"))
        self.assertEqual(app.xmr_from_logs(changed)["refresh"]["unlocked"], "0.0")

    def test_unlocked_error_is_explained(self):
        m = W.xmr_error("monero-wallet-rpc no pudo preparar la transacción", XR.XmrError("No unlocked balance in the specified account"), "asb")
        self.assertIn("10 bloques", m)
        self.assertIn("No unlocked balance", m)
        self.assertIn("cambiar la cartera del atomic_xmr", m)
        m = W.xmr_error("x", XR.XmrError("not enough unlocked money"), "m1")
        self.assertIn("no hay bastantes", m)
        self.assertNotIn("cartera del atomic_xmr", m)
        self.assertEqual(W.xmr_error("x", XR.XmrError("otro")), "x: otro")


if __name__ == "__main__":
    unittest.main()
