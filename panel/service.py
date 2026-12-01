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

MANAGER = os.environ.get("ASB_SERVICE_MANAGER") or ("launchd" if sys.platform == "darwin" else "systemd")
LAUNCHD_PREFIX = os.environ.get("ASB_LAUNCHD_PREFIX", "org.asb-panel.")
NAME = {"systemd": "systemd", "launchd": "launchd"}[MANAGER]  # para los mensajes («systemd lo vuelve a arrancar…»)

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
        return _launchd(name) if MANAGER == "launchd" else _systemd(name)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return {"error": str(e), "active": None, "sub": None, "restarts": None, "since": None, "pid": None, "started": None, "exec": None}


def status(name):
    """Lo que muestra la página de estado."""
    i = info(name)
    if i.get("error"):
        return {"error": i["error"]}
    return {"active": i["active"], "sub": i["sub"], "restarts": i["restarts"], "since": i["since"],
            "memory": memory_kb(i["pid"]) if i["pid"] else None}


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
    if MANAGER == "launchd":
        label = LAUNCHD_PREFIX + name
        return {"stop": f"launchctl bootout gui/$(id -u)/{label}",
                "start": f"launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/{label}.plist",
                "logs": f"tail -f ~/Library/Logs/asb-panel/{name}.log"}
    return {"stop": f"sudo systemctl stop {name}", "start": f"sudo systemctl start {name}", "logs": f"journalctl -u {name} -f"}


def platform():
    """Sistema y arquitectura con los nombres de los archivos de las releases de eigenwallet (Linux/Darwin, x86_64/aarch64)."""
    import platform as pf
    m = pf.machine().lower()
    return {"os": "Darwin" if sys.platform == "darwin" else "Linux",
            "arch": "aarch64" if m in ("arm64", "aarch64") else "x86_64", "manager": MANAGER}
