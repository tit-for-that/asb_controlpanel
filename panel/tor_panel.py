"""El Tor del panel: el SOCKS por el que van los precios, las comprobaciones de los rendezvous .onion y la prueba
propia del .onion (autoprueba.py). No es el Tor del atomic_xmr (ese es arti, dentro del propio atomic_xmr).

- Paquete LXC/Docker (Supervisor): el «tor» de Debian (C tor, del repositorio de Debian con apt, que comprueba sus
  firmas) como programa «tor» de Supervisor (deploy/tor-start con deploy/torrc): solo cliente, SocksPort
  127.0.0.1:9052, sin ORPort ni salida, datos en ~/panel-tor. Unos 40-60 MB de RAM.
  En el LXC lo instala el actualizador (root): deploy/install.sh, cada actualización y el panel cuando falta (justo
  después de actualizar desde una versión cuyo actualizador aún no lo traía; ver loop). En Docker va en la imagen.
- Instalación a mano (install.sh de la raíz): el tor del sistema en 127.0.0.1:9050, si lo hay.
- ASB_PANEL_TOR=host:puerto usa otro SOCKS; 0/no/off, ninguno (los precios van directos y no hay prueba propia).

Hasta v1.0.66 ninguna instalación del paquete traía Tor para el panel: los precios iban directos (sin Tor) y la
prueba propia y las comprobaciones .onion de los rendezvous decían «el Tor del panel no está disponible».
"""
import json
import os
import shutil
import socket
import time
from pathlib import Path

PROGRAM = "tor"                              # programa de Supervisor (deploy/supervisord.conf)
PACKAGE_PORT = 9052                          # deploy/torrc
TOR_BIN = Path("/usr/bin/tor")
UPDATE_STATE = Path("/var/lib/atomic-market-updater")
LOG = Path.home() / "panel-tor.log"          # salida del programa tor de Supervisor
DOCKERENV = Path("/.dockerenv")
REQUEST = "tor"
UPDATE_CMD = "python3 -I /opt/atomic-market/deploy/update.py tor"
_asked = {"t": 0.0}


def package():
    """¿Paquete LXC/Docker (Supervisor)? Ahí el panel trae su propio tor."""
    return os.environ.get("ASB_SERVICE_MANAGER") == "supervisor"


def docker():
    return DOCKERENV.exists()


def installed():
    return TOR_BIN.is_file() and os.access(TOR_BIN, os.X_OK) if package() else bool(shutil.which("tor"))


def own(proxy):
    """¿Es el SOCKS el del programa tor del paquete (y no otro puesto con ASB_PANEL_TOR)?"""
    return package() and bool(proxy) and tuple(proxy) == ("127.0.0.1", PACKAGE_PORT)


def job():
    """Lo que dejó el actualizador al instalar tor (tor.json): {phase, message, t}."""
    try:
        report = UPDATE_STATE / "tor.json"
        j = json.loads(report.read_text())
        if not isinstance(j, dict):
            return {}
        if j.get("phase") == "running" and time.time() - report.stat().st_mtime > 900:
            j = dict(j, phase="error", message="La instalación se interrumpió.")
        return {k: j[k] for k in ("phase", "message", "t") if k in j}
    except (OSError, ValueError):
        return {}


def auto():
    """¿Puede el panel pedir la instalación al actualizador (LXC con su servicio de actualización)?"""
    return package() and not docker() and os.access(UPDATE_STATE / "request", os.W_OK)


