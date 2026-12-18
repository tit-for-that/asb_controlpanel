"""El Tor del panel (v1.0.67): programa «tor» de Supervisor en el paquete LXC/Docker, instalado por el actualizador
(tor de Debian), detectado por el panel, con mensajes que dicen qué hacer cuando falta. Hasta v1.0.66 el paquete no
traía ninguno: la prueba propia del .onion decía «el Tor del panel no está disponible» y los precios iban directos."""
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import autoprueba as AP  # noqa: E402
import precios as PR  # noqa: E402
import rendezvous as RV  # noqa: E402
import service as SVC  # noqa: E402
import tor_panel as TP  # noqa: E402

spec = importlib.util.spec_from_file_location("release_worker_tor", ROOT / "deploy/update.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
hspec = importlib.util.spec_from_file_location("nym_helper_tor", ROOT / "scripts" / "nym-helper.py")
H = importlib.util.module_from_spec(hspec)
hspec.loader.exec_module(H)

OWN = ("127.0.0.1", 9052)
PKG = {"ASB_SERVICE_MANAGER": "supervisor"}


class Proxy(unittest.TestCase):
    def test_default_is_the_package_tor_in_the_package_and_9050_elsewhere(self):
        with patch.dict(os.environ, PKG, clear=False):
            os.environ.pop("ASB_PANEL_TOR", None)
            self.assertEqual(PR.tor_proxy(), OWN)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(PR.tor_proxy(), ("127.0.0.1", 9050))
        with patch.dict(os.environ, {**PKG, "ASB_PANEL_TOR": "10.0.0.5:9150"}):
            self.assertEqual(PR.tor_proxy(), ("10.0.0.5", 9150))
        with patch.dict(os.environ, {**PKG, "ASB_PANEL_TOR": "off"}):
            self.assertIsNone(PR.tor_proxy())

    def test_tor_is_a_supervised_program(self):
        self.assertIn("tor", SVC.SUPERVISED)


class Problem(unittest.TestCase):
    """El motivo dice qué pasa y qué hacer (no «el Tor del panel no está disponible» a secas)."""

    def setUp(self):
        self.d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.d / "request").touch()
        self.bin = self.d / "tor"
        for k, v in (("UPDATE_STATE", self.d), ("TOR_BIN", self.bin), ("LOG", self.d / "panel-tor.log"),
                     ("DOCKERENV", self.d / "dockerenv")):
            self.enterContext(patch.object(TP, k, v))
        self.enterContext(patch.dict(os.environ, PKG))

    def install(self):
        self.bin.write_text("#!/bin/sh\n")
        self.bin.chmod(0o755)

    def test_not_installed_in_the_lxc_says_update(self):
        msg = TP.problem(OWN)
        self.assertIn("no está instalado", msg)
        self.assertIn("Configuración → Actualizaciones", msg)
        self.assertIn("python3 -I /opt/atomic-market/deploy/update.py tor", msg)
        self.assertNotIn("no está disponible", msg)

    def test_install_running_or_failed(self):
        (self.d / "tor.json").write_text(json.dumps({"phase": "running", "message": "x", "t": int(time.time())}))
        self.assertIn("se está instalando", TP.problem(OWN))
        (self.d / "tor.json").write_text(json.dumps({"phase": "error", "message": "apt-get install: sin red", "t": 1}))
        self.assertIn("(apt-get install: sin red)", TP.problem(OWN))

    def test_docker_says_rebuild_the_image(self):
        (self.d / "dockerenv").touch()
        self.assertIn("imagen de Docker", TP.problem(OWN))
        self.assertFalse(TP.auto())

    def test_installed_but_the_program_does_not_start_shows_the_last_tor_message(self):
        self.install()
        (self.d / "panel-tor.log").write_text(
            "Dec 15 16:37:00.000 [notice] Tor 0.4.8 opening log file.\n"
            "Dec 15 16:37:01.000 [warn] Could not bind to 127.0.0.1:9052: Address already in use.\n"
            "Dec 15 16:37:01.000 [notice] Catching signal TERM, exiting cleanly.\n")
        msg = TP.problem(OWN, lambda: "fatal")
        self.assertIn("no arranca (programa «tor» de Supervisor: fatal)", msg)
        self.assertIn("«[warn] Could not bind to 127.0.0.1:9052: Address already in use.»", msg)
        self.assertIn("tail tor", msg)
        self.assertIn("no escucha en 127.0.0.1:9052", TP.problem(OWN, lambda: "active"))

    def test_other_socks_and_manual_install(self):
        self.assertIn("ASB_PANEL_TOR (10.0.0.5:9150)", TP.problem(("10.0.0.5", 9150)))
        with patch.dict(os.environ, {"ASB_SERVICE_MANAGER": "systemd"}):
            self.assertIn("sudo apt install tor", TP.problem(("127.0.0.1", 9050)))
        self.assertIn("desactivado", TP.problem(None))

    def test_status_when_listening(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        st = TP.status(srv.getsockname())
        self.assertTrue(st["ok"])
        self.assertIsNone(st["problem"])


class Request(unittest.TestCase):
    def setUp(self):
        self.d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.req = self.d / "request"
        self.req.write_text("")
        os.utime(self.req, (1, 1))
        self.bin = self.d / "tor"
        for k, v in (("UPDATE_STATE", self.d), ("TOR_BIN", self.bin), ("DOCKERENV", self.d / "dockerenv")):
            self.enterContext(patch.object(TP, k, v))
        self.enterContext(patch.dict(os.environ, PKG))

    def test_asks_the_updater(self):
        self.assertTrue(TP.request())
        self.assertEqual(self.req.read_text(), "tor\n")

    def test_does_not_step_on_another_recent_request_or_an_update(self):
        self.req.write_text("simplex\n")
        self.assertFalse(TP.request())
        self.assertEqual(self.req.read_text(), "simplex\n")
        os.utime(self.req, (1, 1))
        self.assertFalse(TP.request(busy=lambda: True))
        self.assertTrue(TP.request(busy=lambda: False))

    def test_not_when_installed_or_running(self):
        (self.d / "tor.json").write_text(json.dumps({"phase": "running", "t": int(time.time())}))
        self.assertFalse(TP.request())
        (self.d / "tor.json").unlink()
        self.bin.write_text("")
        self.bin.chmod(0o755)
        self.assertFalse(TP.request())

    def test_loop_requests_the_install_then_starts_the_program(self):
        started, states = [], ["fatal"]
        TP.loop(lambda: OWN, lambda: states[0], lambda: started.append(1), waits=(0,), sleep=lambda s: None)
        self.assertEqual(self.req.read_text(), "tor\n")
        self.bin.write_text("")
        self.bin.chmod(0o755)
        self.assertTrue(TP.loop(lambda: OWN, lambda: states[0], lambda: started.append(1), waits=(0,), sleep=lambda s: None))
        self.assertEqual(started, [1])
        states[0] = "active"
        self.assertTrue(TP.loop(lambda: OWN, lambda: states[0], lambda: started.append(1), waits=(0,), sleep=lambda s: None))
        self.assertEqual(started, [1])

    def test_loop_does_nothing_with_another_socks_or_after_a_recent_failure(self):
        self.assertFalse(TP.loop(lambda: ("10.0.0.5", 9150), lambda: "fatal", lambda: None, waits=(0,), sleep=lambda s: None))
        (self.d / "tor.json").write_text(json.dumps({"phase": "error", "message": "x", "t": int(time.time())}))
        self.assertFalse(TP.loop(lambda: OWN, lambda: "fatal", lambda: None, waits=(0,), sleep=lambda s: None))
        self.assertEqual(self.req.read_text(), "")


class SelfTestAndRendezvous(unittest.TestCase):
    def test_selftest_detail_says_what_to_do(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        st = AP.SelfTest(d / "a.json", lambda: ("o" * 56 + ".onion", 9939), lambda t: None, proxy=OWN,
                         probe=lambda h, p, proxy: {"ok": None, "error": "tor_down", "detail": AP.SKIPS["tor_down"]},
                         tor_problem=lambda proxy: f"El Tor del panel no está instalado ({proxy[1]}): actualiza.")
        r = st.run()
        self.assertEqual(r["detail"], "El Tor del panel no está instalado (9052): actualiza.")
        last = st.summary()["last"]
        self.assertEqual(last["reason"], AP.SKIPS["tor_down"])
        self.assertNotEqual(last["reason"], last["detail"])
        self.assertEqual(st.summary()["streak"], 0)  # no se pudo probar: no es un fallo

    def test_selftest_retries_sooner_without_tor(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        now = [10_000.0]
        calls = []
        st = AP.SelfTest(d / "a.json", lambda: ("o" * 56 + ".onion", 9939), lambda t: None, proxy=OWN,
                         probe=lambda h, p, proxy: calls.append(1) or {"ok": None, "error": "tor_down", "detail": ""},
                         clock=lambda: now[0])
        st.run("auto")
        now[0] += AP.SKIP_RETRY
        ticks = iter(range(2))
        with patch.object(AP.time, "sleep", side_effect=lambda s: next(ticks)):
            with self.assertRaises(StopIteration):
                st.loop(first_delay=0)
        self.assertEqual(len(calls), 2)

    def test_rendezvous_onion_check_says_why(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        a = "12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw"
        oa = f"/onion3/3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd:8888/p2p/{a}"
        rv = RV.Rendezvous(d / "config.toml", d / "s.json", lambda: [oa], lambda t: None, proxy=lambda: None,
                           tor_problem=lambda proxy: "El Tor del panel no está instalado: actualiza.")
        rv.check_async = lambda peer: rv.check(peer) and False
        rv.set_enabled(a, False)
        c = rv.state()["nodes"][0]["check"]
        self.assertIsNone(c["ok"])
        self.assertEqual(c["results"][0]["detail"], "El Tor del panel no está instalado: actualiza.")


class Updater(unittest.TestCase):
    def setUp(self):
        self.d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.bin = self.d / "tor"
        for k, v in (("STATE", self.d), ("TOR_BIN", self.bin), ("SYSTEMD", self.d), ("DOCKERENV", self.d / "dockerenv")):
            self.enterContext(patch.object(worker, k, v))
        self.enterContext(patch("os.geteuid", return_value=0))
        self.calls = []

    def fake_run(self, preinstalled=False, fail=None):
        def run(cmd, **kw):
            self.calls.append(cmd)
            if cmd[0] == "dpkg-query":
                return Mock(returncode=0 if preinstalled else 1, stdout="install ok installed" if preinstalled else "", stderr="")
            if fail and fail in cmd:
                return Mock(returncode=100, stdout="", stderr="E: Unable to locate package tor")
            if cmd[:2] == ["apt-get", "install"]:
                self.assertEqual(kw["env"]["DEBIAN_FRONTEND"], "noninteractive")
                self.bin.write_text("")
            return Mock(returncode=0, stdout="", stderr="")
        return run

    def report(self):
        return json.loads((self.d / "tor.json").read_text())

    def test_installs_debian_tor_and_turns_off_the_system_service(self):
        self.assertTrue(worker.prepare_tor(run=self.fake_run()))
        self.assertIn(["apt-get", "install", "-y", "--no-install-recommends", "tor"], self.calls)
        self.assertIn(["systemctl", "disable", "--now", "tor.service"], self.calls)
        self.assertIn(["systemctl", "disable", "--now", "tor@default.service"], self.calls)
        self.assertEqual(self.report()["phase"], "done")
        self.assertEqual(oct((self.d / "tor.json").stat().st_mode & 0o777), "0o644")

    def test_a_tor_that_was_already_there_is_left_alone(self):
        worker.prepare_tor(run=self.fake_run(preinstalled=True))
        self.assertFalse([c for c in self.calls if c[0] == "systemctl"])
        self.calls.clear()
        self.assertTrue(worker.prepare_tor(run=self.fake_run()))
        self.assertEqual(self.calls, [])  # ya está: nada que hacer

    def test_docker_has_no_system_service_to_stop(self):
        (self.d / "dockerenv").touch()
        worker.prepare_tor(run=self.fake_run())
        self.assertFalse([c for c in self.calls if c[0] == "systemctl"])

    def test_failure_is_reported(self):
        self.assertFalse(worker.prepare_tor(run=self.fake_run(fail="install")))
        r = self.report()
        self.assertEqual(r["phase"], "error")
        self.assertIn("Unable to locate package tor", r["message"])

    def test_only_as_root(self):
        with patch("os.geteuid", return_value=1000):
            self.assertFalse(worker.prepare_tor(run=self.fake_run()))
        self.assertEqual(self.calls, [])

    def test_request_and_command_line(self):
        (self.d / "request").write_text("tor\n")
        with patch.object(worker, "prepare_tor") as prep, patch.object(worker, "fix_links"):
            worker.main()
        prep.assert_called_once()
        with patch.object(worker, "prepare_tor", return_value=False), patch.object(sys, "argv", ["update.py", "tor", "--strict"]):
            with self.assertRaises(SystemExit) as e:
                worker.main()
        self.assertEqual(e.exception.code, 1)

    def test_an_update_installs_it(self):
        src = (ROOT / "deploy/update.py").read_text()
        body = src[src.index("def apply("):src.index("def main(")]
        self.assertRegex(body, r"\(\"[^\"]*tor[^\"]*\", prepare_tor\)")  # en la lista de componentes de después


class Package(unittest.TestCase):
    """deploy/: programa de Supervisor, torrc solo cliente, lanzador, instalador, imagen Docker y paquete."""

    def conf_block(self, text):
        m = re.search(r"^\[program:tor\]\n((?:[^\[\n].*\n?)*)", text, re.M)
        self.assertIsNotNone(m)
        return m.group(0).strip().splitlines()

    def test_supervisor_program_and_installer_migration_match(self):
        conf = self.conf_block((ROOT / "deploy/supervisord.conf").read_text())
        self.assertIn("command=/bin/sh /opt/atomic-market/deploy/tor-start", conf)
        self.assertIn("stdout_logfile=/var/lib/atomic-market/panel-tor.log", conf)
        script = (ROOT / "deploy/install.sh").read_text()
        line = next(ln for ln in script.splitlines() if "printf '%s\\n' '[program:tor]'" in ln)
        start = script.index(line)
        cmd = script[start:script.index(">>", start)]
        with tempfile.TemporaryDirectory() as d:
            out = subprocess.run(["/bin/sh", "-c", cmd.replace("\\\n", " ")], capture_output=True, text=True, cwd=d, check=True).stdout
        self.assertEqual(out.strip().splitlines(), conf)
        self.assertIn("update.py tor", script)
        self.assertIn("update tor", script)

    def test_torrc_is_client_only_on_localhost(self):
        rc = [ln.split(None, 1) for ln in (ROOT / "deploy/torrc").read_text().splitlines() if ln.strip() and not ln.startswith("#")]
        opts = {}
        for k, v in rc:
            opts.setdefault(k, []).append(v)
        self.assertEqual(opts["SocksPort"], ["127.0.0.1:9052"])
        self.assertEqual(opts["ORPort"], ["0"])
        self.assertEqual(opts["ExitRelay"], ["0"])
        self.assertEqual(opts["ClientOnly"], ["1"])
        self.assertEqual(opts["SocksPolicy"], ["accept 127.0.0.1", "reject *"])
        self.assertTrue(opts["DataDirectory"][0].startswith("/var/lib/atomic-market/"))
        for k in ("ControlPort", "HiddenServiceDir", "DirPort"):
            self.assertTrue(k not in opts or opts[k] == ["0"], k)

    def test_launcher(self):
        s = (ROOT / "deploy/tor-start").read_text()
        self.assertIn('exec "$bin" --defaults-torrc /dev/null -f "$conf"', s)
        self.assertIn("conf=/opt/atomic-market/deploy/torrc", s)
        self.assertIn("asb-request", s)  # fuera de Nym como el atomic_xmr
        self.assertIn('127.0.0.1:9052) ;;', s)
        self.assertEqual(subprocess.run(["sh", "-n", str(ROOT / "deploy/tor-start")]).returncode, 0)

    def run_launcher(self, env):
        with tempfile.TemporaryDirectory() as d:
            p = subprocess.Popen(["sh", str(ROOT / "deploy/tor-start")], env={"PATH": os.environ["PATH"], "HOME": d, **env},
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
            time.sleep(0.5)
            alive = p.poll() is None
            os.killpg(p.pid, 9)
            return alive, p.communicate()[0]

    def test_launcher_idles_with_another_socks(self):
        alive, out = self.run_launcher({"ASB_PANEL_TOR": "10.0.0.5:9150"})
        self.assertTrue(alive)
        self.assertIn("no arranca su propio tor", out)

    @unittest.skipIf(Path("/usr/bin/tor").exists(), "aquí hay tor")
    def test_launcher_waits_for_the_updater(self):
        alive, out = self.run_launcher({})
        self.assertTrue(alive)
        self.assertIn("tor todavía no está instalado", out)

    def test_docker_and_package(self):
        self.assertRegex((ROOT / "deploy/Dockerfile").read_text(), r"apt-get install [^\n]* tor && rm")
        pkg = (ROOT / "deploy/package.sh").read_text()
        self.assertIn("deploy/tor-start", pkg)
        self.assertIn("deploy/torrc", pkg)

    def test_nym_helper_moves_the_panel_tor_out_of_nym_too(self):
        self.assertTrue(H.is_asb(["/bin/sh", "/opt/atomic-market/deploy/tor-start"]))
        self.assertTrue(H.is_asb(["/usr/bin/tor", "--defaults-torrc", "/dev/null", "-f", "/opt/atomic-market/deploy/torrc"]))
        self.assertFalse(H.is_asb(["/usr/bin/tor", "-f", "/etc/tor/torrc"]))
        self.assertFalse(H.is_asb(["/usr/bin/tor"]))
        # el tor movido en marcha no cuenta como «atomic_xmr movido en marcha» (eso reinicia el atomic_xmr)
        self.assertFalse(H.ASB_NAMES.count("tor"))


if __name__ == "__main__":
    unittest.main()
