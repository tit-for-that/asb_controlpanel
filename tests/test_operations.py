import errno
import os
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app


class Withdrawals(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        password = self.root / "password"
        password.write_text("test")
        self.rules = app.RT.Rules(self.root)
        for key, value in {
            "PASSWORD_FILE": password, "WD": self.rules, "_btcbal": {},
        }.items():
            self.enterContext(patch.object(app, key, value))
        self.enterContext(patch.object(app.PS, "get", return_value={"withdraw_btc": True, "withdraw_xmr": True, "lang": "es"}))
        self.enterContext(patch.object(app, "_log_change"))
        self.enterContext(patch.object(app, "_notify"))
        self.enterContext(patch.object(app.STATUS, "invalidate"))

    def bind_withdrawals(self):
        self.enterContext(patch.object(app, "WITHDRAWALS", app.make_withdrawals()))

    def xmr_wallet(self):
        wallet = {"dir": self.root, "address": "source", "label": "test wallet"}
        sources = lambda: {"test": wallet}
        pool = app.XR.Pool(self.root, sources)
        self.enterContext(patch.object(app, "XP", pool))
        self.enterContext(patch.object(app, "xmr_sources", sources))
        self.enterContext(patch.object(app, "xmr_daemon", return_value=("test", None)))
        self.enterContext(patch.object(app.RT, "validate_xmr", side_effect=lambda addr, _: addr))
        for method in ("_ensure_rpc", "_open", "_refresh"):
            self.enterContext(patch.object(pool, method))

        def rpc(method, params, timeout):
            if method == "transfer":
                target = params["destinations"][0]
                return {"amount": target["amount"], "fee": 100, "tx_metadata": target["address"]}
            self.assertEqual(method, "relay_tx")
            return {"tx_hash": params["hex"]}

        call = self.enterContext(patch.object(pool, "call", side_effect=rpc))
        self.bind_withdrawals()
        return call, {"wallet": "xmr:test", "address": "first", "amount": "1"}

    def test_xmr_only_relays_the_reviewed_transaction(self):
        call, first = self.xmr_wallet()
        second = {**first, "address": "second", "amount": "2"}
        a = app.withdraw_action({**first, "action": "preview"})
        b = app.withdraw_action({**second, "action": "preview"})
        with self.assertRaisesRegex(app.EditError, "caducado"):
            app.withdraw_action({**first, "action": "send", "token": a["token"]})
        self.assertEqual([c.args[0] for c in call.call_args_list], ["transfer", "transfer"])
        out = app.withdraw_action({**second, "action": "send", "token": b["token"]})
        self.assertEqual(out["txids"], ["second"])
        self.assertEqual(out["amount"], "2")

    def test_xmr_send_checks_updated_limit(self):
        call, data = self.xmr_wallet()
        preview = app.withdraw_action({**data, "action": "preview"})
        self.rules.set_rules(daily_limit_xmr="0.5")
        with self.assertRaisesRegex(app.EditError, "límite"):
            app.withdraw_action({**data, "action": "send", "token": preview["token"]})
        self.assertEqual([c.args[0] for c in call.call_args_list], ["transfer"])

    def xmr_split_wallet(self, swaps=()):
        wallet = {"dir": self.root, "address": "own", "label": "Wallet del ASB"}
        sources = lambda: {"asb": wallet}
        pool = app.XR.Pool(self.root, sources)
        self.enterContext(patch.object(app, "XP", pool))
        self.enterContext(patch.object(app, "xmr_sources", sources))
        self.enterContext(patch.object(app, "xmr_daemon", return_value=("test", None)))
        self.active = list(swaps)
        self.enterContext(patch.object(app, "active_swaps", side_effect=lambda: self.active))
        for method in ("_ensure_rpc", "_open", "_refresh"):
            self.enterContext(patch.object(pool, method))
        pool.state["asb"] = {"balance": 5 * 10 ** 12, "unlocked": 4 * 10 ** 12}

        def rpc(method, params=None, timeout=60):
            if method == "get_address":
                return {"address": "own"}
            if method == "incoming_transfers":
                return {"transfers": [{"amount": 4 * 10 ** 12, "unlocked": True}, {"amount": 10 ** 12, "unlocked": False}]}
            if method == "sweep_all":
                return {"amount_list": [4 * 10 ** 12 - 300], "fee_list": [300], "tx_metadata_list": ["meta"]}
            self.assertEqual(method, "relay_tx")
            return {"tx_hash": "split-tx"}

        call = self.enterContext(patch.object(pool, "call", side_effect=rpc))
        self.bind_withdrawals()
        return call

    def test_xmr_split_sends_n_outputs_to_the_wallet_itself(self):
        call = self.xmr_split_wallet()
        self.rules.set_rules(allowlist_only=True, daily_limit_xmr="0.5")
        data = {"wallet": "xmr:asb", "parts": 4, "address": "attacker"}
        p = app.withdraw_action({**data, "action": "preview_split"})
        sweep = next(c for c in call.call_args_list if c.args[0] == "sweep_all").args[1]
        self.assertEqual((sweep["address"], sweep["outputs"], sweep["do_not_relay"], sweep["subaddr_indices_all"]), ("own", 4, True, True))
        self.assertEqual((p["address"], p["outputs"], p["outputs_free"], p["outputs_locked"]), ("own", 4, 1, 1))
        self.assertEqual(p["per_part"], app.RT.fmt_xmr((4 * 10 ** 12 - 300) // 4))
        out = app.withdraw_action({**data, "action": "send_split", "token": p["token"]})
        self.assertEqual(out["txids"], ["split-tx"])
        self.assertEqual(self.rules.used_24h("xmr"), 0)
        self.assertEqual(self.rules.history(1)[0]["kind"], "xmr_split")

    def test_xmr_split_token_does_not_send_with_other_parts_or_as_withdrawal(self):
        call = self.xmr_split_wallet()
        p = app.withdraw_action({"wallet": "xmr:asb", "parts": 4, "action": "preview_split"})
        with self.assertRaisesRegex(app.EditError, "no coinciden"):
            app.withdraw_action({"wallet": "xmr:asb", "parts": 5, "action": "send_split", "token": p["token"]})
        p = app.withdraw_action({"wallet": "xmr:asb", "parts": 4, "action": "preview_split"})
        with self.assertRaises(app.EditError):
            app.withdraw_action({"wallet": "xmr:asb", "address": "own", "amount": "todo", "action": "send", "token": p["token"]})
        self.assertNotIn("relay_tx", [c.args[0] for c in call.call_args_list])

    def test_xmr_split_checks_parts_and_swaps(self):
        call = self.xmr_split_wallet()
        for parts in (1, 16, "x", None):
            with self.assertRaisesRegex(app.EditError, "partes"):
                app.withdraw_action({"wallet": "xmr:asb", "parts": parts, "action": "preview_split"})
        p = app.withdraw_action({"wallet": "xmr:asb", "parts": 3, "action": "preview_split"})
        self.active = ["swap"]
        with self.assertRaisesRegex(app.EditError, "swap"):
            app.withdraw_action({"wallet": "xmr:asb", "parts": 3, "action": "send_split", "token": p["token"]})
        with self.assertRaisesRegex(app.EditError, "swap"):
            app.withdraw_action({"wallet": "xmr:asb", "parts": 3, "action": "preview_split"})
        self.assertNotIn("relay_tx", [c.args[0] for c in call.call_args_list])
        self.assertIsNone(app.XP.prepared)

    def test_xmr_split_rejects_tiny_parts(self):
        call = self.xmr_split_wallet()
        call.side_effect = lambda m, p=None, timeout=60: ({"address": "own"} if m == "get_address" else {"transfers": []} if m == "incoming_transfers"
                                                         else {"amount_list": [10 ** 9], "fee_list": [1], "tx_metadata_list": ["m"]})
        with self.assertRaisesRegex(app.EditError, "menos partes"):
            app.withdraw_action({"wallet": "xmr:asb", "parts": 2, "action": "preview_split"})
        self.assertIsNone(app.XP.prepared)

    def test_new_xmr_review_cancels_the_other_without_a_false_failure(self):
        call = self.xmr_split_wallet()
        base = call.side_effect

        def rpc(method, params=None, timeout=60):
            if method == "transfer":
                return {"amount": params["destinations"][0]["amount"], "fee": 100, "tx_metadata": "withdraw-meta"}
            return base(method, params, timeout)

        call.side_effect = rpc
        self.enterContext(patch.object(app.RT, "validate_xmr", side_effect=lambda addr, _: addr))
        wd = {"wallet": "xmr:asb", "address": "dest", "amount": "1"}
        w = app.withdraw_action({**wd, "action": "preview"})
        sp = app.withdraw_action({"wallet": "xmr:asb", "parts": 4, "action": "preview_split"})
        with self.assertRaisesRegex(app.EditError, "caducado"):
            app.withdraw_action({**wd, "action": "send", "token": w["token"]})
        self.assertEqual(self.rules.history(), [])
        out = app.withdraw_action({"wallet": "xmr:asb", "parts": 4, "action": "send_split", "token": sp["token"]})
        self.assertEqual(out["txids"], ["split-tx"])

    def test_xmr_split_checks_the_smallest_tx_when_there_are_several(self):
        call = self.xmr_split_wallet()
        base = call.side_effect
        call.side_effect = lambda m, p=None, timeout=60: ({"amount_list": [10 ** 12, 10 ** 9], "fee_list": [1, 1], "tx_metadata_list": ["a", "b"]}
                                                         if m == "sweep_all" else base(m, p, timeout))
        with self.assertRaisesRegex(app.EditError, "más pequeñas"):
            app.withdraw_action({"wallet": "xmr:asb", "parts": 4, "action": "preview_split"})
        self.assertIsNone(app.XP.prepared)

    def btc_wallet(self):
        (self.root / "info.json").write_text('{"address": "source"}')
        (self.root / "key.json").write_text('{"private_key_hex": "stub"}')
        self.enterContext(patch.object(app, "_wdir", return_value=self.root))
        self.enterContext(patch.object(app, "electrum_url", return_value="test"))
        self.enterContext(patch.object(app.RT, "validate_btc", side_effect=lambda addr, _: addr))
        self.enterContext(patch.object(app.BS, "prepare", return_value={
            "amount": 1000, "fee": 100, "fee_rate": 1, "vsize": 100, "rates": {},
            "balance": 5000, "hex": "stub", "txid": "test",
        }))
        self.bind_withdrawals()
        return {"wallet": "btc:test", "address": "destination", "amount": "0.00001"}

    def test_send_checks_current_allowlist(self):
        data = self.btc_wallet()
        self.rules.add_address("btc", data["address"], "trusted")
        self.rules.set_rules(allowlist_only=True)
        preview = app.withdraw_action({**data, "action": "preview"})
        self.rules.remove_address(data["address"])
        with patch.object(app.BS, "broadcast") as broadcast:
            with self.assertRaisesRegex(app.EditError, "libreta"):
                app.withdraw_action({**data, "action": "send", "token": preview["token"]})
        broadcast.assert_not_called()

    def test_concurrent_confirmations_share_daily_limit(self):
        data = self.btc_wallet()
        self.rules.set_rules(daily_limit_btc="0.00001")
        a, b = [app.withdraw_action({**data, "action": "preview"}) for _ in range(2)]
        entered, release, second_started, overlapping = (threading.Event() for _ in range(4))

        def broadcast(*_):
            if entered.is_set():
                overlapping.set()
            entered.set()
            self.assertTrue(release.wait(5))
            return None

        def confirm(review, started=None):
            if started:
                started.set()
            return app.withdraw_action({**data, "action": "send", "token": review["token"]})

        with patch.object(app.BS, "broadcast", side_effect=broadcast) as send, ThreadPoolExecutor(2) as workers:
            first = workers.submit(confirm, a)
            try:
                self.assertTrue(entered.wait(5))
                second = workers.submit(confirm, b, second_started)
                self.assertTrue(second_started.wait(5))
                self.assertFalse(overlapping.wait(0.1))
            finally:
                release.set()
            self.assertTrue(first.result(timeout=5)["ok"])
            with self.assertRaisesRegex(app.EditError, "límite"):
                second.result(timeout=5)
        send.assert_called_once()

    def test_asb_btc_preview_and_send_keep_the_existing_rpc_contract(self):
        self.enterContext(patch.object(app, "active_swaps", return_value=[]))
        self.enterContext(patch.object(app, "_rpc_num", return_value=2000))
        self.enterContext(patch.object(app.RT, "validate_btc", side_effect=lambda addr, _: addr))
        rpc = self.enterContext(patch.object(app, "rpc_call", return_value={
            "result": {"amount": 1000, "txid": "test"},
        }))
        self.bind_withdrawals()
        data = {"wallet": "btc:asb", "address": "destination", "amount": "0.00001"}
        preview = app.withdraw_action({**data, "action": "preview"})
        rpc.assert_not_called()
        result = app.withdraw_action({**data, "action": "send", "token": preview["token"]})
        rpc.assert_called_once_with("withdraw_btc", "test", ["destination", 1000])
        self.assertEqual(result["txid"], "test")

    def test_daily_limit_reads_beyond_display_history(self):
        self.rules.record({"kind": "btc", "ok": True, "sats": 1000})
        for _ in range(201):
            self.rules.record({"kind": "xmr", "ok": False})
        self.rules.set_rules(daily_limit_btc="0.00001")
        with self.assertRaisesRegex(app.RT.WithdrawError, "límite"):
            self.rules.check("btc", "destination", 1000)


class Restores(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.home / "staging"
        self.root = self.work / "backup"
        self.asb = self.home / "asb"
        self.panel = self.home / "panel"
        self.config = self.asb / "config.toml"
        self.old_seed = self.asb / "data" / "seed.pem"
        self.incoming_seed = self.root / "asb" / "data" / "seed.pem"
        for path, content in (
            (self.config, "old config"), (self.old_seed, "old seed"),
            (self.root / "asb" / "home" / "config.toml", "new config"),
            (self.incoming_seed, "new seed"),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        manifest = {"paths": {"asb_home": str(self.asb), "data_dir": str(self.asb / "data")}}
        self.running = {"asb", "simplex-bot"}
        self.events = []
        self.enterContext(patch.object(app.Path, "home", return_value=self.home))
        self.enterContext(patch.object(app, "HERE", self.panel))
        self.enterContext(patch.object(app, "SERVICE", "asb"))
        self.enterContext(patch.object(app, "_restore", {
            "test": {"work": self.work, "root": self.root, "man": manifest, "t": time.time()},
        }))
        self.enterContext(patch.object(app, "backup_sources", return_value={
            "asb_home": self.asb, "auth_file": self.asb / "rpc-auth", "wallets_dir": None,
            "simplex_dir": None, "config_file": self.config, "panel_dir": self.panel,
        }))
        self.enterContext(patch.object(app, "active_swaps", return_value=[]))
        self.enterContext(patch.object(app, "XP", app.XR.Pool(self.panel, dict)))
        self.enterContext(patch.object(app, "WD", app.RT.Rules(self.panel)))
        self.enterContext(patch.object(app, "WITHDRAWALS", app.make_withdrawals()))
        self.enterContext(patch.object(app, "_log_change"))
        self.enterContext(patch.object(app, "_sessions", {}))
        self.timer = self.enterContext(patch.object(app.threading, "Timer"))
        self.enterContext(patch.object(app.SVC, "managed", return_value=True))
        self.enterContext(patch.object(app.SVC, "set_running", side_effect=self.set_running))
        self.real_replace = os.replace

    def set_running(self, name, running):
        if running:
            self.running.add(name)
        else:
            self.running.remove(name)
        self.events.append((name, running))

    def replace(self, src, dst):
        self.assertEqual(self.running, set(), "los servicios deben seguir parados durante el cambio")
        return self.real_replace(src, dst)

    def test_restores_before_restarting_services(self):
        with patch.object(app.BK.os, "replace", side_effect=self.replace):
            result = app.restore_apply("test")
        self.assertEqual(self.config.read_text(), "new config")
        self.assertEqual(self.old_seed.read_text(), "new seed")
        self.assertEqual((Path(result["previous_dir"]) / "asb" / "data" / "seed.pem").read_text(), "old seed")
        self.assertEqual(self.events, [("asb", False), ("simplex-bot", False), ("simplex-bot", True), ("asb", True)])
        self.timer.return_value.start.assert_called_once()

    def test_stop_failure_does_not_touch_files(self):
        def set_running(name, running):
            if name == "simplex-bot" and not running:
                raise RuntimeError("no se pudo parar SimpleX")
            self.set_running(name, running)

        with patch.object(app.SVC, "set_running", side_effect=set_running), patch.object(app.BK, "apply") as apply:
            with self.assertRaisesRegex(app.EditError, "no se pudo parar SimpleX"):
                app.restore_apply("test")
        apply.assert_not_called()
        self.assertEqual(self.running, {"asb", "simplex-bot"})
        self.assertIn("test", app._restore)
        self.timer.assert_not_called()

    def test_rolls_back_after_partial_restore_before_restarting(self):
        def replace(src, dst):
            if Path(src).name == "incoming" and dst == self.old_seed.parent:
                self.assertEqual(self.config.read_text(), "new config")
                raise OSError("fallo simulado al instalar datos")
            return self.replace(src, dst)

        with patch.object(app.BK.os, "replace", side_effect=replace):
            with self.assertRaisesRegex(app.EditError, "fallo simulado"):
                app.restore_apply("test")
        self.assertEqual(self.config.read_text(), "old config")
        self.assertEqual(self.old_seed.read_text(), "old seed")
        self.assertEqual(self.running, {"asb", "simplex-bot"})
        self.assertFalse(app.XP.paused)
        self.timer.assert_not_called()

    def test_failed_rollback_leaves_services_stopped(self):
        def replace(src, dst):
            if dst == self.old_seed.parent:
                raise OSError("fallo de disco")
            return self.replace(src, dst)

        with patch.object(app.BK.os, "replace", side_effect=replace):
            with self.assertRaisesRegex(app.EditError, "No se pudo revertir"):
                app.restore_apply("test")
        self.assertEqual(self.running, set())
        self.assertTrue(app.XP.paused)
        self.timer.assert_not_called()

    def test_cross_device_backup_keeps_original_for_rollback(self):
        def replace(src, dst):
            if src == self.old_seed.parent and "restaurar-anterior-" in str(dst):
                raise OSError(errno.EXDEV, "otro sistema de archivos")
            if Path(src).name == "incoming" and dst == self.old_seed.parent:
                raise OSError("fallo simulado")
            return self.replace(src, dst)

        with patch.object(app.BK.os, "replace", side_effect=replace):
            with self.assertRaisesRegex(app.EditError, "fallo simulado"):
                app.restore_apply("test")
        self.assertEqual(self.old_seed.read_text(), "old seed")
        self.assertEqual(self.config.read_text(), "old config")
        self.assertEqual(self.running, {"asb", "simplex-bot"})


if __name__ == "__main__":
    unittest.main()


class Fixes(unittest.TestCase):
    """Arreglos de la revisión: ASB no gestionado, sincronización Monero ocupada y regla de sudo ausente."""

    def test_unmanaged_asb_does_not_touch_files(self):
        stopped = []
        with patch.object(app.restoration.service, "managed", side_effect=lambda name: name != "asb"), \
                patch.object(app.restoration.service, "set_running", side_effect=lambda n, r: stopped.append((n, r))), \
                patch.object(app.restoration.backup, "apply") as apply:
            with self.assertRaisesRegex(app.restoration.RestoreError, "no está en systemd"):
                app.restoration.restore({"man": {}, "root": "x"}, services=("asb", "simplex-bot"), required=("asb",),
                                        previous_dir="p", sources={}, before_apply=lambda: None)
        apply.assert_not_called()
        self.assertEqual(stopped, [])

    def test_missing_optional_service_is_skipped(self):
        events = []
        with patch.object(app.restoration.service, "managed", side_effect=lambda name: name == "asb"), \
                patch.object(app.restoration.service, "set_running", side_effect=lambda n, r: events.append((n, r))), \
                patch.object(app.restoration.backup, "apply"):
            app.restoration.restore({"man": {}, "root": "x"}, services=("asb", "simplex-bot"), required=("asb",),
                                    previous_dir="p", sources={"asb_home": "a", "auth_file": "b", "panel_dir": "c",
                                                               "wallets_dir": None, "simplex_dir": None, "config_file": None},
                                    before_apply=lambda: None)
        self.assertEqual(events, [("asb", False), ("asb", True)])

    def test_sudo_without_rule_explains_install_sh(self):
        with patch.object(app.SVC, "MANAGER", "systemd"), \
                patch.object(app.SVC, "_service_command", side_effect=RuntimeError("sudo: se requiere una contraseña")):
            with self.assertRaisesRegex(RuntimeError, "install.sh"):
                app.SVC.set_running("asb", False)

    def test_other_service_errors_are_not_rewritten(self):
        with patch.object(app.SVC, "MANAGER", "systemd"), \
                patch.object(app.SVC, "_service_command", side_effect=RuntimeError("Job for asb.service failed")):
            with self.assertRaisesRegex(RuntimeError, "Job for asb.service failed"):
                app.SVC.set_running("asb", False)

    def _hold(self, lock):
        taken, release = threading.Event(), threading.Event()

        def holder():
            with lock:
                taken.set()
                release.wait(5)
        t = threading.Thread(target=holder)
        t.start()
        taken.wait(5)
        return release, t

    def test_xmr_review_does_not_hang_while_another_wallet_syncs(self):
        with tempfile.TemporaryDirectory() as d:
            pool = app.XR.Pool(Path(d), lambda: {"w": {"dir": d}})
            release, t = self._hold(pool.lock)
            try:
                with patch.object(app.XR, "LOCK_WAIT", 0.1):
                    start = time.monotonic()
                    with self.assertRaisesRegex(app.XR.XmrError, "sincronizando"):
                        pool.prepare_tx("w", "addr", 1)
                    self.assertLess(time.monotonic() - start, 2)
            finally:
                release.set()
                t.join()

    def test_restore_does_not_hang_while_monero_syncs(self):
        with tempfile.TemporaryDirectory() as d:
            pool = app.XR.Pool(Path(d), dict)
            release, t = self._hold(pool.lock)
            try:
                with patch.object(app, "XP", pool), patch.object(app, "RESTORE_LOCK_WAIT", 0.1), \
                        patch.object(app, "_restore_apply") as inner:
                    with self.assertRaisesRegex(app.EditError, "sincronizando una cartera Monero"):
                        app.restore_apply("tok")
                    inner.assert_not_called()
                self.assertTrue(app._backup_lock.acquire(blocking=False), "el candado de backups debe quedar libre")
                app._backup_lock.release()
            finally:
                release.set()
                t.join()



class CompraMoneroNode(unittest.TestCase):
    """BTC → XMR usa el nodo Monero del asb, también con usuario y contraseña (que van aparte de la url)."""

    def test_asb_node_with_login(self):
        with patch.object(app, "active_daemon_url", return_value="http://alice:s%40cr%3Aet@node.example:18089"):
            self.assertEqual(app._compra_monero_node(), ("http://node.example:18089", "alice:s@cr:et"))
            info = app._compra_nodes_info({"monero_node": "http://node.example:18089", "electrum_urls": []})
            self.assertEqual((info["monero_from"], info["monero_why_not"]), ("asb", None))

    def test_asb_node_without_login_and_no_node(self):
        with patch.object(app, "active_daemon_url", return_value="http://127.0.0.1:18081"):
            self.assertEqual(app._compra_monero_node(), ("http://127.0.0.1:18081", None))
        with patch.object(app, "active_daemon_url", return_value=None), patch.object(app, "node_settings", return_value={}):
            self.assertIsNone(app._compra_monero_node())
            self.assertEqual(app._compra_nodes_info({"electrum_urls": []})["monero_why_not"], "sin_nodo")
