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
        self.assertIn(f"args -d {data}/bot -p 5225 --create-bot-display-name Atomic Market --smp-proxy always", out)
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


class FakeClient:
    """simplex-chat de mentira: nada sale de aquí (se apunta lo que se habría enviado)."""
    alive = True

    def __init__(self):
        self.cmds, self.sent = [], []

    def cmd(self, c):
        self.cmds.append(c)
        return {}

    def send_text(self, cid, text):
        self.sent.append((cid, text))

    def delete_contact(self, cid):
        self.cmds.append(f"(borrar contacto {cid})")


class BotLanguageTest(unittest.TestCase):
    """Idioma de los avisos: respuestas del bot, menú de órdenes y órdenes en inglés (/status, /balance, /help)."""

    def setUp(self):
        import avisos as AV
        import avisos_textos as AT
        self.AV, self.AT = AV, AT
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(AT, "TEXTOS", AT.Textos(self.tmp)))
        self.enterContext(patch.object(panel.I18N.catalog(), "current", lambda: "es"))   # panel en español
        self.swaps = {"swaps": [{"swap_id": "ab12cd34ef", "state": "btc is redeemed", "start_date": "2026-03-02 9:05:03",
                                 "btc_amount": 1_250_000, "xmr_amount": 500_000_000_000}]}
        src = {"service": lambda: {"active": "active", "sub": "running"}, "node": lambda: {"ok": True, "height": 3_400_000, "synced": False},
               "quote": lambda: {"ask_price": "0.0025 BTC"}, "swaps": lambda: self.swaps, "job": lambda: None,
               "disk_path": str(self.tmp), "balances": lambda: {"btc": 1000, "xmr": 2 * 10**12}}
        self.bot = AV.Avisos(self.tmp, src)
        self.bot.client, self.bot.uid = FakeClient(), 1
        self.bot.state["owner"] = {"id": 7, "name": "phone", "since": 0}
        self.bot._save_state = lambda: None

    def ask(self, text):
        self.bot._command(text)
        return self.bot.client.sent[-1][1]

    def test_default_is_the_panel_language_and_spanish_stays_as_before(self):
        self.assertEqual(self.bot.settings()["lang"], "panel")
        self.assertEqual(self.bot.lang(), "es")
        self.assertTrue(self.ask("/ayuda").startswith("Órdenes (solo lectura):\n/estado – atomic_xmr, nodo y minado"))
        out = self.ask("/estado")
        self.assertIn("atomic_xmr: en marcha\nNodo: OK, altura 3400000 (sincronizando)\nPrecio ofrecido: 0.0025 BTC\nSwaps en curso: 0", out)
        self.assertRegex(out, r"Disco: \d+% usado$")
        self.assertIn("· ab12cd34 · completado\n  BTC cobrado\n  0.0125 BTC ↔ 0.5 XMR · precio 0.02500000 BTC/XMR", self.ask("/swaps"))
        self.assertTrue(self.ask("/swaps").startswith("Últimos swaps:\n\n2 mar 2026, "))
        with patch.object(panel.I18N.catalog(), "current", lambda: "en"):   # panel en inglés: los avisos también
            self.assertEqual(self.bot.lang(), "en")

    def test_english_replies_and_english_commands(self):
        self.bot.save_settings({"lang": "en"})
        self.assertEqual(json.loads((self.tmp / "avisos.json").read_text())["lang"], "en")   # en avisos.json (va en los backups)
        help_ = self.ask("/help")
        self.assertTrue(help_.startswith("Commands (read-only):\n/status – atomic_xmr, node and mining"), help_)
        self.assertEqual(self.ask("/ayuda"), help_)
        self.assertEqual(self.ask("/cualquiera"), help_)
        st = self.ask("/status")
        self.assertIn("atomic_xmr: running\nNode: OK, height 3400000 (syncing)\nOffered price: 0.0025 BTC\nSwaps in progress: 0", st)
        self.assertRegex(st, r"Disk: \d+% used$")
        self.assertEqual(self.ask("/estado"), st)   # las órdenes en español siguen valiendo
        sw = self.ask("/swaps")
        self.assertTrue(sw.startswith("Latest swaps:\n\n2 Mar 2026, "), sw)
        self.assertIn("· ab12cd34 · completed\n  BTC redeemed\n  0.0125 BTC ↔ 0.5 XMR · price 0.02500000 BTC/XMR", sw)
        self.assertEqual(self.ask("/balance"), "Bitcoin: 0.00001 BTC\nMonero: 2 XMR")
        self.assertEqual(self.ask("/saldo"), "Bitcoin: 0.00001 BTC\nMonero: 2 XMR")
        self.bot.save_settings({"detail": False})
        self.assertEqual(self.ask("/balance"), "Amounts are turned off in the panel (Settings → SimpleX alerts).")
        self.bot.src["swaps"] = lambda: {"swaps": []}
        self.assertEqual(self.ask("/swaps"), "No swaps.")
        self.bot.src["service"] = lambda: 1 / 0
        self.assertTrue(self.ask("/status").startswith("Could not get it: "))
        self.assertNotRegex("\n".join(t for _, t in self.bot.client.sent), r"[áéíóúñ¿¡«»]")

    def test_custom_state_text_is_kept_in_english_replies(self):
        self.bot.save_settings({"lang": "en"})
        self.AT.TEXTOS.save({"estado_btc_cobrado": "cobrado ✓"})
        self.assertIn("\n  cobrado ✓\n", self.ask("/swaps"))

    def test_command_menu_follows_the_language(self):
        self.bot.sync_commands()
        self.assertEqual(self.bot.client.cmds, ["/set bot commands " + self.AV.BOT_COMMANDS])
        self.bot.sync_commands()   # sin cambios: no se repite
        self.assertEqual(len(self.bot.client.cmds), 1)
        self.bot.save_settings({"lang": "en"})
        self.assertEqual(self.bot.client.cmds[-1], "/set bot commands 'Status':/status,'Balance':/balance,'Swaps':/swaps,'Help':/help")
        for c in ("/status", "/balance", "/swaps", "/help"):
            self.assertIn(c, self.AV.BOT_COMMANDS_EN)
        self.bot.save_settings({"lang": "panel"})
        with patch.object(panel.I18N.catalog(), "current", lambda: "en"):   # cambia el idioma del panel: check() lo pone
            self.bot.sync_commands()
        self.assertEqual(self.bot.client.cmds[-1], "/set bot commands " + self.AV.BOT_COMMANDS_EN)
        with self.assertRaises(ValueError):
            self.bot.save_settings({"lang": "fr"})

    def test_welcome_test_and_test_text_in_english(self):
        self.bot.save_settings({"lang": "en"})
        self.assertTrue(self.bot.test()["ok"])
        self.assertEqual(self.bot.client.sent[-1][1], "Test alert from the atomic_xmr panel. If you can read it, alerts work.")
        self.bot.test_text("peer_rotation")
        self.assertEqual(self.bot.client.sent[-1][1], "🧪 Test (“Peer ID rotated”, with example data):\n🔄 Peer ID rotated: …7Hq2 (shop) → …k9Lm")
        self.bot.test_text("estado_btc_cobrado")
        self.assertEqual(self.bot.client.sent[-1][1], "🧪 Test (“BTC redeemed”, with example data):\nBTC redeemed")
        self.bot.unlink()
        self.assertEqual(self.bot.client.sent[-1], (7, "This phone has been unlinked from the atomic_xmr panel. You will not receive more alerts."))
        self.bot.save_settings({"lang": "es"})
        self.bot.state["owner"] = {"id": 7, "name": "phone", "since": 0}
        self.bot.test_text("peer_rotation")
        self.assertEqual(self.bot.client.sent[-1][1], "🧪 Prueba («Peer ID rotado», con datos de ejemplo):\n🔄 Peer ID rotado: …7Hq2 (tienda) → …k9Lm")

    def test_alerts_from_checks_in_english(self):
        self.bot.save_settings({"lang": "en"})
        sent = []
        self.bot.emit = lambda ev, text: sent.append(text)
        self.bot.state["swap_states"] = {}
        self.bot.check_swaps()
        self.assertEqual(sent, ["✅ Swap ab12cd34 completed: BTC redeemed · 0.0125 BTC ↔ 0.5 XMR · price 0.02500000 BTC/XMR"])
        self.bot._flag("asb", True, 1, self.bot._render("asb_down", detalle_estado="inactive/dead"), self.bot._render("asb_up"), "asb")
        self.assertEqual(sent[-1], "🔴 atomic_xmr is stopped (inactive/dead)")


