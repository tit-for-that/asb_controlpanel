"""Certificado HTTPS: generar-certs.sh, tls_cert.py y la acción tls_renew de Configuración → Panel."""
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import panel as app  # noqa: E402
import tls_cert as TC  # noqa: E402

HAVE_OPENSSL = shutil.which("openssl") is not None


class Normalize(unittest.TestCase):
    def test_ips_and_names(self):
        self.assertEqual(TC.normalize(["192.168.1.50", "ASB.Casa.", "192.168.1.50", "localhost", ""]),
                         (["192.168.1.50"], ["asb.casa"]))
        self.assertEqual(TC.normalize("10.0.0.5, asb.casa;127.0.0.1"), (["10.0.0.5", "127.0.0.1"], ["asb.casa"]))

    def test_rejects(self):
        for bad in (["8.8.8.8"], ["192.168.1.300"], ["-x"], ["*.casa"], ["asb"], ["a b.casa"], ["asb_casa.lan"], [],
                    ["--nueva-autoridad"], "x" * 300):
            with self.assertRaises(TC.CertError, msg=bad):
                TC.normalize(bad)
        with self.assertRaises(TC.CertError):
            TC.normalize([f"192.168.1.{i}" for i in range(1, 20)])

    def test_ca_allows(self):
        ca = {"nets": ["192.168.0.0/16", "127.0.0.0/8"], "dns": ["localhost", "asb.casa"]}
        self.assertEqual(TC.ca_allows(ca, ["192.168.9.9", "127.0.0.1"], ["asb.casa", "panel.asb.casa"]), [])
        self.assertEqual(TC.ca_allows(ca, ["10.0.0.5"], ["otro.casa", "xasb.casa"]), ["10.0.0.5", "otro.casa", "xasb.casa"])


