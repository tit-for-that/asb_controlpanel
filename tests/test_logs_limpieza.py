"""Logs de atomic_btc y atomic_xmr: fuera del backup (también al restaurar uno antiguo) y limitados en disco
(compra_xmr.prune_logs). Hasta v1.0.55 la búsqueda de makers escribía ~350 MB por hora en tracing*.log."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "panel"))
import backup as BK  # noqa: E402
import compra_xmr as CX  # noqa: E402

MB = 1024**2


def write(p, data=b"x", mtime=None):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


def sparse(p, size, mtime=None):
    """Un archivo grande sin ocupar disco."""
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as f:
        f.truncate(size)
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


class IsLog(unittest.TestCase):
    def test_logs(self):
        for rel in ("compra-xmr/datos/mainnet/logs/tracing.2026-12-13-04.log", "datos/mainnet/logs/swap-all.2026-12-13.log",
                    "logs/swap-all.log", "x/logs/tracing-tor.2026-12-13-04-05.log", "registros/20261213-040000-makers.log",
                    "a/b.log.1", "a/b.log.2.gz", "logs/anything"):
            with self.subTest(rel=rel):
                self.assertTrue(BK.is_log(rel))

    def test_not_logs(self):
        for rel in ("compra-xmr/datos/mainnet/sqlite", "compra-xmr/datos/mainnet/seed.pem", "compra-xmr/estado.json",
                    "compra-xmr/registros/20261213-040000-makers.out", "node-history.jsonl", "asb/data/wallet/wallet.sqlite",
                    "datos/catalog.json", "logs", "blog.txt", "x.logo"):
            with self.subTest(rel=rel):
                self.assertFalse(BK.is_log(rel))


class BackupSinLogs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "asb"
        self.data = self.home / "data"
        self.panel = self.tmp / "panel"
        write(self.home / "config.toml", b'[data]\ndir = "%s/"\n' % str(self.data).encode())
        write(self.data / "seed.pem", b"SEED")
        write(self.data / "sqlite", b"db")
        write(self.data / "logs" / "swap-all.log", b"L" * 1000)
        write(self.data / "logs" / "tracing.2026-12-13-04.log", b"L" * 1000)
        c = self.panel / "compra-xmr"
        write(c / "estado.json", b"{}")
        write(c / "datos" / "mainnet" / "seed.pem", b"SEED2")
        write(c / "datos" / "mainnet" / "sqlite", b"db2")
        write(c / "datos" / "mainnet" / "wallet" / "wallet-db", b"w")
        write(c / "datos" / "mainnet" / "logs" / "tracing.2026-12-13-04.log", b"T" * 5000)
        write(c / "datos" / "mainnet" / "logs" / "swap-all.2026-12-13.log", b"T" * 5000)
        write(c / "datos" / "mainnet" / "logs" / "tracing-libp2p.2026-12-13-04.log", b"T" * 5000)
        write(c / "registros" / "20261213-040000-makers.log", b"T" * 5000)
        write(c / "registros" / "20261213-040000-makers.out", b'{"sellers": []}\n')
        write(self.panel / "ajustes.json", b"{}")
        self.kw = {"asb_home": self.home, "data_dir": self.data, "auth_file": None, "panel_dir": self.panel,
                   "wallets_dir": None, "simplex_dir": None, "config_file": self.home / "config.toml"}

    def test_create_leaves_out_logs_and_keeps_the_rest(self):
        man = BK.create(self.tmp / "b.tar.bz2", {}, **self.kw)
        files = set(man["files"])
        self.assertFalse([f for f in files if ".log" in f or "/logs/" in f], files)
        for need in ("asb/data/seed.pem", "asb/data/sqlite", "asb/home/config.toml", "panel/ajustes.json",
                     "panel/compra-xmr/estado.json", "panel/compra-xmr/datos/mainnet/seed.pem",
                     "panel/compra-xmr/datos/mainnet/sqlite", "panel/compra-xmr/datos/mainnet/wallet/wallet-db",
                     "panel/compra-xmr/registros/20261213-040000-makers.out"):
            self.assertIn(need, files)

    def test_estimate_without_logs(self):
        parts = BK.estimate(**self.kw)
        self.assertLess(parts["panel"], 1000)       # los 20 KB de logs de compra-xmr no cuentan
        self.assertLess(parts["asb"], 1000)

    def test_old_backup_with_logs_restores_without_them(self):
        # Un backup de v1.0.55: el mismo formato, con los logs dentro (y en el manifiesto).
        def walk_all(base, skip=()):
            base = Path(base)
            if base.is_file():
                yield base, ""
                return
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    yield p, p.relative_to(base).as_posix()
        with patch.object(BK, "_walk", walk_all):
            man = BK.create(self.tmp / "old.tar.bz2", {}, **self.kw)
        self.assertIn("panel/compra-xmr/datos/mainnet/logs/tracing.2026-12-13-04.log", man["files"])
        self.assertIn("asb/data/logs/swap-all.log", man["files"])
        dest = self.tmp / "dest"
        dest.mkdir()
        _, root = BK.extract(self.tmp / "old.tar.bz2", dest)
        got = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        self.assertFalse([f for f in got if BK.is_log(f)], got)
        self.assertEqual((root / "panel/compra-xmr/datos/mainnet/seed.pem").read_bytes(), b"SEED2")
        self.assertEqual((root / "asb/data/seed.pem").read_bytes(), b"SEED")
        self.assertIn("panel/compra-xmr/registros/20261213-040000-makers.out", got)

        # Y la restauración completa sigue funcionando.
        new_home, new_panel = self.tmp / "n" / "asb", self.tmp / "n" / "panel"
        new_panel.mkdir(parents=True)
        BK.restore(self.tmp / "old.tar.bz2", new_home, None, new_panel, None, None, self.tmp / "n" / "anterior",
                   log=lambda *a: None)
        self.assertEqual((new_panel / "compra-xmr/datos/mainnet/sqlite").read_bytes(), b"db2")
        self.assertFalse((new_panel / "compra-xmr/datos/mainnet/logs").exists())


class Prune(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())) / "compra-xmr"
        self.logs = self.base / "datos" / "mainnet" / "logs"
        self.jobs = self.base / "registros"
        self.now = time.time()

    def test_age(self):
        h = 3600
        old_trace = write(self.logs / "tracing.2026-12-11-04.log", mtime=self.now - 25 * h)
        old_libp2p = write(self.logs / "tracing-libp2p.2026-12-11-04.log", mtime=self.now - 25 * h)
        new_trace = write(self.logs / "tracing.2026-12-13-04.log", mtime=self.now - 2 * h)
        swap_all = write(self.logs / "swap-all.2026-12-11.log", mtime=self.now - 3 * 86400)
        old_swap_all = write(self.logs / "swap-all.2026-12-01.log", mtime=self.now - 8 * 86400)
        sqlite = write(self.base / "datos" / "mainnet" / "sqlite", mtime=self.now - 100 * 86400)
        old_job = write(self.jobs / "20261101-000000-saldo.log", mtime=self.now - 31 * 86400)
        old_out = write(self.jobs / "20261101-000000-saldo.out", mtime=self.now - 31 * 86400)
        job = write(self.jobs / "20261201-000000-saldo.log", mtime=self.now - 12 * 86400)
        CX.prune_logs(self.base, now=self.now)
        for p in (old_trace, old_libp2p, old_swap_all, old_job, old_out):
            self.assertFalse(p.exists(), p)
        for p in (new_trace, swap_all, sqlite, job):
            self.assertTrue(p.exists(), p)

    def test_big_current_file_is_emptied_and_keeps_being_written(self):
        p = self.logs / "tracing.2026-12-13-04.log"
        p.parent.mkdir(parents=True)
        f = open(p, "ab")          # como el RollingFileAppender: modo añadir
        self.addCleanup(f.close)
        f.truncate(CX.TOOL_LOG_MAX_BYTES + 1)
        freed = CX.prune_logs(self.base, now=self.now)
        self.assertEqual(p.stat().st_size, 0)
        self.assertGreater(freed, CX.TOOL_LOG_MAX_BYTES)
        f.write(b"next\n")
        f.flush()
        self.assertEqual(p.read_bytes(), b"next\n")

    def test_total_cap_deletes_oldest_first(self):
        n = CX.TOOL_LOGS_MAX_TOTAL // (90 * MB) + 2
        files = [sparse(self.logs / f"tracing-libp2p.2026-12-13-{i:02d}.log", 90 * MB, self.now - (n - i) * 1800)
                 for i in range(n)]
        current = sparse(self.logs / "tracing.2026-12-13-23.log", 90 * MB, self.now - 10)
        CX.prune_logs(self.base, now=self.now)
        left = [p for p in files if p.exists()]
        total = sum(p.stat().st_size for p in left) + current.stat().st_size
        self.assertLessEqual(total, CX.TOOL_LOGS_MAX_TOTAL)
        self.assertTrue(current.exists())
        self.assertFalse(files[0].exists())
        self.assertTrue(files[-1].exists())
        self.assertEqual(left, files[len(files) - len(left):])   # solo los más viejos

    def test_job_logs(self):
        big = self.jobs / "20261213-040000-compra.log"
        big.parent.mkdir(parents=True)
        lines = [json.dumps({"level": "INFO", "fields": {"message": f"line {i}"}}).encode() for i in range(400_000)]
        big.write_bytes(b"\n".join(lines) + b"\n")
        self.assertGreater(big.stat().st_size, CX.JOB_LOG_MAX_BYTES)
        busy = write(self.jobs / "20261213-050000-reanudar.log", b"B" * (CX.JOB_LOG_MAX_BYTES + 1))
        watch = write(self.jobs / "20261213-060000-makers.log", b"W" * (CX.JOB_LOG_MAX_BYTES + 1))
        watch_out = write(self.jobs / "20261213-060000-makers.out", b"O" * (CX.JOB_LOG_MAX_BYTES + 1))
        CX.prune_logs(self.base, busy={busy, watch, watch_out}, shrink_ok={watch, watch_out}, now=self.now)
        size = big.stat().st_size
        self.assertLessEqual(size, CX.JOB_LOG_KEEP)
        self.assertTrue(big.read_bytes().endswith(lines[-1] + b"\n"))
        self.assertTrue(big.read_bytes().startswith(b"{"))        # empieza en una línea entera
        self.assertEqual(busy.stat().st_size, CX.JOB_LOG_MAX_BYTES + 1)   # una orden en marcha no se toca
        self.assertEqual(watch.stat().st_size, 0)
        self.assertEqual(watch_out.stat().st_size, 0)

    def test_missing_dirs(self):
        self.assertEqual(CX.prune_logs(self.base, now=self.now), 0)


if __name__ == "__main__":
    unittest.main()
