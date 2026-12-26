"""Instala una publicación estable oficial. systemd serializa las solicitudes."""
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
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
# monero-wallet-cli (y monero-wallet-rpc) del paquete oficial «Monero CLI», para las wallets Monero minadas y la
# sincronización de saldos. Fuera de ROOT: la actualización intercambia ROOT entero y se lo llevaría.
MONERO_REQUEST = "monero-cli"
MONERO_DIR = Path("/opt/atomic-market-monero-cli")
MONERO_HASHES_URL = "https://www.getmonero.org/downloads/hashes.txt"
MONERO_KEY_URL = "https://raw.githubusercontent.com/monero-project/monero/master/utils/gpg_keys/binaryfate.asc"
MONERO_KEY_FPR = "81AC591FE9C4B65C5806AFC3F0AF4D462A0BDF92"  # binaryFate, firma los binarios oficiales de Monero
MONERO_DOWNLOAD = "https://downloads.getmonero.org/cli/"
MONERO_ARCH = {"x86_64": "linux-x64", "aarch64": "linux-armv8"}
MONERO_KEEP = ("monero-wallet-cli", "monero-wallet-rpc", "LICENSE")
LAST_MONERO = {}  # último estado (también sin carpeta del actualizador, p. ej. en la imagen Docker)
# simplex-chat para el bot de avisos (Configuración → Avisos), programa simplex-bot de Supervisor. Versión y SHA-256
# fijados, los mismos que scripts/instalar-simplex-bot.sh. Fuera de ROOT, como monero-cli.
SIMPLEX_REQUEST = "simplex"
SIMPLEX_DIR = Path("/opt/atomic-market-simplex")
SIMPLEX_VERSION = "v7.1.5"
SIMPLEX_SHA256 = {
    "ubuntu-22_04-x86_64": "85a7ef602f208206103d8c072adb37b575ecc68b42fe68dad8c97afc3e510bf5",
    "ubuntu-24_04-x86_64": "c390d77490a8233ef7ddd83c755258df5b2f8b91e80da77847f70a74dc39e26d",
    "ubuntu-22_04-aarch64": "6e1fc12fbfd819e05de872fe29472f6be6553c4ee7ee223e4a1ed8bedf5038a0",
    "ubuntu-24_04-aarch64": "508ea0c8f98eaa3b44fcc3250e085909d4ba46655f040404cac637f29d238365",
}
SIMPLEX_DOWNLOAD = "https://github.com/simplex-chat/simplex-chat/releases/download/"
SIMPLEX_LIBS = ("libgmp10", "zlib1g", "libzstd1", "openssl")  # lo que enlaza simplex-chat (ldd)
OS_RELEASE = Path("/etc/os-release")
LAST_SIMPLEX = {}
# tor de Debian para el Tor del panel (precios, rendezvous .onion y prueba propia del .onion): programa «tor» de
# Supervisor (deploy/tor-start, deploy/torrc). Del repositorio de Debian con apt (que comprueba sus firmas).
TOR_REQUEST = "tor"
TOR_BIN = Path("/usr/bin/tor")
LAST_TOR = {}
# Cliente del NAS (Configuración → Panel → Backups → Copia en NAS): smbclient (SMB/CIFS) y python3-paramiko (SFTP), de
# Debian con apt. Se usan en espacio de usuario: no se monta nada (vale en un LXC sin privilegios).
NAS_REQUEST = "nas"
NAS_PACKAGES = ("smbclient", "python3-paramiko")
SMBCLIENT_BIN = Path("/usr/bin/smbclient")
LAST_NAS = {}
def origins():
    """panel/origen_updates.py del paquete (de root, no la copia que puede escribir el panel): el servidor local de
    updates y la comprobación de su firma."""
    spec = importlib.util.spec_from_file_location("origen_updates", Path(__file__).resolve().parent.parent / "panel/origen_updates.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Durante una actualización, los pasos de monero-cli, simplex y tor se ven también en la barra de Updates.
ON_REPORT = None


def version(tag):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("La versión solicitada no es estable.")
    return tuple(map(int, tag[1:].split(".")))


# Pasos de la actualización, en orden, con el porcentaje de la barra del panel (Updates) al empezar cada uno.
# status.json lleva el paso («step»), el porcentaje («percent») y, al descargar, los bytes; con un error se queda el
# paso en el que falló. La página Updates tiene la misma lista (los textos de cada paso).
STEPS = {"check": 0, "download": 3, "verify": 55, "extract": 60, "swaps": 65, "install": 69, "restart": 73,
         "probe": 86, "extras": 93}
JOB = {}  # paso y porcentaje actuales de la actualización en curso (para el error)


def status(tag, phase, message, step=None, percent=None, **extra):
    """status.json para el panel. phase: downloading, applying, done o error (lo que ya entendían las versiones
    anteriores del panel); step/percent/extra: el detalle de la barra de progreso."""
    if step:
        JOB.update(step=step, percent=STEPS.get(step, 0) if percent is None else percent)
    elif percent is not None:
        JOB["percent"] = percent
    if phase == "done":
        JOB["percent"] = 100
    if phase in ("downloading", "applying", "done", "error") and "since" not in JOB:
        JOB["since"] = int(time.time())
    data = dict(tag=tag, phase=phase, message=message, t=int(time.time()), **JOB, **extra)
    if "percent" in data:
        data["percent"] = round(min(100, max(0, data["percent"])), 1)
    tmp = STATE / "status.tmp"
    tmp.write_text(json.dumps(data))
    tmp.replace(STATE / "status.json")


def step(tag, name, message, percent=None, **extra):
    status(tag, "downloading" if STEPS.get(name, 0) < STEPS["install"] else "applying", message, name, percent, **extra)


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


def monero_report(phase, message, **extra):
    """Estado de la instalación de monero-wallet-cli para el panel (monero-cli.json, legible por su usuario)."""
    if ON_REPORT:
        try:
            ON_REPORT(phase, message)
        except Exception:  # noqa: BLE001  (la barra es secundaria)
            pass
    LAST_MONERO.clear()
    LAST_MONERO.update(phase=phase, message=message)
    try:
        tmp = STATE / "monero-cli.tmp"
        tmp.write_text(json.dumps(dict(phase=phase, message=message, t=int(time.time()), **extra)))
        tmp.chmod(0o644)
        tmp.replace(STATE / "monero-cli.json")
    except OSError:
        pass  # p. ej. al construir la imagen Docker: no hay carpeta del actualizador


MONERO_DOWNLOAD_LIMIT = 30 * 60  # tiempo total máximo de la descarga del paquete de Monero
PROGRESS_EVERY = 3  # segundos entre avisos de progreso al panel


def _mb(n):
    return f"{n / 1e6:.0f}" if n >= 10e6 else f"{n / 1e6:.1f}"


def _speed(bps):
    return f"{bps / 1e6:.1f} MB/s" if bps >= 1e6 else f"{bps / 1e3:.0f} KB/s"


def progress_text(name, done, total, bps):
    """«Descargando monero-linux-x64-v0.18.4.4.tar.bz2: 68/85 MB (80 %) · 240 KB/s»."""
    size = f"{_mb(done)}/{_mb(total)} MB ({done * 100 // total} %)" if total else f"{_mb(done)} MB"
    return f"Descargando {name}: {size} · {_speed(bps)}"


def _download(url, dest, timeout=60, progress=None, limit=None, clock=time.monotonic, every=None, opener=None):
    """Descarga url en dest. progress(hechos, total, bytes/s) cada PROGRESS_EVERY s (o every); limit: tiempo total
    máximo; opener: para el servidor local (sin proxy ni redirecciones)."""
    every = PROGRESS_EVERY if every is None else every
    req = urllib.request.Request(url, headers={"User-Agent": "Atomic-Market"})
    start = last = clock()
    done = last_done = 0
    try:
        with (opener.open if opener else urllib.request.urlopen)(req, timeout=timeout) as response, open(dest, "wb") as out:
            try:
                total = int(response.headers.get("Content-Length") or 0)
            except (AttributeError, ValueError):
                total = 0
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                now = clock()
                if limit and now - start > limit:
                    got = _mb(done) + ("/" + _mb(total) if total else "")
                    raise ValueError(f"La descarga de {url.rsplit('/', 1)[-1]} superó el límite de {limit // 60:.0f} min "
                                     f"({got} MB): la conexión es demasiado lenta. Vuelve a intentarlo más tarde.")
                if progress and now - last >= every:
                    progress(done, total, (done - last_done) / (now - last))
                    last, last_done = now, done
            if progress:
                end = clock()
                progress(done, total or done, done / (end - start) if end > start else 0)
    except OSError as exc:
        raise ValueError(f"No se pudo descargar {url} ({getattr(exc, 'reason', exc)}). ¿Hay conexión a internet?") from None


def _gpg():
    """Ruta de gpg; si falta, se instala (paquete «gpg» de Debian)."""
    found = shutil.which("gpg")
    if found:
        return found
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    for cmd in (["apt-get", "install", "-y", "--no-install-recommends", "gpg"], ["apt-get", "update", "-qq"],
                ["apt-get", "install", "-y", "--no-install-recommends", "gpg"]):
        subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=600)
        if shutil.which("gpg"):
            return shutil.which("gpg")
    raise ValueError("No se pudo instalar gpg para comprobar la firma.")


