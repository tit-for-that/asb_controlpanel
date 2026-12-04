"""Ayudante root de NymVPN para Atomic Market (Red → Nym).

El panel no es root: escribe una petición en /var/lib/atomic-market-nym/request y una unidad .path de systemd
ejecuta este programa como root. Solo hay dos acciones y ningún argumento libre:
- install: descarga nym-vpn-core (versión y SHA-256 fijados aquí), instala nym-vpnd y nym-vpnc en /usr/local/bin,
  crea el grupo nym-vpn con el usuario del panel dentro (así nym-vpnc habla con el daemon sin root) y arranca
  nym-vpnd.service. Repetirla actualiza los binarios si cambian.
- lockdown: activa o quita el bloqueo («kill switch») de nftables: con él, el tráfico de los usuarios que no son
  root (el ASB y el panel) solo sale por el túnel de Nym o a la red local. Se vuelve a aplicar al arrancar.

Uso: nym-helper.py request | install | boot
"""
import hashlib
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

STATE = Path(os.environ.get("NYM_HELPER_STATE", "/var/lib/atomic-market-nym"))
VERSION = "2026.17.0"
URL = ("https://github.com/nymtech/nym-vpn-client/releases/download/"
       f"nym-vpn-v{VERSION}/nym-vpn-core-v{VERSION}_linux_x86_64.tar.gz")
SHA256 = "2312c08bde366f34b18892f2b31554c7fff14f4b8fd59c2a436bbb1a003b9238"
BINARIES = ("nym-vpnd", "nym-vpnc")
BIN = Path(os.environ.get("NYM_HELPER_BIN", "/usr/local/bin"))
UNIT = Path(os.environ.get("NYM_HELPER_UNIT", "/etc/systemd/system/nym-vpnd.service"))
TUN = Path(os.environ.get("NYM_HELPER_TUN", "/dev/net/tun"))
GROUP = "nym-vpn"
TABLE = "atomic_market_nym"
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}

UNIT_TEXT = f"""[Unit]
Description=NymVPN daemon (Atomic Market)
StartLimitBurst=6
StartLimitIntervalSec=24
After=network.target atomic-market-nym-lockdown.service

[Service]
ExecStart={BIN}/nym-vpnd -v run-as-service
Restart=on-failure
RestartSec=2
LimitCORE=0

[Install]
WantedBy=multi-user.target
"""

TUN_HELP = ("Falta el dispositivo /dev/net/tun. En un LXC de Proxmox hay que pasárselo al contenedor: "
            "en el host, añade a /etc/pve/lxc/ID.conf las líneas "
            "«lxc.cgroup2.devices.allow: c 10:200 rwm» y "
            "«lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file» "
            "(o, en Proxmox 8.1 o posterior, «dev0: /dev/net/tun») y reinicia el LXC.")

# Bloqueo: lo de root (nym-vpnd, apt) sale siempre; el resto, solo por el túnel (tun*/nym*) o a la red local.
LOCKDOWN_RULES = f"""table inet {TABLE}
delete table inet {TABLE}
table inet {TABLE} {{
  chain output {{
    type filter hook output priority 10; policy accept;
    oifname "lo" accept
    meta skuid 0 accept
    oifname "tun*" accept
    oifname "nym*" accept
    ip daddr {{ 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 224.0.0.0/4, 255.255.255.255 }} accept
    ip6 daddr {{ fe80::/10, fc00::/7, ff00::/8 }} accept
    counter drop
  }}
}}
"""


def run(cmd, check=True, timeout=120, **kw):
    return subprocess.run(cmd, check=check, timeout=timeout, env=ENV, capture_output=True, text=True, **kw)


def status(req_id, action, phase, message):
    tmp = STATE / "status.tmp"
    tmp.write_text(json.dumps({"id": req_id, "action": action, "phase": phase, "message": message, "t": int(time.time())}))
    tmp.chmod(0o644)
    tmp.replace(STATE / "status.json")


def tun_problem():
    """None si /dev/net/tun existe y root lo puede abrir; si no, qué hacer."""
    if not TUN.exists():
        return TUN_HELP
    try:
        os.close(os.open(TUN, os.O_RDWR))
    except OSError as exc:
        return f"No se puede abrir /dev/net/tun ({exc.strerror}). " + TUN_HELP
    return None


def panel_user():
    user = (STATE / "user").read_text().strip()
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
        raise ValueError("El usuario del panel guardado no es válido.")
    return user


def download(dest):
    req = urllib.request.Request(URL, headers={"User-Agent": "Atomic-Market"})
    digest = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=120) as response, open(dest, "wb") as out:
        while chunk := response.read(1 << 20):
            digest.update(chunk)
            out.write(chunk)
    if digest.hexdigest() != SHA256:
        raise ValueError("El paquete de Nym descargado no coincide con su SHA-256: no se instala.")


