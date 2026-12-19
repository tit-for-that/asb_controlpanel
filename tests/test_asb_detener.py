"""Estado → «Detener» / «Iniciar» el atomic_xmr y la marca de detenido a mano."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import panel as app  # noqa: E402

spec = importlib.util.spec_from_file_location("release_worker_held", ROOT / "deploy/update.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class StopStart(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.held = self.root / "asb-detenido.json"
        self.enterContext(patch.object(app, "ASB_HELD_FILE", self.held))
        self.enterContext(patch.object(app.STATUS, "invalidate"))
        self.calls = []
        self.enterContext(patch.object(app.SVC, "set_running", side_effect=lambda n, r: self.calls.append((n, r))))
        self.pid = 1234
        self.enterContext(patch.object(app.SVC, "pid", side_effect=lambda n: self.pid))
        pw = self.root / "rpc-password"
        pw.write_text("x")
        self.enterContext(patch.object(app, "PASSWORD_FILE", pw))
        # El atomic_btc va con el atomic_xmr: en estas pruebas, sin compras pendientes y sin procesos de verdad.
        self.at_risk = []
        self.enterContext(patch.object(app.COMPRA, "at_risk", side_effect=lambda: self.at_risk))
        self.paused = []
        self.enterContext(patch.object(app.COMPRA, "pause_all", side_effect=lambda: self.paused.append(1) or {"watch": False, "job": None}))

    def test_stop_refuses_with_running_swaps_unless_forced(self):
        with patch.object(app, "active_swaps", return_value=[{"completed": False}]):
            r = app.asb_stop()
        self.assertFalse(r["ok"])
        self.assertTrue(r["need_force"])
        self.assertEqual(r["swaps"], 1)
        self.assertIn("reembolso", r["message"])
        self.assertEqual(self.calls, [])
        self.assertFalse(self.held.exists())

        with patch.object(app, "active_swaps", side_effect=AssertionError("no se pregunta")):
            r = app.asb_stop(force=True)
        self.assertTrue(r["ok"])
        self.assertEqual(self.calls, [("asb", False)])
        self.assertIsInstance(json.loads(self.held.read_text())["t"], int)

    def test_stop_without_rpc_asks_for_force(self):
        with patch.object(app, "active_swaps", side_effect=app.EditError("No se pudo comprobar si hay swaps en curso: x")):
            r = app.asb_stop()
        self.assertTrue(r["need_force"])
        self.assertEqual(self.calls, [])

    def test_stop_with_no_swaps_and_a_failing_manager_leaves_no_mark(self):
        with patch.object(app, "active_swaps", return_value=[]):
            self.assertTrue(app.asb_stop()["ok"])
        self.held.unlink()
        with patch.object(app, "active_swaps", return_value=[]), \
                patch.object(app.SVC, "set_running", side_effect=RuntimeError("sin permiso")):
            with self.assertRaisesRegex(app.EditError, "sin permiso"):
                app.asb_stop()
        self.assertFalse(self.held.exists())

    def test_start_clears_the_mark_and_restores_it_if_start_fails(self):
        self.pid = None
        self.held.write_text(json.dumps({"t": 5}))
        with patch.object(app.SVC, "set_running", side_effect=RuntimeError("falló")):
            with self.assertRaises(app.EditError):
                app.asb_start()
        self.assertEqual(json.loads(self.held.read_text()), {"t": 5})
        self.assertTrue(app.asb_start()["ok"])
        self.assertEqual(self.calls, [("asb", True)])
        self.assertFalse(self.held.exists())

    def test_held_asb_is_not_restarted_and_does_not_block_checks(self):
        self.pid = None
        self.held.write_text(json.dumps({"t": 5}))
        with patch("os.kill") as kill, patch.object(app, "active_swaps", side_effect=AssertionError("no se pregunta")):
            self.assertIn("detenido a mano", app.restart_asb()["message"])
            app.restart_check_only()   # actualizar o cambiar el nodo no se bloquea
        kill.assert_not_called()

    def test_status_reports_held_and_drops_a_stale_mark(self):
        self.held.write_text(json.dumps({"t": int(time.time())}))
        with patch.object(app.SVC, "status", return_value={"active": "inactive", "sub": "dead"}):
            self.assertTrue(app.service_status()["held"])
        with patch.object(app.SVC, "status", return_value={"active": "active", "sub": "running"}):
            self.assertNotIn("held", app.service_status())
            self.assertTrue(self.held.exists())   # recién detenido: puede seguir parándose
        self.held.write_text(json.dumps({"t": int(time.time()) - 600}))
        with patch.object(app.SVC, "status", return_value={"active": "active", "sub": "running"}):
            app.service_status()
        self.assertFalse(self.held.exists())   # arrancado fuera del panel: la marca ya no vale

    def test_snapshot_of_a_held_asb_is_not_stale(self):
        self.held.write_text(json.dumps({"t": int(time.time())}))
        with patch.object(app.SVC, "status", side_effect=lambda n: {"active": "inactive", "sub": "dead"}), \
                patch.object(app, "asb_proc", return_value={"pid": None, "active": "inactive", "down_since": 1}), \
                patch.object(app, "rpc_all") as rpc_all, patch.object(app, "log_summary", return_value={}), \
                patch.object(app, "electrum_check", return_value={"url": None, "ok": None}), \
                patch.object(app, "wallet_rows", return_value=[]), \
                patch.object(app, "btc_redeem_cached", return_value=None):
            snap, error = app._collect_status()
            self.assertIsNone(error)
            self.assertTrue(snap["service"]["held"])
            self.assertEqual(snap["asb_off"]["state"], "held")
            self.held.unlink()
            # Parado sin la marca (caído o sin arrancar): tampoco son datos antiguos, es un estado; y no se llama al RPC.
            snap, error = app._collect_status()
            self.assertIsNone(error)
            self.assertEqual(snap["asb_off"]["state"], "stopped")
            self.assertIs(snap["asb_running"], False)
            rpc_all.assert_not_called()

    def test_restore_keeps_a_held_asb_stopped(self):
        events = []
        with patch.object(app.restoration.service, "managed", return_value=True), \
                patch.object(app.restoration.service, "set_running", side_effect=lambda n, r: events.append((n, r))), \
                patch.object(app.restoration.backup, "apply"):
            app.restoration.restore({"man": {}, "root": "x"}, services=("asb", "simplex-bot"), required=("asb",),
                                    previous_dir="p", sources={"asb_home": "a", "auth_file": "b", "panel_dir": "c",
                                                               "wallets_dir": None, "simplex_dir": None, "config_file": None},
                                    before_apply=lambda: None, keep_stopped=("asb",))
        self.assertEqual(events, [("asb", False), ("simplex-bot", False), ("simplex-bot", True)])

    def test_alerts_ignore_a_held_asb(self):
        av = app.AVISOS
        flags = []
        with patch.object(av, "_flag", side_effect=lambda key, cond, *a, **k: flags.append((key, cond)) if key == "asb" else None), \
                patch.dict(av.src, {"service": lambda: {"active": "inactive", "sub": "dead", "held": 5}, "node": lambda: None}):
            try:
                av.check()
            except Exception:  # noqa: BLE001 — el resto de comprobaciones no importa aquí
                pass
        self.assertEqual(flags, [("asb", False)])


class Updater(unittest.TestCase):
    def test_started_needs_the_asb_unless_held(self):
        self.assertTrue(worker.started("panel RUNNING pid 1\nasb RUNNING pid 2"))
        self.assertFalse(worker.started("panel RUNNING pid 1\nasb STOPPED"))
        self.assertTrue(worker.started("panel RUNNING pid 1\nasb STOPPED", held=True))
        self.assertFalse(worker.started("panel STARTING\nasb STOPPED", held=True))

    def test_probe_ignores_supervisorctl_exit_code_3(self):
        # supervisorctl status sale con 3 en cuanto un programa no está RUNNING: con el atomic_xmr detenido a mano el
        # panel en marcha tiene que bastar (v1.0.74/v1.0.75 miraban el código de salida y deshacían la actualización).
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        held = tmp / "asb-detenido.json"
        self.enterContext(patch.object(worker, "HELD", held))
        out = "panel                            RUNNING   pid 625, uptime 0:00:01\nasb                              STOPPED   Dec 19 09:05 AM\n"
        run = Mock(return_value=subprocess.CompletedProcess([], 3, out, ""))
        self.assertFalse(worker.probe_started(run))  # sin la marca el atomic_xmr tiene que estar en marcha
        held.write_text("{}")
        self.assertTrue(worker.probe_started(run))
        self.assertEqual(run.call_args[0][0][-3:], ["status", "panel", "asb"])
        run.return_value = subprocess.CompletedProcess([], 3, "panel STARTING\nasb STOPPED\n", "")
        self.assertFalse(worker.probe_started(run))
        run.return_value = subprocess.CompletedProcess([], 2, "unix:///var/lib/atomic-market/supervisor.sock no such file\n", "")
        self.assertFalse(worker.probe_started(run))

    def test_apply_with_a_held_asb_does_not_roll_back(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        held = tmp / "asb-detenido.json"
        held.write_text("{}")
        self.enterContext(patch.object(worker, "HELD", held))
        with patch("subprocess.run") as run:
            worker.check_swaps()   # sin atomic_xmr no se pregunta por los swaps
            run.assert_not_called()


class Launcher(unittest.TestCase):
    """deploy/atomic_xmr-start (LXC/Docker): con la marca pide a Supervisor que lo pare en vez de arrancarlo."""

    def run_start(self, held):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "panel").mkdir()
        (tmp / "configured").touch()
        if held:
            (tmp / "panel/asb-detenido.json").write_text("{}")
        fake = tmp / "fakebin"
        fake.mkdir()
        (fake / "supervisorctl").write_text('#!/bin/sh\necho "$@" > "$HOME/called"\nkill -TERM $PPID\n')
        (fake / "supervisorctl").chmod(0o755)
        script = (ROOT / "deploy/atomic_xmr-start").read_text().replace("/opt/atomic-market/bin/atomic_xmr", "echo ARRANCA")
        (tmp / "start").write_text(script)
        env = dict(os.environ, HOME=str(tmp), PATH=f"{fake}:{os.environ['PATH']}", ASB_HOME=str(tmp), PANEL_PUBLIC_PORT="0")
        r = subprocess.run(["/bin/sh", str(tmp / "start")], env=env, capture_output=True, text=True, timeout=20)
        called = (tmp / "called").read_text().strip() if (tmp / "called").exists() else None
        return r, called

    def test_held_mark_stops_instead_of_starting(self):
        r, called = self.run_start(True)
        self.assertNotIn("ARRANCA", r.stdout)
        self.assertEqual(called, "-c /opt/atomic-market/deploy/supervisord.conf stop asb")
        r, called = self.run_start(False)
        self.assertIn("ARRANCA", r.stdout)
        self.assertIsNone(called)


if __name__ == "__main__":
    unittest.main()
