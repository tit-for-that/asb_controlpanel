#!/usr/bin/env python3
"""Servidor de updates para la red local: los paneles que lo elijan (Updates → engranaje) se actualizan desde este equipo.

  python3 scripts/servidor-updates.py                  hace el paquete, lo firma y lo sirve (Ctrl+C lo para)
  python3 scripts/servidor-updates.py --sin-compilar   sirve lo último que se preparó
  Mientras sirve, mira si hay una versión nueva en esta carpeta (deploy/VERSION en un commit de main) y la prepara sola.
  python3 scripts/servidor-updates.py clave            crea la clave de firma (una vez) y la pone en el panel

Opciones: --ip (por defecto, la de la red local), --puerto (8000), --notas ARCHIVO (por defecto, los commits desde la
última etiqueta), --carpeta, --clave, --solo-preparar. Solo necesita Python y openssl. Ver docs/distribucion.md.
"""
import argparse
import base64
import hashlib
import http.server
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "panel"))
import origen_updates as OU  # noqa: E402

KEY = Path.home() / ".config/atomic-market/updates-ed25519.pem"
OUT = Path.home() / ".local/share/atomic-market/servidor-updates"
FILES = (OU.ASSET, OU.ASSET + ".sha256", "install.sh")
SERVED = ("latest.json", "latest.json.sig", *FILES)
WATCH = 10  # segundos entre miradas a la carpeta
SKIP_IF = ("lo", "docker", "veth", "br-", "virbr", "tun", "tap", "wg", "nym", "tailscale")


def openssl(*args, data=None):
    return subprocess.run(["openssl", *args], input=data, capture_output=True, check=True).stdout


def public_key(key):
    return base64.b64encode(openssl("pkey", "-in", str(key), "-pubout", "-outform", "DER")[-32:]).decode()


def make_key(key):
    if not key.exists():
        key.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        pem = openssl("genpkey", "-algorithm", "ed25519")
        fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
    pub = public_key(key)
    mod = ROOT / "panel/origen_updates.py"
    text = mod.read_text()
    new = re.sub(r'^PUBLIC_KEY = "[^"]*"', f'PUBLIC_KEY = "{pub}"', text, count=1, flags=re.M)
    if new != text:
        mod.write_text(new)
    return pub


def lan_ip():
    for dev in json.loads(subprocess.run(["ip", "-j", "-4", "addr", "show", "scope", "global"], capture_output=True, check=True).stdout):
        if dev.get("ifname", "").startswith(SKIP_IF):
            continue
        for a in dev.get("addr_info", []):
            if any(ipaddress.ip_address(a["local"]) in n for n in OU.NETS):
                return a["local"]
    sys.exit("No encuentro la IP de la red local. Ponla con --ip.")


def notes(tag):
    def git(*args):
        r = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else ""
    last = next((t for t in git("tag", "--merged", "HEAD", "--sort=-v:refname", "v*").split() if t != tag), "")
    return git("log", "--format=- %s", f"{last}..HEAD") if last else ""


def build():
    """El paquete de deploy/package.sh, hecho en una copia con solo los archivos de git: así no entra nada suelto de
    esta carpeta (notas, claves, datos de un panel)."""
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True)
    if listed.returncode:
        sys.exit("Esto no es un clon de git: no se sabe qué archivos son del paquete.")
    with tempfile.TemporaryDirectory() as tmp:
        for name in filter(None, listed.stdout.decode().split("\0")):
            if (ROOT / name).is_file():
                dest = Path(tmp) / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / name, dest)
        subprocess.run(["sh", str(Path(tmp) / "deploy/package.sh")], check=True, stdout=subprocess.DEVNULL)
        files = {n: (Path(tmp) / "dist" / n).read_bytes() for n in FILES[:2]}
        files["install.sh"] = (Path(tmp) / "deploy/install.sh").read_bytes()
    return files


def publish(files, version, text, out, key):
    """Escribe los archivos, latest.json y su firma en out. latest.json, lo último: nunca anuncia algo a medias."""
    out.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"programa": OU.PROGRAM, "formato": OU.FORMAT, "version": version, "notas": text,
                       "archivos": {n: {"sha256": hashlib.sha256(b).hexdigest(), "size": len(b)} for n, b in files.items()}},
                      ensure_ascii=False, indent=1).encode()
    tmp = out / ".firmar"
    tmp.write_bytes(body)
    try:
        sig = base64.b64encode(openssl("pkeyutl", "-sign", "-rawin", "-inkey", str(key), "-in", str(tmp))) + b"\n"
    finally:
        tmp.unlink()
    (out / "latest.json").unlink(missing_ok=True)
    for name, data in (*files.items(), ("latest.json.sig", sig), ("latest.json", body)):
        (out / (name + ".tmp")).write_bytes(data)
        os.replace(out / (name + ".tmp"), out / name)


