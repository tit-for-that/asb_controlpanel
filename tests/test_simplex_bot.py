"""Bot de avisos de SimpleX en el paquete LXC/Docker (v1.0.47): simplex-chat lo instala el actualizador (root) con
versión y SHA-256 fijados, Supervisor lo arranca solo (programa simplex-bot) y el panel nunca manda al terminal:
si falta lo pide, y si está parado lo arranca o deja un botón «Iniciar el bot»."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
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
import service  # noqa: E402

spec = importlib.util.spec_from_file_location("release_worker_simplex", ROOT / "deploy/update.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)

FAKE = b"#!/bin/sh\necho 'SimpleX Chat v7.1.5.0'\n"


class SimplexAssetTest(unittest.TestCase):
    def asset(self, text, machine="x86_64"):
        with tempfile.NamedTemporaryFile("w", suffix="os-release") as f:
            f.write(text)
            f.flush()
            return worker.simplex_asset(Path(f.name), machine)

    def test_same_choice_as_the_install_script(self):
        self.assertEqual(self.asset('ID=debian\nVERSION_ID="13"\n'), "ubuntu-24_04-x86_64")
        self.assertEqual(self.asset('ID=debian\nVERSION_ID="12"\n'), "ubuntu-22_04-x86_64")
        self.assertEqual(self.asset('ID=ubuntu\nVERSION_ID="24.04"\n'), "ubuntu-24_04-x86_64")
        self.assertEqual(self.asset('ID=ubuntu\nVERSION_ID="22.04"\n', "aarch64"), "ubuntu-22_04-aarch64")
        self.assertIsNone(self.asset('ID=debian\nVERSION_ID="13"\n', "riscv64"))

    def test_pinned_hashes_match_the_install_script(self):
        script = (ROOT / "scripts/instalar-simplex-bot.sh").read_text()
        self.assertIn(f"VERSION={worker.SIMPLEX_VERSION}\n", script)
        for asset, digest in worker.SIMPLEX_SHA256.items():
            self.assertRegex(script, rf"{re.escape(asset)}\)\s+echo {digest} ;;")

    def test_install_dir_survives_updates(self):
        self.assertFalse(str(worker.SIMPLEX_DIR).startswith(str(worker.ROOT) + "/"))
        self.assertEqual(panel.SIMPLEX_PACKAGE_DIR, worker.SIMPLEX_DIR)
        self.assertIn(str(worker.SIMPLEX_DIR / "simplex-chat"), (ROOT / "deploy/simplex-start").read_text())


class UpdaterInstallsSimplexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dest = self.tmp / "opt" / "atomic-market-simplex"
        self.dest.parent.mkdir()
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.body = FAKE
        self.urls = []
        for key, value in [("SIMPLEX_DIR", self.dest), ("STATE", self.state),
                           ("SIMPLEX_SHA256", {"ubuntu-24_04-x86_64": hashlib.sha256(FAKE).hexdigest()})]:
            self.enterContext(patch.object(worker, key, value))
        self.enterContext(patch.object(worker, "simplex_asset", return_value="ubuntu-24_04-x86_64"))
        self.enterContext(patch.object(worker.os, "geteuid", return_value=0))

        def download(url, dest, **kw):
            self.urls.append(url)
            Path(dest).write_bytes(self.body)
        self.enterContext(patch.object(worker, "_download", side_effect=download))

    def report(self):
        return json.loads((self.state / "simplex.json").read_text())

    def test_installs_the_pinned_binary_once(self):
        self.assertTrue(worker.prepare_simplex())
        self.assertEqual(self.urls, ["https://github.com/simplex-chat/simplex-chat/releases/download/v7.1.5/"
                                     "simplex-chat-ubuntu-24_04-x86_64"])
        exe = self.dest / "simplex-chat"
        self.assertEqual(exe.read_bytes(), FAKE)
        self.assertTrue(os.access(exe, os.X_OK))
        self.assertEqual((self.dest / "VERSION").read_text().strip(), "v7.1.5")
        self.assertEqual(self.report()["phase"], "done")
        # Ya está: no se descarga otra vez
        self.assertTrue(worker.prepare_simplex())
        self.assertEqual(len(self.urls), 1)

    def test_bad_sha256_installs_nothing(self):
        self.body = FAKE + b"#"
        self.assertFalse(worker.prepare_simplex())
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.report()["phase"], "error")
        self.assertIn("SHA-256", self.report()["message"])

    def test_missing_libraries_are_installed_with_apt(self):
        runs = iter([False, True])
        with patch.object(worker, "_simplex_runs", side_effect=lambda exe: next(runs)), \
                patch.object(worker.subprocess, "run") as run:
            self.assertTrue(worker.prepare_simplex())
        cmds = [c.args[0] for c in run.call_args_list]
        self.assertEqual(cmds[-1][:2], ["apt-get", "install"])
        self.assertIn("libgmp10", cmds[-1])

    def test_a_binary_that_does_not_run_is_not_installed(self):
        with patch.object(worker, "_simplex_runs", return_value=False), patch.object(worker.subprocess, "run"):
            self.assertFalse(worker.prepare_simplex())
        self.assertFalse(self.dest.exists())
        self.assertIn("no arranca", self.report()["message"])

    def test_offline_is_reported_not_raised(self):
        with patch.object(worker, "_download", side_effect=ValueError("No se pudo descargar")):
            self.assertFalse(worker.prepare_simplex())
        self.assertEqual(self.report()["phase"], "error")

    def test_only_as_root(self):
        with patch.object(worker.os, "geteuid", return_value=1000):
            self.assertFalse(worker.prepare_simplex())
        self.assertEqual(self.urls, [])

    def test_request_from_the_panel_and_command_line(self):
        (self.state / "request").write_text("simplex\n")
        with patch.object(worker, "prepare_simplex") as prep, patch.object(worker, "fix_links"):
            worker.main()
        prep.assert_called_once()
        for argv, code in ((["update.py", "simplex"], 0), (["update.py", "simplex", "--strict"], 1)):
            with patch.object(sys, "argv", argv), patch.object(worker, "prepare_simplex", return_value=False), \
                    self.assertRaises(SystemExit) as ex:
                worker.main()
            self.assertEqual(ex.exception.code, code)


class UpdateRunsSimplexStepTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "installed"
        (self.root / "deploy").mkdir(parents=True)
        (self.root / "deploy/VERSION").write_text("v1.0.46")
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            for name, data in [("VERSION", b"v1.0.47"), ("supervisord.conf", b"stdout_logfile=/dev/stdout")]:
                entry = tarfile.TarInfo("package/deploy/" + name)
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
        data = archive.getvalue()
        release = dict(tag_name="v1.0.47", draft=False, prerelease=False,
                       assets=[dict(name=worker.ASSET, digest="sha256:" + hashlib.sha256(data).hexdigest())])
        for key, value in [("ROOT", self.root), ("STATE", self.tmp)]:
            self.enterContext(patch.object(worker, key, value))
        self.enterContext(patch("urllib.request.urlopen", side_effect=lambda r, **k: io.BytesIO(
            json.dumps(release).encode() if "api.github.com" in getattr(r, "full_url", r) else data)))

    def test_update_installs_simplex_and_its_failure_does_not_undo_it(self):
        with patch.object(worker, "check_swaps"), patch("time.sleep"), patch("subprocess.run") as run, \
                patch.object(worker, "prepare_nym"), patch.object(worker, "prepare_monero_cli"), \
                patch.object(worker, "prepare_simplex", side_effect=OSError("x")) as prep:
            run.return_value = Mock(returncode=0, stdout="panel RUNNING\nasb RUNNING")
            worker.apply("v1.0.47")
        prep.assert_called_once()
        self.assertEqual((self.root / "deploy/VERSION").read_text(), "v1.0.47")


class PackageFilesTest(unittest.TestCase):
    def test_supervisor_starts_the_bot_by_itself_and_keeps_it_running(self):
        conf = (ROOT / "deploy/supervisord.conf").read_text()
        block = conf.split("[program:simplex-bot]\n", 1)[1].split("\n[", 1)[0]
        self.assertIn("command=/bin/sh /opt/atomic-market/deploy/simplex-start", block)
        self.assertIn("autostart=true", block)
        self.assertIn("autorestart=true", block)
        # El programa del panel y el del maker no cambian (el actualizador de versiones anteriores los espera)
        self.assertIn("[program:asb]\ncommand=/bin/sh /opt/atomic-market/deploy/atomic_xmr-start\n", conf)

    def test_package_install_and_image_ship_it(self):
        self.assertIn("deploy/simplex-start", (ROOT / "deploy/package.sh").read_text())
        self.assertIn("update.py simplex --strict", (ROOT / "deploy/Dockerfile").read_text())
        install = (ROOT / "deploy/install.sh").read_text()
        self.assertIn("python3 -I /opt/atomic-market/deploy/update.py simplex || true", install)
        self.assertIn(" deploy/simplex-start ", re.search(r'files="([^"]+)"', install)[0])
        self.assertIn("update simplex-bot", install)
        self.assertIn("'[program:simplex-bot]' 'command=/bin/sh /opt/atomic-market/deploy/simplex-start' 'autostart=true'",
                      install)

    def test_start_script_waits_for_the_binary_then_runs_the_bot(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        exe = d / "simplex-chat"
        script = (ROOT / "deploy/simplex-start").read_text().replace("/opt/atomic-market-simplex/simplex-chat", str(exe))
        script = script.replace("sleep 15", "sleep 0.1")
        (d / "start").write_text(script)
        p = subprocess.Popen(["/bin/sh", str(d / "start")], stdout=subprocess.PIPE, text=True,
                             env=dict(os.environ, HOME=str(d / "home")))
        time.sleep(0.5)
        self.assertIsNone(p.poll())   # espera, sin terminar (Supervisor no lo da por fallido)
        exe.write_text('#!/bin/sh\necho "args $*"\n')
        exe.chmod(0o755)
        out, _ = p.communicate(timeout=10)
        self.assertEqual(p.returncode, 0)
        data = d / "home/simplex-bot/data"
        self.assertIn(f"args -d {data}/bot -p 5225 --create-bot-display-name ASB Panel --smp-proxy always", out)
        self.assertEqual(data.stat().st_mode & 0o777, 0o700)


class SupervisorServiceTest(unittest.TestCase):
    def test_simplex_bot_is_a_supervised_program(self):
        with patch.object(service, "MANAGER", "supervisor"), patch.object(service, "_run") as run:
            run.return_value = Mock(stdout="simplex-bot                      RUNNING   pid 4242, uptime 0:01:00\n")
            i = service.info("simplex-bot")
            self.assertEqual((i["active"], i["pid"], i["exec"]), ("active", 4242, None))
            self.assertEqual(run.call_args.args[0][-2:], ["status", "simplex-bot"])
            run.return_value = Mock(stdout="simplex-bot                      FATAL     Exited too quickly\n")
            self.assertEqual(service.info("simplex-bot")["sub"], "fatal")
            self.assertTrue(service.managed("simplex-bot"))
            self.assertFalse(service.managed("otro"))
            self.assertEqual(service.info("otro")["active"], "inactive")


class PanelSimplexTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pkg = self.tmp / "pkg"
        self.state = self.tmp / "updater"
        self.state.mkdir()
        (self.state / "request").touch()
        for key, value in [("SIMPLEX_PACKAGE_DIR", self.pkg), ("UPDATE_STATE", self.state), ("_sxi", {"asked": 0.0})]:
            self.enterContext(patch.object(panel, key, value))
        self.enterContext(patch.object(panel.SVC, "MANAGER", "supervisor"))
        self.enterContext(patch.object(panel.NYM, "update_busy", return_value=False))
        self.active = "inactive"
        self.enterContext(patch.object(panel.SVC, "is_active", side_effect=lambda n: self.active))
        self.started = []
        self.enterContext(patch.object(panel.SVC, "set_running", side_effect=lambda n, r: self.started.append((n, r))))
        self.enterContext(patch.object(panel.SVC, "managed", return_value=True))

    def install(self):
        self.pkg.mkdir()
        (self.pkg / "simplex-chat").write_bytes(FAKE)

    def test_missing_binary_is_requested_from_the_updater_not_the_terminal(self):
        r = panel.avisos_action({"action": "start"})
        self.assertEqual((self.state / "request").read_text(), "simplex\n")
        self.assertIn("arranca solo", r["message"])
        self.assertEqual(panel.simplex_setup()["job"]["phase"], "queued")
        self.assertEqual(self.started, [])
        # Pedida: no se vuelve a escribir
        (self.state / "request").write_text("")
        panel.avisos_action({"action": "start"})
        self.assertEqual((self.state / "request").read_text(), "")

    def test_installed_but_stopped_bot_is_started_by_the_button(self):
        self.install()
        r = panel.avisos_action({"action": "start"})
        self.assertEqual(self.started, [("simplex-bot", True)])
        self.assertIn("arrancando", r["message"])
        self.active = "active"
        self.assertIn("ya está en marcha", panel.avisos_action({"action": "start"})["message"])
        self.assertEqual(len(self.started), 1)

    def test_start_failure_is_a_panel_error(self):
        self.install()
        with patch.object(panel.SVC, "set_running", side_effect=RuntimeError("ERROR (no such process)")):
            with self.assertRaises(panel.EditError) as ex:
                panel.avisos_action({"action": "start"})
        self.assertIn("No se pudo arrancar el bot", str(ex.exception))

    def test_startup_loop_installs_then_starts_without_anyone_touching_anything(self):
        panel.simplex_loop(waits=(0,), sleep=lambda s: None)
        self.assertEqual((self.state / "request").read_text(), "simplex\n")
        self.install()
        self.assertTrue(panel.simplex_loop(waits=(0,), sleep=lambda s: None))
        self.assertEqual(self.started, [("simplex-bot", True)])
        # En marcha: no se toca
        self.active = "active"
        self.assertTrue(panel.simplex_loop(waits=(0,), sleep=lambda s: None))
        self.assertEqual(len(self.started), 1)

    def test_startup_loop_does_not_insist_after_a_recent_failure(self):
        (self.state / "simplex.json").write_text(json.dumps({"phase": "error", "message": "sin red", "t": int(time.time())}))
        self.assertFalse(panel.simplex_loop(waits=(0,), sleep=lambda s: None))
        self.assertEqual((self.state / "request").read_text(), "")

    def test_outside_the_package_nothing_is_installed(self):
        with patch.object(panel.SVC, "MANAGER", "systemd"):
            s = panel.simplex_setup()
            self.assertEqual((s["package"], s["found"], s["auto"]), (False, True, False))
            self.assertFalse(panel.simplex_loop(waits=(0,), sleep=lambda s: None))
            panel.avisos_action({"action": "start"})   # systemd: lo arranca su gestor
        self.assertEqual(self.started, [("simplex-bot", True)])

    def test_avisos_page_never_sends_to_the_terminal(self):
        html = (ROOT / "panel/avisos.html").read_text()
        self.assertNotIn("Arráncalo en el terminal", html)
        self.assertNotIn("start_cmd", html)
        self.assertIn('id="botstart"', html)
        self.assertIn('action: "start"', html)


if __name__ == "__main__":
    unittest.main()