@unittest.skipUnless(HAVE_OPENSSL, "sin openssl")
class Script(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copy(ROOT / "panel" / "tls" / "generar-certs.sh", self.dir)

    def run_script(self, *args):
        return subprocess.run(["bash", str(self.dir / "generar-certs.sh"), *args], capture_output=True, text=True, timeout=60)

    def info(self):
        TC._cache.update(key=None, info=None)
        with patch.object(TC, "machine_ips", return_value=["192.168.1.60"]):
            return TC.info(self.dir, 8443)

    def test_renew_keeps_authority_and_new_one_allows_names(self):
        self.assertEqual(self.run_script("192.168.1.50").returncode, 0)
        i = self.info()
        fp = i["ca"]["fingerprint"]
        self.assertEqual(i["cert"]["ips"], ["192.168.1.50", "127.0.0.1"])
        self.assertIn("192.168.0.0/16", i["ca"]["nets"])
        self.assertEqual(i["uncovered"], ["192.168.1.60"])
        self.assertGreater(i["days_left"], 800)

        # Otra IP de la misma red: misma autoridad
        ips, names, out = TC.renew(self.dir, ["192.168.1.60", "192.168.1.50"])
        i = self.info()
        self.assertEqual(i["ca"]["fingerprint"], fp)
        self.assertEqual(i["cert"]["ips"], ["192.168.1.60", "192.168.1.50", "127.0.0.1"])
        self.assertEqual(i["uncovered"], [])
        self.assertTrue((self.dir / "server.crt.old").exists())

        # Un nombre o una red que la autoridad no permite: hace falta una nueva
        with self.assertRaisesRegex(TC.CertError, "Crear una autoridad nueva"):
            TC.renew(self.dir, ["192.168.1.60", "asb.casa"])
        self.assertEqual(self.run_script("10.0.0.5").returncode, 3)
        self.assertEqual(self.run_script("192.168.1.60", "asb.casa").returncode, 3)
        self.assertEqual(self.run_script("8.8.8.8").returncode, 2)
        self.assertEqual(self.run_script("--otra").returncode, 2)
        self.assertEqual(self.info()["ca"]["fingerprint"], fp)

        TC.renew(self.dir, ["192.168.1.60", "asb.casa"], new_ca=True)
        i = self.info()
        self.assertNotEqual(i["ca"]["fingerprint"], fp)
        self.assertIn("asb.casa", i["ca"]["dns"])
        self.assertEqual(i["cert"]["dns"], ["localhost", "asb.casa"])
        self.assertTrue((self.dir / "ca.crt.old").exists())
        # La autoridad nueva admite subdominios del nombre
        TC.renew(self.dir, ["192.168.1.60", "panel.asb.casa"])
        self.assertEqual(oct((self.dir / "server.key").stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct((self.dir / "ca.key").stat().st_mode & 0o777), "0o600")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.dir / "server.crt", self.dir / "server.key")


@unittest.skipUnless(HAVE_OPENSSL, "sin openssl")
class RenewAction(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copy(ROOT / "panel" / "tls" / "generar-certs.sh", self.dir)
        subprocess.run(["bash", str(self.dir / "generar-certs.sh"), "192.168.1.50"], capture_output=True, check=True, timeout=60)
        TC._cache.update(key=None, info=None)
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(self.dir / "server.crt", self.dir / "server.key")
        self.enterContext(patch.object(app, "TLS_DIR", self.dir))
        self.enterContext(patch.object(app, "TLS_CTX", self.ctx))
        self.enterContext(patch.object(TC, "machine_ips", return_value=["192.168.1.60"]))
        self.log = self.enterContext(patch.object(app, "_log_change"))
        self.notify = self.enterContext(patch.object(app, "_notify"))
        self.enterContext(patch.object(app, "ajustes_data", side_effect=lambda: {"tls": app.tls_data()}))

    def test_renew_reloads_logs_and_notifies(self):
        with patch.object(self.ctx, "load_cert_chain", wraps=self.ctx.load_cert_chain) as reload:
            j = app.ajustes_action({"action": "tls_renew", "names": ["192.168.1.60"], "new_ca": False})
        reload.assert_called_once()
        self.assertTrue(j["ok"])
        self.assertFalse(j["new_ca"])
        self.assertEqual(j["urls"], ["https://192.168.1.60:8443/"])
        self.assertEqual(j["tls"]["uncovered"], [])
        self.assertEqual(self.log.call_args[0][0]["para"], ["192.168.1.60"])
        self.assertIn("renovado", self.notify.call_args[0][0])
        self.assertNotIn("NUEVA", self.notify.call_args[0][0])

    def test_name_needs_new_authority(self):
        with self.assertRaisesRegex(app.EditError, "autoridad"):
            app.ajustes_action({"action": "tls_renew", "names": ["asb.casa"]})
        j = app.ajustes_action({"action": "tls_renew", "names": ["192.168.1.60", "asb.casa"], "new_ca": True})
        self.assertTrue(j["new_ca"])
        self.assertIn("NUEVA", self.notify.call_args[0][0])

    def test_invalid_input(self):
        for names in (None, "8.8.8.8", ["192.168.1.60", "; rm -rf /"], {"a": 1}):
            with self.assertRaises(app.EditError, msg=names):
                app.ajustes_action({"action": "tls_renew", "names": names})

    def test_reload_failure_restores_previous(self):
        before = (self.dir / "server.crt").read_bytes()
        real = self.ctx.load_cert_chain
        calls = []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise ssl.SSLError("roto")
            return real(*a, **k)
        with patch.object(self.ctx, "load_cert_chain", side_effect=flaky):
            with self.assertRaisesRegex(app.EditError, "se mantiene el anterior"):
                app.ajustes_action({"action": "tls_renew", "names": ["192.168.1.60"]})
        self.assertEqual((self.dir / "server.crt").read_bytes(), before)
        self.assertEqual(len(calls), 2)

    def test_needs_asb_password(self):
        with patch.object(app.PS, "get", return_value={"asb_password": False}):
            self.assertTrue(app.needs_asb_password("/api/ajustes", {"action": "tls_renew"}))


if __name__ == "__main__":
    unittest.main()