def handler(out):
    class Handler(http.server.SimpleHTTPRequestHandler):
        """Solo los archivos de SERVED: ni la lista de la carpeta ni nada más."""
        server_version, sys_version = "Atomic-Market-Updates", ""

        def __init__(self, *args):
            super().__init__(*args, directory=str(out))

        def send_head(self):
            if self.path.lstrip("/") not in SERVED:
                self.send_error(404)
                return None
            return super().send_head()
    return Handler


def served(out):
    try:
        return json.loads((out / "latest.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        return ""


def pending(out):
    """(versión, commit) si el último commit de main trae una versión mayor que la que se sirve. Con cambios a medias en los
    archivos de git, nada: el paquete se hace con los archivos de la carpeta."""
    def git(*args):
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()
    num = lambda v: tuple(map(int, v[1:].split("."))) if re.fullmatch(r"v\d+\.\d+\.\d+", v) else ()  # noqa: E731
    try:
        if git("rev-parse", "--abbrev-ref", "HEAD") != "main":
            return None
        version = git("show", "HEAD:deploy/VERSION")
        if num(version) > num(served(out)) and not git("status", "--porcelain", "--untracked-files=no"):
            return version, git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        pass
    return None


def watch(out, key, stop, every=WATCH):
    """Prepara sola cada versión nueva, sin parar de servir. En otro proceso, para que use el código de esa versión.
    Si falla, sigue la anterior y no se reintenta hasta otro commit."""
    failed = None
    while not stop.wait(every):
        new = pending(out)
        if not new or new == failed:
            continue
        print(f"Versión nueva en la carpeta: preparando {new[0]}…", flush=True)
        r = subprocess.run([sys.executable, str(ROOT / "scripts/servidor-updates.py"), "--solo-preparar", "--carpeta", str(out),
                            "--clave", str(key)], capture_output=True, text=True)
        if r.returncode == 0 and served(out) == new[0]:
            print(f"Ahora ofrece {new[0]}.", flush=True)
        else:
            failed = new
            print(f"No se pudo preparar {new[0]}: {r.stderr.strip()[-500:]}\nSe sigue ofreciendo {served(out)}.", flush=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("orden", nargs="?", choices=["servir", "clave"], default="servir")
    p.add_argument("--ip")
    p.add_argument("--puerto", type=int, default=OU.PORT)
    p.add_argument("--notas", type=Path)
    p.add_argument("--carpeta", type=Path, default=OUT)
    p.add_argument("--clave", type=Path, default=KEY)
    p.add_argument("--sin-compilar", action="store_true")
    p.add_argument("--solo-preparar", action="store_true")
    a = p.parse_args(argv)
    if a.orden == "clave":
        print(f"Clave pública (en panel/origen_updates.py): {make_key(a.clave)}")
        print(f"Clave privada: {a.clave}. Guarda una copia: sin ella los paneles no aceptan este servidor.")
        return
    if not a.sin_compilar:
        if not a.clave.exists():
            sys.exit(f"Falta la clave de firma ({a.clave}). Copia la tuya ahí o crea una con: python3 scripts/servidor-updates.py clave")
        if public_key(a.clave) != OU.PUBLIC_KEY:
            sys.exit("La clave de firma no es la que llevan los paneles (PUBLIC_KEY de panel/origen_updates.py): rechazarían el paquete.")
        version = (ROOT / "deploy/VERSION").read_text().strip()
        print(f"Preparando {version}…", flush=True)
        publish(build(), version, a.notas.read_text() if a.notas else notes(version), a.carpeta, a.clave)
    if not (a.carpeta / "latest.json").exists():
        sys.exit("No hay ningún paquete preparado. Ejecútalo sin --sin-compilar.")
    print(f"{json.loads((a.carpeta / 'latest.json').read_text())['version']} en {a.carpeta}")
    if a.solo_preparar:
        return
    ip = a.ip or lan_ip()
    try:
        httpd = http.server.ThreadingHTTPServer((ip, a.puerto), handler(a.carpeta))
    except OSError as exc:
        sys.exit(f"No se puede abrir {ip}:{a.puerto} ({exc.strerror}). Si lo usa otro programa, para ese o elige otro con --puerto.")
    print(f"En el panel: Updates → engranaje → Servidor local → {ip}:{httpd.server_port}\nCtrl+C para parar.", flush=True)
    stop = threading.Event()
    if not a.sin_compilar:
        threading.Thread(target=watch, args=(a.carpeta, a.clave, stop), daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()


if __name__ == "__main__":
    main()
