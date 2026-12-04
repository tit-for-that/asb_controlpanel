import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app


class PolicyTests(unittest.TestCase):
    def test_incomplete_cancellation_is_active(self):
        active = {"state": "btc is cancelled", "completed": False}
        finished = {"state": "btc mercy confirmed", "completed": True}
        with patch.object(app, "rpc_call", return_value={"result": [active, finished]}):
            with tempfile.TemporaryDirectory() as root:
                password = Path(root) / "password"
                password.write_text("test")
                with patch.object(app, "PASSWORD_FILE", password):
                    self.assertEqual(app.active_swaps(), [active])

    def test_missing_or_invalid_rpc_status_blocks_restart(self):
        with tempfile.TemporaryDirectory() as root:
            password = Path(root) / "password"
            with patch.object(app, "PASSWORD_FILE", password), patch.object(app.SVC, "pid") as pid:
                with self.assertRaises(app.EditError):
                    app.restart_asb()
                password.write_text("test")
                for result in (None, {}, [{"state": "btc is redeemed"}], [{"completed": 1}]):
                    with self.subTest(result=result), patch.object(app, "rpc_call", return_value={"result": result}):
                        with self.assertRaises(app.EditError):
                            app.restart_asb()
                pid.assert_not_called()

    def test_missing_login_credentials_do_not_grant_session(self):
        with patch.object(app, "login_password", return_value=None):
            self.assertFalse(app.Handler._session(None))


class RestoreValidationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.root / "backup.tar.bz2"
        self.dest = self.root / "restore"
        self.dest.mkdir()
        self.body = b"example"
        self.path = "panel/ajustes.json"

    def write_backup(self, *files):
        manifest = {"version": app.BK.VERSION, "files": {
            self.path: {"size": len(self.body), "sha256": hashlib.sha256(self.body).hexdigest()},
        }}
        with tarfile.open(self.archive, "w:bz2") as tar:
            for name, body in (*files, ("manifest.json", json.dumps(manifest).encode())):
                member = tarfile.TarInfo(f"{app.BK.ROOT}/{name}")
                member.size = len(body)
                tar.addfile(member, io.BytesIO(body))

    def test_valid_existing_format_can_be_restored(self):
        self.write_backup((self.path, self.body))
        _, root = app.BK.extract(self.archive, self.dest)
        self.assertEqual((root / self.path).read_bytes(), self.body)
        self.assertEqual((root / self.path).parent.stat().st_mode & 0o777, 0o700)

    def test_extra_and_duplicate_entries_rejected_before_extraction(self):
        for name in ("panel/extra", self.path):
            with self.subTest(name=name):
                self.write_backup((self.path, self.body), (name, self.body))
                with self.assertRaises(app.BK.BackupError):
                    app.BK.extract(self.archive, self.dest)
                self.assertEqual(list(self.dest.iterdir()), [])

    def test_extended_header_is_bounded_before_parsing(self):
        self.path = "panel/configuración.json"  # tarfile añade una cabecera PAX.
        self.write_backup((self.path, self.body))
        with patch.object(app.BK, "MAX_TAR_HEADER_BYTES", 1):
            with self.assertRaisesRegex(app.BK.BackupError, "cabecera"):
                app.BK.extract(self.archive, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])
        _, root = app.BK.extract(self.archive, self.dest)
        self.assertEqual((root / self.path).read_bytes(), self.body)

    def test_extraction_limits_apply_before_writing_files(self):
        self.write_backup((self.path, self.body))
        for limit in ("MAX_RESTORE_MEMBERS", "MAX_RESTORE_BYTES", "MAX_MANIFEST_BYTES"):
            with self.subTest(limit=limit), patch.object(app.BK, limit, 1):
                with self.assertRaises(app.BK.BackupError):
                    app.BK.extract(self.archive, self.dest)
                self.assertEqual(list(self.dest.iterdir()), [])
