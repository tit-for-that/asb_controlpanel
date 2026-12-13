"""Carteras Monero minadas cuando faltaba monero-wallet-cli (guardadas solo como claves): en cuanto el panel lo
encuentra, crea sus archivos en segundo plano con la altura de inicio de cada una, sin aplicar ni cambiar la
wallet del atomic_xmr. Y la descarga del paquete de Monero informa de su progreso y tiene un límite de tiempo."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import panel  # noqa: E402

spec = importlib.util.spec_from_file_location("release_worker_xmr_archivos", ROOT / "deploy/update.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)

SK = bytes.fromhex("01" * 31 + "00")
SK2 = bytes.fromhex("02" * 31 + "00")
# monero-wallet-cli de prueba: guarda sus argumentos y lo que recibe por la entrada, y crea la wallet pedida
FAKE_CLI = """#!/bin/sh
d=$(/usr/bin/dirname "$0")
echo "$@" >> "$d/args.log"
/usr/bin/cat > "$d/stdin.last"
/usr/bin/touch "$3" "$3.keys"
echo Generated
"""


class MinedWalletFilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pkg = self.tmp / "pkg"
        self.wallets = self.tmp / "wallets"
        self.live = self.tmp / "asb" / "monero" / "wallets"
        self.live.mkdir(parents=True)
        (self.wallets / "xmr").mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if k not in ("MONERO_CLI", "MONERO_WALLET_RPC")}
        env["PATH"] = str(self.tmp / "nopath")
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(Path, "home", return_value=self.tmp / "home"))
        for key, value in [("MONERO_PACKAGE_DIR", self.pkg), ("MONERO_CLI", "monero-wallet-cli"),
                           ("WALLETS_DIR", self.wallets), ("UPDATE_STATE", self.tmp / "updater"),
                           ("_mcli", {"asked": 0.0}), ("_xmr_fill", {"busy": None, "failed": {}})]:
            self.enterContext(patch.object(panel, key, value))
        self.enterContext(patch.object(panel, "asb_data_dir", return_value=self.tmp / "asb"))
        self.invalidate = self.enterContext(patch.object(panel.STATUS, "invalidate"))
        self.enterContext(patch.object(panel, "rpc_call", return_value={}))

    def mined(self, wid, sk, height, files=False):
        d = self.wallets / "xmr" / wid
        d.mkdir()
        addr = panel.VC.xmr_address(sk)
        (d / "keys.json").write_text(json.dumps({"address": addr, "spend_key": sk.hex(), "restore_height": height}))
        info = {"id": wid, "kind": "xmr", "address": addr, "label": wid, "created": 1796154420, "mined": True,
                "restore_height": height, "files": files}
        if not files:
            info["files_error"] = "No encuentro monero-wallet-cli para crear los archivos de la wallet."
        (d / "info.json").write_text(json.dumps(info))
        return d

    def install_cli(self):
        self.pkg.mkdir(exist_ok=True)
        cli = self.pkg / "monero-wallet-cli"
        cli.write_text(FAKE_CLI)
        cli.chmod(0o755)

    def info(self, wid):
        return json.loads((self.wallets / "xmr" / wid / "info.json").read_text())

    def row(self, wid):
        return next(x for x in panel.list_wallets()["xmr"] if x["id"] == wid)

    def fill(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            done = panel.fill_xmr_files()
        return done, out.getvalue()

    def test_nothing_without_monero_wallet_cli(self):
        self.mined("20261201-AXMR", SK, 3818700)
        self.assertEqual(self.fill()[0], {})
        row = self.row("20261201-AXMR")
        self.assertFalse(row["files"])
        self.assertNotIn("files_pending", row)
        self.assertFalse(row.get("height_ok"))

    def test_files_created_with_each_wallets_height_once_the_cli_appears(self):
        a = self.mined("20261201-AXMR", SK, 3818700)
        b = self.mined("20261205-BXMR", SK2, 3822000)
        self.assertTrue(self.row("20261201-AXMR")["files"] is False)
        self.install_cli()
        self.assertTrue(self.row("20261201-AXMR")["files_pending"])  # «creando archivos…» mientras tanto
        done, log = self.fill()
        self.assertEqual(done, {"20261201-AXMR": "ok", "20261205-BXMR": "ok"})
        for d in (a, b):
            self.assertTrue((d / "asb-wallet.keys").is_file())
            self.assertTrue((d / "asb-wallet").is_file())
            self.assertFalse((d / ".gen").exists())
        args = (self.pkg / "args.log").read_text().splitlines()
        self.assertIn(f"--generate-from-spend-key {a}/.gen/asb-wallet", args[0])
        self.assertIn("--restore-height 3818700", args[0])
        self.assertIn("--restore-height 3822000", args[1])
        self.assertTrue(all("--offline" in x for x in args))
        self.assertEqual((self.pkg / "stdin.last").read_text(), f"{SK2.hex()}\ny\n")  # la clave y el «y» a la altura
        # los dos avisos desaparecen sin aplicar nada
        for wid in ("20261201-AXMR", "20261205-BXMR"):
            info, row = self.info(wid), self.row(wid)
            self.assertTrue(info["files"] and info["height_ok"])
            self.assertNotIn("files_error", info)
            self.assertTrue(row["files"] and row["height_ok"])
            self.assertNotIn("files_pending", row)
        self.assertEqual(self.info("20261201-AXMR")["restore_height"], 3818700)  # altura guardada intacta
        self.invalidate.assert_called()
        self.assertIsNone(panel.wallets_state().get("xmr_active"))  # nada aplicado
        # el registro dice qué se hizo, sin claves
        self.assertIn("20261201-AXMR (altura de inicio 3818700)", log)
        self.assertNotIn(SK.hex(), log)
        self.assertNotIn(SK2.hex(), log)
        # y ya no hay nada que hacer
        self.assertEqual(self.fill()[0], {})
        self.assertEqual(len((self.pkg / "args.log").read_text().splitlines()), 2)

    def test_active_wallet_is_never_touched(self):
        self.mined("20261201-AXMR", SK, 3818700)
        act = self.mined("20261130-ACTIVA", SK2, 3817000)
        panel.save_wallets_state({"xmr_active": "20261130-ACTIVA"})
        for f in ("asb-wallet", "asb-wallet.keys"):
            (self.live / f).write_text("wallet viva del atomic_xmr")
        self.install_cli()
        self.assertEqual(panel.xmr_missing_files(), ["20261201-AXMR"])
        done, _ = self.fill()
        self.assertEqual(done, {"20261201-AXMR": "ok"})
        self.assertEqual(sorted(p.name for p in act.iterdir()), ["info.json", "keys.json"])
        for f in ("asb-wallet", "asb-wallet.keys"):
            self.assertEqual((self.live / f).read_text(), "wallet viva del atomic_xmr")
        self.assertEqual(len((self.pkg / "args.log").read_text().splitlines()), 1)
        self.assertEqual(panel.wallets_state()["xmr_active"], "20261130-ACTIVA")

    def test_wallets_with_files_or_without_keys_are_left_alone(self):
        self.mined("20261201-FILES", SK, 3818700, files=True)
        (self.wallets / "xmr" / "20261201-FILES" / "asb-wallet.keys").write_text("x")
        orig = self.wallets / "xmr" / "20261101-original"
        orig.mkdir()
        (orig / "info.json").write_text(json.dumps({"id": "20261101-original", "original": True}))
        self.install_cli()
        self.assertEqual(panel.xmr_missing_files(), [])
        self.assertEqual(self.fill()[0], {})
        self.assertFalse((self.pkg / "args.log").exists())

    def test_failure_is_recorded_and_not_retried_for_an_hour(self):
        self.mined("20261201-AXMR", SK, 3818700)
        self.pkg.mkdir()
        cli = self.pkg / "monero-wallet-cli"
        cli.write_text("#!/bin/sh\necho 'Error: algo falló'\n")
        cli.chmod(0o755)
        done, log = self.fill()
        self.assertIn("no creó la wallet", done["20261201-AXMR"])
        self.assertIn("no creó la wallet", self.info("20261201-AXMR")["files_error"])
        self.assertIn("no se pudieron crear los archivos de la wallet Monero 20261201-AXMR", log)
        row = self.row("20261201-AXMR")
        self.assertFalse(row["files"])
        self.assertNotIn("files_pending", row)  # vuelve a «sin archivos», con el error en el título
        self.assertEqual(self.fill()[0], {})  # sin insistir enseguida
        self.install_cli()
        with patch.object(panel.time, "time", return_value=panel.time.time() + panel.XMR_FILL_RETRY + 1):
            done, _ = self.fill()
        self.assertEqual(done, {"20261201-AXMR": "ok"})
        self.assertNotIn("files_error", self.info("20261201-AXMR"))

    def test_seeing_the_cli_wakes_the_background_job(self):
        panel._xmr_fill_wake.clear()
        self.assertFalse(panel.monero_cli_setup()["found"])
        self.assertFalse(panel._xmr_fill_wake.is_set())
        self.install_cli()
        self.assertTrue(panel.monero_cli_setup()["found"])
        self.assertTrue(panel._xmr_fill_wake.is_set())
        panel._xmr_fill_wake.clear()
        panel.monero_cli_setup()
        self.assertFalse(panel._xmr_fill_wake.is_set())  # solo al aparecer, no en cada consulta

    def test_loop_runs_at_start_and_after_each_wake(self):
        self.mined("20261201-AXMR", SK, 3818700)
        waits = []

        def wait(period):
            waits.append(period)
            if len(waits) == 1:
                self.install_cli()  # mientras espera, el botón termina de instalarlo
            else:
                raise StopIteration

        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(StopIteration):
            panel.xmr_files_loop(period=120, wait=wait)
        self.assertEqual(waits, [120, 120])
        self.assertTrue(self.info("20261201-AXMR")["height_ok"])

    def test_use_wallet_and_background_share_the_lock(self):
        self.assertIsInstance(panel._xmr_files_lock, type(panel.threading.RLock()))
        self.mined("20261201-AXMR", SK, 3818700)
        self.install_cli()
        self.assertTrue(panel.ensure_xmr_files("20261201-AXMR"))
        self.assertFalse(panel.ensure_xmr_files("20261201-AXMR"))  # ya estaban: nada que hacer

    def test_startup_thread_is_registered(self):
        src = (ROOT / "panel" / "panel.py").read_text()
        self.assertIn("threading.Thread(target=xmr_files_loop, daemon=True).start()", src)


class FakeResponse(io.BytesIO):
    def __init__(self, data, length=True):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))} if length else {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class DownloadProgressTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def clock(self, step):
        t = [0.0]

        def now():
            t[0] += step
            return t[0]
        return now

    def test_progress_is_reported_every_few_seconds_with_size_and_speed(self):
        data = b"x" * (85 * 1000 * 1000 // 100)  # 850 KB en trozos de 64 KiB
        calls = []
        with patch("urllib.request.urlopen", return_value=FakeResponse(data)):
            worker._download("https://e.invalid/monero-linux-x64-v0.18.9.9.tar.bz2", self.tmp / "a",
                             progress=lambda *a: calls.append(a), clock=self.clock(1.0))
        self.assertEqual((self.tmp / "a").read_bytes(), data)
        self.assertGreater(len(calls), 2)
        done, total, bps = calls[0]
        self.assertEqual(total, len(data))
        self.assertEqual(done, 3 * 65536)  # tras 3 s
        self.assertAlmostEqual(bps, 65536.0)
        self.assertTrue(all(b[0] > a[0] for a, b in zip(calls, calls[1:])))

    def test_progress_text(self):
        self.assertEqual(worker.progress_text("monero-linux-x64-v0.18.4.4.tar.bz2", 68_000_000, 85_000_000, 240_000),
                         "Descargando monero-linux-x64-v0.18.4.4.tar.bz2: 68/85 MB (80 %) · 240 KB/s")
        self.assertEqual(worker.progress_text("m.tar.bz2", 1_500_000, 0, 2_500_000),
                         "Descargando m.tar.bz2: 1.5 MB · 2.5 MB/s")

    def test_total_time_limit(self):
        data = b"x" * (64 * 1024 * 10)
        with patch("urllib.request.urlopen", return_value=FakeResponse(data)), \
                self.assertRaisesRegex(ValueError, r"La descarga de m\.tar\.bz2 superó el límite de 30 min \(0\.\d/0\.7 MB\)"):
            worker._download("https://e.invalid/m.tar.bz2", self.tmp / "a", limit=30 * 60, clock=self.clock(400.0))

    def test_installer_reports_progress_and_uses_the_limit(self):
        reports, seen = [], {}

        def fake_download(url, dest, timeout=60, progress=None, limit=None, **kw):
            if url.endswith(".tar.bz2"):
                seen["limit"] = limit
                progress(68_000_000, 85_000_000, 240_000)
                raise ValueError("cortado")
            Path(dest).write_text("x")

        with patch.object(worker, "_download", side_effect=fake_download), \
                patch.object(worker, "signed_hashes", return_value=f"{'a' * 64}  monero-linux-x64-v0.18.9.9.tar.bz2\n"), \
                patch.object(worker, "_gpg", return_value="gpg"), \
                patch.object(worker, "monero_installed", return_value=None), \
                patch.object(worker, "MONERO_DIR", self.tmp / "opt" / "m"), \
                patch.object(worker, "monero_report", side_effect=lambda *a, **k: reports.append((a, k))), \
                patch("os.geteuid", return_value=0), patch("os.uname", return_value=Mock(machine="x86_64")):
            (self.tmp / "opt").mkdir()
            self.assertFalse(worker.prepare_monero_cli())
        self.assertEqual(seen["limit"], 30 * 60)
        self.assertIn((("running", "Descargando monero-linux-x64-v0.18.9.9.tar.bz2: 68/85 MB (80 %) · 240 KB/s"),
                       {"version": "v0.18.9.9"}), reports)
        self.assertEqual(reports[-1][0], ("error", "cortado"))


if __name__ == "__main__":
    unittest.main()
