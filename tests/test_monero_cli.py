"""monero-wallet-cli en el paquete LXC/Docker: lo instala el actualizador (root) con la firma de binaryFate y el
SHA-256 comprobados; el panel lo encuentra primero en /opt/atomic-market-monero-cli y puede pedirlo con un botón."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import panel  # noqa: E402

spec = importlib.util.spec_from_file_location("release_worker_monero", ROOT / "deploy/update.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)

GPG = shutil.which("gpg")
VER = "v0.18.9.9"
NAME = f"monero-linux-x64-{VER}.tar.bz2"


def gpg(home, *args, **kw):
    return subprocess.run([GPG, "--batch", "--no-tty", "--homedir", str(home), *args],
                          capture_output=True, text=True, check=True, **kw)


def make_key(home, uid):
    """Clave de prueba sin contraseña; devuelve (huella, clave pública armada)."""
    home.mkdir(mode=0o700)
    gpg(home, "--passphrase", "", "--pinentry-mode", "loopback", "--quick-gen-key", uid, "ed25519", "sign", "never")
    fpr = next(line.split(":")[9] for line in gpg(home, "--with-colons", "--list-keys").stdout.splitlines()
               if line.startswith("fpr:"))
    return fpr, gpg(home, "--armor", "--export", fpr).stdout


def clearsign(home, text):
    return gpg(home, "--pinentry-mode", "loopback", "--passphrase", "", "--clearsign", input=text).stdout


def tarball(cli=b"#!/bin/sh\necho 'Monero (v0.18.9.9-release)'\n", extra=True):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:bz2") as tar:
        files = [("monero-x86_64-linux-gnu-v0.18.9.9/monero-wallet-cli", cli),
                 ("monero-x86_64-linux-gnu-v0.18.9.9/monero-wallet-rpc", b"#!/bin/sh\n"),
                 ("monero-x86_64-linux-gnu-v0.18.9.9/LICENSE", b"BSD-3")]
        if extra:
            files += [("monero-x86_64-linux-gnu-v0.18.9.9/monerod", b"x" * 100),
                      ("monero-x86_64-linux-gnu-v0.18.9.9/monero-blockchain-import", b"y")]
        for name, data in files:
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(data), 0o755
            tar.addfile(entry, io.BytesIO(data))
    return out.getvalue()


@unittest.skipUnless(GPG, "sin gpg")
class UpdaterInstallsMoneroCliTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keys = Path(tempfile.mkdtemp())
        cls.fpr, cls.pub = make_key(cls.keys / "good", "binaryFate de prueba <a@example.invalid>")
        cls.bad_fpr, cls.bad_pub = make_key(cls.keys / "bad", "otra <b@example.invalid>")

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["gpgconf", "--homedir", str(cls.keys / "good"), "--kill", "all"], capture_output=True)
        subprocess.run(["gpgconf", "--homedir", str(cls.keys / "bad"), "--kill", "all"], capture_output=True)
        shutil.rmtree(cls.keys, ignore_errors=True)

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dest = self.tmp / "opt" / "atomic-market-monero-cli"
        self.dest.parent.mkdir()
        for key, value in [("MONERO_DIR", self.dest), ("STATE", self.tmp), ("MONERO_KEY_FPR", self.fpr)]:
            self.enterContext(patch.object(worker, key, value))
        self.enterContext(patch("os.geteuid", return_value=0))
        self.enterContext(patch("os.uname", return_value=Mock(machine="x86_64")))
        self.archive = tarball()
        self.sign(f"{hashlib.sha256(self.archive).hexdigest()}  {NAME}\n")
        self.urls = []
        self.enterContext(patch("urllib.request.urlopen", side_effect=self.serve))

    def sign(self, lines, home="good", key=None, extra=""):
        body = "# [CLI]\n" + lines + f"{'0' * 64}  monero-linux-armv8-{VER}.tar.bz2\n"
        self.hashes = clearsign(self.keys / home, body) + extra
        self.key = key or self.pub

    def serve(self, req, **kw):
        url = req.full_url
        self.urls.append(url)
        if url == worker.MONERO_KEY_URL:
            return io.BytesIO(self.key.encode())
        if url == worker.MONERO_HASHES_URL:
            return io.BytesIO(self.hashes.encode())
        if url == worker.MONERO_DOWNLOAD + NAME:
            return io.BytesIO(self.archive)
        raise OSError("URL inesperada " + url)

    def report(self):
        return json.loads((self.tmp / "monero-cli.json").read_text())

    def test_good_signature_and_hash_install_only_the_needed_binaries(self):
        self.assertTrue(worker.prepare_monero_cli())
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()),
                         ["LICENSE", "VERSION", "monero-wallet-cli", "monero-wallet-rpc"])
        self.assertTrue(os.access(self.dest / "monero-wallet-cli", os.X_OK))
        self.assertTrue(os.access(self.dest / "monero-wallet-rpc", os.X_OK))
        self.assertEqual(oct(self.dest.stat().st_mode & 0o777), "0o755")  # el usuario del panel lo puede usar
        self.assertEqual((self.dest / "VERSION").read_text().strip(), VER)
        self.assertEqual(self.report()["phase"], "done")
        self.assertEqual(self.report()["version"], VER)
        self.assertEqual(oct((self.tmp / "monero-cli.json").stat().st_mode & 0o777), "0o644")
        self.assertEqual([p for p in self.dest.parent.iterdir()], [self.dest])  # sin restos de la instalación

    def test_same_version_is_not_downloaded_again(self):
        self.assertTrue(worker.prepare_monero_cli())
        self.urls.clear()
        self.assertTrue(worker.prepare_monero_cli())
        self.assertNotIn(worker.MONERO_DOWNLOAD + NAME, self.urls)
        self.assertIn("ya está instalado", self.report()["message"])

    def test_newer_signed_version_replaces_the_old_one(self):
        self.assertTrue(worker.prepare_monero_cli())
        (self.dest / "VERSION").write_text("v0.18.0.0\n")
        (self.dest / "monerod-viejo").write_text("x")
        self.assertTrue(worker.prepare_monero_cli())
        self.assertEqual((self.dest / "VERSION").read_text().strip(), VER)
        self.assertFalse((self.dest / "monerod-viejo").exists())

    def assertNothingInstalled(self, why):
        self.assertFalse(worker.prepare_monero_cli())
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.report()["phase"], "error")
        self.assertRegex(self.report()["message"], why)
        self.assertEqual([p for p in self.dest.parent.iterdir()], [])

    def test_signature_from_another_key_installs_nothing(self):
        self.sign(f"{hashlib.sha256(self.archive).hexdigest()}  {NAME}\n", home="bad", key=self.bad_pub)
        self.assertNothingInstalled("firma")
        self.assertNotIn(worker.MONERO_DOWNLOAD + NAME, self.urls)

    def test_tampered_signed_text_installs_nothing(self):
        self.hashes = self.hashes.replace("# [CLI]", "# [CLI] cambiado")
        self.assertNothingInstalled("firma")

    def test_bad_sha256_installs_nothing(self):
        self.archive = tarball(cli=b"#!/bin/sh\necho troyano\n")
        self.assertNothingInstalled("SHA-256")

    def test_unsigned_line_after_the_signature_does_not_count(self):
        good = hashlib.sha256(self.archive).hexdigest()
        self.sign(f"{'1' * 64}  {NAME}\n", extra=f"{good}  {NAME}\n")
        self.assertNothingInstalled("SHA-256")

    def test_failure_keeps_the_previous_install(self):
        self.assertTrue(worker.prepare_monero_cli())
        (self.dest / "VERSION").write_text("v0.18.0.0\n")
        self.archive = tarball(cli=b"otro")
        self.assertFalse(worker.prepare_monero_cli())
        self.assertEqual((self.dest / "VERSION").read_text().strip(), "v0.18.0.0")
        self.assertTrue((self.dest / "monero-wallet-cli").is_file())

    def test_offline_is_reported_not_raised(self):
        self.enterContext(patch("urllib.request.urlopen", side_effect=OSError("sin red")))
        self.assertNothingInstalled("No se pudo descargar")

    def test_only_as_root(self):
        with patch("os.geteuid", return_value=1000):
            self.assertFalse(worker.prepare_monero_cli())
        self.assertEqual(self.urls, [])
        self.assertFalse((self.tmp / "monero-cli.json").exists())

    def test_request_from_the_panel_installs_without_an_update(self):
        (self.tmp / "request").write_text("monero-cli\n")
        with patch.object(worker, "apply") as apply, patch.object(worker, "fix_links"):
            worker.main()
        apply.assert_not_called()
        self.assertTrue((self.dest / "monero-wallet-cli").is_file())
        self.assertFalse((self.tmp / "status.json").exists())  # no es una actualización

    def test_command_line_for_install_sh_and_docker(self):
        with patch.object(sys, "argv", ["update.py", "monero-cli"]), self.assertRaises(SystemExit) as ex, \
                patch("builtins.print") as out:
            worker.main()
        self.assertEqual(ex.exception.code, 0)
        self.assertIn("instalado", out.call_args.args[0])
        shutil.rmtree(self.dest)
        self.archive = b"roto"
        for argv, code in ((["update.py", "monero-cli"], 0), (["update.py", "monero-cli", "--strict"], 1)):
            with patch.object(sys, "argv", argv), self.assertRaises(SystemExit) as ex, patch("builtins.print"):
                worker.main()
            self.assertEqual(ex.exception.code, code)  # install.sh sigue; la imagen Docker no se construye
        self.assertFalse(self.dest.exists())


class UpdateRunsMoneroStepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "installed"
        (self.root / "deploy").mkdir(parents=True)
        (self.root / "deploy/VERSION").write_text("v1.0.40")
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            for name, data in [("VERSION", b"v1.0.41"), ("supervisord.conf", b"stdout_logfile=/dev/stdout")]:
                entry = tarfile.TarInfo("package/deploy/" + name)
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
        data = archive.getvalue()
        release = dict(tag_name="v1.0.41", draft=False, prerelease=False,
                       assets=[dict(name=worker.ASSET, digest="sha256:" + hashlib.sha256(data).hexdigest())])
        for key, value in [("ROOT", self.root), ("STATE", self.tmp)]:
            self.enterContext(patch.object(worker, key, value))
        self.enterContext(patch("urllib.request.urlopen", side_effect=lambda r, **k: io.BytesIO(
            json.dumps(release).encode() if "api.github.com" in getattr(r, "full_url", r) else data)))

    def test_successful_update_installs_monero_cli_and_its_failure_does_not_undo_it(self):
        with patch.object(worker, "check_swaps"), patch("time.sleep"), patch("subprocess.run") as run, \
                patch.object(worker, "prepare_nym"), patch.object(worker, "prepare_monero_cli",
                                                                   side_effect=OSError("x")) as prep:
            run.return_value = Mock(returncode=0, stdout="panel RUNNING\nasb RUNNING")
            worker.apply("v1.0.41")
        prep.assert_called_once()
        self.assertEqual((self.root / "deploy/VERSION").read_text(), "v1.0.41")

    def test_install_dir_survives_updates(self):
        """La actualización intercambia /opt/atomic-market entero: monero-cli va fuera."""
        self.assertFalse(str(worker.MONERO_DIR).startswith(str(worker.ROOT) + "/"))
        self.assertEqual(worker.MONERO_DIR, Path("/opt/atomic-market-monero-cli"))
        self.assertEqual(panel.MONERO_PACKAGE_DIR, Path("/opt/atomic-market-monero-cli"))


class PanelFindsMoneroCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pkg = self.tmp / "pkg"
        self.home = self.tmp / "home"
        (self.home / "monero-cli").mkdir(parents=True)
        self.path = self.tmp / "path"
        self.path.mkdir()
        self.state = self.tmp / "updater"
        self.state.mkdir()
        (self.state / "request").touch()
        self.wallets = self.tmp / "wallets"
        env = {k: v for k, v in os.environ.items() if k not in ("MONERO_CLI", "MONERO_WALLET_RPC")}
        env["PATH"] = str(self.path)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        for key, value in [("MONERO_PACKAGE_DIR", self.pkg), ("UPDATE_STATE", self.state),
                           ("MONERO_CLI", "monero-wallet-cli"), ("WALLETS_DIR", self.wallets)]:
            self.enterContext(patch.object(panel, key, value))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.object(panel, "_mcli", {"asked": 0.0}))

    def exe(self, path, body="#!/bin/sh\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)
        return str(path)

    def test_lookup_order(self):
        self.assertEqual(panel.find_monero_cli(), "monero-wallet-cli")
        home = self.exe(self.home / "monero-cli/monero-wallet-cli")
        self.assertEqual(panel.find_monero_cli(), home)
        on_path = self.exe(self.path / "monero-wallet-cli")
        self.assertEqual(panel.find_monero_cli(), on_path)
        pkg = self.exe(self.pkg / "monero-wallet-cli")
        self.assertEqual(panel.find_monero_cli(), pkg)  # el del paquete, antes que el PATH y ~/monero-cli
        os.environ["MONERO_CLI"] = "/a/mano"
        self.assertEqual(panel.find_monero_cli(), "/a/mano")  # la variable sigue mandando

    def test_rpc_is_taken_from_the_same_place(self):
        pkg = self.exe(self.pkg / "monero-wallet-cli")
        self.exe(self.pkg / "monero-wallet-rpc")
        self.exe(self.path / "monero-wallet-rpc")
        self.assertEqual(panel.XR.find_rpc(panel.monero_cli()), str(self.pkg / "monero-wallet-rpc"))
        self.assertEqual(panel.monero_cli(), pkg)

    def test_found_after_install_without_restart(self):
        self.assertFalse(panel.monero_cli_setup()["found"])
        self.exe(self.pkg / "monero-wallet-cli")
        self.assertTrue(panel.monero_cli_setup()["found"])
        self.assertEqual(panel.monero_cli(), str(self.pkg / "monero-wallet-cli"))

    def test_request_writes_the_updater_request_and_shows_it_queued(self):
        s = panel.monero_cli_setup()
        self.assertTrue(s["auto"])
        self.assertEqual(s["job"], {})
        r = panel.request_monero_cli()
        self.assertEqual((self.state / "request").read_text(), "monero-cli\n")
        self.assertEqual(r["setup"]["job"]["phase"], "queued")
        (self.state / "request").write_text("")
        self.assertIn("en marcha", panel.request_monero_cli()["message"])  # sin repetir la solicitud
        self.assertEqual((self.state / "request").read_text(), "")
        (self.state / "monero-cli.json").write_text(json.dumps(
            {"phase": "running", "message": "Descargando…", "t": int(time.time()) + 1}))
        self.assertEqual(panel.monero_cli_setup()["job"]["message"], "Descargando…")
        (self.state / "monero-cli.json").write_text(json.dumps(
            {"phase": "error", "message": "sin red", "t": int(time.time()) + 1}))
        self.assertEqual(panel.monero_cli_setup()["job"]["phase"], "error")
        panel.request_monero_cli()  # reintentar tras un error
        self.assertEqual((self.state / "request").read_text(), "monero-cli\n")

    def test_stale_running_job_is_shown_as_interrupted(self):
        report = self.state / "monero-cli.json"
        report.write_text(json.dumps({"phase": "running", "message": "Descargando…", "t": 1}))
        os.utime(report, (time.time() - 3600, time.time() - 3600))
        self.assertEqual(panel.monero_cli_setup()["job"]["phase"], "error")

    def test_no_request_when_installed_without_updater_or_during_an_update(self):
        self.exe(self.pkg / "monero-wallet-cli")
        self.assertIn("ya está instalado", panel.request_monero_cli()["message"])
        self.assertEqual((self.state / "request").read_text(), "")
        (self.pkg / "monero-wallet-cli").unlink()
        (self.state / "request").write_text("v1.0.42\n")
        with self.assertRaisesRegex(panel.EditError, "actualización en curso"):
            panel.request_monero_cli()
        self.assertEqual((self.state / "request").read_text(), "v1.0.42\n")
        (self.state / "request").chmod(0o444)  # instalación normal: no hay actualizador
        try:
            if os.access(self.state / "request", os.W_OK):
                self.skipTest("root")
            self.assertFalse(panel.monero_cli_setup()["auto"])
            with self.assertRaisesRegex(panel.EditError, "scripts/instalar-monero-cli.sh"):
                panel.request_monero_cli()
        finally:
            (self.state / "request").chmod(0o644)

    def test_endpoint_needs_only_the_session(self):
        self.assertFalse(panel.needs_panel_password("/api/monero-cli", {}))
        self.assertFalse(panel.needs_panel_password("/api/monero-cli", {"action": "install"}))

    def test_startup_loop_asks_once_and_does_not_insist_after_a_recent_failure(self):
        sleeps = []
        self.assertFalse(panel.monero_cli_loop(waits=(1, 2), sleep=sleeps.append))
        self.assertEqual((self.state / "request").read_text(), "monero-cli\n")  # 2.ª vuelta: «queued», no repite
        (self.state / "request").write_text("")
        (self.state / "monero-cli.json").write_text(json.dumps({"phase": "error", "message": "x", "t": int(time.time())}))
        panel._mcli["asked"] = 0.0
        self.assertFalse(panel.monero_cli_loop(waits=(1,), sleep=sleeps.append))
        self.assertEqual((self.state / "request").read_text(), "")
        self.exe(self.pkg / "monero-wallet-cli")
        self.assertTrue(panel.monero_cli_loop(waits=(1,), sleep=sleeps.append))

    def test_mined_wallet_without_files_gets_them_once_installed(self):
        """La cartera minada sin archivos (faltaba monero-wallet-cli) se crea al usarla, sin reiniciar el panel."""
        d = self.wallets / "xmr" / "AXMR"
        d.mkdir(parents=True)
        (d / "info.json").write_text(json.dumps({"id": "AXMR", "files": False}))
        (d / "keys.json").write_text("{}")
        keys = {"spend_key": "11" * 32, "restore_height": 3800000}
        with patch.object(panel, "_xmr_keys_checked", return_value=keys), \
                patch.object(panel, "_xmr_fixed_height", return_value=3800000):
            with self.assertRaisesRegex(panel.EditError, "Instalar monero-wallet-cli"):
                panel.ensure_xmr_files("AXMR")
            # monero-wallet-cli de prueba: crea la wallet que se le pide (--generate-from-spend-key RUTA)
            self.exe(self.pkg / "monero-wallet-cli", '#!/bin/sh\n/usr/bin/touch "$3" "$3.keys"\necho Generated\n')
            panel.ensure_xmr_files("AXMR")
        self.assertTrue((d / "asb-wallet.keys").is_file())
        self.assertTrue((d / "asb-wallet").is_file())
        self.assertTrue(panel.list_wallets()["monero_cli"])


class InstallerAndImageTest(unittest.TestCase):
    def test_install_sh_installs_it_without_failing_offline(self):
        script = (ROOT / "deploy/install.sh").read_text()
        self.assertIn("python3 -I /opt/atomic-market/deploy/update.py monero-cli || true", script)
        self.assertRegex(script, r"apt-get install .* gpg ")

    def test_docker_image_installs_it_strictly(self):
        docker = (ROOT / "deploy/Dockerfile").read_text()
        self.assertIn(" gpg ", docker)
        self.assertIn("update.py monero-cli --strict", docker)
        self.assertLess(docker.index("monero-cli --strict"), docker.index("USER atomic-market"))  # como root

    def test_pinned_fingerprint_matches_the_script(self):
        self.assertIn(f'KEY_FPR="{worker.MONERO_KEY_FPR}"', (ROOT / "scripts/instalar-monero-cli.sh").read_text())


if __name__ == "__main__":
    unittest.main()
