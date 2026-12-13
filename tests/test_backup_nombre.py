"""Nombre del backup descargado: atomicmarket-backup-<equipo>-<fecha>.tar.bz2 (antes asb-backup-…)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import panel as app  # noqa: E402


class BackupName(unittest.TestCase):
    def test_new_prefix(self):
        self.assertEqual(app.backup_filename("lxc-117", "20261213-150000"),
                         "atomicmarket-backup-lxc-117-20261213-150000.tar.bz2")

    def test_hostname_sanitised(self):
        self.assertEqual(app.backup_filename("mi_host.local", "x"), "atomicmarket-backup-mihostlocal-x.tar.bz2")
        self.assertEqual(app.backup_filename("___", "x"), "atomicmarket-backup-asb-x.tar.bz2")

    def test_default_uses_system(self):
        self.assertRegex(app.backup_filename(), r"^atomicmarket-backup-[A-Za-z0-9-]+-\d{8}-\d{6}\.tar\.bz2$")


if __name__ == "__main__":
    unittest.main()
