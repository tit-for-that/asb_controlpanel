"""Copia en el NAS (panel/nas.py) y copias cifradas (panel/backup.py).

Ajustes y su validación, contraseñas (600, nunca hacia el navegador), retención (solo borra las copias de este panel),
programación (cada N horas / diaria, reintentos), cifrado de ida y vuelta (y que se note cualquier cambio), errores
de conexión (smbclient falso y SFTP contra puertos cerrados), avisos e idiomas. La prueba con servidores de verdad
(Samba y OpenSSH en contenedores) está en tests/nas_real.py (no corre sola: necesita Docker).
"""
import io
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import avisos  # noqa: E402
import avisos_textos as AT  # noqa: E402
import backup as BK  # noqa: E402
import i18n  # noqa: E402
import nas  # noqa: E402

PW = "contraseña-de-copias-1"
BASE = {"protocol": "smb", "host": "192.168.1.10", "user": "atomic", "share": "backups", "dir": "atomic/copias"}


def mod(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class Validate(unittest.TestCase):
    def test_defaults_and_normalisation(self):
        s = nas.validate(dict(BASE, port="", dir="\\atomic\\copias\\", keep="7", at="3:05"))
        self.assertEqual((s["port"], s["dir"], s["keep"], s["at"], s["mode"], s["auto"]), (None, "atomic/copias", 7, "03:05", "daily", False))
        self.assertEqual(nas.validate(dict(BASE, port=445))["port"], None)   # el de siempre no se guarda
        self.assertEqual(nas.validate(dict(BASE, port="4450"))["port"], 4450)
        self.assertEqual(nas.validate(dict(BASE, host="[fd00::5]"))["host"], "fd00::5")
        sf = nas.validate(dict(BASE, protocol="sftp", dir="/srv/dev-disk-by-uuid-1/backups/"))
        self.assertEqual((sf["share"], sf["dir"]), ("", "/srv/dev-disk-by-uuid-1/backups"))
        self.assertEqual(nas.target(sf), "sftp://atomic@192.168.1.10:22/srv/dev-disk-by-uuid-1/backups")
        self.assertEqual(nas.target(nas.validate(BASE)), "smb://192.168.1.10/backups/atomic/copias")

    def test_rejects(self):
        bad = [({"protocol": "nfs"}, "protocolo"), ({"host": "smb://192.168.1.10/backups"}, "host"), ({"host": ""}, "host"),
               ({"host": "nas local"}, "host"), ({"port": "70000"}, "puerto"), ({"port": "x"}, "puerto"), ({"user": ""}, "usuario"),
               ({"user": "a\nb"}, "usuario"), ({"share": ""}, "recurso"), ({"share": "a/b"}, "recurso"), ({"share": "a;b"}, "recurso"),
               ({"dir": "../fuera"}, "dir_invalido"), ({"dir": "a/../../b"}, "dir_invalido"), ({"dir": 'a"b'}, "dir_invalido"),
               ({"dir": "a;rm"}, "dir_invalido"), ({"keep": 0}, "guardar"), ({"keep": 400}, "guardar"), ({"every_hours": 0}, "horas"),
               ({"mode": "weekly"}, "modo"), ({"at": "25:00"}, "hora"), ({"at": "3pm"}, "hora"), ({"hostkey": "x"}, "huella_invalida")]
        for change, code in bad:
            with self.subTest(change=change), self.assertRaises(nas.NasError) as e:
                nas.validate(dict(BASE, **change))
            self.assertEqual(e.exception.code, code)

    def test_another_server_forgets_the_host_key(self):
        old = nas.validate(dict(BASE, protocol="sftp", hostkey="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA"))
        self.assertEqual(nas.validate({"keep": 3}, old)["hostkey"], old["hostkey"])
        self.assertIsNone(nas.validate({"host": "192.168.1.11"}, old)["hostkey"])
        self.assertIsNone(nas.validate({"port": 2222}, old)["hostkey"])
        self.assertIsNone(nas.validate({"hostkey": None}, old)["hostkey"])

    def test_passwords(self):
        self.assertEqual(nas.check_password("x" * 12), "x" * 12)
        for bad in ("", "corta", "x" * 11, "x" * 300, "con\nsalto-de-linea"):
            with self.assertRaises(nas.NasError):
                nas.check_password(bad)
        for bad in ("", "a\nb", "a\0b"):
            with self.assertRaises(nas.NasError):
                nas.check_nas_password(bad)


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.n = nas.Nas(self.dir, lambda p, pw: {}, threading.Lock(), tag="lxc-1")

    def test_save_keeps_secrets_private(self):
        with self.assertRaises(nas.NasError) as e:   # sin contraseñas no se guarda
            self.n.save(dict(BASE))
        self.assertEqual(e.exception.code, "pw_nas")
        with self.assertRaises(nas.NasError) as e:
            self.n.save(dict(BASE, password="nas-pw", backup_password=PW, backup_password2="otra-distinta-123"))
        self.assertEqual(e.exception.code, "pw_no_coinciden")
        changed = self.n.save(dict(BASE, password="nas-pw", backup_password=PW, backup_password2=PW))
        self.assertIn("password", changed)
        for f in (nas.SETTINGS_FILE, nas.SECRET_FILE):
            self.assertEqual(mod(self.dir / f), 0o600, f)
        self.assertNotIn("nas-pw", (self.dir / nas.SETTINGS_FILE).read_text())
        v = json.dumps(self.n.view())
        self.assertNotIn("nas-pw", v)
        self.assertNotIn(PW, v)
        view = self.n.view()
        self.assertTrue(view["has_password"] and view["has_backup_password"] and view["configured"])
        # vacías: no cambian
        self.n.save(dict(BASE, keep=5, password="", backup_password=""))
        self.assertEqual(self.n.secrets(), {"password": "nas-pw", "backup_password": PW})
        self.assertEqual(self.n.settings()["keep"], 5)

    def test_forget(self):
        self.n.save(dict(BASE, password="nas-pw", backup_password=PW))
        self.n.forget()
        self.assertFalse((self.dir / nas.SECRET_FILE).exists())
        self.assertFalse(self.n.view()["configured"])

    def test_settings_travel_in_backups(self):
        self.assertIn(nas.SETTINGS_FILE, BK.PANEL_FILES)
        self.assertIn(nas.SECRET_FILE, BK.PANEL_FILES)
        self.assertNotIn(nas.STATE_FILE, BK.PANEL_FILES)


class Retention(unittest.TestCase):
    def test_only_own_backups_are_deleted(self):
        own = [f"atomicmarket-backup-lxc-1-202612{d:02d}-033000.tar.bz2.enc" for d in range(1, 21)]
        others = ["atomicmarket-backup-otro-20261201-033000.tar.bz2.enc",      # otro equipo
                  "atomicmarket-backup-lxc-10-20261201-033000.tar.bz2.enc",    # otro equipo con prefijo parecido
                  "atomicmarket-backup-lxc-1-20261201-033000.tar.bz2",         # descargado a mano (sin cifrar)
                  "atomicmarket-backup-lxc-1-20261201-033000.tar.bz2.enc.bak", "notas.txt", "fotos.zip",
                  ".atomicmarket-backup-otro-20261201-033000.tar.bz2.enc.part"]
        part = ".atomicmarket-backup-lxc-1-20261130-033000.tar.bz2.enc.part"
        gone = nas.retention(own + others + [part], "lxc-1", 14)
        self.assertEqual(sorted(gone), sorted(own[:6] + [part]))
        self.assertEqual(nas.retention(own, "lxc-1", 30), [])
        self.assertEqual(nas.retention(own, "lxc-1", 1), own[:-1][::-1] if False else sorted(own[:-1], reverse=True))

    def test_name_patterns(self):
        self.assertEqual(nas.host_tag("mi_host.local"), "mihostlocal")
        self.assertEqual(nas.host_tag("___"), "asb")
        for good in ("atomicmarket-backup-lxc-1-20261201-033000.tar.bz2.enc", "atomicmarket-backup-x-20261201-033000.tar.bz2"):
            self.assertTrue(nas.NAME_RE.match(good))
        for bad in ("../atomicmarket-backup-x-20261201-033000.tar.bz2.enc", "atomicmarket-backup-x/y-20261201-033000.tar.bz2.enc",
                    "atomicmarket-backup-x-20261201-033000.tar.bz2.enc\n", "otro.enc"):
            self.assertFalse(nas.NAME_RE.match(bad), bad)


class Schedule(unittest.TestCase):
    S = dict(nas.DEFAULTS, host="nas", auto=True)

    def test_off(self):
        self.assertIsNone(nas.next_run(dict(self.S, auto=False), {}, 1000))
        self.assertIsNone(nas.next_run(dict(self.S, host=""), {}, 1000))

    def test_interval(self):
        s = dict(self.S, mode="interval", every_hours=6)
        self.assertEqual(nas.next_run(s, {"enabled_at": 1000}, 1000), 1000 + nas.FIRST_DELAY)
        self.assertEqual(nas.next_run(s, {"enabled_at": 1000, "last_attempt": 5000}, 6000), 5000 + 6 * 3600)
        # tras un fallo: a la hora, hasta 3 veces; luego lo normal
        self.assertEqual(nas.next_run(s, {"last_attempt": 5000, "fail_streak": 1}, 6000), 5000 + 3600)
        self.assertEqual(nas.next_run(s, {"last_attempt": 5000, "fail_streak": 3}, 6000), 5000 + 3600)
        self.assertEqual(nas.next_run(s, {"last_attempt": 5000, "fail_streak": 4}, 6000), 5000 + 6 * 3600)
        self.assertEqual(nas.next_run(dict(s, every_hours=1), {"last_attempt": 5000, "fail_streak": 1}, 6000), 5000 + 3600)

    def test_daily(self):
        s = dict(self.S, mode="daily", at="03:30")
        day = time.mktime((2026, 12, 20, 10, 0, 0, 0, 0, -1))
        want = time.mktime((2026, 12, 21, 3, 30, 0, 0, 0, -1))
        self.assertEqual(nas.next_run(s, {"enabled_at": day}, day), want)
        early = time.mktime((2026, 12, 20, 1, 0, 0, 0, 0, -1))
        self.assertEqual(nas.next_run(s, {"enabled_at": early}, early), time.mktime((2026, 12, 20, 3, 30, 0, 0, 0, -1)))
        last = time.mktime((2026, 12, 20, 3, 30, 4, 0, 0, -1))
        self.assertEqual(nas.next_run(s, {"last_attempt": last}, day), want)
        self.assertEqual(nas.next_run(s, {"last_attempt": last, "fail_streak": 2}, day), last + 3600)
        for d in range(1, 370, 7):   # todo el año (cambios de hora incluidos): siempre a las 03:30, al día siguiente
            t = time.mktime((2026, 1, d, 3, 31, 0, 0, 0, -1))
            n = time.localtime(nas.next_run(s, {"last_attempt": t}, t))
            self.assertEqual((n.tm_hour, n.tm_min), (3, 30))
            self.assertLess(nas.next_run(s, {"last_attempt": t}, t) - t, 25 * 3600)


class Encryption(unittest.TestCase):
    def test_round_trip_sizes(self):
        for n in (0, 1, (1 << 20) - 1, 1 << 20, (1 << 20) + 1, 3 * (1 << 20)):
            data = os.urandom(n)
            raw = io.BytesIO()
            e = BK.Encryptor(raw, PW, scrypt=(14, 8, 1))
            for i in range(0, n, 70000):
                e.write(data[i:i + 70000])
            e.finish()
            out = io.BytesIO()
            BK.decrypt_stream(io.BytesIO(raw.getvalue()), out, PW)
            self.assertEqual(out.getvalue(), data, n)

    def test_wrong_password_and_tampering(self):
        raw = io.BytesIO()
        e = BK.Encryptor(raw, PW, scrypt=(14, 8, 1))
        e.write(os.urandom(2 * (1 << 20) + 5))
        e.finish()
        enc = raw.getvalue()
        with self.assertRaisesRegex(BK.BackupError, "contraseña"):
            BK.decrypt_stream(io.BytesIO(enc), io.BytesIO(), "otra-contraseña-x")
        flipped = bytearray(enc)
        flipped[100] ^= 1
        chunk = (1 << 20) + 16
        cases = {"bit cambiado": bytes(flipped), "cortado": enc[:-1], "sin el último bloque": enc[:BK.ENC_HEADER.size + 2 * chunk],
                 "bloques cambiados de orden": enc[:BK.ENC_HEADER.size] + enc[BK.ENC_HEADER.size + chunk:BK.ENC_HEADER.size + 2 * chunk]
                 + enc[BK.ENC_HEADER.size:BK.ENC_HEADER.size + chunk] + enc[BK.ENC_HEADER.size + 2 * chunk:],
                 "cabecera tocada": enc[:40] + bytes([enc[40] ^ 1]) + enc[41:]}
        for what, data in cases.items():
            with self.subTest(what), self.assertRaises(BK.BackupError):
                BK.decrypt_stream(io.BytesIO(data), io.BytesIO(), PW)
        with self.assertRaises(BK.BackupError):
            BK.decrypt_stream(io.BytesIO(b"BZh91AY&SY..."), io.BytesIO(), PW)

    def test_kdf_limits(self):
        with self.assertRaises(BK.BackupError):   # una cabecera con scrypt enorme no se intenta
            BK._kdf(PW, b"s" * 16, 30, 8, 1)

    def _tree(self, root):
        home, data, panel = root / "asb", root / "asb" / "data", root / "panel"
        for d in (data, panel):
            d.mkdir(parents=True)
        (home / "config.toml").write_text("[data]\ndir = \"x\"\n")
        (data / "seed.pem").write_bytes(b"SEMILLA-SECRETA" * 100)
        (panel / "nas.json").write_text("{}")
        return dict(asb_home=home, data_dir=data, auth_file=None, panel_dir=panel, wallets_dir=None, simplex_dir=None)

    def test_backup_create_and_stage(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        kw = self._tree(root)
        out = root / "copia.tar.bz2.enc"
        man = BK.create(out, {"btc_network": "Mainnet"}, password=PW, **kw)
        self.assertTrue(man.get("cifrado"))
        self.assertEqual(mod(out), 0o600)
        self.assertTrue(BK.is_encrypted(out))
        self.assertNotIn(b"SEMILLA-SECRETA", out.read_bytes())
        self.assertNotIn(b"seed.pem", out.read_bytes())
        with self.assertRaisesRegex(BK.BackupError, "contraseña"):
            BK.stage(out, root)
        with self.assertRaisesRegex(BK.BackupError, "contraseña"):
            BK.stage(out, root, "otra-contraseña-mala")
        self.assertEqual([p.name for p in root.iterdir() if p.name.startswith(".restaurar-")], [])   # no deja nada
        work, man2, r = BK.stage(out, root, PW)
        try:
            self.assertEqual((r / "asb" / "data" / "seed.pem").read_bytes(), b"SEMILLA-SECRETA" * 100)
            self.assertIn("panel/nas.json", man2["files"])
            self.assertFalse((work / "descifrado.tar.bz2").exists())   # lo descifrado no se queda
            self.assertIn("venía cifrada", (r / "README.md").read_text())
        finally:
            import shutil
            shutil.rmtree(work)
        plain = root / "plano.tar.bz2"   # los de siempre siguen igual (y no piden contraseña)
        BK.create(plain, {}, **kw)
        self.assertFalse(BK.is_encrypted(plain))
        work, _m, _r = BK.stage(plain, root)
        import shutil
        shutil.rmtree(work)

    def test_cli_decrypt(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out = root / "c.enc"
        BK.create(out, {}, password=PW, **self._tree(root))
        script = str(ROOT / "panel" / "backup.py")
        self.assertEqual(subprocess.run([sys.executable, "-I", script, "cifrado", str(out)]).returncode, 0)
        env = dict(os.environ, ATOMIC_BACKUP_PASSWORD=PW)
        r = subprocess.run([sys.executable, "-I", script, "descifrar", str(out), str(root / "d.tar.bz2")], env=env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(subprocess.run([sys.executable, "-I", script, "cifrado", str(root / "d.tar.bz2")]).returncode, 1)
        self.assertEqual(subprocess.run([sys.executable, "-I", script, "ver", str(root / "d.tar.bz2")],
                                        capture_output=True).returncode, 0)
        r = subprocess.run([sys.executable, "-I", script, "descifrar", str(out), str(root / "e.tar.bz2")],
                           env=dict(env, ATOMIC_BACKUP_PASSWORD="mala-mala-mala"), capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertFalse((root / "e.tar.bz2").exists())

    def test_restore_script_handles_encrypted_copies(self):
        sh = (ROOT / "scripts" / "restaurar-backup.sh").read_text()
        self.assertIn('backup.py" cifrado', sh)
        self.assertIn('backup.py" descifrar', sh)


FAKE_SMB = r"""#!/bin/bash
# smbclient falso: guarda los argumentos, el entorno y lo que llega por PASSWD_FD; contesta lo que haya en «out»
FAKE_DIR=$(dirname "$0")
printf '%s\n' "$@" > "$FAKE_DIR/args"
env > "$FAKE_DIR/env"
eval "cat <&$PASSWD_FD" > "$FAKE_DIR/pw"
cat "$FAKE_DIR/out"
exit "$(cat "$FAKE_DIR/rc")"
"""


class SmbClient(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        exe = self.dir / "smbclient"
        exe.write_text(FAKE_SMB)
        exe.chmod(0o755)
        self.exe = str(exe)
        self.s = nas.validate(dict(BASE, password=None))

    def answer(self, out, rc=0):
        (self.dir / "out").write_text(out)
        (self.dir / "rc").write_text(str(rc))

    def test_password_only_through_the_pipe(self):
        self.answer("  a  A  1  Sun Dec 20 12:00:00 2026\n\n\t\t100 blocks of size 1024. 50 blocks available\n")
        secret = "clave del NAS ñ;\"'$"
        with nas.SmbRemote(self.s, secret, exe=self.exe) as r:
            files, free = r.list()
        self.assertEqual((files, free), ([{"name": "a", "size": 1}], 50 * 1024))
        self.assertEqual((self.dir / "pw").read_text(), secret + "\n")
        for f in ("args", "env"):
            self.assertNotIn("clave del NAS", (self.dir / f).read_text(), f)
        self.assertNotIn("FAKE", (self.dir / "env").read_text())   # entorno mínimo: nada del panel
        args = (self.dir / "args").read_text().splitlines()
        self.assertEqual(args[:3], ["//192.168.1.10/backups", "-U", "atomic"])
        self.assertIn("atomic\\copias", args)   # -D con el directorio

    def test_errors(self):
        cases = [("session setup failed: NT_STATUS_LOGON_FAILURE", "auth"),
                 ("tree connect failed: NT_STATUS_BAD_NETWORK_NAME", "recurso_no"),
                 ("NT_STATUS_ACCESS_DENIED opening remote file \\x", "permiso"),
                 ("do_connect: Connection to 10.0.0.9 failed (Error NT_STATUS_IO_TIMEOUT)", "no_responde"),
                 ("do_connect: Connection to 10.0.0.9 failed (Error NT_STATUS_CONNECTION_REFUSED)", "rechazada"),
                 ("do_connect: Connection to nas.invalid failed (Error NT_STATUS_UNSUCCESSFUL)", "no_host"),
                 ("NT_STATUS_DISK_FULL writing", "lleno"),
                 ("NT_STATUS_SOMETHING_NEW", "otro")]
        for out, code in cases:
            self.answer(out + "\n", 1)
            with self.subTest(code), self.assertRaises(nas.NasError) as e, nas.SmbRemote(self.s, "pw", exe=self.exe) as r:
                r.list()
            self.assertEqual(e.exception.code, code)
            self.assertTrue(str(e.exception))
        self.answer("mkdir: NT_STATUS_OBJECT_NAME_COLLISION\n", 0)   # código 0 pero con error: también cuenta
        with self.assertRaises(nas.NasError), nas.SmbRemote(self.s, "pw", exe=self.exe) as r:
            r.list()

    def test_missing_client(self):
        with patch.object(nas, "smbclient_path", return_value=None), self.assertRaises(nas.NasError) as e:
            nas.SmbRemote(self.s, "pw")
        self.assertEqual(e.exception.code, "falta_smbclient")


@unittest.skipUnless(nas.paramiko_ok(), "sin paramiko")
class SftpErrors(unittest.TestCase):
    def test_refused_and_unknown_host(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        s = nas.validate(dict(BASE, protocol="sftp", host="127.0.0.1", port=port))
        with self.assertRaises(nas.NasError) as e:
            nas.SftpRemote(s, "pw")
        self.assertEqual(e.exception.code, "rechazada")
        with self.assertRaises(nas.NasError) as e:
            nas.SftpRemote(dict(s, host="nas.invalid"), "pw")
        self.assertEqual(e.exception.code, "no_host")


class FakeRemote:
    """Un NAS en memoria con la misma interfaz que SmbRemote/SftpRemote."""

    def __init__(self, files, fail=None):
        self.files, self.fail, self.deleted = files, fail, []

    def __enter__(self):
        if self.fail:
            raise self.fail
        return self

    def __exit__(self, *a):
        pass

    def hostkey(self):
        return None

    def ensure_dir(self):
        return False

    def list(self):
        return [{"name": k, "size": v} for k, v in self.files.items()], 10 ** 12

    def put(self, local, name, timeout, *a):
        self.files[name] = Path(local).stat().st_size

    def rename(self, a, b):
        self.files[b] = self.files.pop(a)

    def delete(self, name):
        self.deleted.append(name)
        del self.files[name]

    def get(self, name, local, timeout, *a):
        Path(local).write_bytes(b"x" * self.files[name])


class Runs(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.notes = []
        self.lock = threading.Lock()
        self.now = [time.mktime((2026, 12, 20, 3, 30, 0, 0, 0, -1))]

        def create(path, pw):
            self.assertEqual(pw, PW)
            Path(path).write_bytes(b"cifrado" * 10)
            return {"files": {"a": 1}}

        self.n = nas.Nas(self.dir, create, self.lock, notify=self.notes.append, tag="lxc-1", clock=lambda: self.now[0])
        self.n.save(dict(BASE, password="nas-pw", backup_password=PW, keep=2, auto=True, mode="interval", every_hours=6))
        old = {f"atomicmarket-backup-lxc-1-202612{d:02d}-033000.tar.bz2.enc": 70 for d in (10, 11, 12)}
        self.remote = FakeRemote(dict(old, **{"notas.txt": 5, "atomicmarket-backup-otro-20261201-033000.tar.bz2.enc": 9}))

    def test_success_keeps_n_and_nothing_else(self):
        with patch.object(nas, "connect", return_value=self.remote):
            self.n.run(auto=False)
        st = self.n.state()
        self.assertTrue(st["last"]["ok"])
        self.assertEqual(st["last"]["deleted"], 2)
        self.assertEqual(sorted(self.remote.files), ["atomicmarket-backup-lxc-1-20261212-033000.tar.bz2.enc",
                                                     "atomicmarket-backup-lxc-1-20261220-033000.tar.bz2.enc",
                                                     "atomicmarket-backup-otro-20261201-033000.tar.bz2.enc", "notas.txt"])
        self.assertFalse(any(n.endswith(".part") for n in self.remote.files))
        self.assertEqual(list((self.dir / "backups" / ".tmp-nas").iterdir()), [])   # nada cifrado ni sin cifrar se queda aquí
        self.assertEqual(self.notes, [])
        self.assertEqual([f["name"] for f in st["remote"]["files"]][0], "atomicmarket-backup-lxc-1-20261220-033000.tar.bz2.enc")
        self.assertIsNone(st.get("last_attempt"))   # a mano no mueve la programación

    def test_auto_failure_alerts_once_a_day(self):
        err = nas.NasError("no_responde")
        with patch.object(nas, "connect", return_value=FakeRemote({}, fail=err)):
            for i in range(3):
                with self.assertRaises(nas.NasError):
                    self.n.run(auto=True)
                self.now[0] += 3600
        self.assertEqual([e.code for e in self.notes], ["no_responde"])
        st = self.n.state()
        self.assertEqual((st["fail_streak"], st["last"]["code"]), (3, "no_responde"))
        self.assertEqual(st["last_attempt"], int(self.now[0] - 3600))
        self.now[0] += nas.ALERT_EVERY
        with patch.object(nas, "connect", return_value=FakeRemote({}, fail=err)), self.assertRaises(nas.NasError):
            self.n.run(auto=True)
        self.assertEqual(len(self.notes), 2)
        with patch.object(nas, "connect", return_value=self.remote):
            self.n.run(auto=True)
        st = self.n.state()
        self.assertEqual((st["fail_streak"], st["alerted_at"], st["last"]["ok"]), (0, None, True))
        self.assertEqual(st["last_ok"]["name"], st["last"]["name"])

    def test_manual_failure_does_not_alert(self):
        with patch.object(nas, "connect", return_value=FakeRemote({}, fail=nas.NasError("auth"))), self.assertRaises(nas.NasError):
            self.n.run(auto=False)
        self.assertEqual(self.notes, [])
        self.assertIn("usuario o la contraseña", self.n.state()["last"]["error"])

    def test_busy_lock(self):
        """Con otra copia, una descarga o una restauración: «Copia ahora» lo dice; la automática no cuenta fallo ni avisa."""
        class Busy:
            def acquire(self, timeout=None):
                return False
        with patch.object(nas, "connect", return_value=self.remote), patch.object(self.n, "lock", Busy()):
            with self.assertRaises(nas.NasError) as e:
                self.n.run(auto=True)
            self.assertEqual(e.exception.code, "ocupado")
            self.assertIsNone(self.n.state().get("last"))
            self.assertIsNone(self.n.state().get("last_attempt"))
            with self.assertRaises(nas.NasError):
                self.n.run(auto=False)
        self.assertEqual(self.n.state()["last"]["code"], "ocupado")
        self.assertEqual(self.notes, [])
        self.assertFalse(self.lock.locked())

    def test_due_and_background_start(self):
        st = self.n.state()
        self.assertEqual(nas.next_run(self.n.settings(), st, self.now[0]), st["enabled_at"] + nas.FIRST_DELAY)
        self.assertFalse(self.n.due())
        self.now[0] += nas.FIRST_DELAY
        self.assertTrue(self.n.due())
        with patch.object(nas, "connect", return_value=self.remote):
            self.n.start(auto=False)
            with self.assertRaises(nas.NasError):
                self.n.start(auto=False)   # ya en marcha
            self.n._thread.join(10)
        self.assertIsNone(self.n.progress)
        self.assertTrue(self.n.state()["last"]["ok"])

    def test_fetch_only_backup_names(self):
        for bad in ("../../etc/passwd", "notas.txt", "atomicmarket-backup-x-1.tar.bz2.enc"):
            with self.assertRaises(nas.NasError):
                self.n.fetch(bad, self.dir / "x")
        name = "atomicmarket-backup-lxc-1-20261212-033000.tar.bz2.enc"
        with patch.object(nas, "connect", return_value=self.remote):
            self.n.fetch(name, self.dir / "bajada")
        self.assertEqual((self.dir / "bajada").stat().st_size, 70)

    def test_restore_progress_for_the_page(self):
        """Mientras se baja una copia para restaurarla, /api/nas enseña la fase y los bytes (smbclient no da progreso: se
        mira el archivo local); el total sale de la última lista del NAS."""
        name = "atomicmarket-backup-lxc-1-20261212-033000.tar.bz2.enc"
        self.assertIsNone(self.n.view()["restore"])
        self.n._set_state(remote={"t": 1, "free": 1, "files": [{"name": name, "size": 70}]})
        seen = []
        remote = self.remote

        class Watch(FakeRemote):
            def get(inner, nm, local, timeout, *a):
                Path(local).write_bytes(b"x" * 30)
                seen.append(self.n.view()["restore"])
                remote.get(nm, local, timeout)

        w = Watch(remote.files)
        with patch.object(nas, "connect", return_value=w):
            self.n.fetch(name, self.dir / "bajada")
        self.assertEqual(seen[0]["phase"], "download")
        self.assertEqual((seen[0]["done"], seen[0]["total"], seen[0]["name"]), (30, 70, name))
        self.assertNotIn("dest", seen[0])   # la ruta local no va a la página
        v = self.n.view()["restore"]
        self.assertEqual((v["phase"], v["done"]), ("check", 70))


class Texts(unittest.TestCase):
    def test_every_page_key_exists_in_both_languages(self):
        html = (ROOT / "panel" / "panel.html").read_text()
        keys = set(re.findall(r'"(panelcfg\.(?:nas|rs)\.[a-z0-9_.]+)"', html))
        self.assertGreater(len(keys), 60)
        for lang in ("es", "en"):
            flat = i18n.flatten(json.loads((ROOT / "panel" / "i18n" / f"{lang}.json").read_text()))
            missing = sorted(k for k in keys if k not in flat)
            self.assertEqual(missing, [], lang)

    def test_every_error_code_has_a_text(self):
        src = (ROOT / "panel" / "nas.py").read_text()
        codes = set(re.findall(r'NasError\("([a-z_]+)"', src)) | {c for _n, c in nas._SMB_ERR}
        for lang in ("es", "en"):
            err = json.loads((ROOT / "panel" / "i18n" / f"{lang}.json").read_text())["panelcfg"]["nas"]["err"]
            self.assertEqual(sorted(codes - set(err)), [], lang)
        e = nas.NasError("auth", "NT_STATUS_LOGON_FAILURE")
        self.assertIn("NAS does not accept", e.text("en"))
        self.assertIn("NT_STATUS_LOGON_FAILURE", e.text("en"))
        self.assertIn("«/x»", nas.NasError("dir_no", "/x").text("es"))

    def test_alert_type_and_texts(self):
        self.assertTrue(avisos.EVENTS["nas_fail"][1])   # activado por defecto
        self.assertEqual(AT.TEMPLATES["nas_fallo"]["event"], "nas_fail")
        for lang, word in (("es", "ha fallado"), ("en", "failed")):
            ev = i18n.catalog().t("avisos.ev.nas_fail", {}, lang=lang, default="")
            self.assertTrue(ev, lang)
            self.assertIn(word, AT.default_text("nas_fallo", lang))
            self.assertIn("{error}", AT.default_text("nas_fallo", lang))


if __name__ == "__main__":
    unittest.main()


class Updater(unittest.TestCase):
    """deploy/update.py nas: instala smbclient y python3-paramiko con apt (como tor), y lo deja en nas.json."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("update_nas", ROOT / "deploy" / "update.py")
        self.u = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.u)
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(self.u, "STATE", self.state))

    def test_installs_with_apt_and_reports(self):
        calls, have = [], {"bin": False}
        fake_bin = self.state / "smbclient"

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[:2] == ["apt-get", "install"]:
                fake_bin.write_text("")
                have["bin"] = True
            ok = cmd[0] != "python3" or have["bin"]
            return subprocess.CompletedProcess(cmd, 0 if ok else 1, "", "")

        with patch.object(self.u, "SMBCLIENT_BIN", fake_bin), patch.object(self.u.os, "geteuid", return_value=0):
            self.assertTrue(self.u.prepare_nas(run))
        self.assertIn(["apt-get", "install", "-y", "--no-install-recommends", "smbclient", "python3-paramiko"], calls)
        self.assertEqual(json.loads((self.state / "nas.json").read_text())["phase"], "done")
        self.assertEqual(mod(self.state / "nas.json"), 0o644)   # el panel (otro usuario) lo lee

    def test_needs_root_and_is_in_the_extras(self):
        with patch.object(self.u, "SMBCLIENT_BIN", self.state / "no"), patch.object(self.u.os, "geteuid", return_value=1000):
            self.assertFalse(self.u.prepare_nas(lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "")))
        self.assertEqual(json.loads((self.state / "nas.json").read_text())["phase"], "error")
        src = (ROOT / "deploy" / "update.py").read_text()
        self.assertIn("prepare_nas))", src)
        self.assertIn("deploy/update.py nas", (ROOT / "deploy" / "install.sh").read_text())
        self.assertRegex((ROOT / "deploy" / "Dockerfile").read_text(), r"apt-get install [^\n]*smbclient python3-paramiko")
