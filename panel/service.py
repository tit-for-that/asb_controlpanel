"""Capa «servicio»: estado, PID y arranque del ASB (y del bot de SimpleX) con systemd (Linux) o launchd (macOS).

El panel no llama a systemctl ni a launchctl directamente: usa estas funciones.
- systemd: unidades del sistema (asb.service, simplex-bot.service…).
- launchd: LaunchAgents del usuario con la etiqueta LAUNCHD_PREFIX + nombre (org.asb-panel.asb…).
Se elige según el sistema, o con la variable ASB_SERVICE_MANAGER=systemd|launchd.

En los dos casos el gestor vuelve a arrancar el proceso unos 10 s después de que termine
(systemd: Restart=always + RestartSec=10; launchd: KeepAlive + ThrottleInterval=10). Por eso
«reiniciar» el ASB es mandarle SIGTERM y dejar que el gestor lo relance.
"""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

MANAGER = os.environ.get("ASB_SERVICE_MANAGER") or ("launchd" if sys.platform == "darwin" else "systemd")
LAUNCHD_PREFIX = os.environ.get("ASB_LAUNCHD_PREFIX", "org.asb-panel.")
# Programas de deploy/supervisord.conf que el panel puede consultar, parar y arrancar (simplex-bot desde v1.0.47).
SUPERVISED = ("asb", "simplex-bot", "tor")
NAME = {"systemd": "systemd", "launchd": "launchd", "supervisor": "Supervisor"}[MANAGER]  # para los mensajes («systemd lo vuelve a arrancar…»)

_C = dict(os.environ, LC_ALL="C", LANG="C")  # salida de ps/launchctl en inglés, para poder leerla


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=5, env=_C)


def memory_kb(pid):
    """Memoria residente del proceso, como «220908 kB» (ps funciona igual en Linux y macOS)."""
    try:
        out = _run(["ps", "-o", "rss=", "-p", str(int(pid))]).stdout.strip()
        return f"{int(out)} kB" if out else None
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


def _fmt_since(t):
    return time.strftime("%a %Y-%m-%d %H:%M:%S %Z", time.localtime(t)) if t else None


# ------------------------------------------------------------------- systemd ---
def _systemd(name):
    props = "ActiveState,SubState,NRestarts,ActiveEnterTimestamp,MainPID,ExecMainStartTimestampMonotonic,ExecStart"
    out = _run(["systemctl", "show", name, "-p", props]).stdout
    info = dict(line.split("=", 1) for line in out.strip().splitlines() if "=" in line)
    pid = int(info.get("MainPID") or 0) or None
    mono = int(info.get("ExecMainStartTimestampMonotonic") or 0)
    m = re.search(r"argv\[\]=([^;]+)", info.get("ExecStart", ""))
    return {
        "active": info.get("ActiveState"),
        "sub": info.get("SubState"),
        "restarts": info.get("NRestarts"),
        "since": info.get("ActiveEnterTimestamp") or None,
        "pid": pid,
        # CLOCK_MONOTONIC de systemd es el mismo reloj que time.monotonic() en Linux
        "started": time.time() - (time.monotonic() - mono / 1e6) if mono else None,
        "exec": m.group(1).strip() if m else None,
    }


# ------------------------------------------------------------------- launchd ---
_restarts = {}  # launchd no cuenta reinicios como systemd: se cuentan los cambios de PID desde que arrancó el panel


def _launchd(name):
    label = LAUNCHD_PREFIX + name
    r = _run(["launchctl", "print", f"gui/{os.getuid()}/{label}"])
    if r.returncode != 0:
        return {"active": "inactive", "sub": "not-loaded", "restarts": None, "since": None, "pid": None, "started": None, "exec": None}
    txt = r.stdout
    state = (re.search(r"^\s*state = (.+)$", txt, re.M) or [None, ""])[1].strip()
    pid = int((re.search(r"^\s*pid = (\d+)$", txt, re.M) or [None, 0])[1]) or None
    args = re.search(r"^\s*arguments = \{\n(.*?)^\s*\}", txt, re.M | re.S)
    exe = " ".join(a.strip() for a in args.group(1).splitlines() if a.strip()) if args else None
    started = None
    if pid:
        try:  # «Tue Dec  1 07:17:41 2026»
            lt = _run(["ps", "-o", "lstart=", "-p", str(pid)]).stdout.strip()
            started = time.mktime(time.strptime(" ".join(lt.split()), "%a %b %d %H:%M:%S %Y")) if lt else None
        except (ValueError, OSError, subprocess.SubprocessError):
            started = None
    seen = _restarts.setdefault(name, {"pid": pid, "n": 0})
    if pid and seen["pid"] and pid != seen["pid"]:
        seen["n"] += 1
    if pid:
        seen["pid"] = pid
    running = state == "running" and pid
    return {
        "active": "active" if running else ("activating" if "spawn" in state else "inactive"),
        "sub": "running" if running else (state.replace(" ", "-") or "dead"),
        "restarts": str(seen["n"]),
        "since": _fmt_since(started),
        "pid": pid,
        "started": started,
        "exec": exe,
    }


