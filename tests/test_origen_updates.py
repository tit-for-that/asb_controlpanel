"""Servidor local de updates (Updates → engranaje): dirección, firma, ajuste, actualizador y scripts/servidor-updates.py.
Todo contra servidores de prueba en 127.0.0.1 y con una clave de firma de usar y tirar."""
import base64
import hashlib
import http.server
import importlib.util
import io
import json
import shutil
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "panel"))
import ajustes  # noqa: E402
import origen_updates as OU  # noqa: E402
import panel as app  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


worker = load("origen_worker", "deploy/update.py")
servidor = load("servidor_updates", "scripts/servidor-updates.py")


def package(tag):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in (("VERSION", tag.encode()), ("supervisord.conf", b"stdout_logfile=/dev/stdout")):
            e = tarfile.TarInfo("package/deploy/" + name)
            e.size = len(data)
            tar.addfile(e, io.BytesIO(data))
    return out.getvalue()


class Address(unittest.TestCase):
    def test_accepts_private_addresses_only(self):
        for text, want in (("192.168.1.152", "192.168.1.152:8000"), (" http://10.0.0.2:81/ ", "10.0.0.2:81"),
                           ("Coder.lan", "coder.lan:8000"), ("pc.casa.local:9000", "pc.casa.local:9000"), ("172.31.0.1", "172.31.0.1:8000")):
            self.assertEqual(OU.parse(text), want)
            self.assertTrue(OU.valid(want))
        for bad, code in (("", "direccion"), (None, "direccion"), ("8.8.8.8", "privada"), ("172.32.0.1", "privada"), ("github.com", "privada"),
                          ("coder", "privada"), ("lan", "privada"), ("192.168.1", "direccion"), ("192.168.1.2:0", "direccion"),
                          ("192.168.1.2:70000", "direccion"), ("https://192.168.1.2", "direccion"), ("a@192.168.1.2", "direccion"),
                          ("192.168.1.2/x", "direccion"), ("192.168.1.2 local=x", "direccion"), ("-x.lan", "privada"), ("169.254.1.1", "privada")):
            with self.subTest(bad=bad), self.assertRaises(OU.OriginError) as cm:
                OU.parse(bad)
            self.assertEqual(cm.exception.code, code)
        self.assertFalse(OU.valid("192.168.1.2"))
        self.assertFalse(OU.valid(["x"]))

    def test_name_must_resolve_to_the_lan(self):
        with patch.object(OU.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("8.8.8.8", 8000))]), self.assertRaises(OU.OriginError) as cm:
            OU.base("coder.lan:8000")
        self.assertEqual(cm.exception.code, "privada")
        with patch.object(OU.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("192.168.1.9", 8000))]):
            self.assertEqual(OU.base("coder.lan:8000"), "http://192.168.1.9:8000/")

    def test_request_line(self):
        self.assertEqual(OU.parse_request(OU.request_text("v1.0.9", "192.168.1.2:80")), ("v1.0.9", "192.168.1.2:80"))
        self.assertEqual(OU.parse_request("check\n"), ("check", ""))
        for bad in ("v1.0.9 local=8.8.8.8", "v1.0.9 otra=1", "v1.0.9 local=192.168.1.2 x"):
            with self.assertRaises(OU.OriginError):
                OU.parse_request(bad)

    def test_setting(self):
        ps = ajustes.Settings(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(ps.get()["updates_origin"], "")
        self.assertEqual(ps.set({"updates_origin": "192.168.1.2:8000"})["updates_origin"], "192.168.1.2:8000")
        for bad in ("8.8.8.8:80", "192.168.1.2", None, 5):
            self.assertEqual(ps.set({"updates_origin": bad})["updates_origin"], "192.168.1.2:8000")
        ps.file.write_text('{"updates_origin": "8.8.8.8:80"}')
        self.assertEqual(ps.get()["updates_origin"], "")
        self.assertEqual(ps.set({"updates_origin": ""})["updates_origin"], "")

    def test_texts_are_the_ones_translated(self):
        for lang in ("es", "en"):
            d = json.loads((ROOT / f"panel/i18n/{lang}.json").read_text())["updates"]["local"]
            self.assertEqual(sorted(d), sorted(OU.TEXTS))
            if lang == "es":
                self.assertEqual(d, OU.TEXTS)
        page = (ROOT / "panel/updates.html").read_text()
        for code, text in OU.TEXTS.items():
            self.assertIn(f'{json.dumps(text, ensure_ascii=False)}: "{code}"', page)


@unittest.skipUnless(shutil.which("openssl"), "sin openssl")
class LocalServer(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key, self.out = self.tmp / "clave.pem", self.tmp / "servidor"
        self.key.write_bytes(servidor.openssl("genpkey", "-algorithm", "ed25519"))
        self.pub = servidor.public_key(self.key)
        self.files = {OU.ASSET: package("v1.0.10"), OU.ASSET + ".sha256": b"x", "install.sh": b"#!/bin/sh\n"}
        self.publish()
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), servidor.handler(self.out))
        self.httpd.RequestHandlerClass.log_message = lambda *a: None
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.origin = f"127.0.0.1:{self.httpd.server_port}"
        self.enterContext(patch.object(OU, "PUBLIC_KEY", self.pub))
        # Instalación de prueba y panel
        self.root, self.state = self.tmp / "opt", self.tmp / "estado"
        (self.root / "deploy").mkdir(parents=True)
        self.state.mkdir()
        self.version = self.root / "deploy/VERSION"
        self.version.write_text("v1.0.9")
        (self.state / "request").touch()
        self.ps, self.log = ajustes.Settings(self.tmp), []
        for mod, k, v in ((app, "PS", self.ps), (app, "RELEASE_VERSION", self.version), (app, "UPDATE_STATE", self.state),
                          (app, "UPDATES_CACHE", self.tmp / "cache"), (app, "SESSIONS_RESUME", self.tmp / "ses"), (app, "_log_change", self.log.append),
                          (app, "restart_check_only", lambda: None), (worker, "ROOT", self.root), (worker, "STATE", self.state),
                          (worker, "origins", lambda: OU), (worker, "check_swaps", lambda: None)):
            self.enterContext(patch.object(mod, k, v))
        self.github = self.enterContext(patch("urllib.request.urlopen", side_effect=AssertionError("no se consulta GitHub")))

    def publish(self, tag="v1.0.10", key=None, files=None):
        servidor.publish(files or self.files, tag, "- notas", self.out, key or self.key)

    def edit(self, sign=True, **changes):
        doc = json.loads((self.out / "latest.json").read_text())
        doc.update(changes)
        (self.out / "latest.json").write_text(json.dumps(doc))
        if sign:
            sig = servidor.openssl("pkeyutl", "-sign", "-rawin", "-inkey", str(self.key), "-in", str(self.out / "latest.json"))
            (self.out / "latest.json.sig").write_bytes(base64.b64encode(sig))

    def code(self):
        with self.assertRaises(OU.OriginError) as cm:
            OU.fetch(self.origin)
        return cm.exception.code

    def test_fetch_and_errors(self):
        r = OU.fetch(self.origin)
        self.assertEqual((r["tag_name"], r["body"]), ("v1.0.10", "- notas"))
        self.assertEqual(r["assets"][0]["digest"], "sha256:" + hashlib.sha256(self.files[OU.ASSET]).hexdigest())
        self.edit(sign=False, version="v9.9.9")
        self.assertEqual(self.code(), "firma")
        other = self.tmp / "otra.pem"
        other.write_bytes(servidor.openssl("genpkey", "-algorithm", "ed25519"))
        self.publish(key=other)
        self.assertEqual(self.code(), "firma")
        self.publish()
        (self.out / "latest.json.sig").unlink()
        self.assertEqual(self.code(), "firma")
        self.publish(files={"install.sh": b"x"})
        self.assertEqual(self.code(), "sin_paquete")
        for bad in ({"programa": "otro"}, {"formato": 2}, {"version": "v1.0.10-beta"}):
            self.publish()
            self.edit(**bad)
            self.assertEqual(self.code(), "no_atomic")
        for text in ("<html>", "[]", "x" * (OU.MAX_JSON + 1)):
            (self.out / "latest.json").write_text(text)
            self.assertEqual(self.code(), "no_atomic")
        (self.out / "latest.json").unlink()
        self.assertEqual(self.code(), "no_atomic")
        self.httpd.shutdown()
        self.httpd.server_close()
        self.assertEqual(self.code(), "no_responde")

    def test_server_only_gives_its_files(self):
        import urllib.error
        (self.out / "secreto").write_text("x")
        for path in ("", "secreto", "../clave.pem", "%2e%2e/clave.pem", "latest.json?x"):
            with self.subTest(path=path), self.assertRaises(urllib.error.HTTPError) as cm:
                OU.opener().open(f"http://{self.origin}/{path}", timeout=5)
            self.assertEqual(cm.exception.code, 404)
            cm.exception.close()

    def test_choose_offer_and_request(self):
        t = app.updates_server({"action": "test", "kind": "local", "address": self.origin})
        self.assertEqual((t["tag"], t["size"]), ("v1.0.10", len(self.files[OU.ASSET])))
        self.assertEqual(self.ps.get()["updates_origin"], "")
        app.UPDATES_CACHE.write_text(json.dumps({"latest": {"tag": "v1.0.99", "ready": True}, "checked": 9e9}))  # lo de GitHub
        app.updates_server({"action": "save", "kind": "local", "address": "http://" + self.origin})
        self.assertEqual(self.log, [{"servidor_updates": self.origin}])
        d = app.updates_data()
        self.assertEqual((d["origin"], d["latest"]["tag"], d["can_update"]), (self.origin, "v1.0.10", True))
        app.request_update("v1.0.10")
        self.assertEqual((self.state / "request").read_text(), f"v1.0.10 local={self.origin}\n")
        self.assertTrue(app.NYM.update_busy(app.time.time(), self.state) or not (self.state / "status.json").exists())
        self.assertEqual(app.updates_data()["job"]["tag"], "v1.0.10")
        (self.state / "status.json").write_text(json.dumps({"tag": "v1.0.10", "phase": "applying"}))
        with self.assertRaises(app.EditError):
            app.updates_server({"action": "save", "kind": "github"})
        self.github.assert_not_called()

    def test_bad_choices(self):
        for body in ({"action": "save", "kind": "local", "address": "8.8.8.8"}, {"action": "save", "kind": "x"}, {"action": "x", "kind": "github"},
                     {"action": "test", "kind": "github"}, {"action": "save", "kind": "local"}):
            with self.subTest(body=body), self.assertRaises(app.EditError):
                app.updates_server(body)
        self.assertEqual(self.ps.get()["updates_origin"], "")

    def test_older_or_same_version_is_never_installed(self):
        self.ps.set({"updates_origin": self.origin})
        for tag in ("v1.0.9", "v1.0.8"):
            self.publish(tag, files={**self.files, OU.ASSET: package(tag)})
            d = app.updates_data(force=True)
            self.assertFalse(d["update_available"] or d["can_update"])
            with self.assertRaises(app.EditError):
                app.request_update(tag)
            with self.assertRaisesRegex(ValueError, "ya está instalada"):
                worker.apply(tag, self.origin)

    def test_down_server_names_itself_and_asks_root(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.ps.set({"updates_origin": self.origin})
        asked = []
        with patch.object(app, "root_release", side_effect=lambda **k: asked.append(k["origin"])):
            d = app.updates_data(force=True)
        self.assertEqual((d["error"], d["can_update"], asked), (OU.TEXTS["no_responde"], False, [self.origin]))

    def test_root_answers_for_its_origin(self):
        (self.state / "request").write_text(f"check local={self.origin}\n")
        worker.main()
        d = json.loads((self.state / "release.json").read_text())
        self.assertEqual((d["origin"], d["release"]["tag_name"]), (self.origin, "v1.0.10"))

        def sleep(_):
            worker.main()
        with patch.object(app.time, "sleep", side_effect=sleep):
            self.assertEqual(app.root_release(origin=self.origin)["tag_name"], "v1.0.10")
        (self.state / "request").write_text("check local=8.8.8.8\n")
        (self.state / "release.json").unlink()
        worker.main()
        self.assertFalse((self.state / "release.json").exists())

    def test_worker_installs_and_rolls_back(self):
        (self.state / "request").write_text(f"v1.0.10 local={self.origin}\n")
        extras = [patch.object(worker, f, lambda: None) for f in ("fix_links", "prepare_nym", "prepare_monero_cli", "prepare_simplex", "prepare_tor", "prepare_nas")]
        for p in extras:
            self.enterContext(p)
        with patch("time.sleep"), patch("subprocess.run") as run:
            run.return_value = Mock(returncode=1, stdout="")
            with self.assertRaisesRegex(RuntimeError, "restaurado"):
                worker.main()
            self.assertEqual(self.version.read_text(), "v1.0.9")
            run.return_value = Mock(returncode=0, stdout="panel RUNNING\nasb RUNNING")
            worker.main()
        self.assertEqual(self.version.read_text(), "v1.0.10")
        self.assertEqual(json.loads((self.state / "status.json").read_text())["phase"], "done")
        self.github.assert_not_called()

    def test_worker_rejects_tampering(self):
        good = self.files[OU.ASSET]
        for data in (good[:-1] + b"x", good + b"x" * 200000):
            (self.out / OU.ASSET).write_bytes(data)
            with self.assertRaisesRegex(ValueError, "suma del servidor local"):
                worker.apply("v1.0.10", self.origin)
        self.publish()
        with patch.object(OU, "PUBLIC_KEY", base64.b64encode(b"\1" * 32).decode()), self.assertRaisesRegex(ValueError, "firma"):
            worker.apply("v1.0.10", self.origin)
        with self.assertRaisesRegex(ValueError, "ha cambiado"):
            worker.apply("v1.0.11", self.origin)
        self.assertEqual(self.version.read_text(), "v1.0.9")


class Script(unittest.TestCase):
    def test_worker_uses_the_packaged_module(self):
        self.assertEqual(worker.origins().TEXTS, OU.TEXTS)
        self.assertEqual(len(base64.b64decode(OU.PUBLIC_KEY)), 32)

    @unittest.skipUnless(shutil.which("git"), "sin git")
    def test_package_only_has_files_from_git(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (d / "deploy").mkdir()
        (d / "deploy/package.sh").write_text('cd "$(dirname "$0")/.."; mkdir dist; ls > dist/' + OU.ASSET + "; : > dist/" + OU.ASSET + ".sha256\n")
        for name in ("deploy/install.sh", "bueno", "suelto"):
            (d / name).write_text("x")
        servidor.subprocess.run(["git", "init", "-q", str(d)], check=True)
        servidor.subprocess.run(["git", "-C", str(d), "add", "deploy", "bueno"], check=True)
        with patch.object(servidor, "ROOT", d):
            files = servidor.build()
        self.assertEqual(files[OU.ASSET].decode().split(), ["bueno", "deploy", "dist"])
        self.assertFalse((d / "dist").exists())

    @unittest.skipUnless(shutil.which("git"), "sin git")
    def test_new_version_is_prepared_while_serving(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out = d / "out"
        out.mkdir()
        repo = d / "repo"
        (repo / "deploy").mkdir(parents=True)
        run = servidor.subprocess.run

        def git(*args):
            run(["git", "-C", str(repo), "-c", "user.name=x", "-c", "user.email=x@example.invalid", *args], check=True, capture_output=True)

        def version(v):
            (repo / "deploy/VERSION").write_text(v + "\n")

        def serve(v):
            (out / "latest.json").write_text(json.dumps({"version": v}))
        git("init", "-q", "-b", "main")
        version("v1.0.9")
        git("add", ".")
        git("commit", "-qm", "a")
        serve("v1.0.9")
        with patch.object(servidor, "ROOT", repo):
            self.assertIsNone(servidor.pending(out))
            version("v1.0.10")
            self.assertIsNone(servidor.pending(out))      # sin commit, no
            git("commit", "-qam", "b")
            (repo / "suelto").write_text("x")             # lo que no es de git no estorba
            self.assertEqual(servidor.pending(out)[0], "v1.0.10")
            git("checkout", "-qb", "otra")
            self.assertIsNone(servidor.pending(out))      # solo main
            git("checkout", "-q", "main")
            (repo / "deploy/VERSION").write_text("a medias")
            self.assertIsNone(servidor.pending(out))
            version("v1.0.10")

            calls, ok = [], False

            def prepare(cmd, **kw):
                if cmd[0] == "git":
                    return run(cmd, **kw)
                calls.append(cmd)
                if ok:
                    serve("v1.0.10")
                return Mock(returncode=0 if ok else 1, stderr="roto")

            def turns(n):
                return Mock(wait=Mock(side_effect=[False] * n + [True]))
            with patch.object(servidor.subprocess, "run", prepare), patch("builtins.print"):
                servidor.watch(out, d / "clave", turns(3))
                self.assertEqual((len(calls), servidor.served(out)), (1, "v1.0.9"))   # un fallo no se repite sin parar
                ok = True
                servidor.watch(out, d / "clave", turns(3))
            self.assertEqual((len(calls), servidor.served(out)), (2, "v1.0.10"))
            self.assertIn("--solo-preparar", calls[1])
            serve("v1.0.11")
            self.assertIsNone(servidor.pending(out))      # nunca hacia atrás

    @unittest.skipUnless(shutil.which("openssl"), "sin openssl")
    def test_key(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (d / "panel").mkdir()
        shutil.copy(ROOT / "panel/origen_updates.py", d / "panel")
        key = d / "c/clave.pem"
        with patch.object(servidor, "ROOT", d):
            pub = servidor.make_key(key)
            self.assertEqual(servidor.make_key(key), pub)   # no se pisa
        self.assertEqual(oct(key.stat().st_mode & 0o777), "0o600")
        self.assertIn(f'PUBLIC_KEY = "{pub}"', (d / "panel/origen_updates.py").read_text())
        with self.assertRaises(SystemExit) as cm:   # otra clave que la del panel: no se prepara nada
            servidor.main(["--clave", str(key), "--carpeta", str(d / "out"), "--solo-preparar"])
        self.assertIn("rechazarían", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
