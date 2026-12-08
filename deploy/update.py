"""Instala una publicación estable oficial. systemd serializa las solicitudes."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request

ROOT = Path("/opt/atomic-market")
STATE = Path("/var/lib/atomic-market-updater")
REPO = "tit-for-that/asb_controlpanel"
ASSET = "atomic-market-amd64.tar.gz"
PANEL_USER = "atomic-market"
DOCKERENV = Path("/.dockerenv")
SYSTEMD = Path("/run/systemd/system")
NYM_REQUEST = "nym"  # el panel lo escribe en la solicitud para que se prepare el ayudante de Nym
CHECK_REQUEST = "check"  # el panel no llega a GitHub (p. ej. kill switch de Nym): lo consulta root, que sí sale
LINKS_REQUEST = "links"  # el panel ve sin rehacer los enlaces de /usr/local/bin tras el cambio de nombre asb → atomic_xmr
LOCAL_BIN = Path("/usr/local/bin")
MAKER = "atomic_xmr"  # el binario del maker en el paquete (bin/atomic_xmr); hasta v1.0.23 se llamaba bin/asb
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases/latest"
# Estado → «Detener» deja esta marca: el atomic_xmr está parado a propósito. Con ella no se comprueban los swaps
# (el RPC no responde) y tras actualizar basta con que arranque el panel: el atomic_xmr sigue detenido.
HELD = Path("/var/lib/atomic-market/panel/asb-detenido.json")


def version(tag):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("La versión solicitada no es estable.")
    return tuple(map(int, tag[1:].split(".")))


def status(tag, phase, message):
    tmp = STATE / "status.tmp"
    tmp.write_text(json.dumps(dict(tag=tag, phase=phase, message=message)))
    tmp.replace(STATE / "status.json")


def exchange(a, b):
    # Intercambio atómico de dos directorios del mismo sistema de archivos Linux.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 2):
        raise OSError(ctypes.get_errno(), "No se pudo intercambiar la instalación")


def check_swaps():
    if HELD.exists():
        return  # detenido a mano: no hay atomic_xmr al que preguntar; sus swaps siguen al iniciarlo
    result = subprocess.run(["runuser", "-u", "atomic-market", "--", "env",
                    "HOME=/var/lib/atomic-market", "ASB_SERVICE_MANAGER=supervisor",
                    "/usr/bin/python3", "-I", "-c",
                    "import sys; sys.path.insert(0,'/var/lib/atomic-market/panel'); "
                    "import panel; panel.restart_check_only()"], capture_output=True, timeout=40)
    if result.returncode:
        raise ValueError("Hay swaps en curso o el atomic_xmr no ha podido confirmar su estado.")


def fix_links():
    """Enlaces de /usr/local/bin al maker del paquete: atomic_xmr y, por compatibilidad, asb (el nombre de antes de
    v1.0.24, que un enlace viejo deja apuntando a bin/asb, que ya no existe). Solo toca enlaces que no existan o que
    ya apunten al paquete; un asb que no sea nuestro (un archivo, o un enlace a otro sitio) se deja. Solo root, nunca
    en Docker (la imagen ya trae los suyos). Devuelve los enlaces cambiados."""
    target = ROOT / "bin" / MAKER
    if os.geteuid() != 0 or DOCKERENV.exists() or not target.is_file():
        return []
    ours = {str(ROOT / "bin" / "asb"), str(target)}
    changed = []
    for name in (MAKER, "asb"):
        link = LOCAL_BIN / name
        if link.is_symlink():
            if os.readlink(link) == str(target) or os.readlink(link) not in ours:
                continue
        elif link.exists():
            continue
        tmp = LOCAL_BIN / f".{name}.tmp"
        tmp.unlink(missing_ok=True)
        tmp.symlink_to(target)
        tmp.replace(link)
        changed.append(name)
    return changed


def prepare_nym():
    """Red → Nym: deja listo el ayudante root con scripts/instalar-nym.sh de la versión instalada.

    Se puede repetir (el script deja todo como debe estar) y no instala ni arranca nym-vpnd: eso solo pasa al
    pulsar «Instalar cliente» en la pestaña. Solo como root con systemd, nunca en Docker. Deja el resultado en
    nym-setup.json para que la pestaña lo muestre si falla.
    """
    if os.geteuid() != 0 or DOCKERENV.exists() or not SYSTEMD.is_dir():
        return False
    script = ROOT / "scripts/instalar-nym.sh"
    if not script.is_file():
        return False
    try:
        result = subprocess.run(["/bin/sh", str(script), PANEL_USER], capture_output=True, text=True, timeout=120)
        report = dict(ok=result.returncode == 0, t=int(time.time()),
                      message=(result.stderr or result.stdout).strip()[-300:] if result.returncode else "")
    except (OSError, subprocess.SubprocessError) as exc:
        report = dict(ok=False, t=int(time.time()), message=str(exc)[:300])
    tmp = STATE / "nym-setup.tmp"
    tmp.write_text(json.dumps(report))
    tmp.replace(STATE / "nym-setup.json")
    return report["ok"]


def check_release():
    """Consulta la última publicación como root (el bloqueo sin VPN de Nym deja salir a root) y la deja en
    release.json para el panel: solo lo que este necesita para ofrecer la actualización."""
    try:
        req = urllib.request.Request(RELEASES_API, headers={"User-Agent": "Atomic-Market"})
        with urllib.request.urlopen(req, timeout=30) as response:
            release = json.load(response)
        data = {"t": int(time.time()), "release": {
            "tag_name": str(release["tag_name"])[:40], "draft": bool(release["draft"]),
            "prerelease": bool(release["prerelease"]), "body": str(release.get("body") or "")[:20000],
            "assets": [{"name": str(a.get("name"))[:200], "digest": str(a.get("digest") or "")[:80]}
                       for a in release.get("assets", [])[:50]]}}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        data = {"t": int(time.time()), "error": str(exc)[:200]}
    tmp = STATE / "release.tmp"
    tmp.write_text(json.dumps(data))
    tmp.chmod(0o644)
    tmp.replace(STATE / "release.json")


def started(out, held=False):
    """Salida de «supervisorctl status panel asb»: los dos RUNNING; con el atomic_xmr detenido a mano, solo el panel
    (el lanzador del atomic_xmr ve la marca y lo deja parado)."""
    state = dict((line.split() + ["", ""])[:2] for line in out.splitlines() if line.strip())
    return state.get("panel") == "RUNNING" and (held or state.get("asb") == "RUNNING")


def apply(tag):
    if version(tag) <= version((ROOT / "deploy/VERSION").read_text().strip()):
        raise ValueError("La versión solicitada ya está instalada.")
    with urllib.request.urlopen(RELEASES_API, timeout=30) as response:
        release = json.load(response)
    if release["tag_name"] != tag or release["draft"] or release["prerelease"]:
        raise ValueError("La publicación ha cambiado. Vuelve a comprobar las actualizaciones.")
    asset = next((a for a in release["assets"] if a["name"] == ASSET), {})
    digest = asset.get("digest") or ""
    if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
        raise ValueError("GitHub todavía no ha publicado el paquete con su SHA-256.")
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as directory:
        stage = Path(directory)
        archive = stage / ASSET
        url = f"https://github.com/{REPO}/releases/download/{tag}/{ASSET}"
        with urllib.request.urlopen(url, timeout=90) as response, archive.open("wb") as out:
            shutil.copyfileobj(response, out)
        with archive.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest[7:]:
                raise ValueError("El paquete descargado no coincide con la suma de GitHub.")
        with tarfile.open(archive) as tar:
            if any(not (m.isfile() or m.isdir()) for m in tar):
                raise ValueError("El paquete contiene entradas inesperadas.")
            tar.extractall(stage, filter="data")
        package = stage / "package"
        if (package / "deploy/VERSION").read_text().strip() != tag:
            raise ValueError("La versión del paquete no coincide.")
        conf = package / "deploy/supervisord.conf"
        conf.write_text(conf.read_text().replace("stdout_logfile=/dev/stdout", "stdout_logfile=/var/lib/atomic-market/panel.log")
                        .replace("stdout_logfile_maxbytes=0", "stdout_logfile_maxbytes=2MB"))
        check_swaps()
        status(tag, "applying", "Aplicando la actualización y reiniciando el servicio…")
        exchange(ROOT, package)
        try:
            subprocess.run(["systemctl", "restart", "atomic-market.service"], check=True, timeout=150)
            for _ in range(60):
                time.sleep(1)
                probe = subprocess.run(["runuser", "-u", "atomic-market", "--", "supervisorctl",
                                        "-c", str(ROOT / "deploy/supervisord.conf"), "status", "panel", "asb"],
                                       capture_output=True, text=True, timeout=10)
                if probe.returncode == 0 and started(probe.stdout, HELD.exists()):
                    break
            else:
                raise RuntimeError("El servicio no ha completado el arranque.")
        except Exception:
            exchange(ROOT, package)
            subprocess.run(["systemctl", "restart", "atomic-market.service"], check=True)
            raise RuntimeError("Falló el arranque. Se ha restaurado la versión anterior.") from None
    try:
        fix_links()  # /usr/local/bin/atomic_xmr (y asb) al binario de la versión nueva
    except Exception:
        pass
    try:
        prepare_nym()  # con el instalar-nym.sh de la versión nueva; si falla, la pestaña Nym lo dice
    except Exception:
        pass


def main():
    with (STATE / "request").open() as f:
        tag = f.read(64).strip()
    try:
        fix_links()  # con cualquier solicitud: tras actualizar desde v1.0.23 o antes, la primera que llegue los rehace
    except OSError:
        pass
    if tag == LINKS_REQUEST:
        return
    if tag == NYM_REQUEST:
        prepare_nym()
        return
    if tag == CHECK_REQUEST:
        check_release()
        return
    try:
        version(tag)
        status(tag, "downloading", "Descargando y verificando el paquete…")
        apply(tag)
        status(tag, "done", "Actualización instalada.")
    except Exception as exc:
        status(tag, "error", str(exc))
        raise


if __name__ == "__main__":
    main()
