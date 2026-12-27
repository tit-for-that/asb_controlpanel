"""Red → Nym: el cliente NymVPN (nym-vpnd + nym-vpnc 2026.17) para todo el servidor.

El daemon nym-vpnd corre como root (nym-vpnd.service) y el panel le habla con nym-vpnc por su socket:
nym-vpnd deja pasar a root y a los usuarios del grupo nym-vpn, y el ayudante root mete en ese grupo al
usuario del panel. Lo que necesita root de verdad (instalar los binarios y el bloqueo con nftables) se pide al
ayudante (scripts/nym-helper.py) escribiendo en /var/lib/atomic-market-nym/request.

Valores por defecto: dVPN (2 saltos WireGuard), entrada y salida al azar, red local permitida (bypass LAN),
bloqueo sin VPN (kill switch) activado y «asb fuera de Nym» activado: el asb (que solo usa Tor y la red local) sale
directo y el resto del servidor por Nym. Eso lo hace el ayudante root con un cgroup para el asb y la marca de «fuera
del túnel» de nym-vpnd (ver scripts/nym-helper.py); se pide en /var/lib/atomic-market-nym/asb-request.

Nunca dejar a nadie fuera (lo que pasó en v1.0.19-v1.0.21):
- El kill switch es solo nuestro bloqueo (tabla atomic_market_nym). Se pide con el estado completo (sync) cada vez que
  cambia algo, esté Nym activado o no, y la pestaña enseña lo que hay de verdad en nftables (firewall.json del
  ayudante). nym-vpnd, además, bloquea internet por su cuenta (también a root) mientras conecta, sin conexión o en
  error: eso no lo quita el kill switch, solo desconectar; la pestaña lo dice.
- La red local: nym-vpnd deja en la tabla main solo las rutas directas, así que la respuesta a un navegador de otra
  192.168.x se iba por el túnel. Con «Permitir la red local», el ayudante marca con 0x14d todo lo que sale hacia las
  redes privadas (la regla de nym-vpnd que lo mete en el túnel no se aplica a lo marcado, esté donde esté) y pone
  reglas de rutas propias. nym-vpnd añade las suyas sin prioridad y, al reconectar (también al cambiar el DNS), quedan
  por delante de las nuestras: la vigilancia lo ve y el ayudante vuelve a poner las nuestras delante. Antes de
  conectar se comprueba con `nym-vpnc lan get` que nym-vpnd permite la red local; si no se puede comprobar, no se
  conecta.
- Vuelta atrás automática: al conectar o cambiar la configuración con Nym activado, el ayudante programa deshacerlo
  todo en GUARD_SECONDS; el panel lo confirma cuando el navegador le sigue llegando después del cambio (cualquier
  petición de la API con sesión, p. ej. la propia pestaña cada 8 s). Si no llega, se desconecta Nym y se quitan el
  bloqueo y las reglas.

La frase de recuperación solo pasa por la memoria: nym-vpnc la recibe como argumento (no admite otra vía) y la
guarda nym-vpnd en su propio almacén de root. Para borrar otro dispositivo de la cuenta se vuelve a pedir: con
ella se firma la petición a la API de Nym, igual que hace nym-vpnc, y se olvida.
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import random
import re
import secrets
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.request

import i18n

HERE = Path(__file__).resolve().parent
NYMVPNC = os.environ.get("NYM_VPNC", "/usr/local/bin/nym-vpnc")
STATE = Path(os.environ.get("NYM_STATE", "/var/lib/atomic-market-nym"))
UPDATER = Path(os.environ.get("NYM_UPDATER", "/var/lib/atomic-market-updater"))
TUN = Path(os.environ.get("NYM_TUN", "/dev/net/tun"))
PROC = Path(os.environ.get("NYM_PROC", "/proc"))
SETTINGS = HERE / "nym.json"
API = "https://nymvpn.com/api/public/v1"
VERSION = "2026.17.0"
DEFAULTS = {"mode": "dvpn", "entry": "", "exit": "", "allow_lan": True, "killswitch": True, "asb_direct": True,
            "lan_dns": "", "enabled": False, "reverted_seen": 0}
GUARD_SECONDS = 150   # sin confirmación del navegador en este tiempo, el ayudante deshace el cambio
CONFIRM_AFTER = 12    # la confirmación solo vale pasado este tiempo desde el cambio (ya aplicado de verdad)
RESOLV = Path(os.environ.get("NYM_RESOLV", "/etc/resolv.conf"))
ENV = {"LC_ALL": "C", "LANG": "C", "PATH": "/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "NO_COLOR": "1"}
CC = re.compile(r"[A-Z]{2}")
NODE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,64}")
WORDS = (12, 15, 18, 21, 24)
_lock = threading.Lock()
_gw_cache = {}
_setup = {"t": 0.0}
_asb = {"t": 0.0}
_sync = {"t": 0.0}
_confirm = {"t": 0.0}
_route = {}  # «Nueva ruta» en curso o la última: {phase, t, from, to, message}
ROUTE_WAIT = 60       # sin conexión con la ruta nueva en este tiempo, se vuelve a la entrada y salida de los ajustes
ROUTE_GIVEUP = 140    # y, si tampoco conecta, se deja de mirar (la vuelta atrás automática desconecta a los 150 s)


class NymError(Exception):
    pass


def _t(key, **params):
    """Texto de la pestaña Red → Nym en el idioma del panel web (red.srv.nym.*)."""
    return i18n.tr("red.srv.nym." + key, **params)


# ------------------------------------------------------------------ ajustes ---
def settings():
    try:
        s = json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        s = {}
    return {k: (s[k] if type(s.get(k)) is type(v) else v) for k, v in DEFAULTS.items()}


def save_settings(s):
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(s))
    tmp.replace(SETTINGS)


# ----------------------------------------------------------------- nym-vpnc ---
def scrub(text, secret=None):
    """Quita los códigos de color y, si se da, cualquier palabra de la frase."""
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text or "")
    if secret:
        for w in set(secret.split()):
            text = re.sub(rf"\b{re.escape(w)}\b", "•••", text)
    return text


def vpnc(*args, timeout=10, secret=None):
    """(código, salida) de nym-vpnc; código 127 si no está, 124 si no contesta a tiempo."""
    try:
        r = subprocess.run([NYMVPNC, "--table-style", "markdown", *args], capture_output=True, text=True,
                           timeout=timeout, env=ENV, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, _t("vpnc_falta")
    except subprocess.TimeoutExpired:
        return 124, _t("vpnd_tiempo")
    except OSError as exc:
        return 126, str(exc)
    return r.returncode, scrub(r.stdout + ("\n" + r.stderr if r.stderr.strip() else ""), secret).strip()


def link_state():
    """Cómo está Nym en este equipo («connected», «connecting», «error»…), o None si no está instalado."""
    if not os.path.exists(NYMVPNC):
        return None
    code, out = vpnc("status")
    return "unknown" if code else parse_status(out)["state"]


def must(*args, timeout=15, secret=None):
    code, out = vpnc(*args, timeout=timeout, secret=secret)
    if code:
        raise NymError(explain(out))
    return out


def explain(out):
    """Mensaje corto, en el idioma del panel, para los errores habituales de nym-vpnc."""
    if "Failed to create RPC client" in out or "No such file or directory" in out or "Connection refused" in out:
        return _t("vpnd_parado")
    if "Permission denied" in out or "PermissionDenied" in out or "AuthorizationDenied" in out:
        return _t("vpnd_permiso")
    lines = [ln for ln in out.splitlines() if ln.strip()]
    return (lines[0] if lines else _t("vpnc_fallo"))[:300]


def kv(out):
    d = {}
    for ln in out.splitlines():
        k, sep, v = ln.partition(":")
        if sep:
            d[k.strip().lower()] = v.strip()
    return d


def parse_status(out):
    """«State: Connected wg to 1.2.3.4:51820 [ID] → 5.6.7.8:51820 [ID]» → dict."""
    line = next((ln[6:].strip() for ln in out.splitlines() if ln.startswith("State:")), "")
    word = line.split(" ", 1)[0].lower()
    state = {"connected": "connected", "connecting": "connecting", "disconnected": "disconnected",
             "disconnecting": "disconnecting", "error": "error", "offline": "offline"}.get(word, "unknown")
    d = {"state": state, "raw": line[:300]}
    m = re.match(r"(?:Connected|Connecting) (wg|mix) to (\S+) \[([^\]]+)\] → (\S+) \[([^\]]+)\]", line)
    if m:
        d.update(mode="dvpn" if m.group(1) == "wg" else "mixnet", entry_addr=m.group(2), entry_id=m.group(3),
                 exit_addr=m.group(4), exit_id=m.group(5))
    m = re.search(r"try #(\d+)", line)
    if m:
        d["try"] = int(m.group(1))
    if state == "error":
        d["reason"] = line.split(":", 1)[1].strip() if ":" in line else line
    return d


def parse_point(text):
    """Debug de EntryPoint/ExitPoint → «» (al azar), «CC» (país) o «node:ID»."""
    m = re.search(r'two_letter_iso_country_code: "([A-Z]{2})"', text)
    if m:
        return m.group(1)
    m = re.search(r"identity: \"?([1-9A-HJ-NP-Za-km-z]{32,64})", text)
    if m:
        return "node:" + m.group(1)
    return ""


def parse_table(out):
    """Tabla markdown de nym-vpnc → filas (dict por cabecera). Une las líneas partidas de los nombres largos."""
    head, rows = None, []
    for ln in out.splitlines():
        ln = ln.strip()
        if not ln.startswith("|"):
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if head is None:
            head = cells
        elif all(re.fullmatch(r":?-+:?", c) for c in cells if c):
            continue
        elif rows and not cells[0]:
            for h, c in zip(head, cells):
                if c:
                    rows[-1][h] = (rows[-1].get(h, "") + " " + c).strip()
        else:
            rows.append(dict(zip(head, cells)))
    return rows


def parse_gateways(out):
    gws = []
    for r in parse_table(out):
        gid = r.get("ID", "")
        if not NODE.fullmatch(gid):
            continue
        loc = r.get("Location", "")
        m = re.search(r"\[([A-Z]{2})(?:-[A-Z0-9]+)?\]\s*$", loc)
        city = re.sub(r"\s*\[[^\]]*\]\s*$", "", loc).split(",")[0].strip()
        perf = re.match(r"(High|Medium|Low|Offline)", r.get("Performance", ""))
        gws.append({"id": gid, "name": r.get("Name", "")[:80], "city": "" if city == "N/A" else city,
                    "country": m.group(1) if m else "", "score": perf.group(1) if perf else "",
                    "exit_ipv4": r.get("Exit IPv4", "") if re.fullmatch(r"[0-9.]+", r.get("Exit IPv4", "")) else ""})
    return gws


def parse_devices(out):
    devs = []
    for r in parse_table(out):
        did = r.get("Device ID", "")
        if NODE.fullmatch(did):
            devs.append({"id": did, "created": r.get("Created at", ""), "updated": r.get("Updated at", ""),
                         "status": r.get("Status", "")})
    return devs


def parse_summary(out):
    """Lo útil del «account summary» de nym-vpnc (un Debug de Rust): plan, caducidad, dispositivos y uso."""
    def grab(pat, conv=str):
        m = re.search(pat, out)
        return conv(m.group(1)) if m else None
    d = {"active": grab(r"is_active: (true|false)", lambda v: v == "true"),
         "valid_until": grab(r"valid_until_utc: \"?([0-9T:\-+. Z]+?)\"?,"),
         "kind": grab(r"kind: \"?([A-Za-z0-9_]+)"),
         "sub_status": grab(r"subscription: Subscription \{[^}]*?status: \"?([A-Za-z_]+)") or grab(r"\bstatus: \"?([A-Za-z_]+)\"?,"),
         "devices_active": grab(r"devices: [A-Za-z]* ?\{\s*active: (\d+)", int),
         "devices_max": grab(r"devices: [A-Za-z]* ?\{[^}]*?max: (\d+)", int),
         "devices_remaining": grab(r"devices: [A-Za-z]* ?\{[^}]*?remaining: (\d+)", int),
         "used_gb": grab(r"used_?[gG][bB]: (\d+)", int), "limit_gb": grab(r"limit_?[gG][bB]: (\d+)", int)}
    if d["valid_until"] and d["valid_until"].isdigit():
        d["valid_until"] = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(d["valid_until"])))
    return d


# -------------------------------------------------------------- ayudante root ---
def helper_ready():
    return os.access(STATE / "request", os.W_OK)


def helper_job():
    try:
        job = json.loads((STATE / "status.json").read_text())
    except (OSError, ValueError):
        return {}
    if job.get("phase") == "running" and time.time() - job.get("t", 0) > 960:
        job = dict(job, phase="error", message=_t("interrumpida"))
    return job


def job_public():
    """El último trabajo del ayudante para la pestaña, con su mensaje en el idioma del panel web."""
    job = helper_job()
    return dict(job, message=helper_text(job["message"])) if isinstance(job.get("message"), str) else job


# Mensajes del ayudante root (scripts/nym-helper.py, en español: status.json y revert.json) → red.srv.nym.helper.*.
# Cada patrón cubre el principio del mensaje; lo que venga detrás (salida de un programa) se deja tal cual.
_HELPER_MSGS = [(re.compile(rx), key) for rx, key in (
    (r"Instalando NymVPN…", "instalando"), (r"Aplicando el bloqueo…", "bloqueo"), (r"Aplicando la red de Nym…", "red"),
    (r"Acción no válida\.", "accion"), (r"NymVPN (?P<v>\S+) instalado y nym-vpnd en marcha\.", "instalado"),
    (r"Red de Nym al día\.", "al_dia"), (r" ?Vuelta atrás automática en (?P<s>\d+) s si el navegador no confirma\.", "vuelta"),
    (r"El navegador no confirmó el cambio a tiempo\.", "no_confirmo"),
    (r"El usuario del panel guardado no es válido\.", "usuario"),
    (r"El paquete de Nym descargado no coincide con su SHA-256: no se instala\.", "sha"),
    (r"El paquete de Nym contiene entradas inesperadas\.", "entradas"),
    (r"Al paquete de Nym le faltan nym-vpnd o nym-vpnc\.", "faltan"),
    (r"Falta nft \(paquete nftables\), necesario para el bloqueo sin VPN\.", "nft"),
    (r"Solo hay binarios de Nym preparados para Linux x86_64\.", "x86"),
    (r"nym-vpnd no responde como se esperaba: ", "version"),
    (r"No se pudo añadir la regla de rutas para (?P<net>\S+)\.", "regla"),
    (r"No se puede abrir /dev/net/tun \((?P<error>[^)]*)\)\. ", "tun_abrir"),
    (r"Falta el dispositivo /dev/net/tun\. .*?y reinicia el LXC\.", "tun"),
)]


def helper_text(msg):
    """Un mensaje del ayudante root en el idioma del panel web; lo que no se reconoce, tal cual."""
    if not msg or i18n.current() == "es":
        return msg
    out, rest = [], str(msg)
    while rest:
        for rx, key in _HELPER_MSGS:
            m = rx.match(rest)
            if m:
                out.append((" " if rest.startswith(" ") else "") + _t("helper." + key, **m.groupdict()))
                rest = rest[m.end():]
                break
        else:
            out.append(rest)
            break
    return "".join(out)


def auto_setup():
    """En el paquete del LXC el actualizador del panel corre como root y prepara el ayudante cuando se le pide."""
    return not Path("/.dockerenv").exists() and os.access(UPDATER / "request", os.W_OK)


def setup_report():
    """Último intento del actualizador de preparar el ayudante: {ok, t, message} o {}."""
    try:
        r = json.loads((UPDATER / "nym-setup.json").read_text())
        return r if isinstance(r, dict) else {}
    except (OSError, ValueError):
        return {}


def update_busy(now, base=None):
    """¿Hay una actualización pedida o en curso? Entonces no se pisa su solicitud."""
    base = base or UPDATER
    req, st = base / "request", base / "status.json"
    try:
        if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", (req.read_text()[:64].split() or [""])[0]):
            return False
        if now - req.stat().st_mtime > 960:
            return False
        job = json.loads(st.read_text())
        return job.get("phase") in ("downloading", "applying") or req.stat().st_mtime > st.stat().st_mtime
    except (OSError, ValueError, AttributeError):
        return True


def ask_setup(now=None):
    """Si falta el ayudante, pide al actualizador (root) que lo prepare. Como mucho una vez por minuto."""
    now = time.time() if now is None else now
    if helper_ready() or not auto_setup() or now - _setup["t"] < 60 or update_busy(now):
        return False
    try:
        (UPDATER / "request").write_text("nym\n")
    except OSError:
        return False
    _setup["t"] = now
    return True


def setup_loop(waits=(20, 100, 480, 1800)):
    """Al arrancar (p. ej. justo después de actualizar), deja preparado el ayudante sin que nadie toque nada."""
    for w in waits:
        time.sleep(w)
        if helper_ready() or not auto_setup():
            return
        ask_setup()


def ask_helper(action, **extra):
    if not helper_ready():
        raise NymError(_t("ayudante_no_listo"))
    req_id = secrets.token_hex(8)
    (STATE / "request").write_text(json.dumps({"action": action, "id": req_id, **extra}) + "\n")
    return req_id


def lockdown_applied():
    try:
        return (STATE / "lockdown").read_text().strip() == "1"
    except OSError:
        return False


def read_state(name):
    try:
        d = json.loads((STATE / name).read_text()[:8192])
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def firewall():
    """Lo que el ayudante vio de verdad en nftables y en las reglas de rutas: {t, lockdown, lan_rules, nym, …}."""
    return read_state("firewall.json")


def desired(s=None):
    """El bloqueo, solo con Nym activado. Las reglas de la red local, siempre que se permita la red local: sin Nym
    no cambian nada (la tabla del túnel está vacía y main es lo de siempre) y así ya están puestas si nym-vpnd conecta
    por su cuenta (conexión automática al arrancar o tras reinstalar el cliente) antes de que el panel lo sepa."""
    s = s or settings()
    return {"lockdown": s["enabled"] and s["killswitch"], "lan": s["allow_lan"]}


def guard():
    """La vuelta atrás pendiente ({token, t, deadline, kind}) o {} si no hay."""
    g = read_state("guard.json")
    return g if isinstance(g.get("token"), str) else {}


def sync(guard_kind=None, wait=0, sleep=None):
    """Pide al ayudante el estado completo (bloqueo y red local según los ajustes) y, si se da guard_kind, una vuelta
    atrás automática. Con wait espera a que lo aplique (y falla si no puede)."""
    sleep = sleep or time.sleep
    want = desired()
    pending = guard()
    token = secrets.token_hex(8) if guard_kind else pending.get("token", "")
    if guard_kind and not os.access(STATE / "confirm", os.W_OK):
        raise NymError(_t("ayudante_version"))
    req_id = ask_helper("sync", lockdown=want["lockdown"], lan=want["lan"], guard=token,
                        guard_seconds=GUARD_SECONDS, guard_kind=guard_kind or pending.get("kind", "config"))
    _sync["t"] = time.time()
    end = time.time() + wait
    while wait and time.time() < end:
        job = helper_job()
        if job.get("id") == req_id and job.get("phase") == "done":
            return req_id
        if job.get("id") == req_id and job.get("phase") == "error":
            raise NymError(_t("ayudante_error", error=helper_text(str(job.get("message", ""))[:300])))
        sleep(0.25)
    if wait:
        raise NymError(_t("ayudante_sin_respuesta"))
    return req_id


def try_confirm(now=None, status_fn=None):
    """Confirma la vuelta atrás pendiente si el cambio ya está aplicado (y, si era conectar, Nym ya está conectado).
    Se llama con cada petición del navegador: que llegue es la prueba de que no se ha quedado fuera."""
    now = time.time() if now is None else now
    if not (STATE / "guard.json").exists() or now - _confirm["t"] < 3:
        return False
    g = guard()
    if not g or read_state("confirm").get("token") == g["token"] or now - g.get("t", now) < CONFIRM_AFTER:
        return False
    _confirm["t"] = now
    if g.get("kind") == "connect":
        code, out = (status_fn or (lambda: vpnc("status", timeout=6)))()
        if code or parse_status(out)["state"] != "connected":
            return False
    try:
        (STATE / "confirm").write_text(json.dumps({"token": g["token"], "t": int(now)}) + "\n")
    except OSError:
        return False
    return True


def browser_seen():
    """Gancho de panel.py para cada GET de la API con sesión."""
    try:
        try_confirm()
    except Exception as exc:  # noqa: BLE001 - nunca debe romper una petición
        print(f"Nym (confirmación): {exc}", flush=True)


def reverted():
    """Si el ayudante deshizo un cambio sin confirmar, el panel lo apunta (Nym desactivado) y lo cuenta una vez."""
    r = read_state("revert.json")
    t = r.get("t") if isinstance(r.get("t"), int) else 0
    if not t:
        return None
    s = settings()
    if t > s["reverted_seen"]:
        save_settings(dict(s, enabled=False, reverted_seen=t))
    return {"t": t, "reason": helper_text(str(r.get("reason", ""))[:200])}


def lan_dns_suggest():
    """Servidores DNS de la red local que tiene ahora el equipo (para proponerlos)."""
    try:
        lines = RESOLV.read_text()[:8192].splitlines()
    except OSError:
        return ""
    out = []
    for ln in lines:
        parts = ln.split()
        if len(parts) >= 2 and parts[0] == "nameserver":
            try:
                ip = ipaddress.ip_address(parts[1])
            except ValueError:
                continue
            if ip.is_private and not ip.is_loopback and str(ip) not in out:
                out.append(str(ip))
    return " ".join(out[:3])


def check_lan_dns(value):
    ips = str(value or "").replace(",", " ").split()
    if len(ips) > 3:
        raise NymError(_t("dns_max"))
    for v in ips:
        try:
            ip = ipaddress.ip_address(v)
        except ValueError:
            raise NymError(_t("dns_no_ip", valor=v[:40])) from None
        if not ip.is_private or ip.is_loopback:
            raise NymError(_t("dns_no_lan", valor=v))
    return " ".join(ips)


def tun_ok():
    return TUN.exists()


def installed_version():
    try:
        return json.loads((STATE / "installed.json").read_text()).get("version")
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------ asb fuera de Nym ---
def asb_ready():
    return os.access(STATE / "asb-request", os.W_OK)


def asb_applied():
    try:
        return (STATE / "asb_direct").read_text().strip() == "1"
    except OSError:
        return False


def asb_report():
    try:
        r = json.loads((STATE / "asb-direct.json").read_text())
        return r if isinstance(r, dict) else {}
    except (OSError, ValueError):
        return {}


def asb_want(s=None):
    """«atomic_xmr fuera de Nym» con el cliente instalado, esté Nym conectado o no: así el atomic_xmr siempre nace en
    asb-direct (el cgroup de un socket se fija al crearlo) y sus conexiones ya llevan la marca cuando Nym conecta.
    Sin Nym, la marca no cambia nada."""
    s = s or settings()
    return bool(s["asb_direct"]) and os.path.exists(NYMVPNC)


def ask_asb(on):
    """Pide al ayudante que saque el asb de Nym (o lo vuelva a meter). Sin ayudante no hace nada."""
    if not asb_ready():
        return False
    (STATE / "asb-request").write_text(json.dumps({"on": bool(on), "t": int(time.time())}) + "\n")
    _asb["t"] = time.time()
    return True


# Nombres del proceso del maker: atomic_xmr desde v1.0.24; asb antes (y el oficial de una instalación a mano).
ASB_NAMES = ("atomic_xmr", "asb")
ASB_LAUNCHERS = ("/deploy/atomic_xmr-start", "/deploy/asb-start")


def is_asb(argv):
    """Igual que en el ayudante: el maker («atomic_xmr … start», o «asb … start» de antes del cambio de nombre o de una
    instalación a mano) o su lanzador (atomic_xmr-start, o asb-start) antes de su exec."""
    if not argv:
        return False
    if os.path.basename(argv[0]) in ASB_NAMES and "start" in argv[1:]:
        return True
    return (os.path.basename(argv[0]) in ("sh", "dash", "bash") and len(argv) > 1
            and argv[1].endswith(ASB_LAUNCHERS))


def asb_procs():
    """[(pid, ¿en el cgroup asb-direct?)] de los procesos del asb de este usuario."""
    out = []
    try:
        entries = list(PROC.iterdir())
    except OSError:
        return out
    for d in entries:
        if not d.name.isdigit():
            continue
        try:
            if d.stat().st_uid != os.getuid():
                continue
            argv = [a.decode(errors="replace") for a in (d / "cmdline").read_bytes().split(b"\0") if a]
            if not is_asb(argv):
                continue
            cg = next((ln[3:].strip() for ln in (d / "cgroup").read_text().splitlines() if ln.startswith("0::")), "")
        except OSError:
            continue
        out.append((int(d.name), os.path.basename(cg) == "asb-direct"))
    return out


def asb_check(now=None, connected=None):
    """Vigilancia (cada minuto): que el ayudante tenga lo que pide la configuración, que el asb esté en su cgroup
    (p. ej. tras reiniciarlo en una instalación con systemd, donde no hay asb-start) y que se haya comprobado el
    túnel dividido de nym-vpnd con Nym conectado. Como mucho una petición por minuto."""
    now = time.time() if now is None else now
    if not asb_ready() or now - _asb["t"] < 60:
        return False
    want = asb_want()
    need = want != asb_applied()
    if want and not need:
        need = any(not direct for _, direct in asb_procs())
    if want and not need:
        rep = asb_report()
        if rep.get("nym_split") is not True:
            if connected is None:
                code, out = vpnc("status", timeout=6)
                connected = not code and parse_status(out)["state"] == "connected"
            need = connected and now - rep.get("t", 0) > (60 if rep.get("nym_split") is None else 600)
    if not need:
        return False
    return ask_asb(want)


def net_check(now=None, live_lan=None, live=None):
    """Vigilancia (cada minuto): que el bloqueo y las reglas de la red local sean lo que piden los ajustes (si no, o si
    hace rato que el ayudante no lo mira, se le vuelve a pedir) y que nym-vpnd siga permitiendo la red local."""
    now = time.time() if now is None else now
    if not helper_ready():
        return False
    s = settings()
    if s["enabled"] and s["allow_lan"] and os.path.exists(NYMVPNC):
        if live_lan is None:
            code, out = vpnc("lan", "get", timeout=6)
            live_lan = kv(out).get("local network policy") if not code else None
        if live_lan == "block":
            vpnc("lan", "set", "allow", timeout=10)
    if now - _sync["t"] < 60:
        return False
    fw, want = firewall(), desired(s)
    stale = now - fw.get("t", 0) > 300
    wrong = (fw.get("lockdown") != want["lockdown"] or (fw.get("lan_rules", 0) >= 4) != want["lan"]
             or (fw.get("lan_rules", 0) > 0 and not want["lan"]))
    if want["lan"] and not (stale or wrong):
        # Nym reconectó: sus reglas por delante de las nuestras o rutas del túnel nuevas que no deben llevar la marca.
        live = lan_live() if live is None else live
        if live is not None:
            ipv4_tunnel = [n for n in fw.get("lan_tunnel", []) if ":" not in n]
            wrong = not live["order"] or sorted(live["tunnel"]) != sorted(ipv4_tunnel) or fw.get("lan_order") is False
    if not (stale or wrong):
        return False
    sync()
    return True


def ip_json(*args):
    try:
        r = subprocess.run(["ip", "-j", *args], capture_output=True, text=True, timeout=10,
                           env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
        data = json.loads(r.stdout or "[]") if not r.returncode else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return data if isinstance(data, list) else None


def lan_live(ip=ip_json):
    """Lo que el panel ve sin root (cada minuto, más a menudo que el informe del ayudante): si las reglas de nym-vpnd
    han quedado por delante de las nuestras (pasa en cada reconexión: el kernel les da la prioridad de la primera regla
    menos uno) y las rutas concretas de la tabla del túnel en la red local (las que la marca no toca). None si no se
    puede mirar."""
    rules, routes = ip("-4", "rule", "show"), ip("-4", "route", "show", "table", "333")
    if rules is None or routes is None:
        return None
    nym = [r.get("priority", 0) for r in rules if isinstance(r, dict) and "dst" not in r
           and (r.get("table") == "333" or (r.get("table") == "main" and r.get("suppress_prefixlen") == 0))]
    mine = [r.get("priority", 0) for r in rules if isinstance(r, dict) and "dst" in r
            and r.get("table") in ("333", "main") and r.get("src") == "all"]
    lan = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")]
    tunnel = []
    for r in routes:
        try:
            net = ipaddress.ip_network(r.get("dst", ""), strict=False) if isinstance(r, dict) else None
        except ValueError:
            continue
        if net and any(net.version == n.version and net.subnet_of(n) for n in lan):
            tunnel.append(net)
    return {"order": not (nym and mine) or max(mine) < min(nym),
            "tunnel": [str(n) for n in ipaddress.collapse_addresses(tunnel)]}


def asb_loop(every=20):
    while True:
        time.sleep(every)
        for check in (net_check, asb_check, restart_loop_tick):
            try:
                check()
            except Exception as exc:  # noqa: BLE001 - la vigilancia no debe morir
                print(f"Nym ({check.__name__}): {exc}", flush=True)


def asb_state(s):
    rep = asb_report()
    procs = asb_procs()
    return {"ready": asb_ready(), "want": asb_want(s), "applied": asb_applied(), "report": rep,
            "running": bool(procs), "direct": bool(procs) and all(d for _, d in procs),
            "restart": restart_public(text=True)}


def tor_route(s=None, rep=None, procs=None):
    """Para la tarjeta de Tor de Estado: ¿sale el Tor del atomic_xmr por Nym o directo? None sin Nym activado."""
    s = s or settings()
    if not s.get("enabled"):
        return None
    rep = asb_report() if rep is None else rep
    procs = asb_procs() if procs is None else procs
    r = restart_public()
    out = {"direct": False, "restart": r}
    tr = i18n.tr
    if not asb_want(s):
        out["text"] = tr("estado.srv.ruta.off")
    elif rep.get("errors"):
        out["text"] = tr("estado.srv.ruta.errores", errores="; ".join(map(str, rep["errors"]))[:300])
    elif rep.get("nym_split") is False:
        out["text"] = tr("estado.srv.ruta.sin_split")
    elif procs and not all(d for _, d in procs):
        out["text"] = tr("estado.srv.ruta.cgroup")
    elif not rep.get("applied") or (rep.get("table") is not None and not rep.get("table")):
        out["text"] = tr("estado.srv.ruta.marca")
    else:
        out.update(direct=True, text=tr("estado.srv.ruta.directo"))
    if r and r.get("notice"):
        out["text"] += " " + notice_text(r["notice"])
    return out


def notice_text(notice):
    """El aviso de reinicio pendiente en el idioma del panel web (se guarda en español)."""
    if notice == SWAP_NOTICE:
        return i18n.tr("estado.srv.ruta.swap_notice")
    if notice.startswith(RESTART_FAIL):
        return i18n.tr("estado.srv.ruta.restart_fail", error=notice[len(RESTART_FAIL):])
    return notice


# ------------------------------------------------- reinicio tras cambiar Nym ---
# Al cambiar Nym con el atomic_xmr en marcha (conectar, desconectar, reconectar, «Nueva ruta», cambiar la
# configuración, o nym-vpnd que reconecta solo), las conexiones que arti ya tenía abiertas cambian de camino a mitad:
# las abiertas sin Nym salen por el túnel con la IP de la red local (y al revés), nadie las contesta y arti se queda
# atascado («Circuit took too long to build», la .onion no responde) aunque se vuelva atrás. Al reiniciar, arti abre
# conexiones nuevas por el camino de ahora. Por eso, cuando el cambio se asienta, el panel reinicia el atomic_xmr:
# nunca con swaps sin terminar (se espera a que acaben) ni si está detenido a mano.
RESTART_SETTLE = 20      # segundos sin más cambios antes de reiniciar
RESTART_COOLDOWN = 600   # los cambios que no hace el panel (nym-vpnd reconecta solo): como mucho un reinicio cada 10 min
_restart = {"pending": None, "since": 0.0, "auto": False, "last": 0.0, "notice": "", "result": None}
_watch = {"key": None}
restart_hook = None      # panel.py: () -> (código, mensaje); código: ok | held | down | swaps | error
SWAP_NOTICE = ("Reinicia el atomic_xmr cuando termine el swap: Tor puede quedarse atascado tras cambiar Nym. "
               "Se reinicia solo en cuanto no haya swaps sin terminar.")
RESTART_FAIL = "No se pudo reiniciar el atomic_xmr tras cambiar Nym: "


def want_restart(reason, auto=False, now=None):
    """Apunta que hay que reiniciar el atomic_xmr cuando el cambio de Nym se asiente."""
    now = time.time() if now is None else now
    if _restart["pending"] is None:
        _restart.update(pending=reason, auto=auto)
    elif not auto:
        _restart.update(pending=reason, auto=False)
    _restart["since"] = now  # se espera a que se asiente el último cambio


def restart_public(text=False):
    """Reinicio pendiente o el último. text: el aviso en el idioma del panel web (se guarda en español)."""
    if _restart["pending"] is None and not _restart["result"]:
        return None
    notice = notice_text(_restart["notice"]) if text and _restart["notice"] else _restart["notice"]
    out = {"pending": _restart["pending"], "notice": notice, "last": _restart["last"] or None}
    if _restart["result"]:
        out["result"] = _restart["result"]
    return out


def proc_start(pid, proc=None):
    """Hora (epoch) a la que arrancó el proceso, de /proc (None si no se puede leer)."""
    proc = proc or PROC
    try:
        fields = (proc / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
        btime = next(int(ln.split()[1]) for ln in (proc / "stat").read_text().splitlines() if ln.startswith("btime "))
        return btime + int(fields[19]) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


def asb_fresh_since(t):
    """True si no hay atomic_xmr en marcha o todos arrancaron después de t (ya tienen conexiones nuevas)."""
    starts = [proc_start(pid) for pid, _ in asb_procs()]
    return all(x is not None and x > t + 1 for x in starts)


def nym_key(st):
    """Lo que, si cambia, rompe las conexiones abiertas: conectado y por qué entrada/salida, o no conectado. None
    mientras conecta o desconecta (no se ha asentado)."""
    state = st.get("state")
    if state in ("connecting", "disconnecting"):
        return None
    if state == "connected":
        return ("connected", st.get("entry_id"), st.get("exit_id"))
    return ("down",)


def nym_watch(st, now=None):
    """Vigilancia: nym-vpnd conecta, se cae o reconecta por su cuenta → reinicio (con enfriamiento)."""
    key = nym_key(st)
    if key is None:
        return False
    prev, _watch["key"] = _watch["key"], key
    if prev is not None and prev != key:
        want_restart("Nym cambió solo: " + ("conectado" if key[0] == "connected" else "sin conexión"), auto=True,
                     now=now)
        return True
    return False


def restart_tick(st=None, now=None):
    """Reinicia el atomic_xmr si toca. Devuelve lo que ha hecho (None si nada)."""
    now = time.time() if now is None else now
    if _restart["pending"] is None or restart_hook is None:
        return None
    if now - _restart["since"] < RESTART_SETTLE:
        return None
    if _restart["auto"] and now - _restart["last"] < RESTART_COOLDOWN:
        return None
    if st is None:
        code, out = vpnc("status", timeout=6) if os.path.exists(NYMVPNC) else (1, "")
        st = parse_status(out) if not code else {"state": "unknown"}
    if st.get("state") in ("connecting", "disconnecting"):
        return None
    reason = _restart["pending"]
    if asb_fresh_since(_restart["since"]):
        _restart.update(pending=None, notice="")
        return "fresh"
    try:
        code, msg = restart_hook()
    except Exception as exc:  # noqa: BLE001 - la vigilancia no debe morir
        code, msg = "error", str(exc)
    if code == "swaps":
        _restart["notice"] = SWAP_NOTICE
        _restart["result"] = {"t": int(now), "code": code, "message": msg}
        return code
    if code == "error":
        _restart["notice"] = RESTART_FAIL + str(msg)[:200]
        _restart["result"] = {"t": int(now), "code": code, "message": str(msg)[:300]}
        _restart["since"] = now  # se reintenta pasado RESTART_SETTLE
        return code
    _restart.update(pending=None, notice="", result={"t": int(now), "code": code, "message": msg, "reason": reason})
    if code == "ok":
        _restart["last"] = now
        log_change({"nym": "reinicio del atomic_xmr", "motivo": reason})
    return code


def moved_check():
    """El ayudante movió a asb-direct un atomic_xmr ya en marcha: sus conexiones de antes no llevan la marca. Con Nym
    activado, se reinicia (como tras un cambio de Nym)."""
    pids = asb_report().get("moved_running")
    if not isinstance(pids, list) or not settings().get("enabled"):
        return False
    alive = {pid for pid, _ in asb_procs()}
    if any(p in alive for p in pids if isinstance(p, int)) and _restart["pending"] is None:
        want_restart("el atomic_xmr se pasó a asb-direct ya en marcha")
        return True
    return False


def restart_loop_tick(now=None):
    now = time.time() if now is None else now
    st = {"state": "unknown"}
    if os.path.exists(NYMVPNC):
        code, out = vpnc("status", timeout=6)
        st = parse_status(out) if not code else {"state": "unknown"}
        if not code:
            nym_watch(st, now)
    moved_check()
    return restart_tick(st, now)


# -------------------------------------------------------------------- estado ---
def state():
    rev = reverted()
    s = settings()
    d = {"settings": s, "defaults": DEFAULTS, "helper": helper_ready(), "job": job_public(),
         "tun": tun_ok(), "docker": Path("/.dockerenv").exists(), "version": VERSION,
         "installed": os.path.exists(NYMVPNC), "installed_version": installed_version(),
         "lockdown": lockdown_applied(), "daemon": False, "auto_setup": auto_setup(), "asb": asb_state(s),
         "firewall": firewall(), "desired": desired(s), "reverted": rev, "lan_dns_suggest": lan_dns_suggest(),
         "guard_seconds": GUARD_SECONDS, "route": route_public()}
    g = guard()
    if g:
        d["guard"] = {"kind": g.get("kind"), "remaining": max(0, int(g.get("deadline", 0) - time.time())),
                      "confirmed": read_state("confirm").get("token") == g["token"]}
    # Que lo que se enseña de nftables sea reciente: con la pestaña abierta, como mucho cada 30 s.
    if d["helper"] and time.time() - d["firewall"].get("t", 0) > 30 and time.time() - _sync["t"] > 30:
        try:
            sync()
        except (OSError, NymError):
            pass
    if not d["helper"] and not d["docker"]:
        ask_setup()
        report = setup_report()
        d["preparing"] = bool(_setup["t"]) and time.time() - _setup["t"] < 120 and report.get("t", 0) < _setup["t"]
        if report.get("ok") is False and not d["preparing"]:
            d["setup_error"] = str(report.get("message") or _t("error_desconocido"))[:300]
    if not d["installed"]:
        return d
    code, out = vpnc("status", timeout=6)
    if code:
        d["error"] = explain(out)
        return d
    d["daemon"] = True
    d["status"] = parse_status(out)
    cfg = {}
    for args in (("lan", "get"), ("tunnel", "get"), ("gateway", "get"), ("auto-connect", "get"),
                 ("account", "get"), ("device", "get"), ("dns", "custom", "get")):
        c, o = vpnc(*args, timeout=6)
        if not c:
            cfg.update(kv(o))
            if args[0] == "dns":
                cfg["dns servers"] = " ".join(m.group(0) for m in re.finditer(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", o))
    d["live"] = {"allow_lan": cfg.get("local network policy") == "allow" if "local network policy" in cfg else None,
                 "mode": ("dvpn" if cfg["two-hop"] == "on" else "mixnet") if "two-hop" in cfg else None,
                 "entry": parse_point(cfg.get("entry point", "")), "exit": parse_point(cfg.get("exit point", "")),
                 "auto_connect": cfg.get("auto-connect") == "on" if "auto-connect" in cfg else None,
                 "lan_dns": (cfg.get("dns servers", "") if cfg.get("custom dns") == "enabled" else "")
                 if "custom dns" in cfg else None}
    acc = cfg.get("account identity", "")
    d["account"] = {"id": acc if acc and acc != "unset" else None, "state": cfg.get("account state", ""),
                    "device": cfg.get("device identity")}
    return d


def gateways(mode="dvpn", force=False):
    """Listas de nodos para elegir entrada y salida: {entry: [...], exit: [...]} (caché de 10 min)."""
    types = ("wg", "wg") if mode != "mixnet" else ("mixnet-entry", "mixnet-exit")
    res = {}
    for side, t in zip(("entry", "exit"), types):
        hit = _gw_cache.get(t)
        if force or not hit or time.time() - hit[0] > 600:
            code, out = vpnc("gateway", "list", t, timeout=40)
            if code:
                return {"error": explain(out), "entry": [], "exit": []}
            hit = _gw_cache[t] = (time.time(), parse_gateways(out))
        res[side] = hit[1]
    return res


def account_info():
    """Plan y dispositivos de la cuenta (preguntan a la API de Nym a través del daemon)."""
    code, out = vpnc("account", "summary", timeout=25)
    d = {"summary": parse_summary(out) if not code else None, "summary_error": explain(out) if code else None}
    code, out = vpnc("device", "list", timeout=25)
    d["devices"] = parse_devices(out) if not code else []
    d["devices_error"] = explain(out) if code else None
    code, out = vpnc("device", "get", timeout=6)
    d["this_device"] = kv(out).get("device identity") if not code else None
    return d


# ------------------------------------------------------------------ acciones ---
def check_point(value, label):
    value = str(value or "").strip()
    if value and not CC.fullmatch(value) and not (value.startswith("node:") and NODE.fullmatch(value[5:])):
        raise NymError(_t("punto_no_valido", punto=label))
    return value


def point_args(side, value):
    if not value:
        return [f"--{side}-random"]
    if value.startswith("node:"):
        return [f"--{side}-id", value[5:]]
    return [f"--{side}-country", value]


def apply_config(s, route=None):
    """Los ajustes en nym-vpnd. Con route=(entrada, salida) se fijan esos dos nodos en vez de los de los ajustes."""
    must("lan", "set", "allow" if s["allow_lan"] else "block")
    must("tunnel", "set", "--two-hop", "on" if s["mode"] == "dvpn" else "off")
    points = ["--entry-id", route[0], "--exit-id", route[1]] if route else \
        [*point_args("entry", s["entry"]), *point_args("exit", s["exit"])]
    must("gateway", "set", *points)
    if s["allow_lan"] and s["lan_dns"]:
        must("dns", "custom", "set", *[a for ip in s["lan_dns"].split() for a in ("--plain", ip)])
        must("dns", "custom", "enable")
    else:
        code, out = vpnc("dns", "custom", "get", timeout=6)
        if not code and kv(out).get("custom dns") == "enabled":
            must("dns", "custom", "disable")


def verify_lan(s):
    """Con «Permitir la red local», que nym-vpnd lo tenga de verdad; si no se puede comprobar, no se sigue."""
    if not s["allow_lan"]:
        return
    code, out = vpnc("lan", "get", timeout=6)
    if code or kv(out).get("local network policy") != "allow":
        raise NymError(_t("lan_sin_comprobar"))


BLOCKING = ("connecting", "error", "offline", "disconnecting")


def config(data):
    s = settings()
    mode = data.get("mode", s["mode"])
    if mode not in ("dvpn", "mixnet"):
        raise NymError(_t("modo_no_valido"))
    new = dict(s, mode=mode, entry=check_point(data.get("entry", s["entry"]), _t("entrada")),
               exit=check_point(data.get("exit", s["exit"]), _t("salida")),
               allow_lan=bool(data.get("allow_lan", s["allow_lan"])),
               killswitch=bool(data.get("killswitch", s["killswitch"])),
               asb_direct=bool(data.get("asb_direct", s["asb_direct"])),
               lan_dns=check_lan_dns(data.get("lan_dns", s["lan_dns"])))
    msgs, st, kind = [], {"state": "disconnected"}, None
    daemon = os.path.exists(NYMVPNC) and not vpnc("status", timeout=6)[0]
    keys = ("mode", "entry", "exit", "allow_lan", "killswitch", "lan_dns")
    if new["enabled"] and helper_ready() and any(new[k] != s[k] for k in keys):
        kind = "config"
    if daemon:
        save_settings(new)  # antes de tocar nada: la vuelta atrás y la vigilancia ya ven lo nuevo
        if kind:
            sync(guard_kind=kind, wait=8)
        _route.clear()  # vuelven la entrada y la salida de los ajustes
        apply_config(new)
        st = parse_status(must("status"))
        if st["state"] in ("connected", "connecting") and (new["mode"], new["entry"], new["exit"]) != (s["mode"], s["entry"], s["exit"]):
            must("reconnect")
            msgs.append(_t("reconectando"))
    else:
        msgs.append(_t("al_conectar"))
    save_settings(new)
    if helper_ready() and not (daemon and kind):
        sync()  # el bloqueo y las reglas, siempre según los ajustes (también con Nym desactivado: quita lo que sobre)
    if asb_want(new) != asb_applied():
        ask_asb(asb_want(new))
    if daemon and st["state"] in ("connected", "connecting") and (
            kind or new["asb_direct"] != s["asb_direct"]):
        want_restart("Configuración de Nym")
    if kind and daemon:
        msgs.append(_t("guard_config", s=GUARD_SECONDS))
    if not new["killswitch"] and st["state"] in BLOCKING:
        msgs.append(_t("ojo_bloqueo"))
    return {"ok": True, "message": " ".join([_t("guardada")] + msgs)}


def connect():
    s = settings()
    if not os.path.exists(NYMVPNC):
        raise NymError(_t("instala_primero"))
    if not tun_ok():
        raise NymError(_t("sin_tun"))
    if not helper_ready():
        raise NymError(_t("ayudante_conectar"))
    _route.clear()
    apply_config(s)
    verify_lan(s)
    save_settings(dict(s, enabled=True))
    try:
        sync(guard_kind="connect", wait=8)  # bloqueo, reglas de la red local y vuelta atrás, antes de conectar
        must("auto-connect", "set", "on")
        must("connect", timeout=20)
    except Exception:
        vpnc("auto-connect", "set", "off", timeout=10)
        vpnc("disconnect", timeout=20)
        save_settings(dict(settings(), enabled=False))
        try:
            sync()
        except (OSError, NymError):
            pass
        raise
    ask_asb(asb_want(s))
    want_restart("Conectar Nym")
    return {"ok": True, "message": _t("conectando", s=GUARD_SECONDS)}


# ------------------------------------------------------------- nueva ruta ---
# Como la «nueva identidad» de Tor: Nym vuelve a conectar por otra entrada y otra salida, elegidas al azar entre los
# nodos en línea y sin repetir ninguno de los de la ruta actual. nym-vpnc no sabe excluir nodos («--entry-random»
# podría repetir), así que el panel elige los dos con «gateway list» y los fija con «gateway set --entry-id/--exit-id»
# hasta el próximo «Conectar» o «Guardar» (que vuelven a poner la entrada y la salida de los ajustes). Lo demás es
# como al conectar: modo, red local, DNS y bloqueo de los ajustes, y vuelta atrás automática pedida al ayudante antes
# de reconectar (si el navegador deja de llegar al panel, se desconecta solo). Al quedar conectado, el ayudante vuelve
# a poner nuestras reglas de rutas por delante de las que nym-vpnd añade al reconectar.
def route_public():
    """La «Nueva ruta» en curso o la última, con su mensaje en el idioma del panel web."""
    r = {k: v for k, v in _route.items() if k in ("phase", "t", "from", "to")}
    if _route.get("msg"):
        key, params = _route["msg"]
        r["message"] = _t(key, **params)
    if r.get("phase") == "running":
        r["elapsed"] = int(time.time() - r.get("t", 0))
    return r or None


def log_change(entry):
    """Una línea en backups/cambios.log, como el resto de cambios del panel."""
    try:
        (HERE / "backups").mkdir(mode=0o700, exist_ok=True)
        with open(HERE / "backups" / "cambios.log", "a") as fh:
            fh.write(json.dumps(dict(entry, fecha=time.strftime("%Y%m%d-%H%M%S"))) + "\n")
    except OSError as exc:
        print(f"Nym (cambios.log): {exc}", flush=True)


def pick_route(s, current, gws, rng):
    """(entrada, salida) al azar: nodos en línea (mejor los de rendimiento alto o medio), ninguno de la ruta actual y
    distintos entre sí. Si los ajustes piden un país, dentro de ese país."""
    used = {current.get("entry_id"), current.get("exit_id")} - {None, ""}

    def pool(side, label):
        nodes = [g for g in gws.get(side, []) if g["id"] not in used and g.get("score") != "Offline"]
        if CC.fullmatch(s[side]):
            nodes = [g for g in nodes if g.get("country") == s[side]]
            if not nodes:
                raise NymError(_t("sin_nodo_pais_" + side, pais=s[side]))
        good = [g for g in nodes if g.get("score") in ("High", "Medium")]
        return good or nodes
    entries, exits = pool("entry", "entry"), pool("exit", "exit")
    rng.shuffle(entries)
    for entry in entries:
        others = [g for g in exits if g["id"] != entry["id"]]
        if others:
            return entry, rng.choice(others)
    raise NymError(_t("sin_nodos_ruta"))


def node_info(g):
    return {"id": g["id"], "name": g.get("name", ""), "country": g.get("country", ""), "city": g.get("city", "")}


def new_route(rng=None, watch=True):
    s = settings()
    if not os.path.exists(NYMVPNC):
        raise NymError(_t("instala_primero"))
    if not helper_ready():
        raise NymError(_t("ayudante_ruta"))
    if _route.get("phase") == "running" and time.time() - _route.get("t", 0) < ROUTE_GIVEUP:
        raise NymError(_t("ruta_en_curso"))
    st = parse_status(must("status"))
    if st["state"] not in ("connected", "connecting"):
        raise NymError(_t("ruta_sin_conexion"))
    gws = gateways(s["mode"])
    if gws.get("error"):
        raise NymError(_t("nodos_error", error=gws["error"]))
    entry, exit_ = pick_route(s, st, gws, rng or random.SystemRandom())
    save_settings(dict(s, enabled=True))
    sync(guard_kind="connect", wait=8)  # bloqueo, reglas de la red local y vuelta atrás, antes de tocar nada
    apply_config(s, route=(entry["id"], exit_["id"]))
    verify_lan(s)
    must("reconnect", timeout=20)
    want_restart("Nueva ruta de Nym")
    before = {k: st.get(k) for k in ("entry_id", "exit_id", "entry_addr", "exit_addr")}
    _route.clear()
    _route.update(phase="running", t=time.time(), **{"from": before},
                  to={"entry": node_info(entry), "exit": node_info(exit_)}, msg=("cambiando", {}))
    if watch:
        threading.Thread(target=route_watch, args=(_route["t"],), daemon=True).start()
    return {"ok": True, "message": _t("ruta_guard", s=GUARD_SECONDS), "route": route_public()}


def route_watch(started, status_fn=None, sleep=time.sleep, clock=time.time, every=3):
    """Espera a que Nym quede conectado por la ruta nueva. Si en ROUTE_WAIT no lo consigue, vuelve a la entrada y la
    salida de los ajustes y reconecta; pasado ROUTE_GIVEUP deja de esperar (la vuelta atrás hará lo suyo)."""
    status_fn = status_fn or (lambda: vpnc("status", timeout=6))
    old = (_route.get("from") or {}).get("entry_id"), (_route.get("from") or {}).get("exit_id")
    left_old, fell_back = False, False
    while clock() - started < ROUTE_GIVEUP:
        sleep(every)
        if _route.get("t") != started:
            return  # otra «Nueva ruta» la ha sustituido
        code, out = status_fn()
        st = parse_status(out) if not code else {"state": "unknown"}
        if st["state"] != "connected":
            left_old = True
        elif st.get("entry_id") and (left_old or (st["entry_id"], st.get("exit_id")) != old):
            return route_done(st, fell_back)
        if not fell_back and clock() - started > ROUTE_WAIT:
            fell_back, left_old = True, False
            try:
                with _lock:
                    if _route.get("t") != started:
                        return
                    apply_config(settings())
                    must("reconnect", timeout=20)
                    want_restart("Nueva ruta de Nym (vuelta a la de los ajustes)")
                _route["msg"] = ("ruta_fallback", {})
            except NymError as exc:
                _route["msg"] = ("ruta_fallback_error", {"error": str(exc)})
    _route.update(phase="error", msg=("ruta_no_conecto", {"s": GUARD_SECONDS}))
    log_change({"nym": "nueva ruta", "resultado": "no conectó",
                "antes": f"{old[0]} → {old[1]}"})


def route_done(st, fell_back):
    to = {"entry_id": st["entry_id"], "exit_id": st.get("exit_id"), "entry_addr": st.get("entry_addr"),
          "exit_addr": st.get("exit_addr")}
    old = _route.get("from") or {}
    _route.update(phase="done", to=dict(_route.get("to") or {}, live=to),
                  msg=("ruta_hecha_ajustes" if fell_back else "ruta_hecha",
                       {"ruta": f"{to['entry_addr'] or to['entry_id']} → {to['exit_addr'] or to['exit_id']}"}))
    log_change({"nym": "nueva ruta", "antes": f"{old.get('entry_id')} → {old.get('exit_id')}",
                "ahora": f"{to['entry_id']} → {to['exit_id']}", **({"nota": "ruta de los ajustes"} if fell_back else {})})
    try:
        sync()  # nym-vpnd ha vuelto a poner sus reglas por delante: el ayudante pone las nuestras antes
    except (OSError, NymError) as exc:
        print(f"Nym (nueva ruta): {exc}", flush=True)
    ask_asb(asb_want())
    return True


def disconnect():
    s = settings()
    _route.clear()  # una «Nueva ruta» a medias ya no debe reconectar
    problems = []
    code, out = vpnc("status", timeout=6) if os.path.exists(NYMVPNC) else (1, "")
    if not code:
        if parse_status(out)["state"] not in ("disconnected", "unknown"):
            want_restart("Desconectar Nym")
        for args, t in ((("auto-connect", "set", "off"), 10), (("disconnect",), 20)):
            code, out = vpnc(*args, timeout=t)
            if code:
                problems.append(explain(out))
    save_settings(dict(s, enabled=False))
    g = guard()
    if g:  # desconectar ya es lo seguro: la vuelta atrás pendiente no tiene nada que deshacer
        try:
            (STATE / "confirm").write_text(json.dumps({"token": g["token"], "t": int(time.time())}) + "\n")
        except OSError:
            pass
    if helper_ready():
        sync()  # quita el bloqueo y las reglas mirando lo que hay de verdad, no lo que se cree que hay
    if asb_applied() != asb_want():
        ask_asb(asb_want())
    if problems:
        raise NymError(_t("desconectar_error", error=problems[0]))
    return {"ok": True, "message": _t("desconectado")}


def mnemonic(value):
    words = unicodedata.normalize("NFKD", str(value or "")).lower().split()
    if len(words) not in WORDS or not all(re.fullmatch(r"[a-z]{3,8}", w) for w in words):
        raise NymError(_t("frase_formato"))
    return " ".join(words)


def login(data):
    phrase = mnemonic(data.get("mnemonic"))
    code, out = vpnc("account", "set", phrase, timeout=45, secret=phrase)
    if code or "Account set successfully" not in out:
        raise NymError(_t("frase_rechazada", error=explain(out)))
    return {"ok": True, "message": _t("login_ok")}


def logout():
    st = parse_status(must("status"))
    if st["state"] not in ("disconnected", "offline", "error"):
        raise NymError(_t("logout_conectado"))
    out = must("account", "forget", timeout=40)
    if "forgotten successfully" not in out:
        raise NymError(explain(out))
    return {"ok": True, "message": _t("logout_ok")}


# --------------------------------------- borrar un dispositivo de la cuenta ---
# Como nym-vpnc no lo hace, se repite su petición: PATCH {"status":"delete_me"} a la API de Nym, firmada con un
# JWT ES256K de la clave de la cuenta (BIP39 → BIP32 m/44'/118'/0'/0/0, secp256k1, dirección bech32 «n1…»).
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _pub33(k):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    return ec.derive_private_key(k, ec.SECP256K1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint)


def account_key(phrase):
    seed = hashlib.pbkdf2_hmac("sha512", unicodedata.normalize("NFKD", phrase).encode(), b"mnemonic", 2048)
    i = hmac.new(b"Bitcoin seed", seed, hashlib.sha512).digest()
    k, c = int.from_bytes(i[:32], "big"), i[32:]
    for idx in (44 | 1 << 31, 118 | 1 << 31, 1 << 31, 0, 0):
        data = (b"\0" + k.to_bytes(32, "big") if idx >> 31 else _pub33(k)) + idx.to_bytes(4, "big")
        i = hmac.new(c, data, hashlib.sha512).digest()
        k, c = (int.from_bytes(i[:32], "big") + k) % _N, i[32:]
    return k


def b58(b):
    n, s = int.from_bytes(b, "big"), ""
    while n:
        n, r = divmod(n, 58)
        s = _B58[r] + s
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + s


def bech32(hrp, data):
    acc = bits = 0
    d5 = []
    for b in data:
        acc, bits = (acc << 8) | b, bits + 8
        while bits >= 5:
            bits -= 5
            d5.append((acc >> bits) & 31)
    if bits:
        d5.append((acc << (5 - bits)) & 31)
    chk = 1
    for x in [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + d5 + [0] * 6:
        top, chk = chk >> 25, (chk & 0x1ffffff) << 5 ^ x
        for j, g in enumerate((0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)):
            chk ^= g if (top >> j) & 1 else 0
    chk ^= 1
    return hrp + "1" + "".join(_B32[x] for x in d5 + [(chk >> 5 * (5 - j)) & 31 for j in range(6)])


def account_address(k):
    pub = _pub33(k)
    try:
        h = hashlib.new("ripemd160", hashlib.sha256(pub).digest()).digest()
    except ValueError:  # OpenSSL sin RIPEMD-160
        return None
    return bech32("n", h)


def _u64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def account_jwt(k, address, now):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import Prehashed, decode_dss_signature
    head = _u64(json.dumps({"alg": "ES256K", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _u64(json.dumps({"exp": 30, "iat": int(now), "pubkey": b58(_pub33(k)), "sub": address},
                           separators=(",", ":")).encode())
    msg = f"{head}.{body}".encode()
    key = ec.derive_private_key(k, ec.SECP256K1())
    digest = hashlib.sha256(msg).digest()
    try:
        sig = key.sign(digest, ec.ECDSA(Prehashed(hashes.SHA256()), deterministic_signing=True))
    except TypeError:  # cryptography < 44: firma aleatoria, igual de válida
        sig = key.sign(digest, ec.ECDSA(Prehashed(hashes.SHA256())))
    r, s = decode_dss_signature(sig)
    s = min(s, _N - s)
    return f"{head}.{body}.{_u64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def _patch(url, jwt):
    req = urllib.request.Request(url, data=b'{"status":"delete_me"}', method="PATCH", headers={
        "Authorization": "Bearer " + jwt, "Content-Type": "application/json", "User-Agent": "Atomic-Market"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status


def delete_device(data, patch=_patch, clock=time.time):
    did = str(data.get("id") or "")
    if not NODE.fullmatch(did):
        raise NymError(_t("dispositivo_no_valido"))
    phrase = mnemonic(data.get("mnemonic"))
    code, out = vpnc("device", "get", timeout=6)
    if not code and kv(out).get("device identity") == did:
        raise NymError(_t("dispositivo_este"))
    code, out = vpnc("account", "get", timeout=6)
    current = kv(out).get("account identity") if not code else None
    k = account_key(phrase)
    address = account_address(k) or current
    if not address:
        raise NymError(_t("frase_cuenta"))
    if current and current != "unset" and current != address:
        raise NymError(_t("frase_otra_cuenta"))
    url = f"{API}/account/{address}/device/{did}"
    now = clock()
    for attempt in (1, 2):
        try:
            patch(url, account_jwt(k, address, now))
            return {"ok": True, "message": _t("dispositivo_eliminado")}
        except urllib.error.HTTPError as exc:
            server = exc.headers.get("Date") if exc.headers else None
            if attempt == 1 and exc.code in (400, 401, 403) and server:
                from email.utils import parsedate_to_datetime
                try:
                    now = parsedate_to_datetime(server).timestamp()  # el reloj de este equipo puede ir desfasado
                    continue
                except (TypeError, ValueError):
                    pass
            raise NymError(_t("api_rechazo_http", code=exc.code)) from None
        except (OSError, ValueError) as exc:
            raise NymError(_t("api_contacto", error=exc)) from None
    raise NymError(_t("api_rechazo"))


def act(data):
    """Acciones de la pestaña (basta con la sesión del panel: no piden contraseña)."""
    a = data.get("action")
    with _lock:
        if a == "install":
            if Path("/.dockerenv").exists():
                raise NymError(_t("docker"))
            return {"ok": True, "id": ask_helper("install"), "message": _t("instalacion_pedida")}
        if a == "connect":
            return connect()
        if a == "disconnect":
            return disconnect()
        if a == "new_route":
            return new_route()
        if a == "config":
            return config(data)
        if a == "login":
            return login(data)
        if a == "logout":
            return logout()
        if a == "delete_device":
            return delete_device(data)
    raise NymError(_t("accion_no_valida"))