def extract(archive, into):
    """Solo nym-vpnd y nym-vpnc, como archivos normales y sin rutas raras."""
    prefix = f"nym-vpn-core-v{VERSION}_linux_x86_64/"
    found = {}
    with tarfile.open(archive) as tar:
        for member in tar:
            name = member.name[len(prefix):] if member.name.startswith(prefix) else None
            if name in BINARIES:
                if not member.isfile():
                    raise ValueError("El paquete de Nym contiene entradas inesperadas.")
                src = tar.extractfile(member)
                path = Path(into) / name
                with open(path, "wb") as out:
                    shutil.copyfileobj(src, out)
                path.chmod(0o755)
                found[name] = path
    if set(found) != set(BINARIES):
        raise ValueError("Al paquete de Nym le faltan nym-vpnd o nym-vpnc.")
    return found


def same(a, b):
    try:
        return Path(a).read_bytes() == Path(b).read_bytes()
    except OSError:
        return False


def ensure_group(user):
    if run(["getent", "group", GROUP], check=False).returncode:
        run(["groupadd", "--system", GROUP])
    # nym-vpnd mira la pertenencia en /etc/group en cada conexión: no hace falta reiniciar el panel.
    run(["usermod", "-aG", GROUP, user])


def ensure_nft():
    if shutil.which("nft", path=ENV["PATH"]):
        return
    if shutil.which("apt-get", path=ENV["PATH"]):
        run(["apt-get", "install", "-y", "--no-install-recommends", "nftables"], timeout=600,
            stdin=subprocess.DEVNULL)
    if not shutil.which("nft", path=ENV["PATH"]):
        raise ValueError("Falta nft (paquete nftables), necesario para el bloqueo sin VPN.")


def install():
    if os.uname().machine != "x86_64":
        raise ValueError("Solo hay binarios de Nym preparados para Linux x86_64.")
    problem = tun_problem()
    if problem:
        raise ValueError(problem)
    user = panel_user()
    with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
        archive = Path(tmp) / "nym.tar.gz"
        download(archive)
        files = extract(archive, tmp)
        version = run([str(files["nym-vpnd"]), "--version"]).stdout.strip()
        if VERSION.split(".")[0] not in version:
            raise ValueError(f"nym-vpnd no responde como se esperaba: {version[:80]}")
        ensure_group(user)
        ensure_nft()
        changed = False
        for name, path in files.items():
            target = BIN / name
            if not same(path, target):
                shutil.copyfile(path, BIN / f".{name}.new")
                (BIN / f".{name}.new").chmod(0o755)
                (BIN / f".{name}.new").replace(target)
                changed = True
    if not UNIT.exists() or UNIT.read_text() != UNIT_TEXT:
        UNIT.write_text(UNIT_TEXT)
        changed = True
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "enable", "nym-vpnd.service"])
    active = run(["systemctl", "is-active", "--quiet", "nym-vpnd.service"], check=False).returncode == 0
    run(["systemctl", "restart" if changed or not active else "start", "nym-vpnd.service"])
    (STATE / "installed.json").write_text(json.dumps({"version": VERSION, "t": int(time.time())}))
    (STATE / "installed.json").chmod(0o644)
    return f"NymVPN {VERSION} instalado y nym-vpnd en marcha."


def apply_lockdown(on):
    if on:
        ensure_nft()
        run(["nft", "-f", "-"], input=LOCKDOWN_RULES)
    elif shutil.which("nft", path=ENV["PATH"]):
        run(["nft", "delete", "table", "inet", TABLE], check=False)


def lockdown(on):
    apply_lockdown(on)
    (STATE / "lockdown").write_text("1\n" if on else "0\n")
    (STATE / "lockdown").chmod(0o644)
    return ("Bloqueo sin VPN activado: el ASB y el panel solo salen a internet por Nym (la red local sigue abierta)."
            if on else "Bloqueo sin VPN desactivado.")


def boot():
    try:
        on = (STATE / "lockdown").read_text().strip() == "1"
    except OSError:
        on = False
    if on:
        apply_lockdown(True)


def request():
    with (STATE / "request").open() as f:
        raw = f.read(4096)
    try:
        req = json.loads(raw)
    except ValueError:
        return
    if not isinstance(req, dict):
        return
    req_id = str(req.get("id", ""))[:40]
    action = req.get("action")
    if action not in ("install", "lockdown"):
        status(req_id, str(action)[:20], "error", "Acción no válida.")
        return
    status(req_id, action, "running", "Instalando NymVPN…" if action == "install" else "Aplicando el bloqueo…")
    try:
        message = install() if action == "install" else lockdown(req.get("on") is True)
        status(req_id, action, "done", message)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, "stderr", "") or ""
        status(req_id, action, "error", (str(exc) + (" " + detail.strip()[-300:] if detail else ""))[:600])
        raise


if __name__ == "__main__":
    if os.geteuid() != 0:
        sys.exit("Hace falta root.")
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "request":
        request()
    elif cmd == "install":
        print(install())
    elif cmd == "boot":
        boot()
    else:
        sys.exit(__doc__)
