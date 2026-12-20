"""Prueba de la copia en el NAS contra servidores de verdad, en contenedores Docker temporales (no corre con unittest:
python3 tests/nas_real.py). Levanta un Samba (recurso «backups» de escritura y «solo» de solo lectura) y un OpenSSH
(SFTP) en la red bridge de Docker, y un cliente Debian 13 con smbclient y python3-paramiko (lo mismo que instala el
actualizador y lleva la imagen) como usuario sin privilegios. Para cada protocolo: errores de conexión (contraseña,
recurso, puerto cerrado, host que no responde, nombre que no existe, sin permiso), «Probar conexión», tres copias con
«guardar 2» (borra solo la suya más antigua: ni otros archivos ni copias de otro equipo), bajarla y restaurarla con la
contraseña de las copias (y con una mala). Al terminar borra contenedores e imágenes. No toca la red del equipo."""
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PW = "clave-de-prueba-123"
IMAGES = {
    "amtest-samba": f"""FROM debian:trixie-slim
RUN apt-get update -qq && apt-get install -y --no-install-recommends samba >/dev/null && rm -rf /var/lib/apt/lists/*
RUN useradd -M -s /usr/sbin/nologin omv && (echo '{PW}'; echo '{PW}') | smbpasswd -s -a omv \\
 && mkdir -p /srv/backups/atomic /srv/solo && chown -R omv /srv/backups \\
 && echo x > /srv/backups/atomic/no-tocar.txt && echo x > /srv/backups/atomic/atomicmarket-backup-otro-20200101-000000.tar.bz2.enc \\
 && echo x > /srv/backups/atomic/atomicmarket-backup-prueba-20200101-000000.tar.bz2 && chown -R omv /srv/backups
RUN printf '[global]\\n  server role = standalone server\\n  map to guest = never\\n  server min protocol = SMB2\\n[backups]\\n  path = /srv/backups\\n  valid users = omv\\n  read only = no\\n[solo]\\n  path = /srv/solo\\n  valid users = omv\\n  read only = yes\\n' > /etc/samba/smb.conf
CMD ["smbd","--foreground","--no-process-group","--debug-stdout"]
""",
    "amtest-sftp": f"""FROM debian:trixie-slim
RUN apt-get update -qq && apt-get install -y --no-install-recommends openssh-server >/dev/null && rm -rf /var/lib/apt/lists/*
RUN useradd -m -s /bin/bash omv && echo 'omv:{PW}' | chpasswd && mkdir -p /run/sshd /home/omv/backups/atomic /home/omv/solo \\
 && echo x > /home/omv/backups/atomic/no-tocar.txt && echo x > /home/omv/backups/atomic/atomicmarket-backup-otro-20200101-000000.tar.bz2.enc \\
 && echo x > /home/omv/backups/atomic/atomicmarket-backup-prueba-20200101-000000.tar.bz2 && chown -R omv /home/omv/backups && chmod 555 /home/omv/solo
CMD ["/usr/sbin/sshd","-D","-e"]
""",
    "amtest-client": """FROM debian:trixie-slim
RUN apt-get update -qq && apt-get install -y --no-install-recommends python3 python3-cryptography smbclient python3-paramiko >/dev/null && rm -rf /var/lib/apt/lists/*
RUN useradd -m -u 10001 atomic
USER atomic
""",
}