def signed_hashes(gpg, key, hashes, work):
    """Texto de hashes.txt que firmó binaryFate (huella fijada), o ValueError. Solo vale la parte firmada: una línea
    añadida fuera de la firma no cuenta."""
    home = Path(work) / "gnupg"
    home.mkdir(mode=0o700)
    base = [gpg, "--batch", "--no-tty", "--homedir", str(home)]
    subprocess.run(base + ["--import", str(key)], capture_output=True, timeout=60)
    out = Path(work) / "hashes.signed"
    r = subprocess.run(base + ["--status-fd", "1", "--output", str(out), "--decrypt", str(hashes)],
                       capture_output=True, text=True, timeout=60)
    if r.returncode or not re.search(rf"^\[GNUPG:\] VALIDSIG .* {MONERO_KEY_FPR}$", r.stdout, re.M) or not out.is_file():
        raise ValueError(f"La firma de hashes.txt no es de binaryFate ({MONERO_KEY_FPR}). No se instala nada.")
    return out.read_text(errors="replace")


def monero_installed():
    """Versión instalada en MONERO_DIR (la que dejó este instalador) o None."""
    try:
        if (MONERO_DIR / "monero-wallet-cli").is_file():
            return (MONERO_DIR / "VERSION").read_text().strip() or None
    except OSError:
        pass
    return None


