import hashlib
import importlib.util
import io
import json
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