class BotNameTest(unittest.TestCase):
    """El bot con el nombre por defecto antiguo pasa a «Atomic Market»; los demás nombres no se tocan."""

    def bot(self, name, reply="userProfileUpdated"):
        import avisos as AV
        bot = AV.Avisos(self.tmp, {})
        profile = {"profileId": 1, "localAlias": "", "displayName": name, "fullName": "", "peerType": "bot",
                   "preferences": {"commands": [{"type": "command", "keyword": "estado"}]}}

        class Client(FakeClient):
            def cmd(self, c):
                super().cmd(c)
                return {"type": "activeUser", "user": {"userId": 3, "profile": profile}} if c == "/user" else {"type": reply}
        bot.client, bot.uid, bot.bot_name = Client(), 3, name
        return bot

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_old_default_is_renamed_keeping_the_rest_of_the_profile(self):
        bot = self.bot("ASB Panel")
        bot.migrate_name()
        self.assertEqual(bot.bot_name, "Atomic Market")
        head, uid, body = bot.client.cmds[-1].split(" ", 2)
        self.assertEqual((head, uid), ("/_profile", "3"))
        self.assertEqual(json.loads(body), {"displayName": "Atomic Market", "fullName": "", "peerType": "bot",
                                            "preferences": {"commands": [{"type": "command", "keyword": "estado"}]}})
        self.assertEqual(len(bot.client.cmds), 2)   # ni contactos ni enlaces: solo leer y cambiar el perfil

    def test_other_names_are_not_touched(self):
        for name in ("Mi bot", "asb panel", "ASB Panel 2", "Atomic Market", None):
            bot = self.bot(name)
            bot.migrate_name()
            self.assertEqual((bot.client.cmds, bot.bot_name), ([], name))

    def test_old_name_chosen_by_hand_stays(self):
        self.bot("Atomic Market").rename("ASB Panel")
        bot = self.bot("ASB Panel")   # el panel se reinicia: el estado se lee del disco
        bot.migrate_name()
        self.assertEqual(bot.client.cmds, [])

    def test_a_failure_does_not_break_the_connection_and_is_retried(self):
        bot = self.bot("ASB Panel", reply="chatCmdError")
        with patch("builtins.print"):
            bot.migrate_name()
        self.assertEqual(bot.bot_name, "ASB Panel")
        self.assertNotIn("bot_name_set", bot.state)

    def test_every_place_that_creates_the_bot_uses_the_new_name(self):
        import avisos as AV
        for f, n in (("deploy/simplex-start", 1), ("scripts/instalar-simplex-bot.sh", 2)):
            text = (ROOT / f).read_text()
            self.assertEqual(text.count(f'--create-bot-display-name "{AV.BOT_NAME}"'), n)
            self.assertNotIn(AV.OLD_BOT_NAME, text)