# ------------------------------------------------------------------ interfaz ---
def info(name):
    """{active, sub, restarts, since, pid, started (epoch), exec}; con los mismos valores que systemd
    (active «active»/«inactive»…, sub «running»…) para que las páginas y los avisos no dependan del gestor."""
    try:
        if MANAGER == "supervisor":
            if name not in SUPERVISED:
                return {"active": "inactive", "pid": None}
            out = _run(["supervisorctl", "-c", "/opt/atomic-market/deploy/supervisord.conf", "status", name])
            match = re.search(r"RUNNING\s+pid (\d+)", out.stdout)
            state = (out.stdout.split() + ["", ""])[1].lower() if out.stdout.strip() else ""
            return {"active": "active" if match else "inactive", "sub": "running" if match else (state or "stopped"),
                    "pid": int(match[1]) if match else None,
                    "exec": f"atomic_xmr --rpc-auth-file {Path.home()}/asb/rpc-auth" if name == "asb" else None}
        return _launchd(name) if MANAGER == "launchd" else _systemd(name)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return {"error": str(e), "active": None, "sub": None, "restarts": None, "since": None, "pid": None, "started": None, "exec": None}


def status(name):
    """Lo que muestra la página de estado."""
    i = info(name)
    if i.get("error"):
        return {"error": i["error"]}
    return {"active": i["active"], "sub": i.get("sub"), "restarts": i.get("restarts"), "since": i.get("since"),
            "started": i.get("started"), "memory": memory_kb(i["pid"]) if i["pid"] else None}


def pid(name):
    return info(name).get("pid")


def started(name):
    return info(name).get("started")


def exec_line(name):
    return info(name).get("exec")


def is_active(name):
    return info(name).get("active") or "?"


def commands(name):
    """Comandos de terminal para parar y arrancar el servicio (para mostrarlos en las páginas)."""
    if MANAGER == "supervisor":
        ctl = "supervisorctl -c /opt/atomic-market/deploy/supervisord.conf"
        return {"stop": f"{ctl} stop {name}", "start": f"{ctl} start {name}", "logs": f"{ctl} tail -f {name}"}
    if MANAGER == "launchd":
        label = LAUNCHD_PREFIX + name
        return {"stop": f"launchctl bootout gui/$(id -u)/{label}",
                "start": f"launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{label}.plist",
                "logs": f"tail -f ~/Library/Logs/asb-panel/{name}.log"}
    return {"stop": f"sudo systemctl stop {name}", "start": f"sudo systemctl start {name}", "logs": f"journalctl -u {name} -f"}


def _service_command(cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=_C)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"No se pudo gestionar el servicio: {exc}") from exc
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"Falló {' '.join(cmd)}")
    return r.stdout.strip()


def managed(name):
    """Indica si existe la unidad o si el LaunchAgent está cargado."""
    if MANAGER == "supervisor":
        return name in SUPERVISED
    if MANAGER == "systemd":
        result = _run(["systemctl", "show", "--property=LoadState", "--value", "--", name])
        state = result.stdout.strip()
        if state == "not-found":
            return False
        if result.returncode or state != "loaded":
            raise RuntimeError(result.stderr.strip() or f"Estado de carga de {name}: {state or 'desconocido'}")
        return True
    target = f"gui/{os.getuid()}/{LAUNCHD_PREFIX}{name}"
    result = _run(["launchctl", "print", target])
    if result.returncode and "Could not find service" not in result.stderr:
        raise RuntimeError(result.stderr.strip() or f"No se pudo consultar {name}")
    return result.returncode == 0


def set_running(name, running):
    """Para o arranca mediante el gestor, respetando Restart/KeepAlive."""
    if MANAGER == "supervisor":
        if not managed(name):
            raise RuntimeError("Servicio desconocido")
        if running != (is_active(name) == "active"):
            _service_command(["supervisorctl", "-c", "/opt/atomic-market/deploy/supervisord.conf",
                              "start" if running else "stop", name])
        return
    if MANAGER == "systemd":
        verb = "start" if running else "stop"
        systemctl = "/usr/bin/systemctl" if Path("/usr/bin/systemctl").is_file() else "/bin/systemctl"
        unit = f"{name.removesuffix('.service')}.service"
        try:
            _service_command(["sudo", "-n", systemctl, verb, "--", unit])
        except RuntimeError as exc:
            if str(exc).startswith("sudo:"):
                raise RuntimeError(f"El panel no tiene permiso para {'arrancar' if running else 'parar'} {unit}. "
                                   "Vuelve a ejecutar install.sh: crea la regla de sudo que lo permite "
                                   "(solo parar y arrancar el atomic_xmr y SimpleX).") from exc
            raise
        return
    label = LAUNCHD_PREFIX + name
    domain = f"gui/{os.getuid()}"
    if running:
        plist = Path.home() / "Library" / "LaunchAgents" / f"{label}.plist"
        # Si se acaba de hacer bootout, launchd puede no haber soltado aún el servicio y bootstrap
        # falla con «5: Input/output error»: se reintenta unos segundos.
        for attempt in range(5):
            try:
                _service_command(["launchctl", "bootstrap", domain, str(plist)])
                return
            except RuntimeError:
                if attempt == 4:
                    raise
                time.sleep(2)
    else:
        _service_command(["launchctl", "bootout", f"{domain}/{label}"])
        # bootout es asíncrono: se espera a que launchd suelte el servicio.
        for _ in range(20):
            if not managed(name):
                return
            time.sleep(0.5)
        raise RuntimeError(f"{name} sigue cargado tras bootout")


def platform():
    """Sistema y arquitectura con los nombres de los archivos de las releases de eigenwallet (Linux/Darwin, x86_64/aarch64)."""
    import platform as pf
    m = pf.machine().lower()
    return {"os": "Darwin" if sys.platform == "darwin" else "Linux",
            "arch": "aarch64" if m in ("arm64", "aarch64") else "x86_64", "manager": MANAGER}