CLIENT = r'''
import os, sys, threading, time, shutil
from pathlib import Path
sys.path.insert(0, "/panel")
import i18n
i18n.setup(Path("/panel/i18n"), lambda: "es")
import nas, backup
SMB, SFTP, PW = sys.argv[1], sys.argv[2], sys.argv[3]
ok = True
def check(cond, what):
    global ok
    print(("  ok   " if cond else "  MAL  ") + what, flush=True)
    ok = ok and cond
src = Path("/tmp/src"); (src / "data").mkdir(parents=True, exist_ok=True)
(src / "data" / "seed.pem").write_bytes(b"SEMILLA" * 50000)
def create(path, pw):
    return backup.create(path, {}, None, password=pw, asb_home=src, data_dir=src / "data", auth_file=None,
                         panel_dir=Path("/tmp/vacio"), wallets_dir=None, simplex_dir=None)
for proto, host in (("smb", SMB), ("sftp", SFTP)):
    print(proto.upper(), host, flush=True)
    d = Path("/tmp/panel-" + proto); d.mkdir()
    n = nas.Nas(d, create, threading.Lock(), tag="prueba")
    base = {"protocol": proto, "host": host, "user": "omv", "share": "backups" if proto == "smb" else "",
            "dir": "atomic" if proto == "smb" else "backups/atomic", "keep": 2, "password": PW}
    errs = [({"password": "mala"}, "auth"), ({"port": 2222}, "rechazada"), ({"host": "10.255.255.1"}, "no_responde"),
            ({"host": "nas-que-no-existe.invalid"}, "no_host"),
            ({"share": "solo", "dir": ""} if proto == "smb" else {"dir": "solo/x"}, "permiso")]
    if proto == "smb":
        errs.append(({"share": "noexiste"}, "recurso_no"))
    for change, code in errs:
        try:
            n.test({**base, **change}); got = "ok"
        except nas.NasError as e:
            got = e.code; msg = str(e)
        check(got == code, f"error {change} -> {got} ({msg if got != 'ok' else ''})")
    n.save({**base, "backup_password": "copias-muy-seguras-1"})
    r = n.test(None)
    check(r["ok"] and r["backups"] == 2, f"probar conexión: {r['target']} · copias {r['backups']} · libre {r['free']}")
    if proto == "sftp":
        check(bool(n.settings()["hostkey"]), "huella SFTP guardada: " + str(r["fingerprint"]))
        good = n.settings()["hostkey"]
        n.save({"hostkey": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOtraClaveDistintaDePruebaXXXXXXXXXXXXXXXX"})
        try:
            n.run(auto=False); got = "ok"
        except nas.NasError as e:
            got = e.code
        check(got == "huella_cambiada", "huella cambiada: no se envía nada -> " + got)
        n.save({"hostkey": good})
    for i in range(3):
        n.run(auto=False); time.sleep(1.1)
    st = n.state()
    names = sorted(f["name"] for f in n.refresh_list()["files"])
    own = [x for x in names if x.startswith("atomicmarket-backup-prueba-") and x.endswith(".enc")]
    check(len(own) == 2 and st["last"]["deleted"] == 1, f"guardar 2: {own}")
    check("atomicmarket-backup-otro-20200101-000000.tar.bz2.enc" in names, "la copia de otro equipo sigue")
    check("atomicmarket-backup-prueba-20200101-000000.tar.bz2" in names, "el .tar.bz2 sin cifrar (descargado a mano) sigue")
    files = n._merged(None)
    with nas.connect(*files[:3]) as rem:
        rem.ensure_dir(); allnames = [f["name"] for f in rem.list()[0]]
    check("no-tocar.txt" in allnames and not any(x.endswith(".part") or x.startswith(".atomicmarket-prueba") for x in allnames),
          "no-tocar.txt sigue y no quedan .part ni archivos de prueba")
    dest = Path("/tmp/bajada-" + proto + ".enc")
    n.fetch(own[-1], dest)
    rv = n.restore_view()
    check(rv["phase"] == "check" and rv["done"] == dest.stat().st_size == rv["total"], f"progreso de la bajada para la página: {rv}")
    work, man, root = backup.stage(dest, "/tmp", "copias-muy-seguras-1")
    check((root / "asb/data/seed.pem").read_bytes() == b"SEMILLA" * 50000, "bajada, descifrada y comprobada")
    shutil.rmtree(work)
    try:
        backup.stage(dest, "/tmp", "otra-mala-del-todo"); check(False, "contraseña mala")
    except backup.BackupError as e:
        check("contraseña" in str(e), "contraseña mala: " + str(e))
    check(b"SEMILLA" not in dest.read_bytes(), "en el NAS va cifrada")
    check(oct(os.stat(d / "nas-secret.json").st_mode)[-3:] == "600", "nas-secret.json 600")
print("TODO BIEN" if ok else "HAY FALLOS")
sys.exit(0 if ok else 1)
'''


def sh(*a, **kw):
    return subprocess.run(a, check=True, capture_output=True, text=True, **kw).stdout.strip()


def main():
    with tempfile.TemporaryDirectory() as tmp:
        for name, df in IMAGES.items():
            (Path(tmp) / name).mkdir()
            (Path(tmp) / name / "Dockerfile").write_text(df)
            print("construyendo", name, flush=True)
            sh("docker", "build", "-q", "-t", name, str(Path(tmp) / name))
        (Path(tmp) / "cliente.py").write_text(CLIENT)
        ids = []
        try:
            for name in ("amtest-samba", "amtest-sftp"):
                ids.append(sh("docker", "run", "-d", "--rm", name))
            time.sleep(3)
            ips = [sh("docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", i) for i in ids]
            r = subprocess.run(["docker", "run", "--rm", "-v", f"{ROOT / 'panel'}:/panel:ro", "-v", f"{tmp}/cliente.py:/cliente.py:ro",
                                "amtest-client", "python3", "/cliente.py", *ips, PW])
            return r.returncode
        finally:
            for i in ids:
                subprocess.run(["docker", "rm", "-f", i], capture_output=True)
            if "--conservar" not in sys.argv:
                subprocess.run(["docker", "rmi", *IMAGES], capture_output=True)


if __name__ == "__main__":
    sys.exit(main())