class PanelAvisosLanguageTest(unittest.TestCase):
    """/api/avisos: «Idioma de los avisos» y «Restaurar textos por defecto» (Avisos SimpleX → Configuración)."""

    def setUp(self):
        import avisos as AV
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(panel.AT, "TEXTOS", panel.AT.Textos(self.tmp)))
        bot = AV.Avisos(self.tmp, {})
        bot.client = None
        self.enterContext(patch.object(panel, "AVISOS", bot))
        self.enterContext(patch.object(panel, "_log_change", lambda e: None))
        self.enterContext(patch.object(panel.I18N.catalog(), "current", lambda: "es"))

    def test_language_and_reset(self):
        r = panel.avisos_action({"action": "texts_lang", "lang": "en"})
        self.assertEqual((r["settings"]["lang"], r["texts_lang"]), ("en", "en"))
        cat = {t["key"]: t for t in r["texts"]}
        self.assertEqual(cat["asb_up"]["default"], "🟢 atomic_xmr is running again")
        self.assertEqual(cat["asb_up"]["name"], "atomic_xmr recuperado")   # la página sigue en el idioma del panel
        self.assertEqual(panel.AT.render("asb_up"), "🟢 atomic_xmr is running again")   # otros módulos: el mismo ajuste
        panel.avisos_action({"action": "texts_save", "changes": {"asb_up": "propio", "asb_down": "🔴 parado"}})
        r = panel.avisos_action({"action": "texts_reset"})
        self.assertEqual(r["removed"], 2)
        self.assertFalse(any(t["custom"] for t in r["texts"]))
        self.assertEqual(panel.AT.TEXTOS.overrides(), {})
        self.assertEqual(panel.avisos_action({"action": "texts_lang", "lang": "panel"})["texts_lang"], "es")
        with self.assertRaises(panel.EditError):
            panel.avisos_action({"action": "texts_lang", "lang": "xx"})


if __name__ == "__main__":
    unittest.main()
