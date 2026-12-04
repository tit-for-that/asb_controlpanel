import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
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
