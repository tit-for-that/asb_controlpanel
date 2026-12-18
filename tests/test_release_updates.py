import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import panel

spec = importlib.util.spec_from_file_location("release_worker", ROOT / "deploy/update.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


class ReleaseUpdateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "installed"
        (self.root / "deploy").mkdir(parents=True)
        version = self.root / "deploy/VERSION"
        version.write_text("v1.0.7")
        (self.tmp / "request").touch()
        for mod, key, value in [(panel, "RELEASE_VERSION", version), (panel, "UPDATE_STATE", self.tmp),
                                (panel, "UPDATES_CACHE", self.tmp / "cache"), (worker, "ROOT", self.root),
                                (panel, "SESSIONS_RESUME", self.tmp / "sesiones.json"),
                                (worker, "STATE", self.tmp)]:
            self.enterContext(patch.object(mod, key, value))
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            for name, data in [("VERSION", b"v1.0.10"), ("supervisord.conf", b"stdout_logfile=/dev/stdout")]:
                entry = tarfile.TarInfo("package/deploy/" + name)
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
        self.archive = archive.getvalue()
        self.release = dict(tag_name="v1.0.10", draft=False, prerelease=False,
                            assets=[dict(name=worker.ASSET, digest="sha256:" + hashlib.sha256(self.archive).hexdigest())])
        def download(request, **kwargs):
            url = getattr(request, "full_url", request)
            return io.BytesIO(json.dumps(self.release).encode() if "api.github.com" in url else self.archive)
        self.enterContext(patch("urllib.request.urlopen", side_effect=download))

    def test_offer_and_request(self):
        self.assertTrue(panel.updates_data()["can_update"])
        with patch.object(panel, "restart_check_only", side_effect=panel.EditError("swaps activos")):
            with self.assertRaises(panel.EditError):
                panel.request_update("v1.0.10")
        self.assertEqual((self.tmp / "request").read_text(), "")
        with patch.object(panel, "restart_check_only"):
            panel.request_update("v1.0.10")
            self.assertFalse(panel.updates_data()["can_update"])

    def _job(self, status, installed="v1.0.7"):
        (self.root / "deploy/VERSION").write_text(installed)
        status_file = self.tmp / "status.json"
        status_file.write_text(json.dumps(status))
        os.utime(self.tmp / "request", (1, 1))  # la solicitud es anterior: no está «en cola»
        return panel.updates_data()

    def test_old_done_is_hidden_when_another_update_is_pending(self):
        d = self._job({"tag": "v1.0.7", "phase": "done", "message": "Actualización instalada."})
        self.assertTrue(d["update_available"])
        self.assertEqual(d["job"], {})

    def test_done_for_another_version_is_hidden(self):
        d = self._job({"tag": "v1.0.9", "phase": "done", "message": "Actualización instalada."}, "v1.0.10")
        self.assertFalse(d["update_available"])
        self.assertEqual(d["job"], {})

    def test_done_matching_installed_names_the_version(self):
        d = self._job({"tag": "v1.0.10", "phase": "done", "message": "Actualización instalada."}, "v1.0.10")
        self.assertEqual(d["job"]["phase"], "done")
        self.assertEqual(d["job"]["message"], "Actualización a v1.0.10 instalada.")

    def test_error_about_an_older_target_is_hidden(self):
        d = self._job({"tag": "v1.0.8", "phase": "error", "message": "falló"})
        self.assertEqual(d["job"], {})

    def test_error_about_the_offered_version_is_shown(self):
        d = self._job({"tag": "v1.0.10", "phase": "error", "message": "falló"})
        self.assertEqual(d["job"], {"tag": "v1.0.10", "phase": "error", "message": "falló"})

    def test_running_phases_are_untouched(self):
        for phase in ("downloading", "applying"):
            d = self._job({"tag": "v1.0.8", "phase": phase, "message": "…"})
            self.assertEqual(d["job"]["phase"], phase)
            self.assertFalse(d["can_update"])
        os.utime(self.tmp / "status.json", (1, 1))
        d = panel.updates_data()
        self.assertEqual(d["job"]["phase"], "error")
        self.assertIn("interrumpió", d["job"]["message"])
        (self.tmp / "request").write_text("v1.0.10\n")
        os.utime(self.tmp / "request", None)
        self.assertEqual(panel.updates_data()["job"]["phase"], "queued")

    def test_apply_and_rollback(self):
        with patch.object(worker, "check_swaps"), patch("time.sleep"), patch("subprocess.run") as run:
            run.return_value = Mock(returncode=0, stdout="panel RUNNING\nasb RUNNING")
            worker.apply("v1.0.10")
            self.assertFalse(panel.updates_data()["update_available"])
            (self.root / "deploy/VERSION").write_text("v1.0.7")
            run.return_value = Mock(returncode=1, stdout="")
            with self.assertRaisesRegex(RuntimeError, "restaurado"):
                worker.apply("v1.0.10")
            self.assertEqual((self.root / "deploy/VERSION").read_text(), "v1.0.7")

    def test_bad_digest(self):
        self.release["assets"][0]["digest"] = "sha256:" + "0"*64
        with self.assertRaisesRegex(ValueError, "suma"):
            worker.apply("v1.0.10")
        self.assertEqual((self.root / "deploy/VERSION").read_text(), "v1.0.7")


    def test_successful_update_prepares_nym_and_rollback_does_not(self):
        with patch.object(worker, "check_swaps"), patch("time.sleep"), patch("subprocess.run") as run, \
                patch.object(worker, "prepare_nym") as prep:
            run.return_value = Mock(returncode=0, stdout="panel RUNNING\nasb RUNNING")
            worker.apply("v1.0.10")
            prep.assert_called_once()
            (self.root / "deploy/VERSION").write_text("v1.0.7")
            run.return_value = Mock(returncode=1, stdout="")
            with self.assertRaises(RuntimeError):
                worker.apply("v1.0.10")
            prep.assert_called_once()

    def test_failed_nym_setup_does_not_undo_the_update(self):
        with patch.object(worker, "check_swaps"), patch("time.sleep"), patch("subprocess.run") as run, \
                patch.object(worker, "prepare_nym", side_effect=OSError("x")):
            run.return_value = Mock(returncode=0, stdout="panel RUNNING\nasb RUNNING")
            worker.apply("v1.0.10")
        self.assertEqual((self.root / "deploy/VERSION").read_text(), "v1.0.10")

    def test_status_reports_steps_percent_and_download_bytes(self):
        """status.json lleva el paso, el porcentaje y los bytes de la descarga para la barra de Updates."""
        seen = []
        real = worker.status
        def spy(*a, **k):
            real(*a, **k)
            seen.append(json.loads((self.tmp / "status.json").read_text()))
        self.release["assets"][0]["size"] = len(self.archive)
        with patch.object(worker, "check_swaps"), patch("time.sleep"), patch("subprocess.run") as run, \
                patch.object(worker, "status", side_effect=spy), patch.object(worker, "prepare_nym"), \
                patch.object(worker, "prepare_monero_cli"), patch.object(worker, "prepare_simplex"), \
                patch.object(worker, "prepare_tor"):
            run.return_value = Mock(returncode=0, stdout="panel RUNNING\nasb RUNNING")
            worker.JOB.clear()
            worker.apply("v1.0.10")
            worker.status("v1.0.10", "done", "Actualización a v1.0.10 instalada.")
        steps = [s["step"] for s in seen]
        order = ["check", "download", "verify", "extract", "swaps", "install", "restart", "probe", "extras"]
        self.assertEqual([x for i, x in enumerate(steps) if i == 0 or steps[i - 1] != x], order)
        percents = [s["percent"] for s in seen]
        self.assertEqual(percents, sorted(percents))
        self.assertEqual(seen[-1]["percent"], 100)
        self.assertEqual(seen[-1]["phase"], "done")
        last_dl = [s for s in seen if s["step"] == "download"][-1]
        self.assertEqual((last_dl["bytes"], last_dl["total"]), (len(self.archive), len(self.archive)))
        self.assertEqual(last_dl["percent"], worker.STEPS["verify"])
        self.assertIn("Descargando el paquete…", last_dl["message"])
        self.assertTrue(all(s["phase"] == "downloading" for s in seen if s["step"] in order[:5]))
        self.assertTrue(all(s["phase"] == "applying" for s in seen[:-1] if s["step"] in order[5:]))

    def test_error_keeps_the_step_where_it_failed(self):
        (self.tmp / "request").write_text("v1.0.10\n")
        with patch.object(worker, "check_swaps", side_effect=ValueError("Hay swaps en curso")):
            with self.assertRaises(ValueError):
                worker.main()
        job = json.loads((self.tmp / "status.json").read_text())
        self.assertEqual((job["phase"], job["step"], job["message"]), ("error", "swaps", "Hay swaps en curso"))
        self.assertEqual(job["percent"], worker.STEPS["swaps"])
        self.assertEqual((self.root / "deploy/VERSION").read_text(), "v1.0.7")
        d = panel.updates_data()
        self.assertEqual(d["job"]["step"], "swaps")

    def test_component_reports_show_in_the_update_bar(self):
        msgs = []
        with patch.object(worker, "check_swaps"), patch("time.sleep"), patch("subprocess.run") as run, \
                patch.object(worker, "prepare_nym") as nym, patch.object(worker, "prepare_simplex") as simplex, \
                patch.object(worker, "prepare_tor") as tor, patch.object(worker, "fix_links") as links, \
                patch.object(worker, "prepare_monero_cli", side_effect=lambda: worker.monero_report("running", "Descargando monero 5/85 MB")), \
                patch.object(worker, "status", side_effect=lambda *a, **k: msgs.append(a[2])):
            run.return_value = Mock(returncode=0, stdout="panel RUNNING\nasb RUNNING")
            worker.apply("v1.0.10")
        self.assertIn("Preparando componentes: Descargando monero 5/85 MB", msgs)
        for prep in (nym, simplex, tor, links):
            prep.assert_called_once()
        self.assertIsNone(worker.ON_REPORT)

    def test_queued_job_has_its_step(self):
        (self.tmp / "request").write_text("v1.0.10\n")
        (self.tmp / "status.json").unlink(missing_ok=True)
        job = panel.updates_data()["job"]
        self.assertEqual((job["phase"], job["step"], job["percent"], job["tag"]), ("queued", "queued", 0, "v1.0.10"))


class UpdateSessionsTest(unittest.TestCase):
    """Las sesiones abiertas sobreviven al reinicio del panel durante una actualización (y solo entonces)."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(panel, "SESSIONS_RESUME", self.tmp / "sesiones.json"))
        self.enterContext(patch.dict(panel._sessions, clear=True))
        self.enterContext(patch.dict(panel._resumed, clear=True))

    def handler(self, tok):
        h = panel.Handler.__new__(panel.Handler)
        h.headers = {"Cookie": f"asb_session={tok}"}
        return h

    def restart(self, now=None):
        panel._sessions.clear()
        panel._resumed.clear()
        return panel.load_update_sessions(now)

    def test_sessions_survive_the_update_restart(self):
        panel._sessions["tok-a"] = panel.time.time() + 100
        panel._sessions["old"] = panel.time.time() - 1
        panel.keep_sessions_for_update()
        f = panel.SESSIONS_RESUME
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("tok-a", f.read_text())   # solo el SHA-256 de la cookie
        self.assertEqual(self.restart(), 1)
        self.assertFalse(f.exists())
        with patch.object(panel, "login_password", return_value="x"), patch.object(panel.PS, "get", return_value={"login": True}):
            self.assertTrue(self.handler("tok-a")._session())
            self.assertTrue(self.handler("tok-a")._session())
            self.assertFalse(self.handler("old")._session())
            self.assertFalse(self.handler("otra")._session())

    def test_old_file_is_ignored_and_closing_sessions_removes_it(self):
        panel._sessions["tok-a"] = panel.time.time() + 100
        panel.keep_sessions_for_update()
        self.assertEqual(self.restart(panel.time.time() + panel.SESSIONS_RESUME_SECS + 5), 0)
        panel._sessions["tok-a"] = panel.time.time() + 100
        panel.keep_sessions_for_update()
        panel.drop_sessions()
        self.assertFalse(panel.SESSIONS_RESUME.exists())
        self.assertEqual(self.restart(), 0)


class NymSetupHookTest(unittest.TestCase):
    """El actualizador (root) prepara el ayudante de Nym con scripts/instalar-nym.sh, sin comandos a mano."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "installed"
        (self.root / "scripts").mkdir(parents=True)
        (self.root / "deploy").mkdir()
        (self.root / "deploy/VERSION").write_text("v1.0.19")
        self.script = self.root / "scripts/instalar-nym.sh"
        self.script.write_text("#!/bin/sh\n")
        self.systemd = self.tmp / "systemd"
        self.systemd.mkdir()
        for key, value in [("ROOT", self.root), ("STATE", self.tmp), ("DOCKERENV", self.tmp / "no-docker"),
                           ("SYSTEMD", self.systemd)]:
            self.enterContext(patch.object(worker, key, value))
        self.run = self.enterContext(patch("subprocess.run", return_value=Mock(returncode=0, stdout="ok", stderr="")))
        self.euid = self.enterContext(patch("os.geteuid", return_value=0))

    def report(self):
        return json.loads((self.tmp / "nym-setup.json").read_text())

    def test_runs_install_script_for_panel_user_and_is_repeatable(self):
        for _ in range(2):
            self.assertTrue(worker.prepare_nym())
            self.assertTrue(self.report()["ok"])
        self.assertEqual(self.run.call_count, 2)
        for call in self.run.call_args_list:
            self.assertEqual(call.args[0], ["/bin/sh", str(self.script), "atomic-market"])
            self.assertNotIn("--instalar", call.args[0])  # nym-vpnd solo al pulsar «Instalar cliente»

    def test_only_as_root(self):
        self.euid.return_value = 1000
        self.assertFalse(worker.prepare_nym())
        self.run.assert_not_called()
        self.assertFalse((self.tmp / "nym-setup.json").exists())

    def test_skipped_in_docker_and_without_systemd(self):
        (self.tmp / "no-docker").touch()
        self.assertFalse(worker.prepare_nym())
        (self.tmp / "no-docker").unlink()
        self.systemd.rmdir()
        self.assertFalse(worker.prepare_nym())
        self.run.assert_not_called()

    def test_failure_is_reported_for_the_tab(self):
        self.run.return_value = Mock(returncode=1, stdout="", stderr="Hace falta systemd.\n")
        self.assertFalse(worker.prepare_nym())
        self.assertEqual(self.report(), {"ok": False, "t": self.report()["t"], "message": "Hace falta systemd."})
        self.run.side_effect = subprocess.TimeoutExpired("sh", 120)
        self.assertFalse(worker.prepare_nym())
        self.assertFalse(self.report()["ok"])

    def test_nym_request_prepares_without_touching_update_status(self):
        (self.tmp / "request").write_text("nym\n")
        with patch.object(worker, "apply") as apply:
            worker.main()
        apply.assert_not_called()
        self.assertTrue(self.report()["ok"])
        self.assertFalse((self.tmp / "status.json").exists())

    def test_nym_request_is_not_shown_as_an_update(self):
        (self.tmp / "request").write_text("nym\n")
        with patch.object(panel, "UPDATE_STATE", self.tmp), patch.object(panel, "RELEASE_VERSION", self.root / "deploy/VERSION"), \
                patch.object(panel, "UPDATES_CACHE", self.tmp / "cache"):
            (self.tmp / "cache").write_text(json.dumps({"checked": 2**40, "latest": {"tag": "v1.0.19", "ready": True}}))
            self.assertEqual(panel.updates_data()["job"], {})
            (self.tmp / "request").write_text("v1.0.20\n")
            self.assertEqual(panel.updates_data()["job"]["phase"], "queued")



class RootReleaseCheckTest(unittest.TestCase):
    """Con el kill switch de Nym el panel (no root) no llega a GitHub: lo consulta el actualizador, que es root."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "request").touch()
        version = self.tmp / "VERSION"
        version.write_text("v1.0.7")
        for mod, key, value in [(panel, "RELEASE_VERSION", version), (panel, "UPDATE_STATE", self.tmp),
                                (panel, "UPDATES_CACHE", self.tmp / "cache"), (worker, "STATE", self.tmp)]:
            self.enterContext(patch.object(mod, key, value))
        self.release = dict(tag_name="v1.0.10", draft=False, prerelease=False, body="notas",
                            assets=[dict(name=worker.ASSET, digest="sha256:" + "a" * 64, url="x")])

    def test_worker_check_writes_release_json(self):
        (self.tmp / "request").write_text("check\n")
        with patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(self.release).encode())), \
                patch.object(worker, "apply") as apply:
            worker.main()
        apply.assert_not_called()
        data = json.loads((self.tmp / "release.json").read_text())
        self.assertEqual(data["release"]["tag_name"], "v1.0.10")
        self.assertEqual(data["release"]["assets"], [{"name": worker.ASSET, "digest": "sha256:" + "a" * 64}])
        self.assertFalse((self.tmp / "status.json").exists())  # no es una actualización
        with patch("urllib.request.urlopen", side_effect=OSError("sin red")):
            worker.check_release()
        self.assertIn("sin red", json.loads((self.tmp / "release.json").read_text())["error"])

    def test_panel_falls_back_to_root_when_blocked(self):
        def worker_answers(_):
            # el actualizador (root) contesta mientras el panel espera
            if (self.tmp / "request").read_text() == "check\n":
                with patch("urllib.request.urlopen", return_value=io.BytesIO(json.dumps(self.release).encode())):
                    worker.check_release()
        with patch("urllib.request.urlopen", side_effect=OSError("Connection refused")), \
                patch.object(panel.time, "sleep", side_effect=worker_answers):
            d = panel.updates_data(force=True)
        self.assertEqual(d["latest"]["tag"], "v1.0.10")
        self.assertTrue(d["update_available"] and d["can_update"])
        self.assertNotIn("error", d)

    def test_no_root_answer_keeps_the_error(self):
        with patch("urllib.request.urlopen", side_effect=OSError("Connection refused")), \
                patch.object(panel.time, "sleep"), patch.object(panel.time, "time", side_effect=[1000.0 + i for i in range(200)]):
            d = panel.updates_data(force=True)
        self.assertIn("Connection refused", d["error"])
        self.assertFalse(d["can_update"])


class RenameMigrationTest(unittest.TestCase):
    """v1.0.24: el maker pasa de bin/asb a bin/atomic_xmr y la herramienta de compra de swap-compra a atomic_btc.
    El paquete lo instala el actualizador de la versión anterior; lo que haga falta después lo hace la versión nueva."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "opt"
        (self.root / "bin").mkdir(parents=True)
        (self.root / "deploy").mkdir()
        (self.root / "deploy/VERSION").write_text("v1.0.24")
        self.maker = self.root / "bin/atomic_xmr"
        self.maker.write_text("#!/bin/sh\n")
        self.local = self.tmp / "local-bin"
        self.local.mkdir()
        (self.tmp / "request").touch()
        for key, value in [("ROOT", self.root), ("STATE", self.tmp), ("LOCAL_BIN", self.local),
                           ("DOCKERENV", self.tmp / "no-docker")]:
            self.enterContext(patch.object(worker, key, value))
        self.euid = self.enterContext(patch("os.geteuid", return_value=0))

    def links(self):
        return {p.name: os.readlink(p) for p in self.local.iterdir()}

    def test_old_dangling_link_is_moved_to_the_new_binary(self):
        (self.local / "asb").symlink_to(self.root / "bin/asb")  # lo que deja v1.0.23 tras cambiar el paquete
        self.assertEqual(worker.fix_links(), ["atomic_xmr", "asb"])
        self.assertEqual(self.links(), {"atomic_xmr": str(self.maker), "asb": str(self.maker)})
        self.assertEqual(worker.fix_links(), [])  # ya está

    def test_foreign_files_and_links_are_left_alone(self):
        (self.local / "asb").write_text("el asb de otra instalación")
        (self.local / "atomic_xmr").symlink_to("/otro/sitio")
        self.assertEqual(worker.fix_links(), [])
        self.assertEqual((self.local / "asb").read_text(), "el asb de otra instalación")
        self.assertEqual(os.readlink(self.local / "atomic_xmr"), "/otro/sitio")

    def test_only_as_root_outside_docker_and_with_the_new_package(self):
        self.euid.return_value = 1000
        self.assertEqual(worker.fix_links(), [])
        self.euid.return_value = 0
        (self.tmp / "no-docker").touch()
        self.assertEqual(worker.fix_links(), [])
        (self.tmp / "no-docker").unlink()
        self.maker.unlink()  # todavía el paquete de antes
        self.assertEqual(worker.fix_links(), [])
        self.assertEqual(self.links(), {})

    def test_links_request_and_any_other_request_fix_the_links(self):
        (self.tmp / "request").write_text("links\n")
        with patch.object(worker, "apply") as apply, patch.object(worker, "prepare_nym") as prep:
            worker.main()
        apply.assert_not_called()
        prep.assert_not_called()
        self.assertFalse((self.tmp / "status.json").exists())  # no es una actualización
        self.assertEqual(self.links(), {"atomic_xmr": str(self.maker), "asb": str(self.maker)})
        for p in self.local.iterdir():
            p.unlink()
        (self.tmp / "request").write_text("nym\n")
        with patch.object(worker, "prepare_nym"):
            worker.main()
        self.assertEqual(set(self.links()), {"atomic_xmr", "asb"})

    def test_successful_update_fixes_the_links(self):
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            for name, data in [("deploy/VERSION", b"v1.0.25"), ("deploy/supervisord.conf", b"stdout_logfile=/dev/stdout"),
                               ("bin/atomic_xmr", b"#!/bin/sh\n")]:
                entry = tarfile.TarInfo("package/" + name)
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
        data = archive.getvalue()
        release = dict(tag_name="v1.0.25", draft=False, prerelease=False,
                       assets=[dict(name=worker.ASSET, digest="sha256:" + hashlib.sha256(data).hexdigest())])
        def download(request, **kwargs):
            url = getattr(request, "full_url", request)
            return io.BytesIO(json.dumps(release).encode() if "api.github.com" in url else data)
        with patch("urllib.request.urlopen", side_effect=download), patch.object(worker, "check_swaps"), \
                patch.object(worker, "prepare_nym"), patch("time.sleep"), patch("subprocess.run") as run:
            run.return_value = Mock(returncode=0, stdout="panel RUNNING\nasb RUNNING")
            worker.apply("v1.0.25")
            probe = [c.args[0] for c in run.call_args_list if "supervisorctl" in c.args[0]][0]
        self.assertEqual(probe[-2:], ["panel", "asb"])  # el programa de Supervisor sigue llamándose asb
        self.assertEqual(self.links(), {"atomic_xmr": str(self.maker), "asb": str(self.maker)})


class PanelRenameTest(unittest.TestCase):
    """El panel: binario del maker, enlaces pendientes y los archivos del paquete con los nombres nuevos."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.maker = self.tmp / "opt/bin/atomic_xmr"
        self.local = self.tmp / "local-bin"
        self.local.mkdir()
        (self.tmp / "request").touch()
        for key, value in [("PACKAGE_BIN", self.maker), ("LOCAL_BIN", self.local), ("UPDATE_STATE", self.tmp)]:
            self.enterContext(patch.object(panel, key, value))

    def test_maker_binary(self):
        with patch.dict(os.environ, {"ASB_BIN": ""}):
            self.assertEqual(panel._asb_bin(), "/usr/local/bin/asb")  # instalación a mano: el asb de eigenwallet
            self.maker.parent.mkdir(parents=True)
            self.maker.write_text("x")
            self.assertEqual(panel._asb_bin(), str(self.maker))  # paquete: directo, sin depender del enlace
        with patch.dict(os.environ, {"ASB_BIN": "/a/medida"}):
            self.assertEqual(panel._asb_bin(), "/a/medida")

    def test_links_loop_asks_root_until_fixed(self):
        self.assertFalse(panel.links_outdated())  # sin paquete (instalación a mano): nada que hacer
        self.maker.parent.mkdir(parents=True)
        self.maker.write_text("x")
        (self.local / "asb").symlink_to(self.tmp / "opt/bin/asb")
        self.assertTrue(panel.links_outdated())
        def root_answers(_):
            if (self.tmp / "request").read_text() == "links\n":
                for name in ("atomic_xmr", "asb"):
                    (self.local / name).unlink(missing_ok=True)
                    (self.local / name).symlink_to(self.maker)
        with patch.object(Path, "exists", lambda p: False if str(p) == "/.dockerenv" else os.path.exists(p)):
            self.assertTrue(panel.links_loop(waits=(0, 0), sleep=lambda w: None) is False)
            self.assertEqual((self.tmp / "request").read_text(), "links\n")
            calls = []
            self.assertTrue(panel.links_loop(waits=(0, 0), sleep=lambda w: (calls.append(w), root_answers(w))))
        self.assertFalse(panel.links_outdated())

    def test_links_loop_does_not_step_on_an_update(self):
        self.maker.parent.mkdir(parents=True)
        self.maker.write_text("x")
        (self.tmp / "request").write_text("v1.0.30\n")
        (self.tmp / "status.json").write_text(json.dumps({"phase": "downloading"}))
        with patch.object(Path, "exists", lambda p: False if str(p) == "/.dockerenv" else os.path.exists(p)):
            self.assertFalse(panel.links_loop(waits=(0,), sleep=lambda w: None))
        self.assertEqual((self.tmp / "request").read_text(), "v1.0.30\n")


class PackageNamesTest(unittest.TestCase):
    """Los archivos del repositorio y del paquete llevan los nombres nuevos."""

    def test_repository_files(self):
        for name in ("bin/atomic_xmr-amd64.xz", "bin/atomic_xmr.sha256", "bin/atomic_btc-5.1.0.xz",
                     "bin/atomic_btc-5.1.0.sha256", "deploy/atomic_xmr-start", "deploy/asb-start"):
            self.assertTrue((ROOT / name).is_file(), name)
        for name in ("bin/asb-amd64.xz", "bin/asb.sha256", "bin/swap-compra-5.1.0.xz", "bin/swap-compra-5.1.0.sha256"):
            self.assertFalse((ROOT / name).exists(), name)
        self.assertTrue((ROOT / "bin/atomic_xmr.sha256").read_text().endswith("  atomic_xmr\n"))
        self.assertTrue((ROOT / "bin/atomic_btc-5.1.0.sha256").read_text().endswith("  atomic_btc-5.1.0\n"))

    def test_launch_paths(self):
        start = (ROOT / "deploy/start").read_text()
        self.assertIn('cp /opt/atomic-market/bin/atomic_btc-* "$HOME/bin/"', start)
        self.assertIn('rm -f "$HOME/bin/swap-compra"', start)
        self.assertIn('ATOMIC_XMR = "/opt/atomic-market/bin/atomic_xmr"', (ROOT / "deploy/firstboot.py").read_text())
        self.assertIn("/usr/local/bin/atomic_xmr", (ROOT / "deploy/Dockerfile").read_text())
        self.assertIn("/usr/local/bin/asb", (ROOT / "deploy/Dockerfile").read_text())

    def test_installer_migrates_an_old_supervisor_config(self):
        script = (ROOT / "deploy/install.sh").read_text()
        sed = next(line.strip() for line in script.splitlines() if line.strip().startswith("sed -i 's@^command="))
        conf = self.enterContext(tempfile.TemporaryDirectory()) + "/supervisord.conf"
        Path(conf).write_text("[program:asb]\ncommand=/bin/sh /opt/atomic-market/deploy/asb-start\nautorestart=true\n")
        subprocess.run(["/bin/sh", "-c", sed.replace('"$target/deploy/supervisord.conf"', '"$1"'), "sh", conf], check=True)
        self.assertEqual(Path(conf).read_text(),
                         "[program:asb]\ncommand=/bin/sh /opt/atomic-market/deploy/atomic_xmr-start\nautorestart=true\n")