def prepare_monero_cli():
    """Instala (o pone al día) monero-wallet-cli y monero-wallet-rpc en MONERO_DIR, como root, del paquete oficial
    de getmonero.org: firma GPG de binaryFate sobre hashes.txt (huella fijada) y SHA-256 del paquete. Con cualquier
    discrepancia no instala nada. Si ya está la versión firmada actual, no descarga el paquete. Deja el resultado
    en monero-cli.json para el panel. Devuelve True si queda instalado."""
    if os.geteuid() != 0:
        return False
    arch = MONERO_ARCH.get(os.uname().machine)
    if not arch:
        monero_report("error", f"Arquitectura no soportada por el paquete de Monero: {os.uname().machine}")
        return False
    monero_report("running", "Comprobando la firma de la versión actual de Monero…")
    try:
        with tempfile.TemporaryDirectory(dir=MONERO_DIR.parent) as work:
            key, hashes = Path(work) / "binaryfate.asc", Path(work) / "hashes.txt"
            _download(MONERO_KEY_URL, key)
            _download(MONERO_HASHES_URL, hashes)
            text = signed_hashes(_gpg(), key, hashes, work)
            m = re.search(rf"^([0-9a-f]{{64}})  (monero-{arch}-(v[0-9.]+)\.tar\.bz2)\s*$", text, re.M)
            if not m:
                raise ValueError(f"hashes.txt no trae el paquete monero-{arch}.")
            digest, name, ver = m.groups()
            if monero_installed() == ver:
                monero_report("done", f"monero-wallet-cli {ver} ya está instalado.", version=ver)
                return True
            monero_report("running", f"Descargando {name} (unos 85 MB)…", version=ver)
            archive = Path(work) / name
            _download(MONERO_DOWNLOAD + name, archive, timeout=120, limit=MONERO_DOWNLOAD_LIMIT,
                      progress=lambda done, total, bps: monero_report("running", progress_text(name, done, total, bps),
                                                                      version=ver))
            with archive.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                    raise ValueError(f"El SHA-256 de {name} no coincide con hashes.txt. No se instala nada.")
            monero_report("running", f"Instalando monero-wallet-cli {ver}…", version=ver)
            new = Path(work) / "new"
            new.mkdir(mode=0o755)
            with tarfile.open(archive, "r:bz2") as tar:
                for member in tar:
                    base = member.name.rsplit("/", 1)[-1]
                    if member.isfile() and base in MONERO_KEEP and not (new / base).exists():
                        with tar.extractfile(member) as src, open(new / base, "wb") as out:
                            shutil.copyfileobj(src, out)
                        (new / base).chmod(0o644 if base == "LICENSE" else 0o755)
            if not (new / "monero-wallet-cli").is_file():
                raise ValueError("El paquete no contiene monero-wallet-cli.")
            (new / "VERSION").write_text(ver + "\n")
            (new / "VERSION").chmod(0o644)
            new.chmod(0o755)
            old = Path(work) / "old"
            if MONERO_DIR.exists():
                MONERO_DIR.rename(old)
            try:
                new.rename(MONERO_DIR)
            except OSError:
                if old.exists():
                    old.rename(MONERO_DIR)
                raise
    except Exception as exc:  # noqa: BLE001  (sin conexión, firma, suma…: el panel lo muestra)
        monero_report("error", str(exc)[:300] or exc.__class__.__name__)
        return False
    monero_report("done", f"monero-wallet-cli {ver} instalado.", version=ver)
    return True