def last_log(n=4000):
    """Último mensaje útil del log del tor del panel (avisos y errores primero), en corto."""
    try:
        with LOG.open("rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - n))
            lines = f.read().decode(errors="replace").splitlines()
    except OSError:
        return ""
    lines = [ln.strip() for ln in lines if ln.strip()]
    bad = [ln for ln in lines if "[warn]" in ln or "[err]" in ln]
    line = (bad or lines or [""])[-1]
    # «Dec 15 16:37:01.000 [warn] …» → «[warn] …»
    i = line.find("[")
    return (line[i:] if 0 <= i < 40 else line)[:220]


def problem(proxy, program_state=None):
    """Por qué no hay Tor del panel y qué hacer, en una frase. program_state: () -> estado del programa tor de
    Supervisor («active», «fatal», «backoff», «stopped»…), solo se consulta en el paquete."""
    if not proxy:
        return "ASB_PANEL_TOR está desactivado: el panel no tiene Tor (los precios van directos y no hay prueba propia)."
    where = f"{proxy[0]}:{proxy[1]}"
    if not own(proxy):
        if package():
            return f"No responde el SOCKS de ASB_PANEL_TOR ({where}): arráncalo o quita ASB_PANEL_TOR para usar el Tor del panel."
        return (f"No hay Tor en {where}: instala tor (sudo apt install tor) o indica otro SOCKS con la variable "
                f"ASB_PANEL_TOR del servicio asb-panel.")
    if not installed():
        j = job()
        if j.get("phase") in ("queued", "running"):
            return "El Tor del panel se está instalando (lo hace el actualizador): arranca solo en cuanto esté."
        why = f" ({j['message']})" if j.get("phase") == "error" and j.get("message") else ""
        if docker():
            return ("El Tor del panel no está en esta imagen de Docker: vuelve a construirla con el Dockerfile de "
                    "esta versión, que lo trae.")
        return (f"El Tor del panel no está instalado{why}: actualiza el panel (Configuración → Actualizaciones) o, "
                f"como root en el LXC, ejecuta «{UPDATE_CMD}».")
    state = ""
    if program_state:
        try:
            state = str(program_state() or "")
        except Exception:  # noqa: BLE001
            state = ""
    tail = last_log()
    tail = f" Último mensaje de tor: «{tail}»." if tail else ""
    if state and state != "active":
        return (f"El Tor del panel no arranca (programa «tor» de Supervisor: {state}).{tail} Mira «supervisorctl -c "
                f"/opt/atomic-market/deploy/supervisord.conf tail tor».")
    return f"El Tor del panel está en marcha pero no escucha en {where} (¿arrancando?).{tail}"


def listening(proxy, timeout=2):
    if not proxy:
        return False
    try:
        socket.create_connection(tuple(proxy), timeout=timeout).close()
        return True
    except OSError:
        return False


def request(busy=None):
    """Pide al actualizador (root) que instale tor. False si no se puede o ya hay otra cosa pedida."""
    if not auto() or installed():
        return False
    if job().get("phase") in ("queued", "running"):
        return False
    if busy and busy():
        return False
    req = UPDATE_STATE / "request"
    try:
        # Otra petición reciente (p. ej. simplex o nym) que el actualizador aún no ha atendido: no se pisa.
        if time.time() - req.stat().st_mtime < 60 and req.read_text()[:64].strip() not in ("", REQUEST):
            return False
        req.write_text(REQUEST + "\n")
    except OSError:
        return False
    _asked["t"] = time.time()
    return True


def status(proxy, program_state=None):
    """Para Estado y Red: {ok, where, package, installed, problem}."""
    ok = listening(proxy)
    return {"ok": ok, "where": f"{proxy[0]}:{proxy[1]}" if proxy else None, "package": package(),
            "installed": installed(), "problem": None if ok else problem(proxy, program_state)}


def loop(proxy, program_state, start, busy=None, waits=(45, 150, 600, 1800, 3600), sleep=time.sleep):
    """En el paquete: si falta tor, se pide al actualizador sin que nadie toque nada (tras actualizar desde una
    versión que no lo traía, el actualizador viejo no lo instala); si está pero el programa está parado (FATAL tras
    arrancar antes de que existiera, o parado sin querer), se arranca. Tras un fallo reciente de la instalación no
    se insiste."""
    for w in waits:
        sleep(w)
        p = proxy() if callable(proxy) else proxy
        if not own(p):
            return False
        if installed():
            if program_state() != "active":
                try:
                    start()
                except Exception:  # noqa: BLE001
                    continue
            return True
        if not auto():
            return False
        j = job()
        if j.get("phase") in ("queued", "running"):
            continue
        if j.get("phase") == "error" and time.time() - j.get("t", 0) < 6 * 3600:
            return False
        request(busy)
    return installed()