def simplex_report(phase, message, **extra):
    """Estado de la instalación de simplex-chat para el panel (simplex.json, legible por su usuario)."""
    if ON_REPORT:
        try:
            ON_REPORT(phase, message)
        except Exception:  # noqa: BLE001  (la barra es secundaria)
            pass
    LAST_SIMPLEX.clear()
    LAST_SIMPLEX.update(phase=phase, message=message)
    try:
        tmp = STATE / "simplex.tmp"
        tmp.write_text(json.dumps(dict(phase=phase, message=message, t=int(time.time()), **extra)))
        tmp.chmod(0o644)
        tmp.replace(STATE / "simplex.json")
    except OSError:
        pass


def simplex_asset(os_release=None, machine=None):
    """Binario de la release de simplex-chat para este sistema, como en scripts/instalar-simplex-bot.sh: Ubuntu
    24.04+ y Debian 13+ usan el de 24.04; los anteriores, el de 22.04. None si no hay para esta arquitectura."""
    info = {}
    try:
        for line in (os_release or OS_RELEASE).read_text().splitlines():
            k, _, v = line.partition("=")
            info[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    try:
        major = int(info.get("VERSION_ID", "0").split(".")[0])
    except ValueError:
        major = 0
    new = major >= 13 if info.get("ID") == "debian" else major >= 24
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(machine or os.uname().machine)
    return f"ubuntu-{'24_04' if new else '22_04'}-{arch}" if arch else None


def _simplex_runs(exe):
    try:
        r = subprocess.run([str(exe), "-v"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and "SimpleX" in r.stdout


def simplex_installed():
    """Versión instalada en SIMPLEX_DIR (la que dejó este instalador) o None."""
    try:
        if (SIMPLEX_DIR / "simplex-chat").is_file():
            return (SIMPLEX_DIR / "VERSION").read_text().strip() or None
    except OSError:
        pass
    return None


def prepare_simplex():
    """Instala simplex-chat (versión y SHA-256 fijados) en SIMPLEX_DIR, como root. El programa simplex-bot de
    Supervisor espera a que esté y arranca solo. Si ya está esa versión, no descarga nada. Si el binario no arranca
    por una biblioteca que falta, la instala con apt. Deja el resultado en simplex.json. True si queda instalado."""
    if os.geteuid() != 0:
        return False
    asset = simplex_asset()
    digest = SIMPLEX_SHA256.get(asset or "")
    if not digest:
        simplex_report("error", f"No hay simplex-chat para este sistema ({asset or os.uname().machine}).")
        return False
    if simplex_installed() == SIMPLEX_VERSION:
        simplex_report("done", f"simplex-chat {SIMPLEX_VERSION} ya está instalado.", version=SIMPLEX_VERSION)
        return True
    name = f"simplex-chat-{asset}"
    simplex_report("running", f"Descargando {name} {SIMPLEX_VERSION}…", version=SIMPLEX_VERSION)
    try:
        SIMPLEX_DIR.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=SIMPLEX_DIR.parent) as work:
            new = Path(work) / "new"
            new.mkdir(mode=0o755)
            exe = new / "simplex-chat"
            _download(f"{SIMPLEX_DOWNLOAD}{SIMPLEX_VERSION}/{name}", exe, timeout=120, limit=MONERO_DOWNLOAD_LIMIT,
                      progress=lambda done, total, bps: simplex_report("running", progress_text(name, done, total, bps),
                                                                       version=SIMPLEX_VERSION))
            with exe.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                    raise ValueError(f"El SHA-256 de {name} no coincide con el fijado. No se instala nada.")
            exe.chmod(0o755)
            if not _simplex_runs(exe):
                simplex_report("running", "Instalando las bibliotecas que necesita simplex-chat…", version=SIMPLEX_VERSION)
                env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
                for cmd in (["apt-get", "update", "-qq"], ["apt-get", "install", "-y", "--no-install-recommends", *SIMPLEX_LIBS]):
                    subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=600)
                if not _simplex_runs(exe):
                    raise ValueError("simplex-chat no arranca en este sistema.")
            (new / "VERSION").write_text(SIMPLEX_VERSION + "\n")
            (new / "VERSION").chmod(0o644)
            new.chmod(0o755)
            old = Path(work) / "old"
            if SIMPLEX_DIR.exists():
                SIMPLEX_DIR.rename(old)
            try:
                new.rename(SIMPLEX_DIR)
            except OSError:
                if old.exists():
                    old.rename(SIMPLEX_DIR)
                raise
    except Exception as exc:  # noqa: BLE001  (sin conexión, suma…: el panel lo muestra)
        simplex_report("error", str(exc)[:300] or exc.__class__.__name__)
        return False
    simplex_report("done", f"simplex-chat {SIMPLEX_VERSION} instalado: el bot de avisos arranca solo.", version=SIMPLEX_VERSION)
    return True


def tor_report(phase, message):
    """Estado de la instalación de tor para el panel (tor.json, legible por su usuario)."""
    if ON_REPORT:
        try:
            ON_REPORT(phase, message)
        except Exception:  # noqa: BLE001  (la barra es secundaria)
            pass
    LAST_TOR.clear()
    LAST_TOR.update(phase=phase, message=message)
    try:
        tmp = STATE / "tor.tmp"
        tmp.write_text(json.dumps(dict(phase=phase, message=message, t=int(time.time()))))
        tmp.chmod(0o644)
        tmp.replace(STATE / "tor.json")
    except OSError:
        pass


def _dpkg_installed(name, run=subprocess.run):
    r = run(["dpkg-query", "-W", "-f=${Status}", name], capture_output=True, text=True, timeout=30)
    return r.returncode == 0 and r.stdout.strip().endswith(" installed")


def prepare_tor(run=subprocess.run):
    """Instala el paquete tor de Debian (apt, sin recomendados) para el programa tor de Supervisor del panel. Si lo
    instala este actualizador, apaga el servicio tor del sistema que el paquete deja activado (127.0.0.1:9050 como
    debian-tor): el panel usa el suyo en 127.0.0.1:9052 y dos tor gastarían el doble de RAM. Un tor que ya estaba
    instalado no se toca. True si queda instalado."""
    if TOR_BIN.is_file():
        tor_report("done", "tor ya está instalado.")
        return True
    if os.geteuid() != 0:
        tor_report("error", "Hay que instalarlo como root.")
        return False
    tor_report("running", "Instalando tor (paquete de Debian)…")
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    try:
        before = _dpkg_installed("tor", run)
        for cmd in (["apt-get", "update", "-qq"], ["apt-get", "install", "-y", "--no-install-recommends", "tor"]):
            r = run(cmd, capture_output=True, text=True, timeout=600, env=env, stdin=subprocess.DEVNULL)
            if r.returncode:
                raise RuntimeError(f"{' '.join(cmd[:2])}: " + ((r.stderr or r.stdout).strip()[-240:] or f"código {r.returncode}"))
        if not TOR_BIN.is_file():
            raise RuntimeError("apt terminó pero no está /usr/bin/tor.")
        if not before and SYSTEMD.is_dir() and not DOCKERENV.exists():
            for unit in ("tor.service", "tor@default.service"):
                run(["systemctl", "disable", "--now", unit], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        tor_report("error", str(exc)[:300] or exc.__class__.__name__)
        return False
    tor_report("done", "tor instalado: el Tor del panel arranca solo.")
    return True


def nas_report(phase, message):
    """Estado de la instalación del cliente del NAS para el panel (nas.json, legible por su usuario)."""
    if ON_REPORT:
        try:
            ON_REPORT(phase, message)
        except Exception:  # noqa: BLE001  (la barra es secundaria)
            pass
    LAST_NAS.clear()
    LAST_NAS.update(phase=phase, message=message)
    try:
        tmp = STATE / "nas.tmp"
        tmp.write_text(json.dumps(dict(phase=phase, message=message, t=int(time.time()))))
        tmp.chmod(0o644)
        tmp.replace(STATE / "nas.json")
    except OSError:
        pass


def nas_installed(run=subprocess.run):
    if not SMBCLIENT_BIN.is_file():
        return False
    r = run(["python3", "-I", "-c", "import paramiko"], capture_output=True, text=True, timeout=60)
    return r.returncode == 0


def prepare_nas(run=subprocess.run):
    """Instala smbclient y python3-paramiko (apt, sin recomendados) para la copia en el NAS. True si quedan."""
    if nas_installed(run):
        nas_report("done", "El cliente del NAS (smbclient y paramiko) ya está instalado.")
        return True
    if os.geteuid() != 0:
        nas_report("error", "Hay que instalarlo como root.")
        return False
    nas_report("running", "Instalando el cliente del NAS (smbclient y python3-paramiko, paquetes de Debian)…")
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    try:
        for cmd in (["apt-get", "update", "-qq"], ["apt-get", "install", "-y", "--no-install-recommends", *NAS_PACKAGES]):
            r = run(cmd, capture_output=True, text=True, timeout=900, env=env, stdin=subprocess.DEVNULL)
            if r.returncode:
                raise RuntimeError(f"{' '.join(cmd[:2])}: " + ((r.stderr or r.stdout).strip()[-240:] or f"código {r.returncode}"))
        if not nas_installed(run):
            raise RuntimeError("apt terminó pero falta smbclient o paramiko.")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        nas_report("error", str(exc)[:300] or exc.__class__.__name__)
        return False
    nas_report("done", "Cliente del NAS instalado: ya se pueden hacer copias en el NAS.")
    return True


def check_release(origin=""):
    """Consulta (en GitHub o en el servidor local) la última publicación como root (el bloqueo sin VPN de Nym deja salir a root) y la deja en
    release.json para el panel: solo lo que este necesita para ofrecer la actualización."""
    try:
        if origin:
            release = origins().fetch(origin)
        else:
            req = urllib.request.Request(RELEASES_API, headers={"User-Agent": "Atomic-Market"})
            with urllib.request.urlopen(req, timeout=30) as response:
                release = json.load(response)
        data = {"t": int(time.time()), "origin": origin, "release": {
            "tag_name": str(release["tag_name"])[:40], "draft": bool(release["draft"]),
            "prerelease": bool(release["prerelease"]), "body": str(release.get("body") or "")[:20000],
            "assets": [{"name": str(a.get("name"))[:200], "digest": str(a.get("digest") or "")[:80]}
                       for a in release.get("assets", [])[:50]]}}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        data = {"t": int(time.time()), "origin": origin, "error": str(exc)[:200]}
    tmp = STATE / "release.tmp"
    tmp.write_text(json.dumps(data))
    tmp.chmod(0o644)
    tmp.replace(STATE / "release.json")


def started(out, held=False):
    """Salida de «supervisorctl status panel asb»: los dos RUNNING; con el atomic_xmr detenido a mano, solo el panel
    (el lanzador del atomic_xmr ve la marca y lo deja parado)."""
    state = dict((line.split() + ["", ""])[:2] for line in out.splitlines() if line.strip())
    return state.get("panel") == "RUNNING" and (held or state.get("asb") == "RUNNING")


def probe_started(run=None):
    """¿Han arrancado el panel y el atomic_xmr tras actualizar? Solo cuenta lo que dice la salida, no el código de
    salida: supervisorctl status sale con 3 si alguno no está RUNNING, y con el atomic_xmr detenido a mano (STOPPED)
    eso pasaba siempre aunque el panel estuviera en marcha (hasta v1.0.75 la actualización acababa en rollback)."""
    probe = (run or subprocess.run)(["runuser", "-u", "atomic-market", "--", "supervisorctl", "-c", str(ROOT / "deploy/supervisord.conf"),
                 "status", "panel", "asb"], capture_output=True, text=True, timeout=10)
    return started(probe.stdout, HELD.exists())


def _mb_es(n):
    return f"{n / 1e6:.1f}".replace(".", ",")


def download_text(done, total, bps):
    """«Descargando el paquete… 12,3 MB / 40,0 MB · 1,2 MB/s»."""
    size = f"{_mb_es(done)} MB / {_mb_es(total)} MB" if total else f"{_mb_es(done)} MB"
    return f"Descargando el paquete… {size}" + (f" · {_speed(bps).replace('.', ',')}" if bps else "")


def apply(tag, origin=""):
    """origin: «host:puerto» del servidor local de updates; vacío, GitHub. Cambia de dónde se baja y con qué se
    comprueba (la suma de GitHub, o la que va firmada en el servidor local); los pasos y la vuelta atrás son los mismos."""
    if origin:
        step(tag, "check", "Comprobando la publicación en el servidor local…")
    else:
        step(tag, "check", "Comprobando la publicación en GitHub…")
    if version(tag) <= version((ROOT / "deploy/VERSION").read_text().strip()):
        raise ValueError("La versión solicitada ya está instalada.")
    opener = None
    if origin:
        local = origins()
        release, opener = local.fetch(origin), local.opener()
    else:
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
        url = release["url"] if origin else f"https://github.com/{REPO}/releases/download/{tag}/{ASSET}"
        lo, hi = STEPS["download"], STEPS["verify"]
        size = asset.get("size") if isinstance(asset.get("size"), int) else 0
        step(tag, "download", "Descargando el paquete…", bytes=0, total=size)

        def progress(done, total, bps):
            if origin and done > size:
                raise ValueError("El paquete descargado no coincide con la suma del servidor local.")
            total = total or size
            step(tag, "download", download_text(done, total, bps),
                 lo + (hi - lo) * min(done / total, 1) if total else lo, bytes=done, total=total, bps=int(bps))

        _download(url, archive, timeout=90, progress=progress, limit=MONERO_DOWNLOAD_LIMIT, every=1,
                  opener=opener)
        step(tag, "verify", "Verificando la firma SHA-256 del paquete…")
        with archive.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest[7:]:
                if origin:
                    raise ValueError("El paquete descargado no coincide con la suma del servidor local.")
                raise ValueError("El paquete descargado no coincide con la suma de GitHub.")
        step(tag, "extract", "Desempaquetando los archivos…")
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
        step(tag, "swaps", "Comprobando que no hay swaps en curso…")
        check_swaps()
        step(tag, "install", "Instalando los archivos del panel y atomic_xmr…")
        exchange(ROOT, package)
        try:
            step(tag, "restart", "Reiniciando servicios (el panel deja de responder unos segundos)…")
            subprocess.run(["systemctl", "restart", "atomic-market.service"], check=True, timeout=150)
            lo, hi = STEPS["probe"], STEPS["extras"]
            step(tag, "probe", "Comprobando que el panel y atomic_xmr responden…")
            for i in range(60):
                time.sleep(1)
                if probe_started():
                    break
                step(tag, "probe", f"Comprobando que el panel y atomic_xmr responden… ({i + 1} s)",
                     lo + (hi - lo) * (i + 1) / 60)
            else:
                raise RuntimeError("El servicio no ha completado el arranque.")
        except Exception:
            exchange(ROOT, package)
            subprocess.run(["systemctl", "restart", "atomic-market.service"], check=True)
            raise RuntimeError("Falló el arranque. Se ha restaurado la versión anterior.") from None
    global ON_REPORT
    extras = (("Rehaciendo los enlaces de /usr/local/bin…", fix_links),  # al binario de la versión nueva
              ("Preparando el ayudante de Nym…", prepare_nym),  # si falla, la pestaña Nym lo dice
              ("Comprobando monero-wallet-cli…", prepare_monero_cli),  # si falla, Identidad y Wallets lo dicen
              ("Comprobando simplex-chat (bot de avisos)…", prepare_simplex),  # si falla, Configuración → Avisos
              ("Comprobando tor (el Tor del panel)…", prepare_tor),  # si falla, la prueba propia del .onion
              ("Comprobando el cliente del NAS (smbclient, paramiko)…", prepare_nas))  # si falla, Backups → Copia en NAS
    for n, (text, prepare) in enumerate(extras):
        pct = STEPS["extras"] + (99 - STEPS["extras"]) * n / len(extras)
        step(tag, "extras", "Preparando componentes: " + text[0].lower() + text[1:], pct)
        ON_REPORT = lambda phase, message, pct=pct: step(tag, "extras", "Preparando componentes: " + message, pct)  # noqa: E731
        try:
            prepare()
        except Exception:  # noqa: BLE001  (no deshacen la actualización)
            pass
        finally:
            ON_REPORT = None


# Textos de la terminal en otro idioma: los de monero-cli, simplex y tor (también los que se ven en la barra de Updates)
# son las plantillas updates.det.* de panel/i18n/es.json; con ATOMIC_LANG=en (lo pone deploy/install.sh) se escriben con
# las de en.json. Los .json (simplex.json, status.json…) siguen en español: la página Updates los traduce.
I18N_DIR = Path(__file__).resolve().parent.parent / "panel" / "i18n"
_PH = re.compile(r"\{(\w+)\}")


def cli_text(message, lang=None):
    """message (español) en el idioma de la terminal (ATOMIC_LANG): si no hay plantilla o falta algo, tal cual."""
    lang = os.environ.get("ATOMIC_LANG", "es") if lang is None else lang
    if lang == "es" or not message:
        return message
    try:
        es, tr = ((json.loads((I18N_DIR / f"{code}.json").read_text(encoding="utf-8"))["updates"]["det"])
                  for code in ("es", lang))
    except (OSError, ValueError, KeyError, TypeError):
        return message
    for key, tpl in es.items():
        parts = _PH.split(tpl)
        m = re.fullmatch("".join("(.+?)" if i % 2 else re.escape(p) for i, p in enumerate(parts)), message, re.S)
        if m and isinstance(tr.get(key), str):
            params = dict(zip(parts[1::2], m.groups()))
            return _PH.sub(lambda g: params.get(g.group(1), g.group(0)), tr[key])
    return message


def main():
    if sys.argv[1:2] == [MONERO_REQUEST]:  # deploy/install.sh y la imagen Docker, como root
        ok = prepare_monero_cli()
        print("monero-wallet-cli: " + cli_text(LAST_MONERO.get("message", "hay que ejecutarlo como root.")))
        sys.exit(0 if ok or "--strict" not in sys.argv else 1)
    if sys.argv[1:2] == [SIMPLEX_REQUEST]:  # deploy/install.sh y la imagen Docker, como root
        ok = prepare_simplex()
        print("simplex-chat: " + cli_text(LAST_SIMPLEX.get("message", "hay que ejecutarlo como root.")))
        sys.exit(0 if ok or "--strict" not in sys.argv else 1)
    if sys.argv[1:2] == [TOR_REQUEST]:  # deploy/install.sh, como root
        ok = prepare_tor()
        print("tor: " + cli_text(LAST_TOR.get("message", "hay que ejecutarlo como root.")))
        sys.exit(0 if ok or "--strict" not in sys.argv else 1)
    if sys.argv[1:2] == [NAS_REQUEST]:  # deploy/install.sh, como root
        ok = prepare_nas()
        print("NAS: " + cli_text(LAST_NAS.get("message", "hay que ejecutarlo como root.")))
        sys.exit(0 if ok or "--strict" not in sys.argv else 1)
    with (STATE / "request").open() as f:
        text = f.read(300).strip()
    tag = text.split(" ", 1)[0][:64]
    try:
        fix_links()  # con cualquier solicitud: tras actualizar desde v1.0.23 o antes, la primera que llegue los rehace
    except OSError:
        pass
    if tag == LINKS_REQUEST:
        return
    if tag == NYM_REQUEST:
        prepare_nym()
        return
    if tag == MONERO_REQUEST:
        prepare_monero_cli()
        return
    if tag == SIMPLEX_REQUEST:
        prepare_simplex()
        return
    if tag == TOR_REQUEST:
        prepare_tor()
        return
    if tag == NAS_REQUEST:
        prepare_nas()
        return
    if tag == CHECK_REQUEST:
        try:
            origin = origins().parse_request(text)[1] if " " in text else ""
        except ValueError:
            return
        check_release(origin)
        return
    try:
        version(tag)
        JOB.clear()
        if " " in text:
            apply(tag, origins().parse_request(text)[1])
        else:
            apply(tag)
        status(tag, "done", f"Actualización a {tag} instalada.")
    except Exception as exc:
        status(tag, "error", str(exc))
        raise


if __name__ == "__main__":
    main()
