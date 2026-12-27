#!/usr/bin/env python3
"""Panel web para el ASB.

Sirve una página en la red local con: estado del servicio, saldos, swaps,
quote actual y avisos recientes del log. Nunca llama a métodos que revelen
seeds ni a métodos que muevan fondos.
"""
import base64
import calendar
import json
import os
import re
import hashlib
import hmac
import shlex
import tarfile
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIND = os.environ.get("PANEL_BIND", "0.0.0.0")
PORT = int(os.environ.get("PANEL_PORT", "8090"))
RPC_URL = os.environ.get("ASB_RPC_URL", "http://127.0.0.1:9944")
PASSWORD_FILE = Path(os.environ.get("ASB_RPC_PASSWORD_FILE", HERE / "rpc-password"))
# Carpeta del ASB (config.toml, data/, orchestrator). Por defecto ~/asb del usuario que ejecuta el panel.
ASB_HOME = Path(os.environ.get("ASB_HOME", str(Path.home() / "asb")))
LOG_FILE = Path(os.environ.get("ASB_LOG_FILE", str(ASB_HOME / "data" / "logs" / "swap-all.log")))
SERVICE = os.environ.get("ASB_SERVICE", "asb")
CACHE_SECS = 10

# Solo lectura. Lista blanca explícita: nada de *_seed, withdraw, set_*, grant_*.
RPC_METHODS = [
    "peer_id",
    "bitcoin_balance",
    "monero_balance",
    "monero_address",
    "active_connections",
    "registration_status",
    "get_current_quote",
    "get_swaps",
    "onion_service_status",
    "multiaddresses",
    "get_external_bitcoin_redeem_address",
]


SECRET_URL = re.compile(r"(://)[^/@\s\"]+:[^/@\s\"]+@")


def scrub(text):
    if "://" not in text:
        return text
    return SECRET_URL.sub(r"\1***:***@", text)


# ¿Está el proceso del atomic_xmr en marcha? Lo dice su gestor (Supervisor, systemd o launchd), no el RPC: con el
# atomic_xmr apagado no se llama a su RPC (no se martillea un puerto cerrado ni sale «Connection refused» en las
# páginas). Se guarda unos segundos para no lanzar un supervisorctl por cada llamada.
ASB_PROC_TTL = 3
_asbproc = {"t": 0.0, "v": None, "down_since": None}
_asbproc_lock = threading.Lock()


def asb_proc(max_age=ASB_PROC_TTL):
    """{"pid", "active", "error"?, "down_since"} del proceso del atomic_xmr según su gestor (en caché max_age s)."""
    with _asbproc_lock:
        if _asbproc["v"] is None or time.monotonic() - _asbproc["t"] >= max_age:
            try:
                i = SVC.info(SERVICE)
            except Exception as e:  # noqa: BLE001
                i = {"error": str(e), "pid": None}
            v = {"pid": i.get("pid"), "active": i.get("active"), "started": i.get("started")}
            if i.get("error"):
                v["error"] = i["error"]
            elif not v["pid"]:
                _asbproc["down_since"] = _asbproc["down_since"] or time.time()
            else:
                _asbproc["down_since"] = None
            _asbproc.update(t=time.monotonic(), v=v)
        return {**_asbproc["v"], "down_since": _asbproc["down_since"]}


def asb_proc_invalidate():
    with _asbproc_lock:
        _asbproc["v"] = None


def asb_down():
    """True si el gestor dice que el atomic_xmr no está en marcha. Si no se puede saber, False (se prueba el RPC)."""
    p = asb_proc()
    return not p.get("error") and not p.get("pid")


def rpc_call(method, password, params=None, timeout=15):
    if asb_down():
        return {"error": I18N.tr("estado.srv.asb_apagado"), "down": True}
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params if params is not None else {}}).encode()
    req = urllib.request.Request(
        RPC_URL,
        data=body,
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + password},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            resp = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return {"error": I18N.tr("estado.srv.rpc_401")}
        return {"error": f"HTTP {e.code}"}
    except Exception as e:  # noqa: BLE001
        return {"error": scrub(str(e))}
    if "error" in resp:
        return {"error": scrub(json.dumps(resp["error"], ensure_ascii=False))}
    return {"result": resp.get("result")}


def rpc_all():
    if not PASSWORD_FILE.exists():
        return {"configured": False, "methods": {}}
    password = PASSWORD_FILE.read_text().strip()
    out = {}
    threads = []

    def run(m):
        out[m] = rpc_call(m, password)

    for m in RPC_METHODS:
        t = threading.Thread(target=run, args=(m,))
        t.start()
        threads.append(t)
    for t in threads:
        t.join(20)
    track_onion(out.get("onion_service_status"))
    return {"configured": True, "methods": out}


_onion = {"key": None, "since": None}


def track_onion(r):
    """Apunta desde cuándo el servicio .onion está en su estado actual (para no alarmar por fallos pasajeros)."""
    res = (r or {}).get("result")
    if not isinstance(res, dict):
        return
    key = (res.get("state"), bool(res.get("reachable")), bool(res.get("problem")))
    if key != _onion["key"]:
        _onion.update(key=key, since=int(time.time()))
    res["since"] = _onion["since"]
    res["incoming"] = tor_incoming()
    res["working"] = onion_working(res)
    res["selftest"] = SELFTEST.summary()


# Si ha entrado una conexión por el .onion en los últimos 10 min, el servicio funciona aunque arti diga
# «Bootstrapping» o «DegradedReachable» (lo dice cada vez que renueva su publicación; ver más abajo).
ONION_WORKING_WINDOW = 600


def onion_working(res, now=None):
    """True si el .onion recibe conexiones de verdad (entrada aceptada reciente) y arti no lo da por roto."""
    if not isinstance(res, dict) or res.get("state") == "Broken":
        return False
    if res.get("state") == "Running" and res.get("reachable") and not res.get("problem"):
        return True
    acc = (((res.get("incoming") or {}).get("latest") or {}).get("accepted") or {}).get("t")
    return bool(acc) and (now or time.time()) - acc < ONION_WORKING_WINDOW


# Conexiones que de verdad llegan por Tor. El estado de arti («Bootstrapping», «DegradedReachable»…) no basta:
# arti vuelve a «Bootstrapping» cada vez que renueva sus puntos de entrada y publica la descripción nueva,
# y con una conexión lenta eso pasa a menudo, aunque los clientes sigan llegando. Lo que cuenta es si entran
# conexiones al .onion: el ASB (5.0.x) las anota en tracing-libp2p*.log como «Connection established» con
# «Listener … /onion3/». Esos archivos ocupan ~65 MB por hora, así que se leen por partes y solo lo nuevo.
_tin = {"pos": {}, "ok": deque(), "fail": deque(), "inc_fail": deque(), "rtt": deque(), "conn": deque(), "t": 0, "has_logs": False,
        "open": {}, "events": deque(maxlen=60), "since": None, "latest": {}}
_tin_lock = threading.Lock()
TOR_WINDOW = 3600
# Pruebas propias del .onion (autoprueba.py): el panel corta tras aceptar /noise y el atomic_xmr lo apunta como
# «Incoming connection failed». Esos fallos no son de clientes: no cuentan como entrantes cortadas.
_selftest_marks = deque(maxlen=50)   # [inicio, fin, usada]
SELFTEST_SLACK = 30


def selftest_mark(start, end):
    with _tin_lock:
        _selftest_marks.append([int(start) - 2, int(end) + SELFTEST_SLACK, False])


def _selftest_failure(t):
    """True (y gasta la marca) si el fallo entrante de las t es una prueba propia del panel (con _tin_lock tomado)."""
    for m in _selftest_marks:
        if not m[2] and m[0] <= t <= m[1]:
            m[2] = True
            return True
    return False
# Ping de libp2p con los clientes conectados por Tor: la mediana de los últimos 10 min dice lo lenta que va
# la red Tor para este ASB. La app de los clientes corta la conexión a los 10 s, así que con pings de
# varios segundos (CPU saturada, conexión lenta) muchos clientes no llegan aunque el .onion esté publicado.
RTT_WINDOW = 600
# Fallos entrantes por Tor. Que un cliente abandone a medio saludo («el cliente cerró») es normal en Tor y un
# solo fallo no dice nada: la tarjeta solo se pone en amarillo cuando se repiten sin que entre nada.
TOR_FAIL_WINDOW = 600      # se miran los últimos 10 min
TOR_FAIL_MIN = 3           # ≥3 fallos y ninguna entrada aceptada en la ventana
TOR_FAIL_RATIO = 0.8       # o ≥80 % de fallos…
TOR_FAIL_RATIO_MIN = 5     # …con al menos 5 intentos (aceptadas + fallidas) en la ventana


def tor_fail_alarm(ok, fails):
    """Motivo (texto) si los fallos entrantes de la ventana indican un problema real, o None.
    ok / fails: entradas aceptadas / fallidas por el .onion en los últimos TOR_FAIL_WINDOW s."""
    mins = TOR_FAIL_WINDOW // 60
    if fails >= TOR_FAIL_MIN and not ok:
        return I18N.tr("estado.srv.tor_alarma_ninguna", fails=fails, mins=mins)
    n = ok + fails
    if n >= TOR_FAIL_RATIO_MIN and fails >= TOR_FAIL_RATIO * n:
        return I18N.tr("estado.srv.tor_alarma_ratio", fails=fails, total=n, mins=mins)
    return None


# Página Logs → Conexiones: eventos de conexión de las últimas horas (lo que guarda el ASB, unas 6 h).
CONN_WINDOW = 6 * 3600
RTT_SLOW = 3.0
_RTT_RE = re.compile(rb'"rtt":"([\d.]+)(ns|\xc2\xb5s|us|ms|s)"')
_RTT_UNIT = {b"ns": 1e-9, b"\xc2\xb5s": 1e-6, b"us": 1e-6, b"ms": 1e-3, b"s": 1.0}
_EP_RE = re.compile(r"(Listener|Dialer) \{ (?:local_addr: (\S+), send_back_addr: (\S+?)|address: (\S+?))(?: \}|,)")
_PEER_RE = re.compile(r'PeerId\(\\?"([1-9A-HJ-NP-Za-km-z]+)\\?"\)')


def _iso_epoch(line):
    try:
        return calendar.timegm(time.strptime(line[14:33].decode(), "%Y-%m-%dT%H:%M:%S"))  # {"timestamp":"2026-…
    except (ValueError, UnicodeDecodeError):
        return None


def _endpoint(text):
    """(clave, entrante?, dirección remota) de un «Listener {…}» / «Dialer {…}» de libp2p."""
    m = _EP_RE.search(text)
    if not m:
        return None, None, None
    if m.group(1) == "Listener":
        return f"L|{m.group(2)}|{m.group(3)}", True, m.group(3)
    return f"D|{m.group(4)}", False, m.group(4)


def _close_reason(text):
    for k, v in (("EndReceived", "el otro lado cerró"), ("CircuitClosed", "circuito de Tor cerrado"), ("KeepAliveTimeout", "sin actividad"),
                 ("ConnectionReset", "conexión reiniciada"), ("NotConnected", "desconectado"), ("TimedOut", "tiempo agotado")):
        if k in text:
            return v
    return "cerrada"


def _conn_ev(t, cat, why="", who=""):
    """Apunta un evento para la página Logs → Conexiones (con _tin_lock tomado)."""
    if t:
        _tin["conn"].append((t, cat, why, who))
        if cat in ("in_ok", "in_fail", "rend_fail"):
            key = "accepted" if cat == "in_ok" else "failed"
            if t >= _tin["latest"].get(key, {}).get("t", 0):
                _tin["latest"][key] = {"t": t, "reason": why}


def _fail_reason(msg):
    """Fase y motivo de una conexión entrante que se cayó, en palabras."""
    stage = ("negociando protocolo" if "Select(" in msg else "saludo cifrado" if "Apply(" in msg
             else "abriendo el circuito" if "AcceptStream" in msg else "")
    why = ("circuito de Tor cerrado" if "CircuitClosed" in msg else "el cliente cerró" if "EndReceived" in msg
           else "conexión reiniciada" if "ConnectionReset" in msg else "tiempo agotado" if "Timeout" in msg or "TimedOut" in msg
           else "otro")
    return f"{stage} · {why}" if stage else why


# Motivos de _fail_reason (y el del rendezvous que no llega): se guardan en español al leer el log y se enseñan en el
# idioma del panel (Estado → Tor, «último fallo»).
_REASON_KEYS = (("tiempo agotado al abrir el circuito Tor", "rend_timeout"), ("negociando protocolo", "negociando"),
                ("saludo cifrado", "saludo"), ("abriendo el circuito", "abriendo"), ("circuito de Tor cerrado", "circuito_cerrado"),
                ("el cliente cerró", "cliente_cerro"), ("conexión reiniciada", "reiniciada"), ("tiempo agotado", "tiempo_agotado"))
# Los demás motivos de Red → Logs de conexión y de los eventos P2P (_close_reason, _hs_dial_reason, _dial_reason, tracing-tor).
_REASON_KEYS_RED = (("el otro lado cerró", "otro_lado"), ("sin actividad", "sin_actividad"), ("desconectado", "desconectado"),
                    ("cerrada", "cerrada"), ("no se pudo bajar la descripción", "descripcion"),
                    ("no se pudo bajar la descripción (circuitos lentos)", "descripcion_lenta"),
                    ("el rendezvous no se completó a tiempo", "rend_tarde"), ("punto de introducción falló", "intro"),
                    ("circuito lento", "circuito_lento"),
                    ("el DNS no encuentra el nombre", "dns"), ("conexión rechazada", "rechazada"),
                    ("circuito de Tor", "circuito_tor"), ("prueba propia del panel", "prueba_propia"),
                    ("circuito de Tor tardó demasiado", "circ_lento"), ("ningún directorio respondió", "hsdir"))


def reason_text(text):
    """Un motivo de fallo de conexión por Tor (de _fail_reason y los de Red → Logs de conexión) en el idioma del panel;
    lo desconocido, tal cual."""
    if not text or I18N.current() == "es":
        return text
    parts = []
    for part in str(text).split(" · "):
        k = next((k for es, k in _REASON_KEYS if part == es), None)
        r = next((k for es, k in _REASON_KEYS_RED if part == es), None)
        parts.append(I18N.tr("estado.srv.motivo." + k, default=part) if k else
                     I18N.tr("red.srv.motivo." + r, default=part) if r else
                     I18N.tr("estado.srv.motivo.otro") if part == "otro" else part)
    return " · ".join(parts)


def _hs_dial_reason(msg):
    m = re.search(r"HsId\(\[[^\]]*\](\w+\.onion)\)", msg)
    who = "…" + m.group(1) if m else ""
    why = ("no se pudo bajar la descripción" if "DescriptorDownload" in msg
           else "el rendezvous no se completó a tiempo" if "RendezvousCompletionTimeout" in msg
           else "punto de introducción falló" if "Intro" in msg else "circuito lento" if "CircTimeout" in msg else "otro")
    if "CircTimeout" in msg and "DescriptorDownload" in msg:
        why += " (circuitos lentos)"
    return why, who


def _dial_reason(msg):
    m = re.search(r"/dns[46]?/([^/]+)/", msg) or re.search(r"/onion3/(\w{8})", msg)
    who = m.group(1) if m else ""
    why = ("el DNS no encuentra el nombre" if "ResolveError" in msg else "tiempo agotado" if "Timeout" in msg or "TimedOut" in msg
           else "conexión rechazada" if "ConnectionRefused" in msg else "TLS" if "Tls" in msg or "tls" in msg
           else "circuito de Tor" if "Circ" in msg else "otro")
    return why, who


def _libp2p_line(ln):
    """Procesa una línea de tracing-libp2p*.log que interese (con _tin_lock tomado)."""
    if b'"P2P quote request received"' in ln:
        try:
            if json.loads(ln)["fields"].get("message") != "P2P quote request received":
                return
        except (ValueError, KeyError):
            return
        t = _iso_epoch(ln)
        if t and t >= _tin["latest"].get("quote", {}).get("t", 0):
            _tin["latest"]["quote"] = {"t": t}
    elif b'"Connection established"' in ln:
        t = _iso_epoch(ln)
        try:
            fl = json.loads(ln)["fields"]
        except (ValueError, KeyError):
            return
        key, inc, addr = _endpoint(fl.get("endpoint", ""))
        peer = fl.get("peer")
        if not (t and key and peer):
            return
        _tin["open"].setdefault((peer, key), []).append(t)
        _tin["events"].append({"t": t, "ev": "abre", "peer": peer, "in": inc, "addr": addr})
        if inc and "/onion3/" in addr:
            _tin["ok"].append(t)
            _conn_ev(t, "in_ok", "", peer[-8:])
        elif not inc:
            _conn_ev(t, "out_ok", "", addr[:60])
    elif b'"Connection closed' in ln:
        t = _iso_epoch(ln)
        try:
            msg = json.loads(ln)["fields"].get("message", "")
        except (ValueError, KeyError):
            return
        key, inc, addr = _endpoint(msg.split("Connected {", 1)[-1])
        pm = _PEER_RE.search(msg)
        if not (t and key and pm):
            return
        lst = _tin["open"].get((pm.group(1), key))
        if lst:
            lst.pop(0)
            if not lst:
                del _tin["open"][(pm.group(1), key)]
        _tin["events"].append({"t": t, "ev": "cierra", "peer": pm.group(1), "in": inc, "addr": addr, "why": _close_reason(msg)})
        _conn_ev(t, "closed", _close_reason(msg), pm.group(1)[-8:])
    elif b'"ping succeeded"' in ln:
        m = _RTT_RE.search(ln)
        t = _iso_epoch(ln)
        if m and t:
            _tin["rtt"].append((t, float(m.group(1)) * _RTT_UNIT[m.group(2)]))
    elif b"Incoming connection failed" in ln:
        # El cliente llegó al .onion pero la conexión se cayó antes de completarse (circuito lento o cortado)
        t = _iso_epoch(ln)
        if t and _selftest_failure(t):
            _conn_ev(t, "self_test", "prueba propia del panel")
        elif t:
            _tin["inc_fail"].append(t)
            _conn_ev(t, "in_fail", _fail_reason(ln.decode("utf-8", "replace")))
    elif b"Rendezvous handshake timed out" in ln:
        t = _iso_epoch(ln)
        if t:
            _tin["fail"].append(t)
            _conn_ev(t, "rend_fail", "tiempo agotado al abrir el circuito Tor")
    elif b"Problem while accepting rendezvous request" in ln:
        t = _iso_epoch(ln)
        if t:
            _tin["fail"].append(t)
            m = re.search(rb"rendezvous request: ([^\"]{0,80})", ln)
            _conn_ev(t, "rend_fail", m.group(1).decode("utf-8", "replace").rstrip(".") if m else "")
    elif b"Failed to upgrade inbound stream" in ln:
        m = re.search(rb'"upgrade":"([^"]*)"', ln)
        _conn_ev(_iso_epoch(ln), "upgrade_fail", m.group(1).decode() if m else "")
    elif b'"Ping failure' in ln:
        m = re.search(rb'"remote_addr":"/onion3/', ln)
        _conn_ev(_iso_epoch(ln), "ping_fail", "tiempo agotado" if b"Timeout" in ln or b"TimedOut" in ln else "otro",
                 "entrante" if m else "")
    elif b'"Dial error: ' in ln and b"ObtainHsCircuit" in ln:
        why, who = _hs_dial_reason(ln.decode("utf-8", "replace"))
        _conn_ev(_iso_epoch(ln), "hs_dial_fail", why, who)
    elif b"Connection attempt to peer failed" in ln:
        why, who = _dial_reason(ln.decode("utf-8", "replace"))
        _conn_ev(_iso_epoch(ln), "dial_fail", why, who)
    elif b"Onion service status changed" in ln:
        m = re.search(rb'"status":"([^"]*)"', ln)
        _conn_ev(_iso_epoch(ln), "onion_status", m.group(1).decode() if m else "")


def _libp2p_scan():
    """Lee lo nuevo de tracing-libp2p*.log (la primera vez, todo lo que guarda el ASB: ~6 h, ~0,4 s)."""
    with _tin_lock:
        now = time.time()
        if now - _tin["t"] < 30:
            return
        _tin["t"] = now
        files = sorted(LOG_DIR.glob("tracing-libp2p*.log"))
        _tin["has_logs"] = bool(files)
        for f in files:
            try:
                st = f.stat()
            except OSError:
                continue
            pos = _tin["pos"].get(f.name) or 0
            if st.st_size < pos:
                pos = 0
            try:
                with open(f, "rb") as fh:
                    if _tin["since"] is None and st.st_size:
                        _tin["since"] = _iso_epoch(fh.readline())
                    fh.seek(pos)
                    rest = b""
                    while True:
                        chunk = fh.read(8 << 20)
                        if not chunk:
                            break
                        lines = (rest + chunk).split(b"\n")
                        rest = lines.pop()
                        for ln in lines:
                            if (b"Connection " in ln or b"rendezvous request" in ln or b"ping succeeded" in ln
                                    or b"Incoming connection failed" in ln or b"Ping failure" in ln
                                    or b"Failed to upgrade inbound" in ln or b"Dial error: " in ln
                                    or b"Onion service status changed" in ln or b"Rendezvous handshake timed out" in ln
                                    or b"P2P quote request received" in ln):
                                _libp2p_line(ln)
                    _tin["pos"][f.name] = fh.tell() - len(rest)
            except OSError:
                continue
        for gone in set(_tin["pos"]) - {f.name for f in files}:
            del _tin["pos"][gone]
        for q in (_tin["ok"], _tin["fail"], _tin["inc_fail"]):
            while q and q[0] < now - TOR_WINDOW:
                q.popleft()
        for q in (_tin["rtt"], _tin["conn"]):  # 6 h: la tarjeta de Tor usa solo los últimos 10 min
            while q and q[0][0] < now - CONN_WINDOW:
                q.popleft()
        # Si el ASB se reinició, las conexiones de antes ya no existen
        started = SVC.started(SERVICE)
        if started:
            _tin["latest"] = {k: v for k, v in _tin["latest"].items() if v["t"] >= int(started)}
            for k in [k for k, v in _tin["open"].items() if v[-1] < started - 5]:
                del _tin["open"][k]


def cpu_load():
    """{load1, load15, cpus, busy}: carga del equipo; «busy» si la de 1 min pasa del número de núcleos."""
    try:
        l1, _l5, l15 = os.getloadavg()
    except OSError:
        return None
    cpus = os.cpu_count() or 1
    return {"load1": round(l1, 2), "load15": round(l15, 2), "cpus": cpus, "busy": l1 > cpus}


def machine_load():
    """cpu_load() más la memoria y la swap libres en MB (None si no se puede leer /proc/meminfo)."""
    out = cpu_load()
    if out is None:
        return None
    try:
        mem = {k: int(v.split()[0]) // 1024 for k, v in (ln.split(":", 1) for ln in Path("/proc/meminfo").read_text().splitlines())}
    except (OSError, ValueError, IndexError):
        mem = {}
    return {**out, "mem_free_mb": mem.get("MemAvailable"), "swap_free_mb": mem.get("SwapFree") if mem.get("SwapTotal") else None}


def tor_incoming():
    """Conexiones por Tor de la última hora (entradas, fallos), ping de los últimos 10 min y carga de CPU,
    o None si el ASB no escribe tracing-libp2p*.log."""
    _libp2p_scan()
    with _tin_lock:
        if not _tin["has_logs"]:
            return None
        since = time.time() - RTT_WINDOW
        rtts = sorted(v for t, v in _tin["rtt"] if t >= since)
        med = rtts[len(rtts) // 2] if rtts else None
        fsince = time.time() - TOR_FAIL_WINDOW
        ok10 = sum(1 for t in _tin["ok"] if t >= fsince)
        fail10 = sum(1 for t in _tin["inc_fail"] if t >= fsince) + sum(1 for t in _tin["fail"] if t >= fsince)
        latest = {k: dict(v, reason=reason_text(v["reason"])) if "reason" in v else dict(v) for k, v in _tin["latest"].items()}
        return {"latest": latest, "count": len(_tin["ok"]), "last": _tin["ok"][-1] if _tin["ok"] else None,
                "rend_fail": len(_tin["fail"]), "inc_fail": len(_tin["inc_fail"]), "window": TOR_WINDOW,
                "rtt_med": round(med, 2) if med is not None else None, "rtt_n": len(rtts),
                "rtt_slow": med is not None and med >= RTT_SLOW, "rtt_window": RTT_WINDOW,
                "ok_recent": ok10, "fail_recent": fail10, "fail_window": TOR_FAIL_WINDOW,
                "fail_alarm": tor_fail_alarm(ok10, fail10),
                "cpu": cpu_load()}


# Eventos de tracing-tor*.log (arti): un archivo por minuto, solo cuando arti tiene algo que contar.
_ttor = {"pos": {}, "t": 0}
_TOR_PATTERNS = ((b"Circuit took too long to build", "circ_slow", "circuito de Tor tardó demasiado"),
                 (b"failed hsdir desc fetch", "hsdir_fail", ""),
                 (b"Unable to download hidden service descriptor", "hsdir_fail", "ningún directorio respondió"),
                 (b"took too long", "circ_slow", ""))


def _tor_scan():
    with _tin_lock:
        now = time.time()
        if now - _ttor["t"] < 30:
            return
        _ttor["t"] = now
        files = sorted(LOG_DIR.glob("tracing-tor*.log"))
        for f in files:
            try:
                size = f.stat().st_size
            except OSError:
                continue
            pos = _ttor["pos"].get(f.name, 0)
            if size < pos:
                pos = 0
            if size == pos:
                continue
            try:
                with open(f, "rb") as fh:
                    fh.seek(pos)
                    data = fh.read()
            except OSError:
                continue
            cut = data.rfind(b"\n") + 1
            _ttor["pos"][f.name] = pos + cut
            for ln in data[:cut].split(b"\n"):
                lvl_warn = b'"level":"WARN"' in ln or b'"level":"ERROR"' in ln
                for pat, cat, why in _TOR_PATTERNS:
                    if pat in ln:
                        if not why:
                            m = re.search(rb'"error":"([^"]{0,80})', ln)
                            why = m.group(1).decode("utf-8", "replace") if m else ""
                            why = re.sub(r"#\d+", "#N", re.sub(r"ed25519:\S+", "…", why))
                        _conn_ev(_iso_epoch(ln), cat, why)
                        break
                else:
                    if lvl_warn:
                        m = re.search(rb'"message":"([^"]{0,100})', ln)
                        _conn_ev(_iso_epoch(ln), "tor_warn", m.group(1).decode("utf-8", "replace") if m else "")
        for gone in set(_ttor["pos"]) - {f.name for f in files}:
            del _ttor["pos"][gone]


CONN_CATS = [
    # clave, nombre, grupo, explicación
    ("in_ok", "Entrantes completadas", "ok", "Clientes que llegaron a tu .onion y conectaron (normalmente piden precio y se van)."),
    ("in_fail", "Entrantes cortadas", "bad", "Llegaron a tu .onion pero la conexión se cayó antes de completarse: casi siempre un cliente "
                                             "que se rinde (la app corta a los 10 s) o un circuito de Tor que se cierra."),
    ("rend_fail", "Rendezvous fallidos", "bad", "El atomic_xmr no pudo montar el circuito de vuelta hasta el punto de encuentro que eligió el cliente."),
    ("upgrade_fail", "Saludos cifrados fallidos", "bad", "La conexión llegó pero se cayó durante el saludo cifrado (noise)."),
    ("ping_fail", "Pings sin respuesta", "warn", "Un peer ya conectado dejó de contestar al ping."),
    ("hs_dial_fail", "Salientes a .onion fallidas", "bad", "El propio atomic_xmr no pudo conectar con un .onion (puntos de encuentro o peers). "
                                                         "Es el mismo error que da la app de eigenwallet."),
    ("dial_fail", "Salientes directas fallidas", "warn", "El atomic_xmr no pudo conectar con un punto de encuentro por internet (DNS, TLS, caído)."),
    ("out_ok", "Salientes completadas", "ok", "Conexiones que abrió el atomic_xmr y funcionaron (puntos de encuentro, peers)."),
    ("circ_slow", "Circuitos lentos (Tor)", "warn", "arti descartó un circuito por tardar más que su límite aprendido."),
    ("hsdir_fail", "Descripciones no descargadas (Tor)", "bad", "arti no pudo bajar la descripción de un .onion desde los directorios de Tor."),
    ("tor_warn", "Avisos de Tor", "warn", "Mensajes WARN/ERROR del registro de arti."),
    ("onion_status", "Cambios de estado del .onion", "info", "Bootstrapping, Running, DegradedReachable…: arti renueva su publicación."),
    ("closed", "Conexiones cerradas", "info", "Conexiones que terminaron (con su motivo)."),
    ("self_test", "Pruebas propias del panel", "info", "El panel llama por Tor a tu .onion para comprobar que responde y corta tras "
                                                      "el saludo: el atomic_xmr lo apunta como entrante cortada, pero no cuenta como fallo."),
]


def conn_logs_data(qs):
    """Página Logs → Conexiones: eventos de conexión del ASB contados por tipo y por franja."""
    try:
        hours = max(1, min(int(qs.get("hours", ["3"])[0]), 6))
    except ValueError:
        hours = 3
    cat_f = (qs.get("cat", [""])[0] or "")[:20]
    _libp2p_scan()
    _tor_scan()
    now = int(time.time())
    since = now - hours * 3600
    step = 600 if hours <= 3 else 1800
    start = since - since % step
    nb = (now - start) // step + 1
    keys = [c[0] for c in CONN_CATS]
    buckets = [{"t": start + i * step, "c": dict.fromkeys(keys, 0), "rtt": []} for i in range(nb)]
    totals = dict.fromkeys(keys, 0)
    reasons = {k: {} for k in keys}
    events = []
    with _tin_lock:
        evs = [e for e in _tin["conn"] if e[0] >= since]
        rtts = [(t, v) for t, v in _tin["rtt"] if t >= since]
        log_since = _tin["since"]
        has_logs = _tin["has_logs"]
    for t, cat, why, who in evs:
        if cat not in totals:
            continue
        totals[cat] += 1
        if why:
            reasons[cat][why] = reasons[cat].get(why, 0) + 1
        i = (t - start) // step
        if 0 <= i < nb:
            buckets[i]["c"][cat] += 1
        if cat not in ("closed", "out_ok") and (not cat_f or cat == cat_f):
            events.append({"t": t, "cat": cat, "why": why, "who": who})
    for t, v in rtts:
        i = (t - start) // step
        if 0 <= i < nb:
            buckets[i]["rtt"].append(v)
    for b in buckets:
        r = sorted(b.pop("rtt"))
        b["rtt"] = round(r[len(r) // 2], 2) if r else None
        b["pings"] = len(r)
    events.sort(key=lambda e: -e["t"])
    events = [dict(e, why=reason_text(e["why"]), who=I18N.tr("red.srv.entrante") if e["who"] == "entrante" else e["who"])
              for e in events[:300]]
    tr_cat = lambda k, f, es: I18N.tr(f"red.srv.cat.{k}.{f}", default=es)  # noqa: E731
    return {"generated_at": now, "hours": hours, "step": step, "has_logs": has_logs, "log_since": log_since,
            "cats": [{"key": k, "label": tr_cat(k, "label", l), "group": g, "help": tr_cat(k, "help", h), "total": totals[k],
                      "reasons": [[reason_text(w), n] for w, n in sorted(reasons[k].items(), key=lambda x: -x[1])[:8]]}
                     for k, l, g, h in CONN_CATS],
            "buckets": buckets, "events": events, "cpu": cpu_load()}


def public_ip_data():
    """Red → Conexiones, «Consultar»: la IP de internet («vía», en el idioma del panel)."""
    v = dict(CX.public_ip())
    if v.get("via") == CX.OPENDNS:
        v["via"] = I18N.tr("red.srv.cx.opendns")
    return v


def conexiones_data(public=False):
    """Todo lo de la página Conexiones: red del equipo, identidad de red del ASB, nodos y servidores,
    conexiones P2P y sockets del proceso con su destino y si van por Tor. Sin contraseñas."""
    st = status()
    m = (st.get("rpc") or {}).get("methods") or {}
    res = lambda k: (m.get(k) or {}).get("result")  # noqa: E731
    pid = SVC.pid(SERVICE)
    flat = flatten(effective_config() or {})
    eps = CX.config_endpoints(flat)
    dns = CX.resolve(sorted({e["host"] for e in eps}))
    relays = CX.tor_relays(asb_data_dir() / "tor" / "cache" / "dir_blobs")
    listen = CX.listening(pid)
    listen_ports = {p for _h, p in listen if p}
    rpc_port = int((re.search(r":(\d+)", RPC_URL) or [0, 0])[1])
    socks = CX.sockets(pid)
    pool = not active_daemon_url()

    by_ip = {}
    for e in eps:
        for ip in dns.get(e["host"], []) or ([e["host"]] if re.match(r"^[\d.]+$|:", e["host"]) else []):
            by_ip.setdefault((ip, e["port"]), set()).add(e["label"] + (f" · {e['host']}" if e["host"] not in ip else ""))
    rows = []
    for la, lp, ra, rp in socks:
        if (ra, rp) in relays["map"]:
            what, via = I18N.tr("red.srv.cx.rele", nombre=relays["map"][(ra, rp)]), "tor"
        elif lp in listen_ports and lp != rpc_port:
            what, via = I18N.tr("red.srv.cx.entrante_directa"), "directa"
        elif (ra, rp) in by_ip:
            what, via = " / ".join(sorted(by_ip[(ra, rp)])), "directa"
        elif pool and rp in (18081, 18089):
            what, via = I18N.tr("red.srv.cx.pool"), "directa"
        elif lp == rpc_port or rp == rpc_port:
            continue  # el propio panel hablando con el RPC
        else:
            what, via = I18N.tr("red.srv.cx.sin_identificar"), "directa"
        rows.append({"local": f"{la}:{lp}", "remote": ra, "port": rp, "what": what, "via": via,
                     "net": "red local" if CX.is_private(ra) else "internet"})
    rows.sort(key=lambda r: (r["via"] != "tor", r["what"], r["remote"]))

    servers = []
    seen = set()
    for e in eps:
        k = (e["label"], e["host"], e["port"])
        if k in seen or e["label"] == e["key"].split(".")[-1]:
            continue
        seen.add(k)
        ips = dns.get(e["host"], [])
        servers.append({"label": e["label"], "host": e["host"], "port": e["port"], "onion": e["onion"], "off": False,
                        "ips": ips[:4], "dns_blocked": bool(ips) and all(CX.is_blackhole(i) for i in ips),
                        "lan": bool(ips) and all(CX.is_private(i) for i in ips),
                        "connected": any(r["remote"] in ips and r["port"] == e["port"] for r in rows)})
    servers.sort(key=lambda s: (s["label"], s["host"]))

    nd = node_data()
    act = active_daemon_url()
    base = split_url(act)[0] if act else None
    last = (nd.get("backup" if nd.get("using_backup") else "primary") or {}).get("last") or {}
    node = {"pool": pool, "url": scrub(base) if base else None, "using_backup": nd.get("using_backup"), "trusted": nd.get("trusted"),
            "ok": last.get("ok"), "ms": last.get("ms"), "height": last.get("height"), "synced": last.get("synced"), "t": last.get("t")}

    lp2p = libp2p_state()
    reg = (res("registration_status") or {}).get("registrations") or []
    on = res("onion_service_status") or {}
    return {
        "generated_at": int(time.time()),
        "asb_running": bool(pid),
        "net": CX.network_info(),
        "public": public_ip_data() if public else None,
        "asb": {"peer_id": (res("peer_id") or {}).get("peer_id"),
                "multiaddresses": (res("multiaddresses") or {}).get("multiaddresses") or [],
                "active_connections": (res("active_connections") or {}).get("connections"),
                "onion": {"state": on.get("state"), "reachable": on.get("reachable"), "working": on.get("working"), "incoming": on.get("incoming"),
                          "selftest": SELFTEST.summary()},
                "listen": [{"ip": h, "port": p, "what": I18N.tr("red.srv.cx.rpc") if p == rpc_port else I18N.tr("red.srv.cx.p2p"),
                            "local_only": h in ("127.0.0.1", "::1")} for h, p in listen]},
        "rendezvous": [{"address": r.get("address"), "connection": r.get("connection"), "registration": r.get("registration"),
                        "paused": r.get("paused") is True, "disabled": r.get("disabled") is True,
                        "ignored": r.get("ignored") is True, "dialing": r.get("dialing") is True, "failed_dials": r.get("failed_dials") or 0} for r in reg],
        "node": node,
        "servers": servers,
        "p2p": lp2p,
        "sockets": rows,
        "tor": {"relays_known": relays["count"], "consensus": relays["valid_after"]},
    }


# ------------------------------------------------------------------ mercado ---
# Makers activos con su precio y cantidades: el registro público que usa la app de eigenwallet (y su
# documentación). Solo trae los makers que conoce ese registro; la app además pregunta a los puntos de
# encuentro de la red P2P, así que puede ver alguno más.
MARKET_URL = os.environ.get("MAKERS_REGISTRY_URL", "https://api.unstoppableswap.net/api/list")
_mkt = {"t": 0, "v": None, "err": None}
_mkt_lock = threading.Lock()


def _sats(v):
    """Cantidad de bitcoin del ASB/registro -> BTC (acepta satoshis o «0.0065 BTC»)."""
    if isinstance(v, (int, float)):
        return v / 1e8
    m = re.match(r"^\s*([\d.]+)\s*BTC", str(v or ""))
    return float(m.group(1)) if m else None


def _maddr_route(a):
    a = a or ""
    m = re.match(r"^/onion3/([a-z2-7]{56}):(\d+)", a)
    if m:
        return "tor", f"{m.group(1)[:10]}….onion"
    m = re.match(r"^/(?:dns4?|dns6|ip4|ip6)/([^/]+)/tcp/(\d+)(/wss)?", a)
    return ("directa", f"{m.group(1)}:{m.group(2)}{' (wss)' if m.group(3) else ''}") if m else ("directa", a[:60])


def market_data(force=False):
    with _mkt_lock:
        if force or not _mkt["v"] or time.time() - _mkt["t"] > 120:
            try:
                req = urllib.request.Request(MARKET_URL, headers={"User-Agent": "panel-asb"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    lst = json.loads(r.read().decode())
                if not isinstance(lst, list):
                    raise ValueError(I18N.tr("mercado.srv.registro_inesperado"))
                _mkt.update(t=time.time(), v=lst, err=None)
            except Exception as e:  # noqa: BLE001
                _mkt.update(err=scrub(str(e))[:200], t=time.time() if not _mkt["v"] else _mkt["t"])
        lst, err, fetched = _mkt["v"] or [], _mkt["err"], _mkt["t"]
    LOGIDX.update()
    market = LOGIDX.market[-1][1] if LOGIDX.market else None
    flat = flatten(effective_config() or {})
    testnet = str(flat.get("bitcoin.network", "Mainnet")).lower() != "mainnet"
    m = ((status().get("rpc") or {}).get("methods") or {})
    mine = ((m.get("peer_id") or {}).get("result") or {}).get("peer_id")
    q = (m.get("get_current_quote") or {}).get("result") or {}
    makers = []
    for x in lst:
        if bool(x.get("testnet")) != testnet:
            continue
        price = _sats(x.get("price"))
        via, where = _maddr_route(x.get("multiAddr"))
        makers.append({"peer": x.get("peerId"), "addr": x.get("multiAddr"), "via": via, "where": where,
                       "price": price, "min": _sats(x.get("minSwapAmount")), "max": _sats(x.get("maxSwapAmount")),
                       "markup": round((price / market - 1) * 100, 2) if price and market else None,
                       "version": x.get("version"), "age_days": int(x["age"] / 86400) if isinstance(x.get("age"), (int, float)) else None,
                       "recommended": bool(x.get("recommended")), "relevancy": x.get("relevancy"),
                       "mine": bool(mine) and x.get("peerId") == mine, "in_registry": True})
    if mine and not any(k["mine"] for k in makers) and q.get("price") is not None:
        price = _sats(q.get("price"))
        makers.append({"peer": mine, "addr": None, "via": "tor", "where": I18N.tr("mercado.srv.tu_atomic"), "price": price,
                       "min": _sats(q.get("min_quantity")), "max": _sats(q.get("max_quantity")),
                       "markup": round((price / market - 1) * 100, 2) if price and market else None,
                       "version": None, "age_days": None, "recommended": False, "relevancy": None,
                       "mine": True, "in_registry": False})
    bal = (m.get("bitcoin_balance") or {}).get("result")
    bal = bal.get("balance") if isinstance(bal, dict) else bal
    s = WD.settings()
    buy = {"enabled": PS.get()["withdraw_btc"], "xmr_address": ((m.get("monero_address") or {}).get("result") or {}).get("address"),
           "btc_balance": RT.fmt_btc(bal) if isinstance(bal, int) else None, "allowlist_only": s["allowlist_only"],
           "daily_limit_btc": s["daily_limit_btc"], "used_24h_btc": RT.fmt_btc(WD.used_24h("btc")), "network": btc_network(),
           "rpc_configured": PASSWORD_FILE.exists()}
    return {"makers": makers, "market": market, "fetched": int(fetched) if fetched else None, "error": err,
            "source": MARKET_URL, "testnet": testnet, "buy": buy}


def libp2p_state():
    """Conexiones P2P abiertas (según el log) y los últimos eventos."""
    _libp2p_scan()
    with _tin_lock:
        conns = []
        for (peer, key), ts in _tin["open"].items():
            inc = key.startswith("L|")
            addr = key.split("|")[-1]
            for t in ts:
                conns.append({"peer": peer, "in": inc, "addr": addr, "since": t})
        conns.sort(key=lambda c: c["since"])
        events = [dict(e, why=reason_text(e["why"])) if e.get("why") else e for e in list(_tin["events"])[-40:][::-1]]
        return {"has_logs": _tin["has_logs"], "open": conns, "events": events,
                "log_since": _tin["since"], "incoming_1h": len(_tin["ok"]), "rend_fail_1h": len(_tin["fail"]),
                "inc_fail_1h": len(_tin["inc_fail"])}


# «Detenido a mano» desde Estado: mientras exista este archivo nada del panel vuelve a arrancar el atomic_xmr
# (ni el lanzador del paquete LXC/Docker al reiniciar el contenedor, ni el actualizador, ni una restauración).
# Lo crea «Detener» y lo borra «Iniciar». El actualizador lo busca en /var/lib/atomic-market/panel.
ASB_HELD_FILE = HERE / "asb-detenido.json"


def asb_held():
    """{"t": epoch} si el atomic_xmr se detuvo a mano desde el panel; None si no."""
    try:
        d = json.loads(ASB_HELD_FILE.read_text())
        return d if isinstance(d, dict) else {"t": None}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"t": None}


def service_status():
    st = SVC.status(SERVICE)
    held = asb_held()
    if held and not st.get("error"):
        if st.get("active") == "active":
            # Alguien lo arrancó fuera del panel (o el sistema al reiniciar): la marca ya no vale.
            if time.time() - (held.get("t") or 0) > 120:
                ASB_HELD_FILE.unlink(missing_ok=True)
        else:
            st["held"] = held.get("t") or True
    return st


# Cuánto tiempo apagado (sin la marca de detenido a mano) antes de parar también el atomic_btc: un reinicio del
# atomic_xmr (Reiniciar, cambio de identidad, Nym…) dura unos segundos y no debe cortar una compra en marcha.
COMPRA_PAUSE_AFTER = 90


def compra_asb_off():
    """Para el atomic_btc (compra_xmr.Compra asb_off): None si el atomic_xmr está en marcha; si no, por qué no se
    puede comprar, reanudar ni buscar makers. Detenido a mano cuenta ya desde que se pulsa «Detener»."""
    if asb_held() or asb_down():
        return I18N.tr("compra.off.motivo")
    return None


def compra_asb_pause():
    """¿Hay que parar lo que esté haciendo el atomic_btc? Detenido a mano, o apagado más de COMPRA_PAUSE_AFTER s."""
    if asb_held() and asb_down():
        return True
    p = asb_proc()
    return not p.get("error") and not p.get("pid") and bool(p.get("down_since")) and time.time() - p["down_since"] >= COMPRA_PAUSE_AFTER


def asb_stop(force=False):
    """Estado → «Detener»: para el atomic_xmr con su gestor (systemd, launchd o Supervisor) y deja la marca de
    detenido a mano; el atomic_btc se para con él (búsqueda de makers y compra o reanudación en marcha; sus swaps
    se reanudan solos al volver a iniciarlo). Con swaps en curso del atomic_xmr o compras del atomic_btc sin
    terminar (o si no se puede comprobar) no hace nada salvo con force."""
    if not force:
        try:
            cp = COMPRA.at_risk()
        except Exception:  # noqa: BLE001  (sin poder leer su base de datos: se avisa igual)
            cp = None
        extra, msgs = {}, []
        if SVC.pid(SERVICE):   # si ya está parado no hay a quién preguntar ni nada que cortar
            try:
                sw = active_swaps()
            except EditError as e:
                sw = None
                msgs.append(I18N.tr("estado.srv.stop_sin_comprobar", error=e))
            if sw:
                extra["swaps"] = len(sw)
                msgs.append(I18N.tr("estado.srv.stop_swaps", n=len(sw)))
        if cp:
            extra["compra"] = len(cp)
            msgs.append(I18N.tr("estado.srv.stop_compra", n=len(cp), lista=", ".join(
                f"{x['swap_id'][:8]} ({x.get('label') or x.get('state') or '?'})" for x in cp[:5])))
        elif cp is None:
            msgs.append(I18N.tr("estado.srv.stop_compra_sin_comprobar"))
        if msgs:
            return {"ok": False, "need_force": True, **extra, "message": "\n\n".join(msgs)}
    tmp = ASB_HELD_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"t": int(time.time())}))
    os.replace(tmp, ASB_HELD_FILE)
    # Primero el atomic_btc (con la marca puesta ya no arranca nada nuevo), luego el atomic_xmr.
    try:
        paused = COMPRA.pause_all()
    except Exception as e:  # noqa: BLE001  (el vigilante lo vuelve a intentar en 15 s)
        print(f"atomic_btc: no se pudo parar al detener el atomic_xmr: {e}", flush=True)
        paused = {}
    try:
        SVC.set_running(SERVICE, False)
    except RuntimeError as e:
        ASB_HELD_FILE.unlink(missing_ok=True)
        asb_proc_invalidate()
        COMPRA.wake.set()     # sigue en marcha: el atomic_btc vuelve a lo suyo
        raise EditError(str(e)) from None
    asb_proc_invalidate()
    STATUS.invalidate()
    msg = I18N.tr("estado.srv.stop_ok")
    if paused.get("job") or paused.get("watch"):
        msg += " " + I18N.tr("estado.srv.stop_ok_btc")
    return {"ok": True, "message": msg, "atomic_btc": paused}


def asb_start():
    """Estado → «Iniciar»: quita la marca de detenido a mano y arranca el atomic_xmr con su gestor."""
    held = asb_held()
    ASB_HELD_FILE.unlink(missing_ok=True)   # antes de arrancar: el lanzador del paquete se para solo si la ve
    if SVC.pid(SERVICE):
        asb_proc_invalidate()
        COMPRA.wake.set()
        STATUS.invalidate()
        return {"ok": True, "message": I18N.tr("estado.srv.start_ya")}
    try:
        SVC.set_running(SERVICE, True)
    except RuntimeError as e:
        if held:
            ASB_HELD_FILE.write_text(json.dumps(held))
        raise EditError(str(e)) from None
    asb_proc_invalidate()
    COMPRA.wake.set()          # el atomic_btc vuelve a estar disponible: reanuda ya sus swaps pendientes
    STATUS.invalidate()
    return {"ok": True, "message": I18N.tr("estado.srv.start_ok")}


def tail_lines(path, max_bytes=600_000):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    lines = data.splitlines()
    if size > max_bytes:
        lines = lines[1:]
    return lines


def newest_log_lines(path, max_bytes=600_000):
    """Recorre registros JSONL desde el final sin cargar toda la ventana en memoria."""
    try:
        with open(path, "rb") as f:
            end = f.seek(0, os.SEEK_END)
            start = max(0, end - max_bytes)
            fragments = []
            while end > start:
                size = min(65536, end - start)
                end -= size
                f.seek(end)
                parts = f.read(size).split(b"\n")
                fragments.append(parts.pop())
                if parts:
                    raw = b"".join(reversed(fragments))
                    if raw:
                        yield raw.rstrip(b"\r").decode("utf-8", "replace")
                    fragments = [parts[0]]
                    for raw in reversed(parts[1:]):
                        yield raw.rstrip(b"\r").decode("utf-8", "replace")
            if not start and fragments:
                yield b"".join(reversed(fragments)).rstrip(b"\r").decode("utf-8", "replace")
    except OSError:
        return


def latest_log_quote():
    for line in newest_log_lines(LOG_FILE):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        fields = event.get("fields", {})
        if fields.get("message") == "Computed quote":
            return quote_fields(fields, event.get("timestamp", ""))
    return None


def quote_fields(fields, timestamp):
    return {"timestamp": timestamp, **{k: v for k, v in fields.items() if k != "message"}}


FEE_PROPOSAL_RE = re.compile(r"Proposed swap fee rate (\d+) sat/kvB is outside local limits (\d+)\.\.=(\d+) sat/kvB")


def log_hint(text):
    """Explicación en castellano de avisos del log que se repiten y tienen arreglo conocido (o None)."""
    if "reserve proof" in (text or "") and "Zero balance" in text:
        return I18N.tr("estado.srv.hint.zero_balance")
    m = FEE_PROPOSAL_RE.search(text or "")
    if not m:
        return None
    rate, lo, hi = (int(x) / 1000 for x in m.groups())
    comma = I18N.current() == "es"   # 2,5 sat/vB en español; 2.5 en inglés
    num = lambda v: f"{v:.3f}".rstrip("0").rstrip(".").replace(".", "," if comma else ".")
    head = I18N.tr("estado.srv.hint.fee_head", rate=num(rate), lo=num(lo), hi=num(hi))
    return head + I18N.tr("estado.srv.hint.fee_low" if rate < lo else "estado.srv.hint.fee_high")


# Avisos por servidor del Electrum del atomic_xmr (llevan server_url): fallos y la vuelta a responder.
ELECTRUM_SERVER_FAIL = ("Electrum no responde", "Conexión con Electrum perdida", "Electrum lento")
ELECTRUM_SERVER_OK = "Electrum vuelve a responder"
ELECTRUM_SERVER_WINDOW = 1800   # segundos: solo los fallos de la última media hora
ELECTRUM_SERVER_MIN_FAILS = 3   # a partir de cuántos fallos se señala el servidor


def electrum_server_why(text):
    """El motivo de un fallo de un servidor Electrum concreto, en corto."""
    e = (text or "").lower()
    if "unknownissuer" in e or "certificate" in e or "invalidcertificate" in e:
        why = "tls"
    elif "lento" in e:
        why = "lento"
    elif "timed out" in e or "timeout" in e or "wouldblock" in e or "resource temporarily unavailable" in e:
        why = "timeout"
    elif "name resolution" in e or "name or service not known" in e or "dns" in e:
        why = "dns"
    elif "refused" in e:
        why = "refused"
    elif "reset" in e or "broken pipe" in e or "eof" in e:
        why = "reset"
    else:
        why = "otro"
    return I18N.tr("estado.srv.electrum." + why)


def electrum_server_health(entries, urls, now):
    """Servidores de electrum_rpc_urls que fallan una y otra vez según el log del atomic_xmr.

    entries: (unix_ts, message, server_url, detail) de más antiguo a más reciente. Un servidor se señala con
    ELECTRUM_SERVER_MIN_FAILS fallos o más en ELECTRUM_SERVER_WINDOW y si no ha vuelto a responder después
    del último. Devuelve [{url, failures, last, why}], el que más falla primero."""
    wanted = set(urls or [])
    stats = {}
    for ts, msg, url, detail in entries:
        if url not in wanted or ts is None or now - ts > ELECTRUM_SERVER_WINDOW:
            continue
        st = stats.setdefault(url, {"url": url, "failures": 0, "last": None, "why": "", "recovered": False})
        if msg.startswith(ELECTRUM_SERVER_OK):
            st["recovered"] = True
        elif msg.startswith(ELECTRUM_SERVER_FAIL):
            st.update(failures=st["failures"] + 1, last=ts, recovered=False,
                      why=electrum_server_why(f"{msg} {detail}"))
    bad = [{k: v for k, v in st.items() if k != "recovered"} for st in stats.values()
           if st["failures"] >= ELECTRUM_SERVER_MIN_FAILS and not st["recovered"]]
    return sorted(bad, key=lambda st: -st["failures"])


def log_time(ts):
    """Segundos unix de la hora de una línea del log (tracing escribe hasta nanosegundos y «Z»)."""
    try:
        ts = re.sub(r"(\.\d{6})\d+", r"\1", ts).replace("Z", "+00:00")
        return datetime.fromisoformat(ts).timestamp()
    except (AttributeError, ValueError):
        return None


# El ASB anota como ERROR «Failed to receive request-response request from peer» cuando el cliente se va a
# media petición (cierra la conexión o el circuito de Tor, o no llega a mandarla a tiempo). En Tor eso es lo
# normal y no es un fallo del atomic_xmr: no cuenta como error ni sale en «Avisos recientes».
CLIENT_GONE_MSG = "Failed to receive request-response request from peer"
_CLIENT_GONE_ERR = ("ConnectionClosed", "EndReceived", "CircuitClosed", "ConnectionReset", "BrokenPipe",
                    "UnexpectedEof", "Timeout", "TimedOut")


def client_gone(msg, err):
    """True si la línea del log es un cliente que colgó a media petición (no un error de verdad)."""
    return msg == CLIENT_GONE_MSG and any(k in str(err) for k in _CLIENT_GONE_ERR)


def log_summary():
    last_quote = None
    events = []
    counts = {"WARN": 0, "ERROR": 0}
    client_gone_n = 0
    quotes = []
    electrum_entries = []
    for line in tail_lines(LOG_FILE):
        try:
            j = json.loads(line)
        except ValueError:
            continue
        f = j.get("fields", {})
        msg = f.get("message", "")
        lvl = j.get("level", "")
        ts = j.get("timestamp", "")
        if f.get("server_url") and msg.startswith(ELECTRUM_SERVER_FAIL + (ELECTRUM_SERVER_OK,)):
            electrum_entries.append((log_time(ts), msg, f["server_url"], str(f.get("error") or "")))
        if msg == "Computed quote":
            last_quote = quote_fields(f, ts)
            m = re.match(r"([\d.]+)", f.get("ask_price", ""))
            if m:
                quotes.append([ts, float(m.group(1))])
        if lvl in counts:
            err = f.get("err") or f.get("error") or ""
            if client_gone(msg, err):
                client_gone_n += 1
                continue
            counts[lvl] += 1
            events.append({
                "timestamp": ts,
                "level": lvl,
                "message": scrub(msg),
                "detail": scrub(str(err))[:600],
                "hint": log_hint(msg + " " + str(err)),
            })
    return {
        "last_quote": last_quote,
        "quote_history": quotes[-120:],
        "recent": collapse_repeats(events[::-1])[:25],
        "counts_in_window": counts,
        "client_gone": client_gone_n,
        "electrum_servers": electrum_server_health(
            electrum_entries, flatten(effective_config() or {}).get("bitcoin.electrum_rpc_urls") or [], time.time()),
    }


def collapse_repeats(events):
    """Junta los avisos iguales (mismo nivel, mensaje y detalle; solo cambia la hora) en uno, con «count» y la
    hora de la primera vez en «first». events va de más reciente a más antiguo; cada grupo queda donde su último."""
    out, seen = [], {}
    for e in events:
        key = (e["level"], e["message"], e.get("detail", ""))
        if key in seen:
            seen[key]["count"] += 1
            seen[key]["first"] = e["timestamp"]
            continue
        seen[key] = {**e, "count": 1, "first": e["timestamp"]}
        out.append(seen[key])
    return out


# Fallos del Electrum del ASB (lo mismo que ELECTRUM_RE en index.html): sin él no cotiza, pero no es el precio.
ELECTRUM_ERR_RE = re.compile(r"electrum|bitcoin wallet (health|failed)|name resolution|name or service not known|fee rate from|"
                             r"min relay fee|failed to get the swap fee rate|broken pipe|header notifications", re.I)


def electrum_why(err):
    """La causa de un fallo de Electrum, en corto (como electrumWhy en index.html)."""
    e = str(err or "")
    for pat, why in ((r"name resolution|name or service not known|nodename nor servname|getaddrinfo", "DNS no resuelve"),
                     (r"timed out|timeout|deadline", "tiempo agotado"), (r"broken pipe", "conexión cortada (Broken pipe)"),
                     (r"connection refused", "conexión rechazada"), (r"connection reset|eof|closed", "conexión cortada"),
                     (r"certificate|tls|ssl", "error TLS"), (r"header notifications", "no avisa de bloques nuevos"),
                     (r"fee rate|relay fee", "no da la comisión de red")):
        if re.search(pat, e, re.I):
            return why
    return "no responde"


def _quote_reason(err):
    e = str(err or "")
    if ELECTRUM_ERR_RE.search(e) and "outside local limits" not in e:
        return f"Electrum (BTC) no responde ({electrum_why(e)}); el precio no tiene la culpa"
    if "Monero daemon" in e:
        return "el nodo Monero no responde bien" + (" (corta la conexión: ChannelClosed)" if "ChannelClosed" in e else ": " + e.splitlines()[-1].strip()[:100])
    if "latest rate" in e or "stale" in e:
        return "no hay una cotización reciente de la fuente configurada"
    if "balance" in e.lower() or "monero" in e.lower():
        return "problema con la wallet Monero: " + e.splitlines()[0][:120]
    return e.splitlines()[0][:160] or "motivo desconocido"


def quote_health():
    """¿Tiene precio el ASB? Mira en el log el último «Computed quote» y los «Failed to make quote» posteriores.
    bad: el último evento es un fallo reciente; since: primer fallo de la racha (dentro de lo que cubre el log)."""
    last_ok = first_bad = last_bad = None
    reason, n = None, 0
    for line in tail_lines(LOG_FILE, 800_000):
        if "quote" not in line:
            continue
        try:
            j = json.loads(line)
        except ValueError:
            continue
        msg, ts = j.get("fields", {}).get("message", ""), j.get("timestamp", "")
        if msg == "Computed quote":
            last_ok, first_bad, n = ts, None, 0
        elif msg.startswith("Failed to make quote"):
            first_bad = first_bad or ts
            last_bad, n = ts, n + 1
            reason = _quote_reason(j["fields"].get("err"))
    recent = bool(last_bad) and time.time() - iso_to_epoch(last_bad) < 600
    bad = bool(first_bad) and recent
    return {"bad": bad, "since": iso_to_epoch(first_bad) if bad else None, "reason": reason if bad else None,
            "failures": n if bad else 0, "last_ok": iso_to_epoch(last_ok) if last_ok else None}


CONFIG_FILE = Path(os.environ.get("ASB_CONFIG_FILE", str(ASB_HOME / "config.toml")))
SECRET_KEY = re.compile(r"pass|secret|token|seed|mnemonic|private|auth|api_key", re.I)


def mask(obj, key=""):
    if isinstance(obj, dict):
        return {k: mask(v, k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask(v, key) for v in obj]
    if isinstance(obj, str):
        if SECRET_KEY.search(key) and not key.endswith(("_url", "_urls")):
            return "*** oculto ***"
        return scrub(obj)
    return obj


def market_from_log():
    avg = ask = ts = None
    for line in tail_lines(LOG_FILE, 300_000):
        if "average_ask" not in line and "Computed quote" not in line:
            continue
        try:
            j = json.loads(line)
        except ValueError:
            continue
        f = j.get("fields", {})
        if "average_ask" in f:
            avg = f["average_ask"]
        if f.get("message") == "Computed quote":
            ask, ts = f.get("ask_price"), j.get("timestamp")
    return {"average_ask": avg, "ask_price": ask, "timestamp": ts}


def config_data():
    import tomllib
    out = {"file": str(CONFIG_FILE)}
    cur = {}
    try:
        st = CONFIG_FILE.stat()
        out["modified"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))
        cur = tomllib.loads(CONFIG_FILE.read_text())
        out["config"] = mask(cur)
    except Exception as e:  # noqa: BLE001
        out["error"] = scrub(str(e))
    ex = SVC.exec_line(SERVICE)
    out["exec_start"] = scrub(ex) if ex else None
    out["market"] = market_from_log()
    eff = effective_config()
    out["effective"] = mask(eff) if eff else None
    out["editable"] = {k: list(v) for k, v in edit_specs(eff, cur).items()}
    out["readonly"] = sorted(READONLY)
    out["pending_restart"] = config_pending_restart()
    net = xmr_network()
    out["developer_tip_default"] = {"network": net, "address": DEFAULT_DEVELOPER_TIP_ADDRESS.get(net)}
    conf = PRECIOS.url_conf()
    out["coingecko_feed"] = {**PRECIOS.feed_status(), "web": bool(conf["url"])}
    fe, flat_eff = out["coingecko_feed"], flatten(eff)
    validity = flat_eff.get("maker.price_ticker_validity_duration_secs") or 3600
    if (eff and fe["ask"] and fe["age"] is not None and fe["age"] <= validity
            and not any(k.startswith("maker.") and OBSOLETE_KEY.match(k) for k in flat_eff)):
        # ASB nuevo: su precio de mercado es el del archivo que publica el panel (CoinGecko o la URL configurada).
        out["market"]["average_ask"] = fe["ask"] + " BTC"
    out["rendezvous_only_onion"] = PS.get()["rendezvous_only_onion"]
    out["can_edit"] = PASSWORD_FILE.exists()
    out["config_backups"] = config_backup_list()
    if PASSWORD_FILE.exists():
        out["external_redeem"] = rpc_call("get_external_bitcoin_redeem_address",
                                          PASSWORD_FILE.read_text().strip())
    return out


# Para distinguir «arrancando» (este proceso aún no ha contestado nunca por RPC) de «no responde» (contestó y ya no).
_rpc_seen = {"pid": None, "since": None, "ok": False}


def asb_off_state(service, proc, rpc_ok, log=None, now=None):
    """Estado del atomic_xmr cuando su RPC no contesta (None si contesta): {"state", "since"?, "last_log"?}.
    state: «held» (detenido a mano), «stopped» (no está en marcha: caído o sin arrancar), «starting» (el proceso
    está en marcha pero aún no ha contestado nunca) o «unresponsive» (contestaba y ha dejado de hacerlo)."""
    now = now or time.time()
    pid = proc.get("pid")
    if pid != _rpc_seen["pid"]:
        _rpc_seen.update(pid=pid, since=now if pid else None, ok=False)
    if rpc_ok:
        _rpc_seen["ok"] = True
        return None
    running = bool(pid) or (proc.get("error") is not None and service.get("active") == "active")
    if service.get("held") and not running:
        return {"state": "held", "since": service["held"] if isinstance(service["held"], (int, float)) and service["held"] is not True else None}
    if running:
        out = {"state": "unresponsive" if _rpc_seen["ok"] else "starting", "since": _rpc_seen["since"]}
    else:
        out = {"state": "stopped", "since": proc.get("down_since")}
    # La última línea útil del log (el último ERROR; si no hay, el último WARN), por si se ha caído.
    rec = (log or {}).get("recent") or []
    last = next((e for e in rec if e.get("level") == "ERROR"), None) or (rec[0] if rec else None)
    if last and out["state"] != "starting":
        out["last_log"] = {k: last.get(k) for k in ("timestamp", "level", "message", "detail", "hint")}
    return out


def _collect_status():
    service = service_status()
    proc = asb_proc(0)   # dato fresco: el interruptor de Estado lo usa para asentarse
    log = log_summary()
    configured = PASSWORD_FILE.exists()
    # Con el proceso parado no se pregunta al RPC (no hay nadie escuchando): se dice que está apagado y ya.
    if configured and not proc.get("error") and not proc.get("pid"):
        rpc = {"configured": True, "methods": {}, "skipped": True}
    else:
        rpc = rpc_all()
    rpc_ok = any("result" in result for result in rpc["methods"].values())
    off = asb_off_state(service, proc, rpc_ok, log) if configured else None
    snap = {"generated_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "service": service, "rpc": rpc, "log": log, "tor_route": nym_tor_route(),
            "asb_running": None if not configured else rpc_ok, "asb_off": off}
    if off:
        # Apagado (o sin contestar): ni oferta ni saldos del RPC; solo lo que el panel sabe por su cuenta.
        snap["rpc"] = {"configured": True, "methods": {}, "down": True}
        snap["electrum_check"] = electrum_check()
        snap["wallets"] = wallet_rows({}, refresh=False)
        snap["xmr_detail"], snap["btc_redeem"] = None, btc_redeem_cached(None)
        error = I18N.tr("estado.srv.stale_servicio") if service.get("error") and proc.get("error") else None
    else:
        snap["xmr_detail"] = asb_xmr_detail(rpc["methods"])
        snap["btc_redeem"] = btc_redeem_cached(rpc["methods"].get("get_external_bitcoin_redeem_address"))
        error = I18N.tr("estado.srv.stale_servicio") if service.get("error") else None
    return snap, error


def nym_tor_route():
    try:
        return NYM.tor_route()
    except Exception:  # noqa: BLE001 - la tarjeta de Tor no depende de Nym
        return None


def status():
    return STATUS.get(wait=True)


# ---------------------------------------------------------------- wallets ---
BTC_DB = Path(os.environ.get("ASB_BTC_DB", str(ASB_HOME / "data" / "wallet" / "wallet-post-bdk-1.0" / "wallet-db.sqlite")))
LOG_DIR = LOG_FILE.parent


def _ts_epoch(ts):
    try:
        return calendar.timegm(time.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


def xmr_from_logs(since=None):
    """Saldo total/desbloqueado y sincronización, leídos del log de la wallet Monero. since: hora del último
    cambio de cartera; lo anterior es de la cartera de antes y no se usa."""
    out = {}
    files = sorted(LOG_DIR.glob("tracing-monero-wallet.*"), key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files[:2]:
        for line in newest_log_lines(f, 400_000):
            if "Refresh done" in line and "refresh" not in out:
                m = re.search(r"balance \(all accounts\): ([\d.]+), unlocked: ([\d.]+)", line)
                ts = re.search(r'"timestamp":"([^"]+)"', line)
                if m and not (since and (_ts_epoch(ts.group(1) if ts else None) or 0) < since):
                    out["refresh"] = {"total": m.group(1), "unlocked": m.group(2), "timestamp": ts.group(1) if ts else None}
            if "Pulled blocks" in line and "sync" not in out:
                # "count 0" significa que no había bloques nuevos y la altura viene a 0: se ignora.
                m = re.search(r"count (\d+), height (\d+), node height (\d+)", line)
                if m and int(m.group(1)) > 0:
                    out["sync"] = {"wallet_height": int(m.group(2)), "node_height": int(m.group(3))}
            if "refresh" in out and "sync" in out:
                return out
    return out


def btc_from_db():
    """Transacciones de la wallet BTC (BDK). Nunca lee las columnas de descriptores."""
    import sqlite3
    out = {"txs": [], "synced_height": None, "addresses_used": 0}
    try:
        c = sqlite3.connect(f"file:{BTC_DB}?mode=ro", uri=True, timeout=3)
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}
    try:
        out["synced_height"] = c.execute("select max(block_height) from bdk_blocks").fetchone()[0]
        out["addresses_used"] = c.execute("select coalesce(sum(last_revealed + 1),0) from bdk_descriptor_last_revealed").fetchone()[0]
        mine = {r[0] for r in c.execute("select spk from bdk_descriptor_derived_spks")}
        received = {}
        for txid, value, script in c.execute("select txid, value, script from bdk_txouts"):
            if script in mine:
                received[txid] = received.get(txid, 0) + value
        anchors = {t: (h, ct) for t, h, ct in c.execute("select txid, block_height, confirmation_time from bdk_anchors")}
        for txid, first_seen, last_seen in c.execute("select txid, first_seen, last_seen from bdk_txs"):
            h, ct = anchors.get(txid, (None, None))
            out["txs"].append({
                "txid": txid,
                "received_sats": received.get(txid, 0),
                "block_height": h,
                "time": ct if ct and ct > 0 else (first_seen or last_seen),
            })
        out["txs"].sort(key=lambda t: t["time"] or 0, reverse=True)
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    finally:
        c.close()
    return out


def wallets_data():
    out = {"rpc_configured": PASSWORD_FILE.exists()}
    rpc = {}
    if out["rpc_configured"]:
        pw = PASSWORD_FILE.read_text().strip()
        for m in ("monero_address", "monero_balance", "bitcoin_balance", "get_external_bitcoin_redeem_address"):
            rpc[m] = rpc_call(m, pw)
    out["rpc"] = rpc
    out["btc_redeem"] = btc_redeem_cached(rpc.get("get_external_bitcoin_redeem_address"))
    changed = wallets_state().get("xmr_changed_at")
    out["xmr_log"] = xmr_from_logs(changed)
    out["btc_db"] = btc_from_db()
    q = latest_log_quote() or {}
    def finfo(p):
        p = Path(p)
        try:
            st = p.stat()
            return {"path": str(p), "exists": True, "size": st.st_size,
                    "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))}
        except OSError:
            return {"path": str(p), "exists": False}

    xmr_dir = BTC_DB.parent.parent.parent / "monero" / "wallets"
    out["paths"] = {
        "btc_dir": str(BTC_DB.parent),
        "btc_db": finfo(BTC_DB),
        "xmr_dir": str(xmr_dir),
        "xmr_wallet": finfo(xmr_dir / "asb-wallet"),
        "xmr_keys": finfo(xmr_dir / "asb-wallet.keys"),
        "seed": finfo(BTC_DB.parent.parent.parent / "seed.pem"),
    }
    stale_q = changed and (_ts_epoch(q.get("timestamp")) or 0) < changed   # cotización de la cartera anterior
    out["unreserved_xmr"] = None if stale_q else q.get("unreserved_xmr_balance")
    out["quote_time"] = q.get("timestamp")
    out["withdraw"] = withdraw_info()
    out["all"] = wallets_web(all_wallets(rpc))
    out["xmr_detail"] = asb_xmr_detail(rpc)
    return out


# -------------------------------------------------------------- retiradas ---
# Reglas en retiradas.py. Aquí solo se habla con el ASB y se avisa. Desactivadas salvo PANEL_WITHDRAW=1.
def btc_network():
    return str(flatten(effective_config() or {}).get("bitcoin.network") or "Mainnet").lower()


def xmr_network():
    return str(flatten(effective_config() or {}).get("monero.network") or "Mainnet").lower()


def xmr_daemon():
    """(url sin credenciales, «usuario:contraseña» o None) del nodo con el que sincronizar la copia, o (None, None)."""
    url = active_daemon_url() or node_settings().get("backup_url") or node_settings().get("primary_url")
    if not url:
        return None, None
    base, user, pw = split_url(url)
    return base, (f"{urllib.parse.unquote(user)}:{urllib.parse.unquote(pw or '')}" if user else None)


def withdraw_info():
    s = WD.settings()
    ps = PS.get()
    return {"enabled": ps["withdraw_btc"], "enabled_xmr": ps["withdraw_xmr"], "network": btc_network(), "allowlist_only": s["allowlist_only"],
            "daily_limit_btc": s["daily_limit_btc"], "used_24h_btc": RT.fmt_btc(WD.used_24h("btc")),
            "addresses": s["addresses"], "history": WD.history(10), "min_btc": RT.fmt_btc(RT.MIN_SATS),
            "network_xmr": xmr_network(), "daily_limit_xmr": s["daily_limit_xmr"], "used_24h_xmr": RT.fmt_xmr(WD.used_24h("xmr")),
            "xmr_sync": {k: v for k, v in XP.snapshot().items() if k != "wallets"}, "xmr_sync_on": ps["xmr_sync"],
            "xmr_rpc": Path(XR.find_rpc(monero_cli())).exists(), "xmr_node": bool(xmr_daemon()[0]), "electrum": electrum_url(),
            "monero_cli_setup": monero_cli_setup()}


def _notify(text):
    try:
        AVISOS.emit(None, text)   # SimpleX y los demás canales (Avisos del panel); no se pueden desactivar
    except Exception:  # noqa: BLE001  (sin bot de avisos no pasa nada)
        pass


def _log_change(entry):
    (HERE / "backups").mkdir(mode=0o700, exist_ok=True)
    with open(HERE / "backups" / "cambios.log", "a") as fh:
        fh.write(json.dumps(dict(entry, fecha=time.strftime("%Y%m%d-%H%M%S"))) + "\n")


# ----------------------------------------------------- todas las carteras ---
# La tabla de Wallets: la wallet interna BTC del ASB (RPC), las direcciones BTC minadas (Electrum del ASB),
# la wallet Monero del ASB y las minadas (copias sincronizadas por XP, ver xmr_retiro.py).
_btcbal = {}            # dirección -> {confirmed, unconfirmed, at, error}
_btcbal_lock = threading.Lock()


def electrum_url():
    urls = flatten(effective_config() or {}).get("bitcoin.electrum_rpc_urls") or []
    urls = [urls] if isinstance(urls, str) else urls
    return next((u for u in urls if not urlsplit(u if "://" in u else "tcp://" + u).hostname.endswith(".onion")), urls[0] if urls else None)


def mined_btc():
    out = []
    for d in sorted((WALLETS_DIR / "btc").glob("*"), reverse=True):
        try:
            info = json.loads((d / "info.json").read_text())
        except (OSError, ValueError):
            continue
        info["has_key"] = (d / "key.json").exists()
        out.append(info)
    return out


def _btc_balances_refresh(addrs):
    url = electrum_url()
    for a in addrs:
        try:
            if not url:
                raise BS.SpendError(I18N.tr("wallets.srv.sin_electrum"))
            b = BS.balance(url, a, btc_network())
            v = {**b, "at": int(time.time()), "ok_at": int(time.time()), "error": None}
        except Exception as e:  # noqa: BLE001
            v = {**_btcbal.get(a, {}), "at": int(time.time()), "error": str(e)[:200]}
        _btcbal[a] = v


def btc_balances(addrs, force=False):
    """Saldos en caché (1 minuto); los caducados se piden a Electrum en segundo plano."""
    stale = [a for a in addrs if force or time.time() - _btcbal.get(a, {}).get("at", 0) > 60]
    if stale and _btcbal_lock.acquire(blocking=False):
        def run():
            try:
                _btc_balances_refresh(stale)
            finally:
                _btcbal_lock.release()
        threading.Thread(target=run, daemon=True).start()
    return {a: _btcbal.get(a) for a in addrs}


ELECTRUM_CHECK_TTL = 60
_elcheck = {"v": None, "busy": False}
_elcheck_lock = threading.Lock()


def _electrum_probe(url, timeout=10):
    """Prueba directa del panel al servidor Electrum (sin el atomic_xmr): versión y altura de la cadena."""
    t0 = time.monotonic()
    out = {"url": scrub(url), "at": int(time.time())}
    try:
        with BS.Electrum(url, timeout=timeout) as el:
            tip = el.call("blockchain.headers.subscribe")
        out.update(ok=True, ms=int((time.monotonic() - t0) * 1000),
                   height=tip.get("height") if isinstance(tip, dict) else None, error=None)
    except Exception as e:  # noqa: BLE001
        out.update(ok=False, ms=None, height=None, error=scrub(str(e))[:200])
    return out


def electrum_check():
    """Estado del servidor Electrum del atomic_xmr comprobado por el panel (Estado con el atomic_xmr apagado). Sin
    bloquear: devuelve el último resultado y, si tiene más de 1 minuto, vuelve a probar en segundo plano.
    → {"url", "ok", "ms", "height", "error", "at", "checking"} o {"url": None} si no hay servidor que probar."""
    url = electrum_url()
    if not url or (urlsplit(url if "://" in url else "tcp://" + url).hostname or "").endswith(".onion"):
        return {"url": scrub(url) if url else None, "onion": bool(url), "ok": None}
    with _elcheck_lock:
        v = _elcheck["v"] if _elcheck["v"] and _elcheck["v"].get("url") == scrub(url) else None
        if not _elcheck["busy"] and (not v or time.time() - v["at"] >= ELECTRUM_CHECK_TTL):
            _elcheck["busy"] = True

            def run():
                try:
                    r = _electrum_probe(url)
                finally:
                    with _elcheck_lock:
                        _elcheck["busy"] = False
                with _elcheck_lock:
                    _elcheck["v"] = r
            threading.Thread(target=run, daemon=True).start()
        return {**(v or {"url": scrub(url), "ok": None}), "checking": _elcheck["busy"]}


def xmr_sources():
    """Las wallets Monero que sincroniza el panel: «asb» (la que usa el ASB ahora) y las de la colección con archivos."""
    st = wallets_state()
    active = st.get("xmr_active")
    out = {"asb": {"dir": asb_data_dir() / "monero" / "wallets", "address": _asb_xmr_address(), "label": "Wallet del atomic_xmr"}}
    for d in sorted((WALLETS_DIR / "xmr").glob("*"), reverse=True):
        try:
            info = json.loads((d / "info.json").read_text())
        except (OSError, ValueError):
            continue
        if info.get("id") == active:
            out["asb"]["label"] = f"Wallet del atomic_xmr · {info.get('label') or info['id']}"
            continue
        if (d / "asb-wallet.keys").exists():
            out[info["id"]] = {"dir": d, "address": info.get("address"), "label": info.get("label") or info["id"]}
    return out


_asbaddr = {"v": None, "t": 0}


def _asb_xmr_address():
    if time.time() - _asbaddr["t"] > 300 and PASSWORD_FILE.exists():
        a = (rpc_call("monero_address", PASSWORD_FILE.read_text().strip()).get("result") or {}).get("address")
        if a:
            _asbaddr.update(v=a, t=time.time())
    return _asbaddr["v"]


def _xp_config():
    url, login = xmr_daemon()
    return url, login, XR.find_rpc(monero_cli()), PS.get()["xmr_sync"]


def all_wallets(rpc):
    """Filas de la tabla «Todas las carteras»."""
    num = lambda m: (lambda v: v.get("balance") if isinstance(v, dict) else v)((rpc.get(m) or {}).get("result"))  # noqa: E731
    ext = ((rpc.get("get_external_bitcoin_redeem_address") or {}).get("result") or {}).get("address")
    rows = [{"key": "btc:asb", "kind": "btc", "label": "Wallet interna del atomic_xmr", "address": None,
             "balance": num("bitcoin_balance"), "available": num("bitcoin_balance"), "source": "asb",
             "tags": ["cobro"] if not ext else [], "can_send": True}]
    if rows[0]["balance"] is None:   # el ASB no responde: el último saldo que vio el panel en Electrum
        last = DATOS.last_balance(btc_asb_key())
        if last:
            rows[0].update(balance=last["balance"], available=last["unlocked"], at=last["at"], source="electrum")
    mined = mined_btc()
    bals = btc_balances([m["address"] for m in mined])
    for m in mined:
        b = bals.get(m["address"]) or {}
        rows.append({"key": "btc:" + m["id"], "kind": "btc", "label": m.get("label") or m["id"], "address": m["address"],
                     "balance": (b.get("confirmed", 0) + b.get("unconfirmed", 0)) if "confirmed" in b else None,
                     "available": b.get("confirmed"), "pending": b.get("unconfirmed"), "at": b.get("at"), "error": b.get("error"),
                     "source": "electrum", "tags": ["cobro"] if ext == m["address"] else [], "can_send": m["has_key"],
                     "why_not": None if m["has_key"] else "sin clave guardada"})
    xs = XP.snapshot()["wallets"]
    for wid, src in xmr_sources().items():
        st = xs.get(wid, {})
        if st.get("address") and src.get("address") and st["address"] != src["address"]:
            # lo guardado es de otra cartera: la nueva se está sincronizando (o su copia no corresponde y hay error)
            st = {"syncing": not st.get("error"), "error": st.get("error")}
        bal = st.get("balance")
        if wid == "asb" and num("monero_balance") is not None:
            bal = num("monero_balance")  # el saldo que ve el propio ASB
        rows.append({"key": "xmr:" + wid, "kind": "xmr", "label": src["label"], "address": src.get("address"),
                     "balance": bal, "available": st.get("unlocked"), "at": st.get("synced"), "error": st.get("error"),
                     "pending": st.get("pool") or None,
                     "locked": max(0, st["balance"] - st["unlocked"] - (st.get("pool") or 0))
                     if isinstance(st.get("balance"), int) and isinstance(st.get("unlocked"), int) else None,
                     "incoming": len(st.get("incoming") or []),
                     "syncing": st.get("syncing"), "source": "asb" if wid == "asb" else "sync",
                     "tags": ["en uso"] if wid == "asb" else [], "can_send": True})
    return rows


_ASB_XMR_LABEL = "Wallet del atomic_xmr"


def wallet_label_web(label):
    """Nombre de una cartera del panel (all_wallets, xmr_sources) en el idioma del panel; los que pone el usuario, tal cual."""
    if label == "Wallet interna del atomic_xmr":
        return I18N.tr("wallets.srv.wallet_interna")
    if label == _ASB_XMR_LABEL:
        return I18N.tr("wallets.srv.wallet_asb")
    if isinstance(label, str) and label.startswith(_ASB_XMR_LABEL + " · "):
        return I18N.tr("wallets.srv.wallet_asb_de", nombre=label[len(_ASB_XMR_LABEL) + 3:])
    return label


def wallets_web(rows):
    """Filas de all_wallets para la web (Wallets → Carteras, Swaps BTC → XMR): nombres, etiquetas y motivos traducidos."""
    tags = {"cobro": "wallets.srv.tag_cobro", "en uso": "wallets.srv.tag_en_uso"}
    out = []
    for r in rows or []:
        r = dict(r, label=wallet_label_web(r.get("label")))
        if r.get("tags"):
            r["tags"] = [I18N.tr(tags[t]) if t in tags else t for t in r["tags"]]
        if r.get("why_not") == "sin clave guardada":
            r["why_not"] = I18N.tr("wallets.srv.sin_clave")
        out.append(r)
    return out


XMR_BLOCK_SECS = 120   # un bloque de Monero cada ~2 min


def xmr_detail(total, st, address=None, now=None):
    """Desglose del saldo XMR del atomic_xmr para Estado y Wallets.

    total: saldo del propio ASB (monero_balance: wallet2 sin «strict», o sea TODO lo que la cartera ve, también lo
    bloqueado y las entradas en el mempool). El ASB no da más; lo desbloqueado, lo bloqueado y cada entrada pendiente
    salen de la copia que sincroniza el panel (st = XP.snapshot()["wallets"]["asb"]), si es de esta misma cartera.
    Todas las entradas pendientes se suman y se listan una a una. → dict o None si no hay copia útil."""
    now = int(now or time.time())
    if not st or not isinstance(st.get("balance"), int) or not isinstance(st.get("unlocked"), int):
        return None
    if address and st.get("address") and st["address"] != address:
        return None   # la copia es de otra cartera (el ASB cambió de wallet y aún no se ha sincronizado la nueva)
    bal, unl, pool = int(st["balance"]), int(st["unlocked"]), st.get("pool")
    synced = int(st.get("synced") or now)
    incoming = []
    for t in st.get("incoming") or []:
        left = t.get("blocks_left")
        incoming.append({**t, "unlock_at": synced + left * XMR_BLOCK_SECS if isinstance(left, int) else None})
    lefts = [t["blocks_left"] for t in incoming if isinstance(t.get("blocks_left"), int)]
    out = {"copy_balance": bal, "unlocked": min(unl, bal), "pool": int(pool) if isinstance(pool, int) else None,
           "locked": max(0, bal - unl - (pool if isinstance(pool, int) else 0)), "incoming": incoming,
           "next_unlock_blocks": min(lefts) if lefts else None, "last_unlock_blocks": max(lefts) if lefts else None,
           "synced": synced, "age": max(0, now - synced)}
    out["next_unlock_at"] = synced + out["next_unlock_blocks"] * XMR_BLOCK_SECS if lefts else None
    out["last_unlock_at"] = synced + out["last_unlock_blocks"] * XMR_BLOCK_SECS if lefts else None
    # Lo que la copia ya ve y el ASB todavía no cuenta (p. ej. su cartera va unos bloques por detrás).
    out["asb_missing"] = bal - int(total) if isinstance(total, int) and bal > int(total) else 0
    return out


def asb_xmr_detail(methods):
    """xmr_detail con lo que acaba de contestar el RPC del ASB (saldo y dirección)."""
    res = lambda k: (methods.get(k) or {}).get("result")  # noqa: E731
    b, a = res("monero_balance"), res("monero_address")
    total = b.get("balance") if isinstance(b, dict) else b
    addr = a.get("address") if isinstance(a, dict) else a
    try:
        st = (XP.snapshot().get("wallets") or {}).get("asb")
    except Exception:  # noqa: BLE001
        return None
    det = xmr_detail(total if isinstance(total, int) else None, st, addr)
    stuck = ASB_GAP.observe(det)
    if det is not None:
        det["asb_stuck"] = stuck
    return det


# ------------------------------------- la cartera del atomic_xmr se queda atrás ---
# Si la cartera del atomic_xmr sigue sin contar algo que la copia del panel ya ve tras varias sincronizaciones
# de la copia (cada INTERVAL_ASB, 2 min), no es que «vaya unos bloques por detrás»: su refresco en segundo plano
# se ha parado. Estado lo avisa con el botón «Reescanear cartera del atomic_xmr», y la primera vez el panel le
# pide al atomic_xmr que despierte su refresco (refresh_monero_wallet sin reescaneo: no cambia nada).
ASB_STUCK_CYCLES = 3


class AsbGap:
    def __init__(self, cycles=ASB_STUCK_CYCLES, kick=None, spawn=None):
        self.cycles = cycles
        self.kick = kick              # función() que pide al atomic_xmr que despierte su refresco
        self.spawn = spawn or (lambda f: threading.Thread(target=f, daemon=True).start())
        self.lock = threading.Lock()
        self.seen = set()             # horas de sincronización de la copia con algo que falta en el atomic_xmr
        self.since = None
        self.kicked = False

    def observe(self, det, now=None):
        """→ None o {"since", "cycles", "missing"} si la falta dura ya `cycles` sincronizaciones de la copia."""
        now = int(now or time.time())
        with self.lock:
            if not det or not det.get("asb_missing"):
                self.seen, self.since, self.kicked = set(), None, False
                return None
            self.seen.add(det.get("synced"))
            self.since = self.since or now
            if len(self.seen) < self.cycles:
                return None
            kick, self.kicked = (self.kick if not self.kicked else None), True
        if kick:
            self.spawn(kick)
        return {"since": self.since, "cycles": len(self.seen), "missing": det["asb_missing"]}


def _asb_wake_refresh():
    if PASSWORD_FILE.exists():
        r = rpc_call("refresh_monero_wallet", PASSWORD_FILE.read_text().strip(), {"rescan": False}, timeout=90)
        print("atomic_xmr: cartera XMR por detrás de la copia del panel; refresco despertado:",
              "ok" if "result" in r else r.get("error"), flush=True)
        XP.sync_asb()


ASB_GAP = AsbGap(kick=_asb_wake_refresh)


def xmr_rescan_action():
    """Estado → «Reescanear cartera del atomic_xmr»: que vuelva a leer la cadena desde la altura de inicio de su
    cartera. Con swaps en curso el atomic_xmr no reescanea; entonces solo despierta su refresco."""
    if not PASSWORD_FILE.exists():
        raise EditError(I18N.tr("estado.srv.rescan.sin_rpc"))
    pw = PASSWORD_FILE.read_text().strip()
    r = rpc_call("refresh_monero_wallet", pw, {"rescan": True}, timeout=120)
    note = I18N.tr("estado.srv.rescan.hecho")
    if "error" in r and "swaps are in progress" in r["error"]:
        r = rpc_call("refresh_monero_wallet", pw, {"rescan": False}, timeout=120)
        note = I18N.tr("estado.srv.rescan.swaps")
    if "error" in r:
        if "Method not found" in r["error"] or "-32601" in r["error"]:
            raise EditError(I18N.tr("estado.srv.rescan.sin_funcion"))
        raise EditError(I18N.tr("estado.srv.rescan.error", error=r["error"][:300]))
    res = r.get("result") or {}
    XP.sync_asb()
    STATUS.invalidate()
    lag = (res.get("daemon_height") or 0) - (res.get("wallet_height") or 0)
    msg = I18N.tr("estado.srv.rescan.saldo", note=note, xmr=f"{res.get('balance', 0) / 1e12:.12g}")
    msg += I18N.tr("estado.srv.rescan.detras", n=lag) if lag > 0 else I18N.tr("estado.srv.rescan.al_dia")
    return {"ok": True, "message": msg, "status": res}


def withdraw_action(data):
    try:
        return WITHDRAWALS.act(data)
    except RT.WithdrawError as exc:
        raise EditError(str(exc)) from None


# ---------------------------------------------------------------- edición ---
# Se puede cambiar cualquier clave que el ASB conozca, esté o no en config.toml (las que faltan
# usan el valor por defecto del ASB). Solo quedan fuera la carpeta de datos y las redes: cambiarlas
# deja al ASB sin sus wallets. Todo cambio pasa antes por `asb config` y se guarda copia.
READONLY = {"data.dir", "bitcoin.network", "monero.network"}
# Opciones retiradas del ASB, que no se enseñan ni se editan: los proveedores de precio (Kraken, Bitfinex,
# HTX, Hyperliquid, Exolix, KuCoin…; todas las maker.price_ticker_* menos la antigüedad máxima del precio),
# la URL de precio (maker.get_price_url y maker.time_interval_price: ahora la consulta el panel, ver
# migrate_price_url) y la estimación de comisiones con mempool.space (el ASB usa solo Electrum).
OBSOLETE_KEY = re.compile(r"^(?:maker\.price_ticker_(?!validity_duration_secs$)|maker\.get_price_url$|maker\.time_interval_price$"
                          r"|bitcoin\.use_mempool_space_fee_estimation$)")

def config_pending_restart():
    """True si config.toml cambió después del último arranque del ASB (los cambios aún no se usan)."""
    try:
        started = SVC.started(SERVICE)
        return bool(started) and CONFIG_FILE.stat().st_mtime > started + 2
    except Exception:  # noqa: BLE001
        return False
URL_RE = re.compile(r"^(https?|wss?|tcp|ssl)://[^\s\"'\\]+$")
ELECTRUM_RE = re.compile(r"^(tcp|ssl)://(\[[0-9A-Fa-f:.]+\]|[^\s\"'\\/:\[\]]+):\d{1,5}/?$")
PEER_RE = re.compile(r"/p2p/(12D3KooW|Qm)[1-9A-HJ-NP-Za-km-z]{30,60}(/|$)")
# (tipo, mínimo, máximo). Las claves que no están aquí toman el tipo del valor que da el ASB.
SCHEMA = {
    "network.listen": ("maddrs", None, None),
    "network.rendezvous_point": ("maddrs", None, None),
    "network.external_addresses": ("maddrs", None, None),
    "network.prometheus_port": ("int", 1, 65535),
    "bitcoin.electrum_rpc_urls": ("urls", None, None),
    "bitcoin.target_block": ("int", 1, 1008),
    "bitcoin.finality_confirmations": ("int", 1, 100),
    "monero.daemon_url": ("nodeurl", None, None),
    "monero.finality_confirmations": ("int", 1, 1000),
    "monero.trusted_daemon": ("bool", None, None),
    "monero.lock_rebuild_confirmations": ("int", 1, 1000),
    "monero.lock_construction_cooldown_secs": ("int", 0, 86400),
    "tor.hidden_service_num_intro_points": ("int", 1, 20),
    "tor.max_concurrent_rend_requests": ("int", 1, 10000),
    "tor.wormhole_max_concurrent_rend_requests": ("int", 1, 10000),
    "tor.wormhole_num_intro_points": ("int", 1, 20),
    "tor.wormhole_swap_freshness_hours": ("int", 1, 87600),
    "maker.min_buy_btc": ("float", 0.0001, 100),
    "maker.max_buy_btc": ("float", 0.0001, 100),
    "maker.ask_spread": ("float", -0.5, 1),
    "maker.min_ask_price_btc_per_xmr": ("float", 0.0001, 0.99),
    "maker.developer_tip": ("float", 0, 0.2),
    "maker.developer_tip_address": ("xmraddr", None, None),
    "maker.btc_swap_fee_rate_multiplier": ("float", 1, 3),
    "maker.btc_swap_fee_rate_floor_sat_per_vb": ("float", 1, 3),
    "maker.btc_redeem_base_fee_multiplier": ("decstr", 1, 10),
    "maker.price_ticker_validity_duration_secs": ("int", 10, 86400),
    "maker.external_bitcoin_redeem_address": ("btcaddr", None, None),
    "maker.wallet_snapshot_cache_ttl_secs": ("int", 0, 3600),
    "maker.hermes_funding_amount_piconero": ("int", 0, 10**13),
    "maker.hermes_min_swap_amount": ("float", 0, 100),
    "maker.refund_policy.anti_spam_deposit_ratio": ("float", 0, 0.2),
}


# Dirección que recibe la propina si maker.developer_tip_address no está puesta (swap-env/src/defaults.rs).
DEFAULT_DEVELOPER_TIP_ADDRESS = {
    "mainnet": "4A1tNBcsxhQA7NkswREXTD1QGz8mRyA7fGnCzPyTwqzKdDFMNje7iHUbGhCetfVUZa1PTuZCoPKj8gnJuRrFYJ2R2CEzqbJ",
    "stagenet": "54ZYC5tgGRoKMJDLviAcJF2aHittSZGGkFZE6wCLkuAdUyHaaiQrjTxeSyfvxycn3yiexL4YNqdUmHuaReAk6JD4DQssQcF",
}
# Margen mínimo (maker.ask_spread) que acepta el atomic_xmr desde v1.0.48: −50 %. Los anteriores no podían cotizar
# con un margen negativo, así que con ellos el mínimo sigue siendo 0.
MIN_ASK_SPREAD = -0.5


def asb_has_tip_address(eff):
    """True si el atomic_xmr instalado conoce maker.developer_tip_address (v1.0.48 o posterior): `asb config` la
    lista (a null si no está puesta). Con él llegan también los márgenes negativos."""
    return "maker.developer_tip_address" in flatten(eff)


def flatten(obj, prefix=""):
    out = {}
    for k, v in (obj or {}).items():
        full = f"{prefix}.{k}" if prefix else k
        if isinstance(v, dict):
            out.update(flatten(v, full))
        else:
            out[full] = v
    return out


def edit_specs(eff, cur):
    """Claves editables y su tipo: todas las del ASB (eff) y las del archivo (cur), menos READONLY."""
    vals = {**flatten(cur), **flatten(eff)}
    specs = {}
    for k, v in vals.items():
        if k in READONLY or OBSOLETE_KEY.match(k):
            continue
        if k == "maker.ask_spread" and not asb_has_tip_address(eff):
            specs[k] = ("float", 0, 1)  # atomic_xmr anterior a v1.0.48: un margen negativo le impide cotizar
        elif k in SCHEMA:
            specs[k] = SCHEMA[k]
        elif SECRET_KEY.search(k) and not k.endswith(("_url", "_urls")):
            specs[k] = ("secret", None, None)
        elif isinstance(v, bool):
            specs[k] = ("bool", None, None)
        elif isinstance(v, int):
            specs[k] = ("int", 0, None)
        elif isinstance(v, float):
            specs[k] = ("float", 0, None)
        elif isinstance(v, list):
            specs[k] = ("urls", None, None) if k.endswith("_urls") else ("list", None, None)
        elif k.endswith("_url"):
            specs[k] = ("url", None, None)
        else:
            specs[k] = ("str", None, None)
    return specs


_eff_cache = {"key": None, "val": None}


def effective_config():
    """La configuración que usa de verdad el ASB (con sus valores por defecto), según `asb config`.
    Se guarda en caché mientras no cambien config.toml ni el binario del ASB."""
    try:
        st, bst = CONFIG_FILE.stat(), os.stat(ASB_BIN)
    except OSError:
        return None
    key = (st.st_mtime_ns, st.st_size, bst.st_mtime_ns, bst.st_size)
    if _eff_cache["key"] == key:
        return _eff_cache["val"]
    val = None
    try:
        r = subprocess.run([ASB_BIN, "--config", str(CONFIG_FILE), "config"], capture_output=True, text=True, timeout=60)
        m = re.search(r"^\{\s*$", r.stdout, re.M)
        if r.returncode == 0 and m:
            val = json.loads(r.stdout[m.start():])
            if not isinstance(val, dict):
                val = None
    except Exception:  # noqa: BLE001
        val = None
    _eff_cache.update(key=key, val=val)
    return val


_edit_lock = threading.Lock()


class EditError(Exception):
    pass


# Tope mínimo de venta, en BTC por XMR: lo hace cumplir el propio atomic_xmr desde v1.0.89 (swap-feed Rate::ask). Los
# anteriores no arrancan con una clave que no conocen: solo se puede escribir si `asb config` la lista (edit_specs).
MIN_ASK_KEY = "maker.min_ask_price_btc_per_xmr"
BTC_AMOUNT_KEYS = {"maker.min_buy_btc", "maker.max_buy_btc", MIN_ASK_KEY}


def btc_8_decimals(v):
    """True si la cantidad de BTC no pasa de 8 decimales (el ASB la lee como bitcoin::Amount)."""
    from decimal import Decimal, InvalidOperation
    try:
        d = Decimal(str(v).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        return False
    return d.is_finite() and d == d.quantize(Decimal("0.00000001"))


def validate_tip_address(value, network):
    """maker.developer_tip_address: vacío = None (la de los desarrolladores); si no, una dirección Monero normal o
    subdirección de la red del atomic_xmr (como swap_env::config::developer_tip_address; integradas no)."""
    v = value.strip() if isinstance(value, str) else None
    if v is None:
        raise EditError(I18N.tr("config.srv.texto", clave="maker.developer_tip_address"))
    if not v:
        return None
    if len(v) == 106:
        raise EditError(I18N.tr("config.srv.tip_integrada", clave="maker.developer_tip_address"))
    try:
        return RT.validate_xmr(v, network)
    except RT.WithdrawError as e:
        raise EditError(f"maker.developer_tip_address: {e}") from None


def coerce(key, value, spec):
    kind, lo, hi = spec
    if kind == "xmraddr":
        return validate_tip_address(value, xmr_network())
    if kind in ("urls", "maddrs", "list"):
        if isinstance(value, str):
            value = [x.strip() for x in re.split(r"[\n,]", value) if x.strip()]
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise EditError(I18N.tr("config.srv.lista", clave=key))
        value = [x.strip() for x in value if x.strip()]
        for x in value:
            if kind == "urls" and not URL_RE.match(x):
                raise EditError(I18N.tr("config.srv.url_x", clave=key, x=x))
            if kind == "maddrs" and not re.match(r"^/[^\s\"'\\]+$", x):
                raise EditError(I18N.tr("config.srv.maddr_x", clave=key, x=x))
            if re.search(r"[\s\"\\]", x) or "***" in x:
                raise EditError(I18N.tr("config.srv.valor_x", clave=key, x=x))
            if key == "network.rendezvous_point" and not PEER_RE.search(x):
                raise EditError(I18N.tr("config.srv.rendezvous_x", clave=key, x=x))
            if key == "bitcoin.electrum_rpc_urls" and not ELECTRUM_RE.match(x):
                raise EditError(I18N.tr("config.srv.electrum_x", clave=key, x=x))
        if len(set(value)) != len(value):
            dup = next(x for i, x in enumerate(value) if x in value[:i])
            raise EditError(I18N.tr("config.srv.repetido_x", clave=key, x=dup))
        return value
    if kind in ("str", "url", "secret", "nodeurl", "btcaddr"):
        if not isinstance(value, str):
            raise EditError(I18N.tr("config.srv.texto", clave=key))
        v = value.strip()
        if not v or len(v) > 1000 or "***" in v or re.search(r"[\x00-\x1f]", v):
            raise EditError(I18N.tr("config.srv.valor", clave=key))
        if kind == "url" and not URL_RE.match(v):
            raise EditError(I18N.tr("config.srv.url", clave=key))
        if kind == "nodeurl" and not re.match(r"^https?://[^\s\"'\\]+$", v):
            raise EditError(I18N.tr("config.srv.nodeurl", clave=key))
        if kind == "btcaddr":
            v = validate_btc_mainnet(v)
        return v
    try:
        if kind == "bool":
            if isinstance(value, bool):
                return value
            raise ValueError
        if kind == "int":
            v = int(str(value).strip())
        else:
            v = float(str(value).strip().replace(",", "."))
    except (ValueError, TypeError):
        raise EditError(I18N.tr("config.srv.valor_x", clave=key, x=repr(value)))
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise EditError(I18N.tr("config.srv.rango", clave=key, lo=lo, hi=hi if hi is not None else "∞"))
    if kind == "decstr":
        return f"{v:.2f}"
    return v


def toml_literal(v):
    if isinstance(v, list):
        return "[" + ", ".join(json.dumps(x) for x in v) + "]"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, float):
        return repr(v)
    return str(v)


def _value_end(lines, i):
    """Última línea del valor que empieza en lines[i] (los arrays pueden ocupar varias)."""
    depth, j = 0, i
    while j < len(lines):
        txt = lines[j] if j > i else lines[j].split("=", 1)[1]
        txt = re.sub(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'', "", txt).split("#", 1)[0]
        depth += txt.count("[") - txt.count("]")
        if depth <= 0:
            return j
        j += 1
    return len(lines) - 1


def apply_changes(text, changes):
    """Cambia, añade o quita (valor None) claves conservando comentarios y orden.
    Las que no estaban se añaden al final de su tabla, que se crea si falta."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    for full, val in changes.items():
        table, key = full.rsplit(".", 1) if "." in full else ("", full)
        cur, header, hit = "", (0 if table == "" else None), None
        i = 0
        while i < len(lines):
            st = lines[i].strip()
            m = re.match(r"^\[([A-Za-z0-9_.\-]+)\]\s*(#.*)?$", st)
            if m:
                cur = m.group(1)
                if cur == table and header is None:
                    header = i + 1
                i += 1
                continue
            m = re.match(r"^(\s*)([A-Za-z0-9_\-]+)(\s*=\s*)", lines[i])
            if m and cur == table:
                end = _value_end(lines, i)
                if m.group(2) == key:
                    hit = (i, end, m)
                    break
                header = end + 1  # las nuevas van tras la última clave de su tabla
                i = end
            i += 1
        if hit:
            i, j, m = hit
            if val is None:
                del lines[i:j + 1]
            else:
                lines[i:j + 1] = [f"{m.group(1)}{key}{m.group(3)}{toml_literal(val)}\n"]
        elif val is not None:
            if header is None:
                lines += ["\n", f"[{table}]\n"]
                header = len(lines)
            lines.insert(header, f"{key} = {toml_literal(val)}\n")
    return "".join(lines)


def set_monero_node(text, url, trusted=None):
    """Pone (o quita, si url es None) monero.daemon_url en config.toml, aunque la línea no exista.
    Sin daemon_url el ASB usa su «pool» de nodos públicos. trusted (True/False) fija trusted_daemon."""
    lines = text.splitlines(keepends=True)
    table, start, end = "", None, len(lines)
    for i, line in enumerate(lines):
        m = re.match(r"^\[([A-Za-z0-9_.\-]+)\]\s*(#.*)?$", line.strip())
        if m:
            if table == "monero" and start is not None:
                end = i
                break
            table = m.group(1)
            if table == "monero":
                start = i
    if start is None:  # no hay tabla [monero]: se añade al final
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines += ["\n", "[monero]\n"]
        start, end = len(lines) - 1, len(lines)
    want = {}
    if url is not None:
        want["daemon_url"] = toml_literal(url)
    if trusted is not None:
        want["trusted_daemon"] = toml_literal(bool(trusted))
    out, i = lines[:start + 1], start + 1
    body = lines[start + 1:end]
    kept = []
    for line in body:
        m = re.match(r"^(\s*)([A-Za-z0-9_\-]+)(\s*=\s*)(.*?)(\s*)$", line.rstrip("\r\n"))
        key = m.group(2) if m else None
        if key == "daemon_url" and url is None:
            continue  # se quita: vuelve al pool público
        if key in want:
            nl = line[len(line.rstrip("\r\n")):] or "\n"
            line = f"{m.group(1)}{key}{m.group(3)}{want.pop(key)}{nl}"
        kept.append(line)
    new_lines = [f"{k} = {v}\n" for k, v in want.items()]  # las que no existían, justo bajo [monero]
    return "".join(out + new_lines + kept + lines[end:])


# El binario del maker. En el paquete LXC/Docker es atomic_xmr (antes «asb», con un enlace en /usr/local/bin que
# puede no estar al día tras actualizar); en una instalación a mano, el asb oficial de eigenwallet.
PACKAGE_BIN = Path("/opt/atomic-market/bin/atomic_xmr")


def _asb_bin():
    return os.environ.get("ASB_BIN") or (str(PACKAGE_BIN) if PACKAGE_BIN.is_file() else "/usr/local/bin/asb")


ASB_BIN = _asb_bin()


def asb_validate(text):
    """Pasa el config candidato por `asb config`; si el ASB no lo acepta, no se guarda."""
    backups = HERE / "backups"
    backups.mkdir(mode=0o700, exist_ok=True)
    tmp = backups / f".candidato-{os.getpid()}-{threading.get_ident()}.toml"
    tmp.write_text(text)
    os.chmod(tmp, 0o600)
    try:
        r = subprocess.run([ASB_BIN, "--config", str(tmp), "config"], capture_output=True, text=True, timeout=60)
    except Exception as e:  # noqa: BLE001
        raise EditError(I18N.tr("config.srv.no_valida_asb", error=e))
    finally:
        tmp.unlink(missing_ok=True)
    if r.returncode != 0:
        out = re.sub(r"\x1b\[[0-9;]*m", "", (r.stderr or "") + (r.stdout or ""))
        lines = [l.strip() for l in out.splitlines() if l.strip()]
        if "Caused by:" in lines:  # la causa concreta (p. ej. «missing field `min_buy_btc`») es lo útil
            err = " · ".join(l.lstrip("0123456789: ") for l in lines[lines.index("Caused by:") + 1:][:3])
        else:
            err = next((l for l in lines if l.startswith("Error:")), (lines[-1:] or [I18N.tr("config.srv.error_desconocido")])[0])
        err = err.replace("missing field", I18N.tr("config.srv.falta_la_clave"))
        raise EditError(I18N.tr("config.srv.asb_no_acepta", error=scrub(err.replace("Error: ", ""))))


def save_config(changes):
    """changes: {clave: valor nuevo, o None para quitarla del archivo (vuelve al valor por defecto)}."""
    import tomllib
    if not isinstance(changes, dict):
        raise EditError(I18N.tr("config.srv.no_cambios"))
    with _edit_lock:
        old = CONFIG_FILE.read_text()
        cur = tomllib.loads(old)
        eff = effective_config()
        specs = edit_specs(eff, cur)
        # Sin nodo propio (el atomic_xmr usa los públicos) esta clave puede no estar en ningún sitio, y hay que poder ponerla.
        specs.setdefault("monero.daemon_url", SCHEMA["monero.daemon_url"])
        clean = {}
        for k, v in changes.items():
            if k not in specs:
                raise EditError(I18N.tr("config.srv.no_editable", clave=k))
            clean[k] = None if v is None else coerce(k, v, specs[k])
        for k in BTC_AMOUNT_KEYS & clean.keys():
            if clean[k] is not None and not btc_8_decimals(changes[k]):
                raise EditError(I18N.tr("config.srv.ocho_decimales", clave=k))
        flat = flatten(cur)
        clean = {k: v for k, v in clean.items() if not (v is None and k not in flat)}  # quitar lo que no está: nada que hacer
        if not clean:
            raise EditError(I18N.tr("config.srv.no_cambios"))

        def now(key):
            return clean[key] if key in clean else flat.get(key)

        mn, mx = now("maker.min_buy_btc"), now("maker.max_buy_btc")
        if isinstance(mn, (int, float)) and isinstance(mx, (int, float)) and mn > mx:
            raise EditError(I18N.tr("config.srv.min_max"))
        node_changed = "monero.daemon_url" in clean and clean["monero.daemon_url"] != flat.get("monero.daemon_url")
        if node_changed and clean["monero.daemon_url"]:
            r = probe_node(clean["monero.daemon_url"])
            if not r["ok"]:
                raise EditError(I18N.tr("config.srv.nodo_no_responde", error=r.get("error", "")))
            if r.get("synced") is False:
                raise EditError(I18N.tr("config.srv.nodo_no_sincronizado"))
        new = apply_changes(old, clean)
        got = flatten(tomllib.loads(new))  # si no es TOML válido, no se escribe nada
        for k, v in clean.items():
            if (k in got) == (v is None) or (v is not None and got[k] != v):
                raise EditError(I18N.tr("config.srv.no_escribir", clave=k))
        if "network.rendezvous_point" in clean:
            check_only_onion_config(new)
        asb_validate(new)
        backups = HERE / "backups"
        backups.mkdir(mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (backups / f"config-{stamp}.toml").write_text(old)
        os.chmod(backups / f"config-{stamp}.toml", 0o600)
        tmp = CONFIG_FILE.with_suffix(".toml.panel-tmp")
        tmp.write_text(new)
        os.chmod(tmp, CONFIG_FILE.stat().st_mode & 0o777)
        os.replace(tmp, CONFIG_FILE)
        if node_changed:  # que la página Nodo sepa cuál es ahora el principal
            s = node_settings()
            nu = clean["monero.daemon_url"] or ""
            if nu != s.get("backup_url"):
                s["primary_url"] = nu
                save_node_settings(s)

        def shown(k, v):
            if v is None:
                return "(por defecto)"
            return "*** oculto ***" if specs[k][0] == "secret" else (scrub(v) if isinstance(v, str) else v)
        changed = {k: {"antes": shown(k, flat.get(k)), "ahora": shown(k, v)} for k, v in clean.items()}
        with open(backups / "cambios.log", "a") as f:
            f.write(json.dumps({"fecha": stamp, "cambios": changed}, ensure_ascii=False, default=str) + "\n")
    return {"ok": True, "backup": f"backups/config-{stamp}.toml", "changed": _shown_tr(changed)}


def clean_retired_keys():
    """Quita de config.toml las claves de las opciones retiradas (OBSOLETE_KEY), pero solo si el
    ASB instalado ya no las conoce (el ASB nuevo las ignora; uno antiguo todavía las usaría). Copia del archivo
    en backups/ y nota en cambios.log. Conserva la fecha del archivo: para el ASB no cambia nada, así que no
    hace falta reiniciarlo. Devuelve las claves quitadas ([] si no había ninguna, None si no se tocó)."""
    import tomllib
    migrate_price_url()   # la URL de precio pasa al panel antes de que se quite de config.toml
    with _edit_lock:
        try:
            st = CONFIG_FILE.stat()
            old = CONFIG_FILE.read_text()
            gone = [k for k in flatten(tomllib.loads(old)) if OBSOLETE_KEY.match(k)]
        except Exception:  # noqa: BLE001
            return None
        if not gone:
            return []
        eff = effective_config()
        if not eff or any(OBSOLETE_KEY.match(k) for k in flatten(eff)):
            return None
        new = apply_changes(old, {k: None for k in gone})
        try:
            got = flatten(tomllib.loads(new))
            if any(k in got for k in gone) or {k: v for k, v in flatten(tomllib.loads(old)).items() if k not in gone} != got:
                return None
            asb_validate(new)
        except Exception as e:  # noqa: BLE001
            print("config.toml: no se quitan las claves retiradas:", e, flush=True)
            return None
        try:   # si alguien lo cambió a mano mientras se validaba, no se pisa: se vuelve a mirar en 10 min
            now = CONFIG_FILE.stat()
            if (now.st_mtime_ns, now.st_size) != (st.st_mtime_ns, st.st_size) or CONFIG_FILE.read_text() != old:
                return None
        except OSError:
            return None
        backups = HERE / "backups"
        backups.mkdir(mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bak = backups / f"config-{stamp}.toml"
        if bak.exists():  # otra copia en el mismo segundo: no se pisa
            bak = backups / f"config-{stamp}-{os.getpid()}-{threading.get_ident()}.toml"
        bak.write_text(old)
        os.chmod(bak, 0o600)
        tmp = CONFIG_FILE.with_suffix(".toml.panel-tmp")
        tmp.write_text(new)
        os.chmod(tmp, st.st_mode & 0o777)
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(tmp, CONFIG_FILE)
        with open(backups / "cambios.log", "a") as f:
            f.write(json.dumps({"fecha": stamp, "cambios": {k: {"antes": "(opción retirada)", "ahora": "(quitada)"}
                                                             for k in gone}}, ensure_ascii=False) + "\n")
    print("config.toml: quitadas las claves retiradas:", ", ".join(gone), flush=True)
    return gone


def migrate_price_url():
    """maker.get_price_url y maker.time_interval_price de config.toml pasan a la URL de precio del panel, una vez
    por valor (si después se cambia en el panel, el valor viejo que siga en config.toml no la pisa). → la
    configuración adoptada o None si no había nada nuevo."""
    import tomllib
    try:
        maker = tomllib.loads(CONFIG_FILE.read_text()).get("maker") or {}
    except Exception:  # noqa: BLE001
        return None
    url, every = maker.get("get_price_url"), maker.get("time_interval_price")
    if url is None and every is None:
        return None
    key = json.dumps([url, every])
    if DATOS.meta("precio_url_migrated_from") == key:
        return None
    cur = PRECIOS.url_conf()
    try:
        conf = PRECIOS.set_url_conf(url if isinstance(url, str) else cur["url"],
                                    every if isinstance(every, int) and not isinstance(every, bool) else cur["every"])
    except PR.PriceUrlError as e:
        print("config.toml: no se adopta la URL de precio:", e, flush=True)
        conf = None
    DATOS.set_meta("precio_url_migrated_from", key)
    if conf:
        _log_change({"precio_url": {"antes": "maker.get_price_url en config.toml (lo consultaba el atomic_xmr)",
                                    "ahora": f"la consulta el panel cada {conf['every']} s" if conf["url"] else "CoinGecko"}})
        print("Precio: la URL de config.toml la consulta ahora el panel" if conf["url"] else
              "Precio: sin URL en config.toml (CoinGecko)", flush=True)
    return conf


VALIDITY_KEY = "maker.price_ticker_validity_duration_secs"


def precio_fuentes_data():
    """Estado → Precios: las fuentes (PRECIOS.sources_data) y los ajustes de precio que se cambian en esa página:
    la URL propia con su intervalo y la antigüedad máxima que acepta el ASB (maker.price_ticker_validity_duration_secs
    de config.toml, con la misma API y las mismas reglas que el editor de Configuración)."""
    import tomllib
    out = PRECIOS.sources_data()
    conf = PRECIOS.url_conf()
    out["price_url"] = {"url": conf["url"], "every": conf["every"], "min": PR.URL_EVERY_MIN, "max": PR.URL_EVERY_MAX,
                        "default": PR.URL_EVERY}
    out["can_edit"] = PASSWORD_FILE.exists()
    out["node_admin"] = cripto_admin() if out["node_configured"] else None
    try:
        cur = tomllib.loads(CONFIG_FILE.read_text())
    except Exception:  # noqa: BLE001
        cur = {}
    try:
        spec = edit_specs(effective_config(), cur).get(VALIDITY_KEY)
    except Exception:  # noqa: BLE001
        spec = None
    pending = config_pending_restart()
    out["validity_edit"] = {"editable": bool(spec), "in_file": flatten(cur).get(VALIDITY_KEY),
                            "min": spec[1] if spec else None, "max": spec[2] if spec else None,
                            "pending_restart": pending}
    out["pending_restart"] = pending
    eff = effective_config()
    try:
        specs = edit_specs(eff, cur)
    except Exception:  # noqa: BLE001
        specs = {}
    fc, fe = flatten(cur), flatten(eff)
    out["asb_edit"] = {k: {"editable": k in specs, "in_file": fc.get(k), "effective": fe.get(k),
                           "min": specs[k][1] if k in specs else None, "max": specs[k][2] if k in specs else None}
                       for k in PRICE_ASB_KEYS}
    out["offer"] = offer_data(out, {**fe, **fc}, pending)
    out["btc_eur"] = (PRECIOS.cards()["ref"] or {}).get("eur")
    return out


# Lo que se cambia en Estado → Precios → Configuración con /api/config (y sus reglas): comisión, cantidades por swap,
# antigüedad máxima del precio y precio mínimo de venta.
PRICE_ASB_KEYS = ("maker.ask_spread", "maker.min_buy_btc", "maker.max_buy_btc", VALIDITY_KEY, MIN_ASK_KEY)


def _dec(v):
    from decimal import Decimal, InvalidOperation
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _btc_text(sats):
    from decimal import Decimal
    return None if sats is None else format((Decimal(int(sats)) / Decimal(100_000_000)).quantize(Decimal("0.00000001")), "f")


def _miles(n):
    """Entero con separador de miles del idioma del panel (es: 660.000; en: 660,000)."""
    return f"{int(n):,}".replace(",", "." if I18N.current() == "es" else ",")


def _to_sats(btc):
    from decimal import Decimal, ROUND_HALF_EVEN
    d = _dec(btc)
    return None if d is None else int((d * 100_000_000).to_integral_value(rounding=ROUND_HALF_EVEN))


def offer_sats(market_sats, spread):
    """Lo que pide el atomic_xmr por 1 XMR, como swap-feed Rate::ask(): precio + (precio × ask_spread) truncado a
    satoshis enteros (Decimal → u64)."""
    from decimal import Decimal, ROUND_DOWN
    extra = (Decimal(int(market_sats)) * Decimal(spread)).to_integral_value(rounding=ROUND_DOWN)
    return int(market_sats) + int(extra)


def floor_info(flat, market_sats, spread):
    """El tope mínimo de venta de config.toml frente a lo que saldría sin él (mercado con la comisión), o None si no
    hay tope. below: sin el tope se ofrecería por debajo, así que el atomic_xmr ofrece justo al tope."""
    floor = _to_sats(flat.get(MIN_ASK_KEY))
    if not floor or floor < 0:
        return None
    base = offer_sats(market_sats, spread) if market_sats and spread is not None else None
    return {"sats": floor, "btc": _btc_text(floor), "base_sats": base, "base_btc": _btc_text(base),
            "below": base is not None and base < floor}


def live_quote():
    """get_current_quote del RPC del ASB: {"price", "min_quantity", "max_quantity"} en satoshis, {"error"} o None."""
    if not PASSWORD_FILE.exists():
        return None
    q = rpc_call("get_current_quote", PASSWORD_FILE.read_text().strip())
    if "error" in q:
        return {"error": q["error"]}
    r = q.get("result")
    if not isinstance(r, dict) or not all(isinstance(r.get(k), int) and not isinstance(r.get(k), bool) and r[k] >= 0
                                          for k in ("price", "min_quantity", "max_quantity")):
        return {"error": I18N.tr("precios.srv.rpc_inesperada")}
    return {k: r[k] for k in ("price", "min_quantity", "max_quantity")}


def offer_data(d, flat, pending):
    """Tarjeta «Precio del atomic_xmr»: precio de mercado que usa, el que ofrece con la comisión (como lo calcula el
    ASB), las cantidades por swap de config.toml y, si el RPC responde, la cotización en vivo y en qué difiere."""
    ch, n = next((r for r in d.get("sources") or [] if r.get("chosen")), None), d.get("node")
    if n and n["sats"]:
        ch = {"sats_per_xmr": n["sats"], "btc_per_xmr": n["btc"], "age": n["age"],
              "label": I18N.tr("precios.srv.label.nodo_de", x=n["from"]) if n["from"] else PR.label(PR.NODE)}
    spread = _dec(flat.get("maker.ask_spread"))
    if spread is not None and not MIN_ASK_SPREAD <= spread <= 1:
        spread = None
    out = {"market_sats": ch["sats_per_xmr"] if ch else None, "market_btc": ch["btc_per_xmr"] if ch else None,
           "label": ch["label"] if ch else None, "age": ch["age"] if ch else None,
           "spread": format(spread.normalize(), "f") if spread is not None else None,
           "spread_pct": float(spread * 100) if spread is not None else None,
           "offer_sats": None, "offer_btc": None,
           "min_btc": _btc_text(_to_sats(flat.get("maker.min_buy_btc"))) if _dec(flat.get("maker.min_buy_btc")) is not None else None,
           "max_btc": _btc_text(_to_sats(flat.get("maker.max_buy_btc"))) if _dec(flat.get("maker.max_buy_btc")) is not None else None,
           "live": None, "notes": [], "pending_restart": pending, "floor": None}
    if ch and ch["sats_per_xmr"] and spread is not None:
        out["offer_sats"] = offer_sats(ch["sats_per_xmr"], spread)
    fl = out["floor"] = floor_info(flat, out["market_sats"], spread)
    if fl and fl["below"]:
        out["offer_sats"] = fl["sats"]
    out["offer_btc"] = _btc_text(out["offer_sats"])
    q = live_quote()
    if fl:   # actúa de verdad: la cotización en vivo es justo el tope (sin RPC, si no falta reiniciar)
        fl["active"] = fl["below"] and (not pending if q is None else q.get("price") == fl["sats"])
    if q is None:
        return out
    if "error" in q:
        out["live"] = {"error": q["error"]}
        return out
    live = {"price_sats": q["price"], "price_btc": _btc_text(q["price"]),
            "min_btc": _btc_text(q["min_quantity"]), "max_btc": _btc_text(q["max_quantity"]), "spread_pct": None}
    if ch and ch["sats_per_xmr"] and q["price"]:
        live["spread_pct"] = round((q["price"] / ch["sats_per_xmr"] - 1) * 100, 3)
    out["live"] = live
    notes = out["notes"]
    if out["offer_sats"] is not None and q["price"] and abs(q["price"] - out["offer_sats"]) > 1:
        why = I18N.tr("precios.srv.nota.why_reinicio" if pending else "precios.srv.nota.why_anterior")
        notes.append(I18N.tr("precios.srv.nota.vivo_distinta", vivo=_miles(q["price"]), calc=_miles(out["offer_sats"]), why=why))
    mx, mn = _to_sats(flat.get("maker.max_buy_btc")), _to_sats(flat.get("maker.min_buy_btc"))
    if q["max_quantity"] == 0 and q["price"]:
        notes.append(I18N.tr("precios.srv.nota.no_cotiza"))
    else:
        if mx is not None and q["max_quantity"] < mx:
            notes.append(I18N.tr("precios.srv.nota.max_menor", vivo=live["max_btc"], conf=_btc_text(mx)))
        if mn is not None and q["min_quantity"] > mn:
            notes.append(I18N.tr("precios.srv.nota.min_mayor", vivo=live["min_btc"], conf=_btc_text(mn)))
    return out


def price_url_action(data):
    """Estado → Precios: URL propia (vacía = CoinGecko) e intervalo."""
    before = PRECIOS.url_conf()
    try:
        conf = PRECIOS.set_url_conf(data.get("url", ""), data.get("every", PR.URL_EVERY))
    except PR.PriceUrlError as e:
        raise EditError(str(e)) from None
    if (conf["url"], conf["every"]) != (before["url"], before["every"]):
        _log_change({"precio_url": {"antes": {"url": PR.url_label(before["url"]) if before["url"] else "CoinGecko",
                                              "cada": before["every"]},
                                    "ahora": {"url": PR.url_label(conf["url"]) if conf["url"] else "CoinGecko",
                                              "cada": conf["every"]}}})
    msg = I18N.tr("precios.srv.url_guardada", s=conf["every"]) if conf["url"] else I18N.tr("precios.srv.url_quitada")
    return {**precio_fuentes_data(), "ok": True, "message": msg}


def price_node_action(n):
    """Estado → Precios con el nodo-cripto: {"use"} (usar sus precios o las fuentes propias), {"reset"} (el orden del nodo) u
    {"order", "off", "swap", "every"}: qué exchange o swap suyo se usa primero, cuáles no, en qué dirección se miran los
    swaps ("sell": 1 XMR → BTC; "buy": 1 BTC → XMR) y cada cuánto se lee."""
    if not isinstance(n, dict) or not PRECIOS.node_url():
        raise EditError(I18N.tr("precios.srv.err.fuente_desconocida"))
    if isinstance(n.get("use"), bool):
        if n["use"] != bool(PRECIOS.node_on()):
            PRECIOS.set_node(n["use"])
            _log_change({"precio_nodo_usar": {"antes": not n["use"], "ahora": n["use"]}})
        return {"ok": True, "message": I18N.tr("precios.srv.nodo_usado" if n["use"] else "precios.srv.nodo_quitado"), **precio_fuentes_data()}
    if not PRECIOS.node_on():
        raise EditError(I18N.tr("precios.srv.err.fuente_desconocida"))
    before, ibefore, way = PRECIOS.node_conf(), PRECIOS.every(PR.NODE), PRECIOS.swap_dir()
    try:
        if n.get("every") is not None:
            PR.check_intervals({PR.NODE: n["every"]})
        if n.get("reset") is True:
            PRECIOS.set_node_conf()
        elif n.get("order") is not None:
            PRECIOS.set_node_conf(n["order"], n.get("off"), way=n.get("swap"))
        elif n.get("swap") is not None:
            PRECIOS.set_swap_dir(n["swap"])
        if n.get("every") is not None:
            PRECIOS.set_intervals({PR.NODE: n["every"]})
    except PR.SourcesError as e:
        raise EditError(str(e)) from None
    conf = PRECIOS.node_conf()
    if (conf["order"], conf["off"]) != (before["order"], before["off"]):
        names = lambda c: [k + (" (desactivada)" if k in c["off"] else "") for k in c["order"]]  # noqa: E731
        _log_change({"precio_nodo_fuentes": {"antes": names(before), "ahora": names(conf)}})
    if PRECIOS.swap_dir() != way:
        _log_change({"precio_nodo_swap": {"antes": PR.SWAP_DIRS[way], "ahora": PR.SWAP_DIRS[PRECIOS.swap_dir()]}})
    if PRECIOS.every(PR.NODE) != ibefore:
        _log_change({"precio_nodo_intervalo": {"antes": ibefore, "ahora": PRECIOS.every(PR.NODE)}})
    out = precio_fuentes_data()
    src = (out["node"] or {}).get("from")
    return {"ok": True, "message": I18N.tr("precios.srv.nodo_guardado", fuente=src) if src and out["node"]["ok"] else I18N.tr("precios.srv.nodo_guardado_sin"), **out}


def price_node_history(qs):
    """El gráfico de XMR/BTC de una fuente del nodo-cripto (lo que él tiene guardado)."""
    try:
        return PRECIOS.node_history(qs.get("source", [""])[0], qs.get("range", ["7d"])[0])
    except (PR.SourcesError, PR.FetchError) as e:
        raise EditError(str(e)) from None


def cripto_admin():
    """La página de precios de la administración del nodo-cripto: ahí se activan sus fuentes y se pone Tor o internet."""
    try:
        web = (cripto_saved()["datos"].get("nodo") or {}).get("panel")
        if isinstance(web, str) and re.match(r"https?://[A-Za-z0-9.:\[\]-]+/?$", web):
            return web.rstrip("/") + "/admin#precios"
    except (AttributeError, KeyError, TypeError):
        pass
    url = cripto_prices_url()
    return urllib.parse.urljoin(url, "/admin#precios") if url else None


def price_sources_action(data):
    """Estado → Precios: orden de las fuentes (la primera con precio reciente es la del atomic_xmr) y cuáles se piden."""
    if data.get("node") is not None:
        return price_node_action(data["node"])
    before, ibefore = PRECIOS.sources_conf(), PRECIOS.intervals()
    try:
        if data.get("intervals") is not None:
            PR.check_intervals(data["intervals"])   # todo o nada: se comprueba antes de guardar nada
        if data.get("order") is not None or data.get("off") is not None:
            PRECIOS.set_sources_conf(data.get("order"), data.get("off"))
        if data.get("intervals") is not None:
            PRECIOS.set_intervals(data["intervals"])
    except PR.SourcesError as e:
        raise EditError(str(e)) from None
    conf, iv = PRECIOS.sources_conf(), PRECIOS.intervals()
    if conf != before:
        names = lambda c: [PR.LABELS[k] + (" (desactivada)" if k in c["off"] else "") for k in c["order"]]  # noqa: E731
        _log_change({"precio_fuentes": {"antes": names(before), "ahora": names(conf)}})
    if iv != ibefore:
        _log_change({"precio_intervalos": {"antes": {PR.LABELS[k]: v for k, v in ibefore.items() if v != iv[k]},
                                           "ahora": {PR.LABELS[k]: v for k, v in iv.items() if v != ibefore[k]}}})
    first = next((k for k in conf["order"] if k not in conf["off"] and (k != "url" or PRECIOS.url_conf()["url"])), None)
    msg = I18N.tr("precios.srv.fuentes_guardadas", fuente=PR.label(first))
    return {"ok": True, "message": msg, **precio_fuentes_data()}


def retired_keys_loop():
    """Mira cada 10 min (y al arrancar) si quedan claves retiradas: el ASB nuevo puede instalarse con el panel en marcha."""
    while True:
        try:
            clean_retired_keys()
        except Exception as e:  # noqa: BLE001
            print("config.toml, claves retiradas:", e, flush=True)
        time.sleep(600)


# ------------------------------------------- config.toml como texto ---
# Configuración → «Editar config.toml»: el archivo entero en un editor de código. Lleva credenciales
# (nodo, claves de API): basta con la sesión del panel; si el guardado cambia la dirección de cobro,
# pide confirmar la contraseña del panel (needs_panel_password).
# Al guardar: TOML válido, sin tocar la carpeta de datos ni las redes, `asb config` lo acepta,
# nadie lo cambió mientras tanto, copia del anterior, registro en cambios.log y aviso por SimpleX.
RAW_MAX_BYTES = 40 * 1024  # cabe de sobra en el máximo de 64 KB de una petición, aun con el JSON escapado


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _toml_error(e):
    """Mensaje de tomllib en el idioma del panel y la línea del fallo (para marcarla en el editor)."""
    msg = str(e)
    m = re.search(r"\(at line (\d+), column (\d+)\)", msg)
    line = int(m.group(1)) if m else getattr(e, "lineno", None)
    text = re.sub(r"\s*\(at (line \d+, column \d+|end of document)\)", "", msg)
    where = (I18N.tr("config.srv.toml_linea", linea=m.group(1), columna=m.group(2)) if m
             else (I18N.tr("config.srv.toml_final") if "end of document" in msg else ""))
    return I18N.tr("config.srv.toml", donde=where, error=text), line


def _shown_tr(changed):
    """Copia de {clave: {antes, ahora}} para la respuesta, con «(por defecto)» y «(no está)» en el idioma del panel
    (cambios.log se queda en español)."""
    marks = {"(por defecto)": I18N.tr("config.srv.por_defecto"), "(no está)": I18N.tr("config.srv.no_esta")}
    return {k: {a: (marks.get(v, v) if isinstance(v, str) else v) for a, v in c.items()} for k, c in changed.items()}


def _shown_value(key, v):
    if v is None:
        return "(no está)"
    if isinstance(v, str) and SECRET_KEY.search(key.rsplit(".", 1)[-1]) and not key.endswith(("_url", "_urls")):
        return "*** oculto ***"
    return mask(v, key.rsplit(".", 1)[-1])


def config_raw_load():
    try:
        text = CONFIG_FILE.read_text()
    except OSError as e:
        raise EditError(I18N.tr("config.srv.no_leer", file=CONFIG_FILE, error=e.strerror or e)) from None
    st = CONFIG_FILE.stat()
    return {"text": text, "sha": _sha(text), "file": str(CONFIG_FILE),
            "modified": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
            "readonly": sorted(READONLY), "pending_restart": config_pending_restart()}


def _raw_candidate(text, base_sha):
    """Comprueba el texto nuevo; devuelve (anterior, nuevo, claves cambiadas {clave: (antes, ahora)})."""
    import tomllib
    if not isinstance(text, str):
        raise EditError(I18N.tr("config.srv.falta_texto"))
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if len(text.encode()) > RAW_MAX_BYTES:
        raise EditError(I18N.tr("config.srv.grande", kb=RAW_MAX_BYTES // 1024))
    if "\x00" in text:
        raise EditError(I18N.tr("config.srv.nulos"))
    if text and not text.endswith("\n"):
        text += "\n"
    old = CONFIG_FILE.read_text()
    if base_sha and base_sha != _sha(old):
        raise EditError(I18N.tr("config.srv.cambiado"))
    try:
        new_cfg = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        msg, line = _toml_error(e)
        err = EditError(msg)
        err.line = line
        raise err from None
    new_flat = flatten(new_cfg)
    try:
        old_flat = flatten(tomllib.loads(old.lstrip("\ufeff")))
        ref, ref_note = old_flat, ""
    except tomllib.TOMLDecodeError:
        # El archivo actual ya estaba roto: se puede arreglar desde aquí. Las claves protegidas se comparan
        # con la última copia que sí se puede leer (si no hay ninguna, el ASB decide con `asb config`).
        old_flat = {}
        ref, ref_note = _last_good_backup_flat(), I18N.tr("config.srv.protegidas_nota")
    touched = []
    if ref is not None:
        eff = None
        for k in sorted(READONLY):
            if k in ref and k not in new_flat:
                touched.append(k)  # quitarla haría que el ASB use su valor por defecto, que puede ser otro
            elif k not in ref and k in new_flat:
                if eff is None:  # el valor que usa ahora el ASB es el por defecto
                    eff = flatten(effective_config() or {}) if ref is old_flat else {}
                if eff.get(k) != new_flat[k]:
                    touched.append(k)
            elif ref.get(k) != new_flat.get(k):
                touched.append(k)
    if touched:
        raise EditError(I18N.tr("config.srv.protegidas", claves=", ".join(touched), nota=ref_note))
    changed = {k: (old_flat.get(k), new_flat.get(k)) for k in sorted(set(old_flat) | set(new_flat))
               if old_flat.get(k) != new_flat.get(k) or (k in old_flat) != (k in new_flat)}
    return old, text, changed


def _last_good_backup_flat():
    """Las claves de la copia de config.toml más reciente que se puede leer, o None si no hay ninguna."""
    import tomllib
    for b in config_backup_list(limit=200):
        try:
            return flatten(tomllib.loads((HERE / "backups" / b["name"]).read_text().lstrip("\ufeff")))
        except (OSError, tomllib.TOMLDecodeError):
            continue
    return None


def config_raw_check(text, base_sha=None):
    """Solo comprueba (botón «Comprobar»): TOML, claves protegidas y `asb config`. No escribe nada."""
    with _edit_lock:
        old, new, changed = _raw_candidate(text, base_sha)
        if new != old:
            if "network.rendezvous_point" in changed:
                check_only_onion_config(new)
            asb_validate(new)
    return {"ok": True, "same": new == old, "changed": _shown_tr({k: {"antes": _shown_value(k, a), "ahora": _shown_value(k, b)}
                                                                   for k, (a, b) in changed.items()})}


def config_raw_save(text, base_sha):
    if not base_sha:
        raise EditError(I18N.tr("config.srv.recarga"))
    with _edit_lock:
        old, new, changed = _raw_candidate(text, base_sha)
        if new == old:
            raise EditError(I18N.tr("config.srv.no_cambios"))
        if "network.rendezvous_point" in changed:
            check_only_onion_config(new)
        asb_validate(new)
        backups = HERE / "backups"
        backups.mkdir(mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bak = backups / f"config-{stamp}.toml"
        if bak.exists():  # dos guardados en el mismo segundo: no se pisa la copia
            bak = backups / f"config-{stamp}-{os.getpid()}-{threading.get_ident()}.toml"
        bak.write_text(old)
        os.chmod(bak, 0o600)
        tmp = CONFIG_FILE.with_suffix(".toml.panel-tmp")
        tmp.write_text(new)
        os.chmod(tmp, CONFIG_FILE.stat().st_mode & 0o777)
        os.replace(tmp, CONFIG_FILE)
        if "monero.daemon_url" in changed:  # que la página Nodo sepa cuál es ahora el principal
            s = node_settings()
            nu = changed["monero.daemon_url"][1] or ""
            if nu != s.get("backup_url"):
                s["primary_url"] = nu
                save_node_settings(s)
        shown = {k: {"antes": _shown_value(k, a), "ahora": _shown_value(k, b)} for k, (a, b) in changed.items()}
        with open(backups / "cambios.log", "a") as f:
            f.write(json.dumps({"fecha": stamp, "editor": "config.toml a mano", "cambios": shown},
                               ensure_ascii=False, default=str) + "\n")
    keys = list(shown)
    _notify(AT.render("config_toml", claves=(": " + ", ".join(keys[:8]) + (f" y {len(keys) - 8} más" if len(keys) > 8 else "")
                                              if keys else " (solo comentarios o formato)")))
    try:
        STATUS.invalidate()
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "backup": f"backups/{bak.name}", "changed": _shown_tr(shown), "sha": _sha(new)}


BACKUP_NAME = re.compile(r"^config-[0-9]{8}-[0-9]{6}(-[0-9]+-[0-9]+)?\.toml$")


def config_backup_list(limit=30):
    """Copias de config.toml que guarda el panel antes de cada cambio (las más nuevas primero). Sin contenido."""
    out = []
    try:
        files = [f for f in (HERE / "backups").iterdir() if BACKUP_NAME.match(f.name) and f.is_file()]
    except OSError:
        return out
    for f in sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)[:limit]:
        st = f.stat()
        out.append({"name": f.name, "size": st.st_size,
                    "date": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))})
    return out


def config_backup_get(name):
    name = str(name or "")
    if not BACKUP_NAME.match(name):
        raise EditError(I18N.tr("config.srv.copia_no_valida"))
    f = HERE / "backups" / name
    if not f.is_file():
        raise EditError(I18N.tr("config.srv.copia_no_existe"))
    if f.stat().st_size > RAW_MAX_BYTES:
        raise EditError(I18N.tr("config.srv.copia_grande"))
    return {"name": name, "text": f.read_text(errors="replace")}


def config_raw_action(data):
    a = data.get("action")
    if a == "load":
        return config_raw_load()
    if a == "backup_get":
        return config_backup_get(data.get("name"))
    if a == "check":
        return config_raw_check(data.get("text"), data.get("base_sha"))
    if a == "save":
        return config_raw_save(data.get("text"), data.get("base_sha"))
    raise EditError(I18N.tr("config.srv.accion"))


# ------------------------------------------------- dirección de cobro BTC ---
_B32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _bech32_polymod(values):
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        b = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (b >> i) & 1 else 0
    return chk


def validate_btc_mainnet(addr):
    """Comprueba formato y suma de verificación de una dirección BTC de mainnet."""
    import hashlib
    a = addr.strip()
    if a.lower().startswith("bc1"):
        if a != a.lower() and a != a.upper():
            raise EditError(I18N.tr("config.srv.btc_mayusculas"))
        a = a.lower()
        hrp, _, data = a.rpartition("1")
        if hrp != "bc" or len(data) < 7 or any(c not in _B32 for c in data):
            raise EditError(I18N.tr("config.srv.btc_bech32"))
        d = [_B32.index(c) for c in data]
        pm = _bech32_polymod([ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + d)
        ver = d[0]
        if not ((ver == 0 and pm == 1) or (ver > 0 and pm == 0x2BC830A3)):
            raise EditError(I18N.tr("config.srv.btc_suma"))
        return a
    if a[:1] in ("1", "3"):
        if any(c not in _B58 for c in a):
            raise EditError(I18N.tr("config.srv.btc_no_valida"))
        n = 0
        for c in a:
            n = n * 58 + _B58.index(c)
        raw = n.to_bytes(25, "big") if n.bit_length() <= 200 else b""
        if len(raw) != 25 or hashlib.sha256(hashlib.sha256(raw[:21]).digest()).digest()[:4] != raw[21:]:
            raise EditError(I18N.tr("config.srv.btc_suma"))
        return a
    if a[:1] in ("m", "n", "2") or a.lower().startswith(("tb1", "bcrt1")):
        raise EditError(I18N.tr("config.srv.btc_testnet"))
    raise EditError(I18N.tr("config.srv.btc_no_parece"))


def set_redeem_address(address):
    pw = PASSWORD_FILE.read_text().strip()
    if address:
        addr = validate_btc_mainnet(address)
        r = rpc_call("set_external_bitcoin_redeem_address", pw, [addr])
    else:
        r = rpc_call("clear_external_bitcoin_redeem_address", pw)
    if "error" in r:
        raise EditError(I18N.tr("identidad.srv.rechazo", error=r["error"]))
    now = rpc_call("get_external_bitcoin_redeem_address", pw)
    cur = (now.get("result") or {}).get("address")
    backups = HERE / "backups"
    backups.mkdir(mode=0o700, exist_ok=True)
    with open(backups / "cambios.log", "a") as f:
        f.write(json.dumps({"fecha": time.strftime("%Y%m%d-%H%M%S"), "external_bitcoin_redeem_address": cur}) + "\n")
    _extaddr["v"] = cur
    STATUS.invalidate()
    return {"ok": True, "address": cur}


def restart_asb(force=False):
    """Reinicia el ASB parando su proceso: systemd (Restart=always) lo vuelve a lanzar."""
    if asb_held() and not SVC.pid(SERVICE):
        return {"ok": True, "message": I18N.tr("estado.srv.restart_held")}
    if not force:
        restart_check_only()
    pid = SVC.pid(SERVICE)
    if not pid:
        raise EditError(I18N.tr("estado.srv.restart_parado"))
    os.kill(pid, 15)
    STATUS.invalidate()
    return {"ok": True, "message": I18N.tr("estado.srv.restart_ok", manager=SVC.NAME)}


# ------------------------------------------------------------ índice de log ---
import calendar
import secrets
import sys
from collections import deque
from datetime import datetime
from urllib.parse import parse_qs, urlsplit


def iso_to_epoch(ts):
    try:
        return calendar.timegm(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


# Fallos del monedero del atomic_xmr que no son del nodo: la prueba de reserva sin saldo desbloqueado
# («Zero balance»), el saldo, la wallet BTC… No cuentan como fallos del nodo Monero.
NOT_NODE_FAILURE = ("reserve proof", "Zero balance", "Bitcoin wallet health check failed", "Experienced wallet error")


def is_node_failure(fields):
    """¿Esta línea del log es un fallo del nodo Monero? Solo «Monero daemon RPC health check failed» (no pudo
    pedirle la altura), no los avisos de la wallet (prueba de reserva, «Zero balance») ni la wallet BTC, que
    antes también se contaban por llevar «health check failed» o salir junto a ellos."""
    err = " ".join(str(fields.get(k) or "") for k in ("err", "error"))
    if "Monero daemon RPC health check failed" not in err:
        return False
    return not any(x in err for x in NOT_NODE_FAILURE)


class LogIndex:
    """Lee swap-all.log de forma incremental y guarda precios y fallos del nodo."""
    KEEP = 8 * 86400

    def __init__(self, path):
        self.path = path
        self.offset = 0
        self.market = deque()   # (t, precio mercado)
        self.ask = deque()      # (t, tu precio)
        self.health = deque()   # t de cada fallo de health check
        self.lock = threading.Lock()

    def update(self):
        with self.lock:
            try:
                size = self.path.stat().st_size
            except OSError:
                return
            if size < self.offset:  # el log se ha rotado o truncado
                self.offset = 0
                self.market.clear(); self.ask.clear(); self.health.clear()
            if size == self.offset:
                return
            with open(self.path, "rb") as f:
                f.seek(self.offset)
                chunk = f.read()
            end = chunk.rfind(b"\n") + 1
            self.offset += end
            for raw in chunk[:end].splitlines():
                if b"average_ask" not in raw and b"Computed quote" not in raw and b"health check failed" not in raw:
                    continue
                try:
                    j = json.loads(raw)
                except ValueError:
                    continue
                t = iso_to_epoch(j.get("timestamp"))
                if t is None:
                    continue
                f_ = j.get("fields", {})
                if "average_ask" in f_:
                    m = re.match(r"([\d.]+)", f_["average_ask"])
                    if m:
                        self.market.append((t, float(m.group(1))))
                if f_.get("message") == "Computed quote":
                    m = re.match(r"([\d.]+)", f_.get("ask_price", ""))
                    if m:
                        self.ask.append((t, float(m.group(1))))
                if is_node_failure(f_):
                    self.health.append(t)
            cut = time.time() - self.KEEP
            for dq in (self.market, self.ask):
                while dq and dq[0][0] < cut:
                    dq.popleft()
            while self.health and self.health[0] < cut:
                self.health.popleft()

    def prices(self, seconds, bucket):
        self.update()
        cut = time.time() - seconds

        def series(dq):
            b = {}
            for t, v in dq:
                if t >= cut:
                    k = t - t % bucket
                    s = b.setdefault(k, [0.0, 0])
                    s[0] += v; s[1] += 1
            return [[k, round(s[0] / s[1], 8)] for k, s in sorted(b.items())]

        return {"market": series(self.market), "ask": series(self.ask), "bucket": bucket}

    def health_per_hour(self, hours=24):
        self.update()
        now = time.time()
        start = int(now - now % 3600) - (hours - 1) * 3600
        counts = [0] * hours
        for t in self.health:
            i = (t - start) // 3600
            if 0 <= i < hours:
                counts[int(i)] += 1
        return {"start": start, "counts": counts}


LOGIDX = LogIndex(LOG_FILE)
PRICE_HISTORY = HERE / "price-history.jsonl"


def price_loop():
    """Cada 5 min guarda tu precio (RPC del ASB) y el de mercado (antes del margen), para la gráfica."""
    cut = time.time() - LogIndex.KEEP
    try:
        for line in PRICE_HISTORY.read_text().splitlines():
            r = json.loads(line)
            if r["t"] >= cut:
                if r.get("market"):
                    LOGIDX.market.append((r["t"], r["market"]))
                if r.get("ask"):
                    LOGIDX.ask.append((r["t"], r["ask"]))
    except (OSError, ValueError):
        pass
    n = 0
    while True:
        row = {"t": int(time.time())}
        try:   # precio de mercado: el último de CoinGecko (el mismo que lee el ASB), si no tiene más de 2 h
            ask, age = PRECIOS.feed_ask()
            if age <= 7200:
                row["market"] = float(ask)
        except Exception:  # noqa: BLE001
            pass
        if PASSWORD_FILE.exists():
            q = rpc_call("get_current_quote", PASSWORD_FILE.read_text().strip())
            price = (q.get("result") or {}).get("price")
            if isinstance(price, (int, float)) and price > 0:
                row["ask"] = price / 1e8
        if len(row) > 1:
            with LOGIDX.lock:
                if "market" in row:
                    LOGIDX.market.append((row["t"], row["market"]))
                if "ask" in row:
                    LOGIDX.ask.append((row["t"], row["ask"]))
            try:
                with open(PRICE_HISTORY, "a") as f:
                    f.write(json.dumps(row) + "\n")
                n += 1
                if n % 288 == 0:  # recorta el archivo una vez al día
                    keep = [l for l in PRICE_HISTORY.read_text().splitlines() if json.loads(l)["t"] >= time.time() - LogIndex.KEEP]
                    PRICE_HISTORY.write_text("\n".join(keep) + "\n")
            except (OSError, ValueError):
                pass
        time.sleep(300)


# ------------------------------------------------------------ nodo Monero ---
NODE_FILE = HERE / "node-backup.json"
NODE_HISTORY = HERE / "node-history.jsonl"
_node_hist = {"primary": deque(maxlen=7 * 1440), "backup": deque(maxlen=7 * 1440)}


def split_url(url):
    """'http://u:p@host:port' -> ('http://host:port', u, p)"""
    m = re.match(r"^(https?://)(?:([^:@/]+):([^@/]*)@)?(.+)$", url or "")
    if not m:
        return url, None, None
    return m.group(1) + m.group(4), m.group(2), m.group(3)


def probe_node(url, timeout=10):
    base, user, pw = split_url(url)
    handlers = []
    if user:
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        mgr.add_password(None, base, user, pw)
        handlers += [urllib.request.HTTPDigestAuthHandler(mgr), urllib.request.HTTPBasicAuthHandler(mgr)]
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(base.rstrip("/") + "/json_rpc",
                                 data=b'{"jsonrpc":"2.0","id":"0","method":"get_info"}',
                                 headers={"Content-Type": "application/json"})
    t0 = time.monotonic()
    try:
        with opener.open(req, timeout=timeout) as r:
            info = json.loads(r.read().decode()).get("result", {})
        ms = round((time.monotonic() - t0) * 1000)
        return {"t": int(time.time()), "ok": True, "ms": ms, "height": info.get("height"),
                "synced": info.get("synchronized"), "busy": info.get("busy_syncing")}
    except Exception as e:  # noqa: BLE001
        return {"t": int(time.time()), "ok": False, "ms": None, "error": scrub(str(e))[:200]}


def node_settings():
    try:
        return json.loads(NODE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_node_settings(s):
    tmp = NODE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s))
    os.chmod(tmp, 0o600)
    os.replace(tmp, NODE_FILE)


def active_daemon_url():
    import tomllib
    try:
        return tomllib.loads(CONFIG_FILE.read_text()).get("monero", {}).get("daemon_url")
    except Exception:  # noqa: BLE001
        return None


def node_loop():
    # Recupera el historial guardado (sobrevive a reinicios del panel).
    cut = time.time() - 7 * 86400
    try:
        for line in NODE_HISTORY.read_text().splitlines():
            r = json.loads(line)
            if r["t"] >= cut and r.get("role") in _node_hist:
                _node_hist[r["role"]].append(r)
    except (OSError, ValueError):
        pass
    n = 0
    while True:
        rows = []
        act = active_daemon_url()
        if act:
            rows.append(("primary", probe_node(act)))
        bk = node_settings().get("backup_url")
        if bk and bk != act:
            rows.append(("backup", probe_node(bk)))
        try:
            with open(NODE_HISTORY, "a") as f:
                for role, r in rows:
                    _node_hist[role].append(r)
                    f.write(json.dumps({**r, "role": role}) + "\n")
            n += 1
            if n % 360 == 0:  # recorta el archivo cada ~6 h
                keep = [json.dumps({**r, "role": k}) for k, dq in _node_hist.items() for r in dq]
                NODE_HISTORY.write_text("\n".join(keep) + "\n")
            os.chmod(NODE_HISTORY, 0o600)
        except OSError:
            pass
        time.sleep(60)


def summarize(hist, seconds):
    cut = time.time() - seconds
    rows = [r for r in hist if r["t"] >= cut]
    oks = [r["ms"] for r in rows if r["ok"]]
    oks_sorted = sorted(oks)
    return {
        "samples": len(rows),
        "fails": sum(1 for r in rows if not r["ok"]),
        "uptime": round(100 * len(oks) / len(rows), 1) if rows else None,
        "ms_avg": round(sum(oks) / len(oks)) if oks else None,
        "ms_p95": oks_sorted[int(0.95 * (len(oks_sorted) - 1))] if oks else None,
    }


def node_data():
    s = node_settings()
    act = active_daemon_url()
    using_backup = bool(s.get("backup_url")) and act == s.get("backup_url")
    import tomllib
    try:
        trusted = bool(tomllib.loads(CONFIG_FILE.read_text()).get("monero", {}).get("trusted_daemon"))
    except Exception:  # noqa: BLE001
        trusted = False
    prim = s.get("primary_url") if s.get("primary_url") is not None else (act or "")
    out = {"active_url": scrub(act or ""), "using_backup": using_backup, "pool": not act, "trusted": trusted,
           "backup_url": scrub(s.get("backup_url") or ""), "primary_url": scrub(prim) if prim else "",
           "health_errors": LOGIDX.health_per_hour(24), "can_edit": PASSWORD_FILE.exists()}
    for role, hist in _node_hist.items():
        last = hist[-1] if hist else None
        out[role] = {"last": last, "h1": summarize(hist, 3600), "h24": summarize(hist, 86400),
                     "series": [[r["t"], r["ms"] if r["ok"] else None] for r in hist if r["t"] >= time.time() - 86400]}
    return out


def node_action(data):
    action = data.get("action")
    s = node_settings()
    if action == "test":
        return probe_node(str(data.get("url") or "").strip())
    if action == "set_backup":
        url = str(data.get("url") or "").strip()
        if url and not re.match(r"^https?://[^\s]+$", url):
            raise EditError(I18N.tr("nodo.srv.url_http"))
        if url:
            r = probe_node(url)
            if not r["ok"]:
                raise EditError(I18N.tr("nodo.srv.no_responde", error=r.get("error", "")))
        s["backup_url"] = url or None
        _node_hist["backup"].clear()
        save_node_settings(s)
        return {"ok": True}
    if action in ("use_backup", "use_primary"):
        act = active_daemon_url()
        if action == "use_backup":
            if not s.get("backup_url"):
                raise EditError(I18N.tr("nodo.srv.sin_respaldo"))
            if act != s["backup_url"]:
                s["primary_url"] = act or ""  # "" = el pool público
            target = s["backup_url"]
        else:
            if s.get("primary_url") is None:
                raise EditError(I18N.tr("nodo.srv.sin_principal"))
            target = s["primary_url"]
        return switch_node(target or None, s, I18N.tr("nodo.srv.cambiado"))
    if action == "set_primary":
        url = str(data.get("url") or "").strip()
        if not url:
            raise EditError(I18N.tr("nodo.srv.escribe_url"))
        if not re.match(r"^https?://[^\s\"'\\]+$", url):
            raise EditError(I18N.tr("nodo.srv.url_mal"))
        trusted = data.get("trusted")
        s["primary_url"] = url
        return switch_node(url, s, I18N.tr("nodo.srv.principal_guardado"),
                           trusted=bool(trusted) if isinstance(trusted, bool) else None)
    if action == "set_pool":
        s["primary_url"] = ""
        return switch_node(None, s, I18N.tr("nodo.srv.pool"), trusted=False)
    raise EditError(I18N.tr("comun.err.accion"))


def switch_node(target, s, msg, trusted=None):
    """Escribe el nodo en config.toml (target None = pool público), lo valida con el ASB, guarda copia
    y reinicia el ASB. No hace nada si el nodo no responde o hay swaps en curso."""
    import tomllib
    if target:
        r = probe_node(target)
        if not r["ok"]:
            raise EditError(I18N.tr("nodo.srv.ese_no_responde", error=r.get("error", "")))
        if r.get("synced") is False:
            raise EditError(I18N.tr("nodo.srv.no_sincronizado"))
    restart_check_only()  # si hay swaps en curso no se toca nada
    with _edit_lock:
        old = CONFIG_FILE.read_text()
        new = set_monero_node(old, target, trusted)
        if new == old:
            save_node_settings(s)
            return {"ok": True, "message": I18N.tr("nodo.srv.ya_tenia")}
        tomllib.loads(new)
        asb_validate(new)
        backups = HERE / "backups"
        backups.mkdir(mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (backups / f"config-{stamp}.toml").write_text(old)
        os.chmod(backups / f"config-{stamp}.toml", 0o600)
        tmp = CONFIG_FILE.with_suffix(".toml.panel-tmp")
        tmp.write_text(new)
        os.chmod(tmp, CONFIG_FILE.stat().st_mode & 0o777)
        os.replace(tmp, CONFIG_FILE)
    save_node_settings(s)
    _node_hist["primary"].clear()
    res = restart_asb()
    return {"ok": True, "message": f"{msg} {res['message']}"}


def active_swaps():
    if not PASSWORD_FILE.exists():
        raise EditError(I18N.tr("estado.srv.swaps_check", error=I18N.tr("estado.srv.swaps_check_sin_pw")))
    swaps = rpc_call("get_swaps", PASSWORD_FILE.read_text().strip())
    if "error" in swaps:
        raise EditError(I18N.tr("estado.srv.swaps_check", error=swaps["error"]))
    rows = swaps.get("result")
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or type(row.get("completed")) is not bool for row in rows
    ):
        raise EditError(I18N.tr("estado.srv.swaps_check", error=I18N.tr("estado.srv.swaps_check_invalida")))
    return [row for row in rows if not row["completed"]]


def restart_check_only():
    if asb_held() and not SVC.pid(SERVICE):
        return  # detenido a mano: no hay atomic_xmr que cortar (sus swaps siguen al iniciarlo)
    a = active_swaps()
    if a:
        raise EditError(I18N.tr("estado.srv.restart_swaps", n=len(a)))


# ------------------------------------------------------------------ swaps ---
_TXHASH = re.compile(r'"tx_hash"\s*:\s*"([0-9a-fA-F]{64})"')
_STATE_NAME = re.compile(r'^\s*\{\s*"Alice"\s*:\s*\{\s*"(\w+)"')


def swap_db():
    """La base de datos de swaps del asb: <data.dir del config.toml>/sqlite (o ASB_SWAP_DB)."""
    return Path(os.environ.get("ASB_SWAP_DB") or asb_data_dir() / "sqlite")


def xmr_lock_txids(db=None):
    """{swap_id: {"txid", "sent"}} del bloqueo de XMR. get_swaps no lo da: sale del transfer_proof guardado en los
    estados del swap en la base de datos del asb (solo lectura; el tx_key nunca se devuelve). Vale el último
    (si el asb rehízo la transacción, la primera nunca llegó a la cadena); «sent» es False mientras el último
    estado con ella sea XmrLockTransactionConstructed (construida pero quizá sin publicar)."""
    import sqlite3
    out = {}
    try:
        c = sqlite3.connect(f"file:{db or swap_db()}?mode=ro", uri=True, timeout=3)
    except Exception:  # noqa: BLE001
        return out
    try:
        for sid, state in c.execute("select swap_id, state from swap_states where state like '%transfer_proof%' order by id"):
            m = _TXHASH.search(state or "")
            if m:
                name = _STATE_NAME.match(state or "")
                out[sid] = {"txid": m.group(1).lower(), "sent": not (name and name.group(1) == "XmrLockTransactionConstructed")}
    except Exception:  # noqa: BLE001
        pass
    finally:
        c.close()
    return out


def swaps_data():
    """Desde la base de datos del panel (al momento). La recogida en segundo plano la mantiene al día."""
    if _datos["swaps_at"] is None and not DATOS.swaps():
        datos_swaps()   # primera vez y sin nada guardado: se espera a la primera recogida
    swaps = DATOS.swaps()
    xtx = {s["swap_id"]: {"txid": s["_panel"]["xmr_lock_txid"], "sent": s["_panel"]["xmr_lock_sent"]}
           for s in swaps if s["_panel"].get("xmr_lock_txid")}
    chains, prices = DATOS.swap_chains(), DATOS.swap_prices()
    tip = DATOS.meta("btc_tip") or {}
    xmr_need = xmr_finality()
    for s in swaps:
        P = s["_panel"]
        P["txs"] = swap_txs(s, (chains.get(s["swap_id"]) or {}).get("data"), tip.get("height"), xmr_need)
        P["price"] = SD.price_for(DATOS, s, prices.get(s["swap_id"]))
        P["timeline"] = swap_timeline(s, P["txs"])
    now_price = {c: DATOS.price_latest(c) for c in ("btc", "xmr")}
    return {"configured": True, "swaps": swaps, "xmr_lock_txids": xtx, "explorers": EXPLORERS.get(),
            "price_now": {"btc_eur": now_price["btc"][1], "xmr_eur": now_price["xmr"][1],
                          "at": min(now_price["btc"][0], now_price["xmr"][0])} if all(now_price.values()) else None,
            "btc_tip": tip or None, "chain_error": _swaps_msg(_datos.get("chain_error")),
            "updated": _datos["swaps_at"], "source": _datos["swaps_source"], "warning": _swaps_msg(_datos["swaps_error"])}


def _swaps_msg(v):
    """Aviso de la recogida de swaps para la web, en el idioma del panel al pedirlo: la recogida (en segundo plano)
    guarda (clave, detalle) — ("electrum", error), ("sin_electrum", None), ("asb_db", error) — o un texto tal cual
    (el error del RPC del atomic_xmr)."""
    if not isinstance(v, tuple):
        return v
    key, detail = v
    if key == "electrum":
        return I18N.tr("swaps.back.chain_electrum", "Electrum: {why}", why=electrum_why(detail))
    if key == "sin_electrum":
        return I18N.tr("swaps.back.chain_sin_electrum", "El atomic_xmr no tiene servidor Electrum configurado")
    return I18N.tr("swaps.back.asb_db_error", "No se pudo leer la base de datos del asb: {error}", error=detail)


def swaps_estadisticas(qs, now=None):
    """Swaps → XMR → BTC → Estadísticas (swap_stats.stats), desde la base de datos del panel."""
    try:
        return SST.stats(DATOS, qs, now)
    except SST.BadRange as e:
        return {"error": str(e)}


_cuenta = {"t": 0.0, "compra": None}


def swaps_activos(now=None):
    """Cuántos swaps hay en curso, para el globo de «Swaps» del menú (lo pide cada página cada ~15 s). Sin tocar el
    RPC del atomic_xmr: los del maker salen de la última recogida (datos_loop, cada 15 s) y las compras de la base de
    datos de atomic_btc, como mucho una lectura cada 10 s."""
    now = time.monotonic() if now is None else now
    if _cuenta["compra"] is None or now - _cuenta["t"] >= 10:
        try:
            _cuenta["compra"] = COMPRA.unfinished()
        except Exception:  # noqa: BLE001
            _cuenta["compra"] = _cuenta["compra"] or 0
        _cuenta["t"] = now
    maker, compra = _datos.get("unfinished"), _cuenta["compra"] or 0
    return {"maker": maker, "compra": compra, "total": (maker or 0) + compra}


XMR_LOCK_SENT = "xmr lock transaction sent"


# Paso de la línea de tiempo → la transacción cuyas confirmaciones se enseñan en él («[ N / 10 ]»). Va en el primero
# de la lista que haya pasado el swap (el panel puede no haber visto alguno).
STEP_TXS = (("lock", ("bitcoin lock transaction in mempool", "btc is locked")),
            ("xmr_lock", (XMR_LOCK_SENT, "xmr is locked", "xmr lock transfer proof sent")),
            ("redeem", ("bitcoin redeem transaction published", "btc is redeemed")),
            ("early_refund", ("btc is early refundable", "btc is early refunded")),
            ("cancel", ("btc is cancelled",)),
            ("refund", ("btc is refunded", "btc is partially refunded", "xmr is refundable")),
            ("punish", ("btc is punished",)),
            ("amnesty", ("btc withhold published", "btc withheld", "btc mercy published", "btc mercy confirmed")))
NOT_CONFIRMED = re.compile(r",?\s*sin confirmar$", re.I)


def swap_timeline(s, txs=None):
    """Línea de tiempo del detalle de un swap (pasos.alice): los estados con la hora a la que entró en cada uno,
    de la base de datos del atomic_xmr (state_history) o, si no está, de lo que fue viendo el panel cada 15 s.
    txs: las de swap_txs; cada una pone sus confirmaciones («conf») en su paso."""
    P = s.get("_panel") or {}
    hist = s.get("state_history") if isinstance(s.get("state_history"), list) else None
    if not hist:
        hist = [{"state": e.get("state"), "at": e.get("at")} for e in P.get("events") or []]
    tl = PASOS.alice(hist, s.get("state"), bool(s.get("completed")))
    by = {t["kind"]: t for t in txs or []}
    for kind, states in STEP_TXS:
        t = by.get(kind)
        step = next((st for st in tl["steps"] if st["state"] in states and st["status"] != "future"), None) if t else None
        if not step:
            continue
        step["conf"] = {"n": t["conf"], "need": t["need"], "coin": t["coin"], "txid": t["txid"]}
        if isinstance(t["conf"], int) and t["conf"] > 0:
            # «BTC del cliente visto en la red, sin confirmar» (en el idioma del panel: pasos.sin_confirmar)
            suffix = I18N.tr("pasos.sin_confirmar", ", sin confirmar")
            label = step["label"]
            step["label"] = label[:-len(suffix)] if suffix and label.endswith(suffix) else NOT_CONFIRMED.sub("", label)
    return tl


def xmr_finality():
    """Las confirmaciones del bloqueo de XMR que pide el atomic_xmr (monero.finality_confirmations; 10 por defecto)."""
    import tomllib
    try:
        need = (tomllib.loads(CONFIG_FILE.read_text()).get("monero") or {}).get("finality_confirmations")
    except (OSError, ValueError):
        need = None
    return need if isinstance(need, int) and not isinstance(need, bool) and need > 0 else XR.UNLOCK_CONF


def xmr_lock_confirmations(txid, need=None):
    """(confirmaciones, las que pide el atomic_xmr) del bloqueo de XMR, con la altura de la copia de la cartera del
    atomic_xmr que sincroniza el panel (cada 2 min). Sin tope: 25 son 25. → None si no se sabe (sin sincronizar o
    aún sin bloque)."""
    try:
        height = (XP.snapshot().get("wallets") or {}).get("asb", {}).get("height")
        txh = DATOS.tx_height("xmr", txid)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(height, int) or not isinstance(txh, int) or txh <= 0 or height < txh:
        return None
    return height - txh, need or xmr_finality()


BTC_TX_LABELS = {"lock": "Bloqueo BTC del cliente", "redeem": "Cobro BTC (redeem)", "cancel": "Cancelación BTC",
                 "refund": "Reembolso BTC al cliente", "early_refund": "Reembolso anticipado BTC al cliente",
                 "punish": "Castigo BTC (punish)", "amnesty": "Depósito anti-spam",
                 "partial_refund": "Reembolso parcial BTC al cliente", "withhold": "Retención del depósito anti-spam",
                 "mercy": "Devolución del depósito anti-spam", "xmr_lock": "Bloqueo XMR (tuyo)"}


def swap_txs(s, chain, tip, xmr_need):
    """Las transacciones de un swap, en orden, para el detalle: [{"kind", "coin", "label", "txid", "height", "time",
    "conf", "need", "status", "note"}]. status: seen (en la red) · mempool (sin confirmar) · pending (aún no se ha
    visto: la de cobro y la de castigo se conocen de antemano) · unknown (aún no se ha mirado en la cadena).
    conf: confirmaciones, o None si no se saben."""
    P = s.get("_panel") or {}
    st = str(s.get("state") or "")
    chain = [e for e in chain or [] if isinstance(e, dict) and e.get("txid")]
    by = {e["kind"]: e for e in chain}
    out = []

    def btc(kind, e, note=""):
        if e is None:
            return
        h = e.get("height")
        status = "pending" if e.get("missing") else "unknown" if "height" not in e else "seen" if h else "mempool"
        c = SD.confs(h, tip) if status in ("seen", "mempool") else None
        lk = kind
        if kind == "refund" and "partially" in st:
            lk = "partial_refund"
        if kind == "amnesty":
            lk = "withhold" if "withh" in st else "mercy" if "mercy" in st else kind
        label = I18N.tr(f"swaps.back.tx.{lk}", BTC_TX_LABELS[lk])   # en el idioma del panel (swaps.back.tx.*)
        out.append({"kind": kind, "coin": "btc", "label": label, "txid": e["txid"], "height": h, "time": e.get("time"),
                    "conf": c, "need": SD.BTC_NEED, "status": status, "note": note})

    lock = by.get("lock") or ({"txid": s["btc_lock_txid"]} if s.get("btc_lock_txid") else None)
    btc("lock", lock)
    xt = P.get("xmr_lock_txid")
    if xt:
        info = DATOS.tx_info("xmr", xt) or {}
        conf = xmr_lock_confirmations(xt, xmr_need)
        sent = P.get("xmr_lock_sent") is not False
        out.append({"kind": "xmr_lock", "coin": "xmr", "label": I18N.tr("swaps.back.tx.xmr_lock", BTC_TX_LABELS["xmr_lock"]), "txid": xt, "height": info.get("height"),
                    "time": info.get("time"), "fee": info.get("fee"), "conf": conf[0] if conf else (0 if sent and info and not info.get("height") else None),
                    "need": xmr_need, "status": "seen" if info.get("height") else "mempool" if info else "unknown" if sent else "pending",
                    "note": "" if sent else I18N.tr("swaps.back.nota.construida", "construida: puede que no llegara a publicarse")})
    for kind in ("redeem", "early_refund", "cancel", "refund", "punish", "amnesty"):
        btc(kind, by.get(kind))
    if "redeem" not in by and s.get("btc_redeem_txid") and re.search(r"redeem", st):
        btc("redeem", {"txid": s["btc_redeem_txid"], "missing": True},
            I18N.tr("swaps.back.nota.redeem_sin_electrum", "publicada por el atomic_xmr: aún no la da Electrum"))
    if "punish" not in by and s.get("btc_punish_txid") and re.search(r"punish", st):
        btc("punish", {"txid": s["btc_punish_txid"], "missing": True},
            I18N.tr("swaps.back.nota.sin_electrum", "aún no la da Electrum"))
    return out


def grant_mercy(swap_id):
    if not re.match(r"^[0-9a-fA-F-]{8,64}$", swap_id or ""):
        raise EditError(I18N.tr("swaps.back.mercy_id", "ID de swap no válido"))
    r = rpc_call("grant_mercy", PASSWORD_FILE.read_text().strip(), [swap_id])
    if "error" in r:
        raise EditError(I18N.tr("swaps.back.mercy_rechazada", "El atomic_xmr rechazó la devolución: {error}", error=str(r["error"])))
    with open(HERE / "backups" / "cambios.log", "a") as f:
        f.write(json.dumps({"fecha": time.strftime("%Y%m%d-%H%M%S"), "grant_mercy": swap_id}) + "\n")
    return {"ok": True, "result": r.get("result")}


# ------------------------------------------------------------------- logs ---
def logs_data(qs):
    levels = set((qs.get("level", ["WARN,ERROR"])[0] or "").upper().split(",")) - {""}
    text = (qs.get("q", [""])[0] or "").lower()[:200]
    try:
        limit = max(10, min(int(qs.get("limit", ["300"])[0]), 2000))
    except ValueError:
        limit = 300
    seen = {}
    for line in newest_log_lines(LOG_FILE, 4_000_000):
        try:
            j = json.loads(line)
        except ValueError:
            continue
        lvl = j.get("level", "")
        if levels and lvl not in levels:
            continue
        f_ = j.get("fields", {})
        msg = f_.get("message", "")
        extra = {k: v for k, v in f_.items() if k != "message"}
        if text:
            blob = scrub(msg + " " + json.dumps(extra, ensure_ascii=False))
            if text not in blob.lower():
                continue
        fields = {k: scrub(str(v))[:800] for k, v in extra.items()}
        message = scrub(msg)
        key = (lvl, message, tuple(sorted(fields.items())))
        if key in seen:
            # Un aviso que se repite (mismo nivel, mensaje y campos; solo cambia la hora) va en una sola fila.
            e = seen[key]
            e["count"] += 1
            e["first"] = j.get("timestamp")
            continue
        if len(seen) >= limit:
            continue  # sigue contando las repeticiones de las filas ya listadas, pero no añade más
        if not text:
            blob = scrub(msg + " " + json.dumps(extra, ensure_ascii=False))
        seen[key] = {
            "timestamp": j.get("timestamp"), "first": j.get("timestamp"), "count": 1, "level": lvl,
            "message": message, "fields": fields, "hint": log_hint(blob), "target": j.get("target") or j.get("filename", ""),
        }
    return {"entries": list(seen.values()), "file": str(LOG_FILE)}


# --------------------------------------------------------------------- QR ---
sys.path.insert(0, str(HERE / "lib"))


def qr_svg(text):
    import io
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathFillImage, box_size=10, border=2,
                      error_correction=qrcode.constants.ERROR_CORRECT_M)
    b = io.BytesIO()
    img.save(b)
    return b.getvalue()


# --------------------------------------------------------------- identidad ---
import shutil
sys.path.insert(0, str(HERE))  # con python3 -I la carpeta del script no está en sys.path
import vanity_core as VC  # noqa: E402
import gpu_remote as GR  # noqa: E402
import service as SVC  # noqa: E402  (systemd o launchd)
import conexiones as CX  # noqa: E402
import red_info as RI  # noqa: E402
import nym as NYM  # noqa: E402


def nym_restart_asb():
    """Red → Nym: reinicio del atomic_xmr cuando se asienta un cambio de Nym (sus conexiones de Tor de antes se
    quedan atascadas). Nunca con swaps sin terminar ni si está detenido a mano (misma comprobación que «Reiniciar»)."""
    if asb_held():
        return "held", "detenido a mano: no se reinicia"
    if not SVC.pid(SERVICE):
        return "down", "no está en marcha"
    try:
        swaps = active_swaps()
    except EditError as exc:
        return "error", str(exc)
    if swaps:
        return "swaps", f"{len(swaps)} swap(s) sin terminar"
    restart_asb(force=True)
    return "ok", "atomic_xmr reiniciado tras el cambio de Nym"


NYM.restart_hook = nym_restart_asb
import retiradas as RT  # noqa: E402
WD = RT.Rules(HERE)
import ajustes as AJ  # noqa: E402
import criptonodo as CN  # noqa: E402
import exploradores as EX  # noqa: E402
import logos as LOGOS  # noqa: E402
import origen_updates as OU  # noqa: E402
PS = AJ.Settings(HERE)
import i18n as I18N  # noqa: E402  (idiomas del panel web: panel/i18n/*.json; ver panel/i18n/README.md)
I18N.setup(HERE / "i18n", lambda: PS.get()["lang"])
EXPLORERS = EX.Explorers(HERE / "exploradores.json", lambda: {"btc": btc_network(), "xmr": xmr_network()})
CRIPTO_FILE = HERE / "cripto-nodo.json"
import xmr_retiro as XR  # noqa: E402
import pasos as PASOS  # noqa: E402
import btc_spend as BS  # noqa: E402
import backup as BK  # noqa: E402
import restoration  # noqa: E402
from status_cache import StatusCache  # noqa: E402
from withdrawals import Withdrawals  # noqa: E402
STATUS = StatusCache(_collect_status, CACHE_SECS)
XP = XR.Pool(HERE / "xmr-sync", lambda: xmr_sources())

# ------------------------------------------------- datos propios del panel ---
# El panel guarda en su base de datos (panel/datos.sqlite) lo que va viendo, y lo saca por su cuenta:
# swaps de la base de datos del asb (y del RPC si responde), Monero de sus copias de las carteras y BTC
# del servidor Electrum. Así las páginas no esperan al asb y el historial no se pierde.
import datos as DB  # noqa: E402
import recogida as RC  # noqa: E402
import swap_detalle as SD  # noqa: E402
import swap_stats as SST  # noqa: E402
import contabilidad as CT  # noqa: E402

DATOS = DB.Store(HERE / "datos.sqlite")
DATOS_EVERY = 15         # swaps
BTC_SCAN_EVERY = 300     # historial BTC por Electrum
BTC_LOOKAHEAD = 25
BTC_SCRIPTS_MAX = 50000   # solo un tope de seguridad
_datos = {"swaps_at": None, "swaps_source": None, "swaps_error": None, "unfinished": None, "btc_at": 0, "btc_error": None,
          "running": False}
_swaps_lock = threading.Lock()
_btc_lock = threading.Lock()
_datos_wake = threading.Event()
_btc_wake = threading.Event()


def collect_swaps():
    """Swaps: el RPC del asb si responde (es lo más completo) y siempre su base de datos (txid de XMR, y
    todo lo demás si el RPC no responde). Se guardan en la del panel."""
    rpc_swaps, err = None, None
    if PASSWORD_FILE.exists():
        r = rpc_call("get_swaps", PASSWORD_FILE.read_text().strip())
        if "error" in r:
            err = r["error"]
        else:
            lst = r.get("result")
            if isinstance(lst, dict):
                lst = next((v for v in lst.values() if isinstance(v, list)), [lst])
            rpc_swaps = lst or []
    db_swaps, xtx, db_ok = [], {}, False
    try:
        db_swaps, xtx = RC.asb_db_swaps(swap_db())
        db_ok = True
    except Exception as e:  # noqa: BLE001
        err = err or ("asb_db", scrub(str(e))[:200])   # el texto, en el idioma del panel al pedirlo (_swaps_msg)
    if rpc_swaps is not None:
        known = {str(s.get("swap_id")) for s in rpc_swaps if isinstance(s, dict)}
        hist = {s["swap_id"]: s["state_history"] for s in db_swaps if s.get("state_history")}
        rpc_swaps = [dict(s, state_history=hist[str(s.get("swap_id"))]) if isinstance(s, dict) and str(s.get("swap_id")) in hist
                     else s for s in rpc_swaps]   # get_swaps no da cuándo entró en cada estado: sale de su base de datos
        swaps, source = rpc_swaps + [s for s in db_swaps if s["swap_id"] not in known], "rpc"
    else:
        swaps, source = db_swaps, "asb-db"
    changes = DATOS.save_swaps(swaps, xtx)
    try:
        SD.remember_prices(DATOS, swaps)   # el precio de BTC y XMR del momento, a los swaps nuevos
    except Exception as e:  # noqa: BLE001
        print("swaps: no se pudo guardar el precio:", scrub(str(e))[:200], flush=True)
    # Con el RPC respondiendo, un fallo de su base de datos también se avisa: de ella salen la tx XMR de bloqueo y las horas.
    _datos.update(swaps_at=int(time.time()), swaps_source=source, swaps_error=err)
    if rpc_swaps is not None or db_ok:
        # Sin terminar, como en la rotación: cualquier estado no final (completed=false) del RPC o de su base de datos.
        # Si no se pudo leer ninguna de las dos, se queda lo de la vez anterior.
        _datos["unfinished"] = len({str(s.get("swap_id")) for s in (rpc_swaps or []) + db_swaps
                                    if isinstance(s, dict) and s.get("swap_id") and not s.get("completed")})
    if any(old is not None for _sid, old, _new in changes):
        XP.sync_asb()   # un swap avanzó: la cartera del ASB puede haber cambiado, que se vea ya
    return changes


def _bdk_scripts(db=None):
    """Scripts de la wallet BTC interna del asb, de su base de datos (BDK): todos los ya usados de cada cadena
    (recepción y cambio) y unos pocos más. Nunca se leen descriptores ni claves."""
    import sqlite3
    c = sqlite3.connect(f"file:{db or BTC_DB}?mode=ro", uri=True, timeout=3)
    try:
        try:
            rows = c.execute("select s.spk from bdk_descriptor_derived_spks s left join bdk_descriptor_last_revealed r "
                             "on r.descriptor_id = s.descriptor_id where s.spk_index <= coalesce(r.last_revealed, -1) + ? "
                             "order by s.descriptor_id, s.spk_index limit ?", (BTC_LOOKAHEAD, BTC_SCRIPTS_MAX)).fetchall()
        except sqlite3.Error:
            rows = c.execute("select spk from bdk_descriptor_derived_spks limit ?", (BTC_SCRIPTS_MAX,)).fetchall()
        return [bytes(r[0]) for r in rows]
    finally:
        c.close()


def _bdk_key(db):
    """Huella de una cartera BDK: de sus descriptor_id (hashes públicos). None si aún no tiene direcciones."""
    import sqlite3
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
    try:
        ids = sorted(str(r[0]) for r in c.execute("select distinct descriptor_id from bdk_descriptor_derived_spks"))
    finally:
        c.close()
    return hashlib.sha256("|".join(ids).encode()).hexdigest()[:16] if ids else None


def btc_asb_key():
    """Clave de la wallet BTC interna en la base de datos del panel: «btc:asb:<huella>», con la huella sacada de
    los descriptor_id de BDK (hashes públicos). Si el asb pasa a otra wallet (otra seed, otra copia restaurada),
    su historial va aparte y no se mezcla con el de la anterior."""
    try:
        fp = _bdk_key(BTC_DB)
        if fp:
            key = "btc:asb:" + fp
            if key != DATOS.meta("btc_asb_key"):
                DATOS.set_meta("btc_asb_key", key)
            return key
    except Exception:  # noqa: BLE001
        pass
    return DATOS.meta("btc_asb_key") or "btc:asb"


def btc_wallets():
    """{clave en la base de datos del panel: lista de scripts} de las carteras BTC: la interna, la de cobro
    externa y las minadas."""
    out, net = {}, btc_network()
    try:
        out[btc_asb_key()] = _bdk_scripts()
    except Exception:  # noqa: BLE001
        pass
    ext = _extaddr["v"]
    if ext and ext != DATOS.meta("btc_external"):
        DATOS.set_meta("btc_external", ext)   # para seguirla tras reiniciar el panel aunque el asb no responda
    for a in [ext or DATOS.meta("btc_external")] + [m.get("address") for m in mined_btc()]:
        if a and "btc:" + a not in out:
            try:
                out["btc:" + a] = [BS.script_for(a, net)]
            except Exception:  # noqa: BLE001
                pass
    return out


_compra_keys = []       # claves de las carteras BTC del atomic_btc que hay ahora


def collect_compra_btc():
    """Cartera BTC del atomic_btc: saldo y movimientos, de su propia base de datos (sin preguntar a ningún servidor)."""
    keys = []
    for db in COMPRA.ledger_dbs()[1]:
        fp = _bdk_key(db)
        if not fp:
            continue
        key = "btc:compra:" + fp
        keys.append(key)
        balance, txs, raws = CT.bdk_txs(db)
        for txid, h in raws.items():
            if DATOS.raw_get(txid) is None:
                DATOS.raw_put(txid, h)
        DATOS.save_balance(key, "btc", balance)
        DATOS.save_txs(key, "btc", txs)
        DATOS.prune_unconfirmed(key, [t["txid"] for t in txs])
    _compra_keys[:] = keys


def collect_btc():
    try:
        collect_compra_btc()
    except Exception as e:  # noqa: BLE001
        print("contabilidad: no se pudo leer la cartera del atomic_btc:", scrub(str(e))[:200], flush=True)
    url = electrum_url()
    if not url:
        _datos.update(btc_error=I18N.tr("wallets.srv.sin_electrum"))
        return
    errors = []
    try:
        with BS.Electrum(url) as el:
            h = RC.BtcHistory(el, DATOS.raw_get, DATOS.raw_put)
            for key, scripts in btc_wallets().items():
                try:
                    bal, txs = h.scan(scripts)
                    DATOS.save_balance(key, "btc", bal["confirmed"] + bal["unconfirmed"], bal["confirmed"])
                    DATOS.save_txs(key, "btc", txs)
                    DATOS.prune_unconfirmed(key, [t["txid"] for t in txs])
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{key}: {scrub(str(e))[:120]}")
    except Exception as e:  # noqa: BLE001
        errors.append(scrub(str(e))[:200])
    _datos.update(btc_at=int(time.time()), btc_error="; ".join(errors) or None)


def _xmr_refreshed(wid, st, transfers):
    """Tras sincronizar una copia Monero: saldo y movimientos a la base de datos, por la dirección de la cartera."""
    addr = st.get("address") or (xmr_sources().get(wid) or {}).get("address")
    if not addr:
        return
    DATOS.save_balance("xmr:" + addr, "xmr", st.get("balance"), st.get("unlocked"))
    if transfers is not None:
        rows = DB.xmr_transfers(transfers)
        DATOS.save_txs("xmr:" + addr, "xmr", rows)
        DATOS.prune_unconfirmed("xmr:" + addr, [t["txid"] for t in rows])


XP.on_refresh = _xmr_refreshed

# Precios de CoinGecko (pestaña Precios de Mercado), con todo el historial en la base de datos del panel.
import precios as PR  # noqa: E402

def asb_price_validity():
    """maker.price_ticker_validity_duration_secs de config.toml (3600 si no está): lo más viejo que acepta el atomic_xmr."""
    import tomllib
    try:
        v = (tomllib.loads(CONFIG_FILE.read_text()).get("maker") or {}).get("price_ticker_validity_duration_secs")
    except (OSError, ValueError):
        v = None
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 3600


def price_direct_label():
    try:
        return I18N.tr("precios.srv.ruta.nym") if NYM.settings().get("enabled") else I18N.tr("precios.srv.ruta.directa")
    except Exception:  # noqa: BLE001
        return I18N.tr("precios.srv.ruta.directa")


PRECIOS = PR.Prices(DATOS, price_file=CONFIG_FILE.with_name("coingecko-price.json"), validity=asb_price_validity,
                    direct_label=price_direct_label, node_url=lambda: cripto_prices_url(),
                    on_node=lambda ok, st: price_node_notice(ok, st), on_node_new=lambda names: price_node_new(names))

import compra_xmr as CPX  # noqa: E402


def _compra_electrum():
    urls = flatten(effective_config() or {}).get("bitcoin.electrum_rpc_urls") or []
    return [urls] if isinstance(urls, str) else list(urls)      # con los .onion: qué se usa lo decide compra_xmr


def _compra_to_book(addr):
    """La dirección de depósito de la herramienta entra en la libreta: es del propio panel, y así se le puede
    enviar BTC desde las carteras aunque esté activado «solo direcciones de la libreta»."""
    if not any(a["address"] == addr for a in WD.settings()["addresses"]):
        WD.add_address("btc", addr, "Compra de XMR (panel)")
        _log_change({"libreta_añadida": addr, "motivo": "compra de XMR"})


_csrc = {"v": [], "t": 0}


def _compra_sources():
    """Carteras BTC del panel (Wallets → Carteras) desde las que se puede pagar la compra; se lee como mucho cada 20 s."""
    if time.time() - _csrc["t"] > 20:
        rpc = {}
        if PASSWORD_FILE.exists():
            pw = PASSWORD_FILE.read_text().strip()
            rpc = {m: rpc_call(m, pw) for m in ("bitcoin_balance", "get_external_bitcoin_redeem_address")}
        try:
            rows = [r for r in all_wallets(rpc) if r["kind"] == "btc"]
        except Exception as e:  # noqa: BLE001  (no tumbar la pestaña por un saldo)
            print(f"compra: no se pudieron leer las carteras: {e}", flush=True)
            rows = None
        if rows is not None:
            _csrc.update(t=time.time(), v=[{k: r.get(k) for k in ("key", "label", "address", "balance", "available", "can_send", "why_not")}
                                         for r in rows])
    return wallets_web(_csrc["v"])


_cbook = {"done": None}


def _compra_state():
    st = COMPRA.state(view=True)
    m = ((status().get("rpc") or {}).get("methods") or {})
    res = lambda k: (m.get(k) or {}).get("result")  # noqa: E731
    xb = res("monero_balance")
    s = WD.settings()
    st["rules"] = {"enabled": PS.get()["withdraw_btc"], "allowlist_only": s["allowlist_only"], "daily_limit_btc": s["daily_limit_btc"],
                   "used_24h_btc": RT.fmt_btc(WD.used_24h("btc")), "book": [a["address"] for a in s["addresses"] if a.get("kind") == "btc"]}
    st["mine"] = (res("peer_id") or {}).get("peer_id")
    st["xmr"] = {"address": st.get("xmr_address"), "balance": xb.get("balance") if isinstance(xb, dict) else xb,
                 "unlocked": ((XP.snapshot().get("wallets") or {}).get("asb") or {}).get("unlocked")}
    deps = {a["address"] for a in st.get("addresses") or []} | ({st["deposit"]} if st.get("deposit") else set())
    st["transfers"] = [dict(e, dir="sale") if e.get("from") == "compra-xmr" else dict(e, dir="entra") for e in WD.history(300)
                       if e.get("kind") == "btc" and (e.get("from") == "compra-xmr" or e.get("address") in deps)][:100]
    st["nodes"] = _compra_nodes_info(st)
    # Para pintar los makers como en Mercado → Makers: precio de mercado, por dónde se llega y lo que dice el registro.
    st["market"] = LOGIDX.market[-1][1] if LOGIDX.market else None
    reg = {x.get("peerId"): x for x in (_mkt["v"] or []) if isinstance(x, dict)}
    st["sellers"] = [dict(x) for x in st.get("sellers") or []] if st.get("sellers") is not None else None   # copia: no tocar el estado guardado
    for x in st["sellers"] or []:
        x["via"], x["where"] = _maddr_route(x.get("multiaddr"))
        r = reg.get(x.get("peer_id"))
        x["in_registry"] = bool(r)
        x["age_days"] = int(r["age"] / 86400) if r and isinstance(r.get("age"), (int, float)) else None
        x["recommended"] = bool(r and r.get("recommended"))
    if st.get("deposit") and _cbook["done"] != st["deposit"]:   # depósitos pedidos antes de que se añadieran solos
        try:
            _compra_to_book(st["deposit"])
            _cbook["done"] = st["deposit"]
        except RT.WithdrawError:
            pass
    st["sources"] = _compra_sources()
    return st


def _compra_monero_node():
    """(url sin credenciales, «usuario:contraseña» o None): el mismo nodo que el asb (o el de reserva del panel).
    La contraseña llega a la herramienta por su entorno (compra_xmr.LOGIN_ENV), nunca en la orden."""
    base, cred = xmr_daemon()
    return (base, cred) if base else None


def _compra_nodes_info(st):
    """Los nodos del atomic_xmr que usa la herramienta si no se le ponen otros en Ajustes (sin credenciales)."""
    ns = node_settings()
    base = xmr_daemon()[0]
    src = "asb" if active_daemon_url() else "panel" if (ns.get("backup_url") or ns.get("primary_url")) else None
    return {"electrum": _compra_electrum(), "monero": base, "monero_from": src,
            "monero_why_not": None if COMPRA._asb_node()[0] else "formato" if base else "sin_nodo"}


COMPRA = CPX.Compra(HERE / "compra-xmr", HERE, network=btc_network, electrum_urls=_compra_electrum,
                    monero_node=_compra_monero_node, xmr_address=_asb_xmr_address,
                    validate_btc=lambda a: RT.validate_btc(a, btc_network()),
                    check_withdraw=lambda a, sats: WD.check("btc", a, sats),
                    withdraw_enabled=lambda: PS.get()["withdraw_btc"], record=WD.record,
                    reserve=lambda key, sats: WD.reserve(key, "btc", sats), release=WD.release,
                    on_deposit=lambda a: _compra_to_book(a),
                    log_change=_log_change, notify=_notify, asb_off=compra_asb_off, asb_pause=compra_asb_pause,
                    tor_proxy=PR.tor_proxy, nym_state=lambda: NYM.link_state(), load=machine_load)


def precios_data(qs):
    if qs.get("force", ["0"])[0] == "1":
        PRECIOS.request_refresh()   # se pide en segundo plano; la página vuelve a preguntar en unos segundos
    elif not PRECIOS.st["markets_at"]:
        PRECIOS.wake.set()
    out = PRECIOS.data(qs.get("range", ["7d"])[0])
    flat = current_config_flat()
    sp = current_ask_spread(flat)
    out["cards"]["ask_spread"] = format(sp.normalize(), "f") if sp is not None else None
    out["cards"]["floor"] = floor_info(flat, (out["cards"].get("offer") or {}).get("sats"), sp)
    return out


def current_config_flat():
    """La configuración del atomic_xmr en claves planas: la de config.toml y, lo que no está, la efectiva."""
    import tomllib
    try:
        cur = flatten(tomllib.loads(CONFIG_FILE.read_text()))
    except Exception:  # noqa: BLE001
        cur = {}
    try:
        eff = flatten(effective_config())
    except Exception:  # noqa: BLE001
        eff = {}
    return {**eff, **cur}


def current_ask_spread(flat):
    """maker.ask_spread, como en «Precio del atomic_xmr»; None si no se puede leer o está fuera de rango. Para
    Estado → «Saldo Bitcoin»: el precio con la comisión."""
    spread = _dec(flat.get("maker.ask_spread"))
    return spread if spread is not None and MIN_ASK_SPREAD <= spread <= 1 else None


FLOOR_MARGIN = 1.005   # el episodio acaba con el precio un 0,5 % por encima del tope, para no avisar en bucle


def price_floor_state():
    """Para los avisos: ¿está actuando el tope mínimo de venta? {"active", "floor", "base"} (en BTC; sin tope, solo
    active False) o None si no se sabe o el precio está rozando el tope (el aviso se queda como estaba)."""
    flat = current_config_flat()
    if _to_sats(flat.get(MIN_ASK_KEY)) is None:
        return {"active": False}
    fl = floor_info(flat, (PRECIOS.cards()["offer"] or {}).get("sats"), current_ask_spread(flat))
    if not fl or fl["base_sats"] is None:
        return None
    out = {"floor": fl["btc"], "base": fl["base_btc"]}
    if not fl["below"]:
        return {"active": False, **out} if fl["base_sats"] >= fl["sats"] * FLOOR_MARGIN else None
    # Lo que dice el atomic_xmr en marcha, no config.toml: puede faltar reiniciarlo.
    return {"active": True, **out} if (live_quote() or {}).get("price") == fl["sats"] else None


def datos_swaps():
    with _swaps_lock:
        try:
            collect_swaps()
        except Exception as e:  # noqa: BLE001
            _datos.update(swaps_error=scrub(str(e))[:200])


def datos_loop():
    time.sleep(5)
    while True:
        datos_swaps()
        _datos_wake.wait(DATOS_EVERY)
        _datos_wake.clear()


SWAP_CHAIN_EVERY = 20    # cadena BTC de los swaps en curso (confirmaciones en vivo)
SWAP_CHAIN_IDLE = 300    # sin nada pendiente


def collect_swap_chain():
    """Las tx BTC de los swaps y la altura de la cadena (swap_detalle.collect), por el Electrum del atomic_xmr.
    → True si queda algo por mirar (swaps sin terminar o sin todas sus confirmaciones)."""
    swaps = [s for s in DATOS.swaps() if s.get("btc_lock_txid")]
    if not SD.busy(swaps, DATOS.swap_chains()):
        return False
    url = electrum_url()
    if not url:
        _datos["chain_error"] = ("sin_electrum", None)   # el texto, al pedirlo (_swaps_msg)
        return True
    try:
        with BS.Electrum(url) as el:
            SD.collect(DATOS, swaps, el, RC.BtcHistory(el, DATOS.raw_get, DATOS.raw_put))
        _datos["chain_error"] = None
    except Exception as e:  # noqa: BLE001
        _datos["chain_error"] = ("electrum", str(e))   # se enseña solo la causa en corto (electrum_why), al pedirlo
    return True


def swap_chain_loop():
    time.sleep(25)
    while True:
        busy = True
        try:
            busy = collect_swap_chain()
        except Exception as e:  # noqa: BLE001
            print("swaps: error al mirar la cadena BTC:", scrub(str(e))[:200], flush=True)
        time.sleep(SWAP_CHAIN_EVERY if busy else SWAP_CHAIN_IDLE)


def btc_loop():
    """Aparte de los swaps: un Electrum lento no tiene que retrasar la recogida de swaps."""
    time.sleep(20)
    while True:
        with _btc_lock:
            try:
                collect_btc()
            except Exception as e:  # noqa: BLE001
                _datos.update(btc_at=int(time.time()), btc_error=scrub(str(e))[:200])
        _btc_wake.wait(BTC_SCAN_EVERY)   # o antes, si se pulsa «Actualizar saldos»
        _btc_wake.clear()


def wallet_db_key(row_key):
    """Clave de una fila de Wallets («btc:asb», «btc:<id minada>», «xmr:<id>») → clave en la base de datos."""
    kind, _, wid = str(row_key).partition(":")
    if kind == "btc":
        if wid == "asb":
            return btc_asb_key()
        m = next((m for m in mined_btc() if m.get("id") == wid), None)
        return "btc:" + m["address"] if m and m.get("address") else None
    if kind == "xmr":
        src = xmr_sources().get(wid) or {}
        addr = src.get("address") or (XP.snapshot()["wallets"].get(wid) or {}).get("address")
        return "xmr:" + addr if addr else None
    return None


def xmr_tx_confs(txs, st, now=None):
    """Confirmaciones de cada entrada XMR de Movimientos, con lo que vio la última sincronización de la copia
    (st = XP.snapshot()["wallets"][wid]): las bloqueadas salen de pending_summary (vía xmr_detail, con su hora de
    desbloqueo); las demás, de la altura de la copia. Añade a cada entrada «conf» y, según el caso, «mempool»,
    «blocks_left»/«unlock_at» (aún bloqueada) o «unlocked». Las salidas y las filas sin datos quedan como estaban."""
    det = xmr_detail(None, st, now=now) if st else None
    locked = {t.get("txid"): t for t in (det or {}).get("incoming") or [] if t.get("txid")}
    tip = st.get("height") if st and isinstance(st.get("height"), int) else None
    for t in txs:
        if t.get("direction") != "in":
            continue
        if t.get("status") == "pool":
            t.update(conf=0, mempool=True)
        elif t.get("status") != "ok":
            continue
        elif t.get("txid") in locked:
            p = locked[t["txid"]]
            t.update(conf=p.get("conf"), blocks_left=p.get("blocks_left"), unlock_at=p.get("unlock_at"))
        elif tip and isinstance(t.get("height"), int) and t["height"] > 0:
            conf = max(0, tip - t["height"])
            if conf >= XR.UNLOCK_CONF:
                t.update(conf=conf, unlocked=True)
            else:   # bloqueada pero fuera de la lista (solo se guardan 20) o la lista no llegó
                left = max(1, XR.UNLOCK_CONF - conf)
                t.update(conf=conf, blocks_left=left,
                         unlock_at=int(st.get("synced") or time.time()) + left * XMR_BLOCK_SECS)
    return txs


def xmr_state_for(addr):
    """La copia sincronizada (estado de XP) de la cartera con esa dirección, o None."""
    try:
        ws = XP.snapshot().get("wallets") or {}
    except Exception:  # noqa: BLE001
        return None
    return next((w for w in ws.values() if addr and w.get("address") == addr), None)


def _repeated_wallets(txs):
    """Carteras cuyos movimientos ya están en otra: una dirección de cobro o minada que es de la wallet interna o del
    atomic_btc, y la clave «btc:asb» sin huella de las primeras versiones."""
    own = {}
    for t in txs:
        if t["kind"] == "btc":
            own.setdefault(t["wallet"], set()).add((t["txid"], t["direction"], t["amount"]))
    big = {w for w in own if w.startswith(("btc:asb:", "btc:compra:"))}
    skip = {"btc:asb"} if own.get("btc:asb") and any(own["btc:asb"] <= own[w] for w in big) else set()
    scripts = set()
    try:
        scripts.update(_bdk_scripts())
    except Exception:  # noqa: BLE001
        pass
    for db in COMPRA.ledger_dbs()[1]:
        try:
            scripts.update(_bdk_scripts(db))
        except Exception:  # noqa: BLE001
            pass
    for w in {w for w in own if w not in big} - {"btc:asb"}:
        try:
            if BS.script_for(w[4:], btc_network()) in scripts:
                skip.add(w)
        except Exception:  # noqa: BLE001
            pass
    return skip


def _wallet_labels():
    """{clave en la base de datos: nombre} de las carteras que el panel sigue ahora."""
    tr = I18N.tr
    ext = _extaddr["v"] or DATOS.meta("btc_external")
    out = {btc_asb_key(): tr("conta.cartera.asb_btc"), **{k: tr("conta.cartera.compra") for k in _compra_keys}}
    if ext:
        out["btc:" + ext] = tr("conta.cartera.externa")
    out.update({"btc:" + m["address"]: str(m.get("label") or m.get("id")) for m in mined_btc() if m.get("address")})
    for wid, x in xmr_sources().items():
        if x.get("address"):
            out["xmr:" + x["address"]] = tr("conta.cartera.asb_xmr") if wid == "asb" else str(x["label"])
    return out


def contabilidad_libro():
    """El libro de Swaps → Contabilidad (contabilidad.Ledger), con lo que hay ahora en las bases de datos."""
    errors = []
    try:
        collect_compra_btc()
    except Exception as e:  # noqa: BLE001
        errors.append(scrub(str(e))[:200])
    compras = []
    for db in COMPRA.ledger_dbs()[0]:
        try:
            compras += CT.bob_swaps(db)
        except Exception as e:  # noqa: BLE001
            errors.append(scrub(str(e))[:200])
    return CT.Ledger(DATOS, compras, _wallet_labels(), _repeated_wallets(DATOS.all_txs())), errors


def contabilidad_data(qs, now=None):
    led, errors = contabilidad_libro()
    try:
        out = CT.report(led, qs, now)
    except SST.BadRange as e:
        return {"error": str(e)}
    return {**out, "explorers": EXPLORERS.get(), "btc_error": _datos["btc_error"], "compra_error": "; ".join(errors) or None}


def movimientos_data(qs):
    key = wallet_db_key(qs.get("wallet", [""])[0])
    if not key:
        return {"txs": [], "balances": [], "note": I18N.tr("wallets.srv.sin_direccion")}
    txs = DATOS.txs(key)
    if key.startswith("xmr:"):
        xmr_tx_confs(txs, xmr_state_for(key[4:]))
    return {"wallet": key, "kind": key.split(":")[0], "txs": txs,
            "balances": DATOS.balances(key, time.time() - 90 * 86400),
            "btc_at": _datos["btc_at"] or None, "btc_error": _datos["btc_error"], "explorers": EXPLORERS.get()}

VANITY_DIR = HERE / "vanity"
VANITY_PROCS = int(os.environ.get("VANITY_PROCS", str(max(1, (os.cpu_count() or 4) - 2))))
GPU_EXE = HERE / "gpu" / "vanity_gpu"
# Velocidades de referencia medidas en una RTX 6000 Ada (intentos/s); se usan hasta que un minado mida la real.
GPU_RATE = {"btc": 2_700_000_000, "xmr": 3_600_000_000, "onion": 3_700_000_000, "onion_full": 1_400_000_000,
            "peer": 100_000_000}
_gpu_cache = {}


def gpu_name():
    """Nombre de la GPU con la que se minará: la NVIDIA local si el minero GPU está compilado y hay tarjeta;
    si no, la GPU remota enlazada (gpu-remote.json) si responde; si no, None (CPU)."""
    if "t" in _gpu_cache and time.time() - _gpu_cache["t"] < (300 if _gpu_cache["name"] else 60):
        return _gpu_cache["name"]
    name = None
    engine = os.environ.get("VANITY_ENGINE", "auto")
    if engine in ("auto", "local") and os.access(GPU_EXE, os.X_OK) and os.path.exists("/dev/nvidia0"):
        try:
            name = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True,
                                  text=True, timeout=10).stdout.strip().splitlines()[0] or None
        except (OSError, subprocess.SubprocessError, IndexError):
            name = None
    if not name and engine in ("auto", "remote") and GR.load():
        try:
            i = GR.info(timeout=3)
            if i.get("ready"):
                name = I18N.tr("identidad.srv.gpu_remota", gpu=i.get("gpu") or "GPU")
        except GR.RemoteError:
            name = None
    _gpu_cache.update(t=time.time(), name=name)
    return name
_peer_first = {}


def asb_data_dir():
    import tomllib
    try:
        d = tomllib.loads(CONFIG_FILE.read_text()).get("data", {}).get("dir")
    except Exception:  # noqa: BLE001
        d = None
    return Path(d or ASB_HOME / "data")


def id_paths():
    d = asb_data_dir()
    return {
        "seed": d / "seed.pem",
        "btc_wallet": d / "wallet" / "wallet-post-bdk-1.0",
        "keystore": d / "tor" / "state" / "keystore" / "hss" / "asb",
        "hss_state": d / "tor" / "state" / "hss" / "asb",
    }


def peer_first_chars():
    """Frecuencia del primer carácter tras '12D3KooW' (no todos son posibles)."""
    if not _peer_first:
        import collections
        c = collections.Counter(VC.peer_id_from_seed(os.urandom(32))[8] for _ in range(6000))
        tot = sum(c.values())
        _peer_first.update({k: n / tot for k, n in c.items()})
    return _peer_first


_xmr_first = {}


def xmr_first_chars():
    """Frecuencia del carácter tras el «4» en direcciones Monero (solo unos pocos son posibles)."""
    if not _xmr_first:
        import collections
        c = collections.Counter(VC.xmr_b58(b"\x12" + os.urandom(7))[1] for _ in range(20000))
        tot = sum(c.values())
        _xmr_first.update({k: n / tot for k, n in c.items()})
    return _xmr_first


def check_pattern(kind, text, pos, icase):
    if not text or len(text) > 12:
        raise EditError(I18N.tr("identidad.srv.pat.largo"))
    if pos not in ("start", "middle", "end"):
        raise EditError(I18N.tr("identidad.srv.pat.posicion"))
    if kind == "peer":
        bad = [ch for ch in text if ch not in VC.B58]
        if bad:
            raise EditError(I18N.tr("identidad.srv.pat.peer_char", chars="".join(sorted(set(bad)))))
        if pos == "start":
            first = peer_first_chars()
            ok = [ch for ch in first if (ch.lower() == text[0].lower() if icase else ch == text[0])]
            if not ok:
                raise EditError(I18N.tr("identidad.srv.pat.peer_first", c=text[0], lista=" ".join(sorted(first))))
    elif kind == "onion":
        t = text.lower()
        bad = [ch for ch in t if ch not in VC.B32]
        if bad:
            raise EditError(I18N.tr("identidad.srv.pat.onion_char", chars="".join(sorted(set(bad)))))
    elif kind == "btc":
        t = text.lower()
        bad = [ch for ch in t if ch not in VC._BECH]
        if bad:
            raise EditError(I18N.tr("identidad.srv.pat.btc_char", chars="".join(sorted(set(bad)))))
    elif kind == "xmr":
        bad = [ch for ch in text if ch not in VC.B58]
        if bad:
            raise EditError(I18N.tr("identidad.srv.pat.xmr_char", chars="".join(sorted(set(bad)))))
        if pos not in ("start", "middle"):
            raise EditError(I18N.tr("identidad.srv.pat.xmr_pos"))
        if pos == "middle":  # dentro del primer bloque: 4 + un carácter libre + texto (como mucho 8)
            if len(text) > 8:
                raise EditError(I18N.tr("identidad.srv.pat.xmr_middle"))
            return
        if len(text) > 9:
            raise EditError(I18N.tr("identidad.srv.pat.xmr_largo"))
        first = xmr_first_chars()
        ok = [ch for ch in first if (ch.lower() == text[0].lower() if icase else ch == text[0])]
        if not ok:
            raise EditError(I18N.tr("identidad.srv.pat.xmr_first", c=text[0], lista=" ".join(sorted(first))))
    else:
        raise EditError(I18N.tr("identidad.srv.pat.tipo"))


def estimate(kind, text, pos, icase):
    """Número medio de intentos para encontrar el patrón."""
    if kind in ("onion", "btc"):
        tries = 32.0 ** len(text)
        length = 55 if kind == "onion" else 38
    elif kind == "xmr" and pos == "middle":
        tries = 1.0
        for ch in text:
            variants = 2 if icase and ch.lower() != ch.upper() and ch.lower() in VC.B58 and ch.upper() in VC.B58 else 1
            tries *= 58 / variants
        return tries / max(1, 9 - len(text))
    elif kind == "xmr":
        tries = 1.0
        for ch in text[1:]:
            variants = 2 if icase and ch.lower() != ch.upper() and ch.lower() in VC.B58 and ch.upper() in VC.B58 else 1
            tries *= 58 / variants
        first = xmr_first_chars()
        p1 = sum(f for ch, f in first.items() if (ch.lower() == text[0].lower() if icase else ch == text[0]))
        return tries / max(p1, 1e-9)
    else:
        tries = 1.0
        for ch in text:
            variants = 2 if icase and ch.lower() != ch.upper() and ch.lower() in VC.B58 and ch.upper() in VC.B58 else 1
            tries *= 58 / variants
        length = 44
        if pos == "start":
            first = peer_first_chars()
            p1 = sum(f for ch, f in first.items() if (ch.lower() == text[0].lower() if icase else ch == text[0]))
            v1 = 2 if icase and text[0].lower() != text[0].upper() and text[0].lower() in VC.B58 and text[0].upper() in VC.B58 else 1
            tries = tries / (58 / v1) / max(p1, 1e-9)
    if pos == "middle":
        tries /= max(1, length - len(text) - 1)
    return tries


_vanity_proc = {}


def job_state():
    p = _vanity_proc.get("p")
    if p is not None and p.poll() is not None:  # recoge el proceso terminado (sin zombis)
        _vanity_proc.pop("p", None)
    try:
        j = json.loads((VANITY_DIR / "job.json").read_text())
    except (OSError, ValueError):
        return None
    if j.get("status") == "running":
        pid = j.get("pid", -1)
        alive = pid > 0
        if alive:
            try:
                os.kill(pid, 0)
            except OSError:
                alive = False
        if not alive:
            j["status"] = "stopped"
    return j


def vanity_rate(kind="peer", pos="start"):
    j = job_state()
    gpu = gpu_name()
    def mode(k, p):  # la .onion en medio/final necesita un hash más por candidato: va más lenta
        return "full" if k == "onion" and p != "start" else "std"
    if (j and j.get("kind") == kind and mode(kind, pos) == mode(j.get("kind"), j.get("pos", "start"))
            and j.get("rate") and j.get("elapsed", 0) > 5
            and (j.get("engine") == "gpu") == bool(gpu)):
        return j["rate"]
    if gpu:
        return GPU_RATE["onion_full" if kind == "onion" and pos != "start" else kind]
    return DEFAULT_RATE.get(kind, 27000) * VANITY_PROCS


def start_job(kind, text, pos, icase):
    check_pattern(kind, text, pos, icase)
    j = job_state()
    if j and j.get("status") == "running":
        raise EditError(I18N.tr("identidad.srv.ya_minando"))
    VANITY_DIR.mkdir(mode=0o700, exist_ok=True)
    job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    if kind == "onion":
        text = text.lower()
    proc = subprocess.Popen([sys.executable, "-I", str(HERE / "vanity_worker.py"), kind, text, pos, "1" if icase else "0",
                             str(VANITY_PROCS), str(VANITY_DIR), job_id],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                            env=dict(os.environ, PANEL_LANG=I18N.current()))
    _vanity_proc["p"] = proc
    (VANITY_DIR / "job.json").write_text(json.dumps({"id": job_id, "kind": kind, "text": text, "pos": pos,
                                                     "icase": icase, "started": int(time.time()), "tries": 0,
                                                     "rate": 0, "elapsed": 0, "status": "running", "pid": proc.pid}))
    return {"ok": True, "id": job_id}


def resume_job():
    """Al arrancar el panel: si había un minado en marcha y su proceso murió (p. ej. por reiniciar el
    panel), se relanza con los mismos datos. La búsqueda es aleatoria y sin memoria: no se pierde nada."""
    j = job_state()
    if j and j.get("status") == "stopped":
        try:
            start_job(j["kind"], j["text"], j["pos"], bool(j.get("icase")))
            print("Minado reanudado:", j["kind"], j["text"], flush=True)
        except Exception as e:  # noqa: BLE001
            print("No se pudo reanudar el minado:", e, flush=True)


def cancel_job():
    j = job_state()
    if not j or j.get("status") != "running":
        return {"ok": True}
    if j.get("pid", -1) > 0:
        try:
            os.killpg(j["pid"], 15)
        except OSError:
            pass
    j["status"] = "cancelled"
    (VANITY_DIR / "job.json").write_text(json.dumps(j))
    return {"ok": True}


def vanity_results():
    try:
        return json.loads((VANITY_DIR / "results.json").read_text())
    except (OSError, ValueError):
        return []


def delete_result(rid):
    res = [r for r in vanity_results() if r["id"] != rid]
    (VANITY_DIR / "results.json").write_text(json.dumps(res))
    (VANITY_DIR / "keys" / f"{rid}.secret").unlink(missing_ok=True)
    return {"ok": True}


def id_backups():
    out = []
    for d in sorted((HERE / "backups").glob("identidad-*"), reverse=True):
        try:
            meta = json.loads((d / "info.json").read_text())
        except (OSError, ValueError):
            meta = {}
        out.append({"name": d.name, **meta})
    return out


def peer_preconditions():
    """El Peer ID sale de la seed, igual que la wallet BTC: solo se cambia si esa wallet está vacía."""
    problems = []
    if not PASSWORD_FILE.exists():
        return [I18N.tr("identidad.srv.pre.sin_pw")]
    pw = PASSWORD_FILE.read_text().strip()
    bal = rpc_call("bitcoin_balance", pw)
    b = (bal.get("result") or {}).get("balance") if "result" in bal else None
    if b is None:
        problems.append(I18N.tr("identidad.srv.pre.saldo_err"))
    elif b > 0:
        problems.append(I18N.tr("identidad.srv.pre.saldo", sats=b))
    db = btc_from_db()
    if db.get("txs"):
        problems.append(I18N.tr("identidad.srv.pre.txs"))
    try:
        if active_swaps():
            problems.append(I18N.tr("identidad.srv.pre.swaps"))
    except EditError as e:
        problems.append(str(e))
    return problems


def current_identity():
    out = {"peer_id": None, "onion": None}
    if PASSWORD_FILE.exists():
        pw = PASSWORD_FILE.read_text().strip()
        out["peer_id"] = (rpc_call("peer_id", pw).get("result") or {}).get("peer_id")
        m = re.search(r"/onion3/([a-z2-7]{56})", str(rpc_call("multiaddresses", pw).get("result")))
        out["onion"] = m.group(1) if m else None
    return out


def identity_data():
    group_tick()
    autosave_found()
    out = {"job": job_state(), "results": vanity_results(), "backups": id_backups(),
           "procs": VANITY_PROCS, "gpu": gpu_name(), "wallets": list_wallets(), "groups": groups_load()}
    if PASSWORD_FILE.exists():
        pw = PASSWORD_FILE.read_text().strip()
        out["peer_id"] = (rpc_call("peer_id", pw).get("result") or {}).get("peer_id")
        ma = str(rpc_call("multiaddresses", pw).get("result"))
        m = re.search(r"/onion3/([a-z2-7]{56})", ma)
        out["onion"] = m.group(1) if m else None
    out["peer_blockers"] = peer_preconditions()
    out["rotation"] = rotation_data(out.get("peer_id"))
    return out


def _backup_dir(kind, note):
    d = HERE / "backups" / f"identidad-{time.strftime('%Y%m%d-%H%M%S')}-{kind}-{secrets.token_hex(2)}"
    d.mkdir(mode=0o700, parents=True)
    (d / "info.json").write_text(json.dumps({"kind": kind, "fecha": int(time.time()), **note}))
    return d


def apply_identity(rid, stopped=False, cur=None):
    """stopped=True: lo llama apply_group con el ASB ya parado y las comprobaciones hechas; no reinicia."""
    r = next((x for x in vanity_results() if x["id"] == rid), None)
    if not r:
        raise EditError(I18N.tr("identidad.srv.resultado_no"))
    if r["kind"] not in ("peer", "onion"):
        raise EditError(I18N.tr("identidad.srv.btc_xmr_carteras"))
    secret = bytes.fromhex((VANITY_DIR / "keys" / f"{rid}.secret").read_text().strip())
    P = id_paths()
    cur = cur if cur is not None else current_identity()
    if r["kind"] == "peer":
        if VC.peer_id_from_seed(secret) != r["value"]:
            raise EditError(I18N.tr("identidad.srv.peer_danado"))
        blockers = [] if stopped else peer_preconditions()
        if blockers:
            raise EditError(I18N.tr("identidad.srv.no_cambia", lista=" · ".join(blockers)))
        bk = _backup_dir("peer", {"anterior": cur.get("peer_id"), "nuevo": r["value"]})
        shutil.copy2(P["seed"], bk / "seed.pem")
        os.chmod(bk / "seed.pem", 0o600)
        tmp = P["seed"].with_suffix(".pem.panel-tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(VC.seed_to_pem(secret).encode())
        if VC.peer_id_from_seed(VC.seed_from_pem(tmp.read_text())) != r["value"]:
            tmp.unlink()
            raise EditError(I18N.tr("identidad.srv.seed_verif"))
        os.replace(tmp, P["seed"])
        if P["btc_wallet"].exists():  # la wallet BTC vacía de la seed anterior: el ASB creará la nueva
            shutil.move(str(P["btc_wallet"]), str(bk / "wallet-post-bdk-1.0"))
    else:
        # 32 bytes = clave ed25519 normal (minado en CPU) · 64 bytes = clave ya expandida (minado en GPU)
        if len(secret) == 64:
            if secret[0] & 7 or secret[31] & 0xC0 != 0x40:
                raise EditError(I18N.tr("identidad.srv.onion_formato"))
            if VC.onion_from_pub(VC.expanded_pub(secret)) != r["value"]:
                raise EditError(I18N.tr("identidad.srv.onion_danado"))
        elif VC.onion_from_seed(secret) != r["value"]:
            raise EditError(I18N.tr("identidad.srv.onion_danado"))
        if not stopped and active_swaps():
            raise EditError(I18N.tr("identidad.srv.swaps_no_cambia"))
        bk = _backup_dir("onion", {"anterior": cur.get("onion"), "nuevo": r["value"]})
        exp = secret if len(secret) == 64 else VC.expand(secret)
        pub = VC.expanded_pub(exp)
        if VC.onion_from_pub(pub) != r["value"]:
            raise EditError(I18N.tr("identidad.srv.onion_verif"))
        if P["keystore"].exists():
            shutil.move(str(P["keystore"]), str(bk / "keystore-asb"))
        if P["hss_state"].exists():
            shutil.move(str(P["hss_state"]), str(bk / "hss-asb"))
        P["keystore"].mkdir(mode=0o700, parents=True)
        key = VC.build_openssh("ed25519-expanded@spec.torproject.org", pub, exp, "", os.urandom(4))
        f = P["keystore"] / "ks_hs_id.ed25519_expanded_private"
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(key)
        kt, pub2, _sec, _c, _n = VC.parse_openssh(f.read_text())
        if VC.onion_from_pub(pub2) != r["value"]:
            raise EditError(I18N.tr("identidad.srv.onion_archivo"))
    with open(HERE / "backups" / "cambios.log", "a") as fh:
        fh.write(json.dumps({"fecha": time.strftime("%Y%m%d-%H%M%S"), "identidad": r["kind"], "nuevo": r["value"], "copia": bk.name}) + "\n")
    if stopped:
        return {"ok": True, "backup": bk.name}
    res = restart_asb()
    return {"ok": True, "message": I18N.tr("identidad.srv.aplicado", copia=bk.name, reinicio=res["message"])}


def restore_identity(name):
    bk = HERE / "backups" / name
    if not re.match(r"^identidad-[\w-]+$", name) or not bk.is_dir():
        raise EditError(I18N.tr("identidad.srv.copia_no"))
    info = json.loads((bk / "info.json").read_text())
    P = id_paths()
    if active_swaps():
        raise EditError(I18N.tr("identidad.srv.swaps_no_restaura"))
    now = _backup_dir(info["kind"], {"anterior": "(antes de restaurar " + name + ")", "nuevo": info.get("anterior")})
    if info["kind"] == "peer":
        blockers = peer_preconditions()
        if blockers:
            raise EditError(I18N.tr("identidad.srv.no_restaura", lista=" · ".join(blockers)))
        shutil.copy2(P["seed"], now / "seed.pem")
        if P["btc_wallet"].exists():
            shutil.move(str(P["btc_wallet"]), str(now / "wallet-post-bdk-1.0"))
        shutil.copy2(bk / "seed.pem", P["seed"])
        if (bk / "wallet-post-bdk-1.0").exists():
            shutil.copytree(bk / "wallet-post-bdk-1.0", P["btc_wallet"])
    else:
        for src, dst in (("keystore-asb", "keystore"), ("hss-asb", "hss_state")):
            if P[dst].exists():
                shutil.move(str(P[dst]), str(now / src))
            if (bk / src).exists():
                shutil.copytree(bk / src, P[dst])
    res = restart_asb()
    return {"ok": True, "message": I18N.tr("identidad.srv.restaurado", reinicio=res["message"])}


# ----------------------------------------------------- rotación del Peer ID ---
# Identidad → Rotación: el panel cambia solo el Peer ID cada N minutos entre los marcados, cuando no hay swaps
# sin terminar ni ha empezado ni terminado ninguno en esos N minutos. Mismo camino que «Aplicar» a mano (apply_identity).
import rotacion as RO  # noqa: E402

ROTATION = RO.Store(HERE / "rotacion.json")
ROTATION_EVERY = 60
_peerrot = {"status": None, "checked": None}
_peerrot_wake = threading.Event()
# Un solo cambio de identidad a la vez: aplicar/restaurar a mano, aplicar un grupo, cambiar la wallet XMR o
# corregir su altura (todos paran el atomic_xmr) y la rotación automática.
_identity_busy = threading.Lock()


class identity_change:
    """with identity_change(): … — espera a que termine otro cambio de identidad (hasta 2 min) o da error."""
    def __enter__(self):
        if not _identity_busy.acquire(timeout=120):
            raise EditError(I18N.tr("identidad.srv.otro_cambio"))

    def __exit__(self, *_exc):
        _identity_busy.release()


def peer_order():
    """Peer ID minados/guardados con su clave, en el orden de la pestaña Rotación (los más antiguos primero, así los
    nuevos van al final y el orden de la rotación no cambia). → [(valor, resultado)]"""
    out, seen = [], set()
    for r in reversed(vanity_results()):
        if r.get("kind") == "peer" and r.get("value") not in seen and (VANITY_DIR / "keys" / f"{r['id']}.secret").exists():
            seen.add(r["value"])
            out.append((r["value"], r))
    return out


def peer_applied_at(peer):
    """Cuándo se puso este Peer ID: la copia de identidad más reciente con él como «nuevo»."""
    for b in id_backups():   # más recientes primero
        if b.get("kind") == "peer" and b.get("nuevo") == peer and isinstance(b.get("fecha"), int):
            return b["fecha"]
    return None


def rotation_swaps():
    """{"unfinished", "last_start", "last_end", "error"} para decidir la rotación. Sin terminar = cualquier estado no
    final (también esperando cancelación, reembolso, castigo o el depósito anti-spam): lo que dice el RPC del atomic_xmr
    (completed=false) y su base de datos. Último inicio: de cualquier swap de su base de datos, también los intentos
    que no llegaron a bloquear BTC. Último final: cuándo entró en su último estado (el final) el que terminó más tarde
    de los que no están sin terminar; los intentos que no pasaron del inicio cuentan por su último estado.
    Si algo no se puede leer, error (y no se rota)."""
    import sqlite3
    out = {"unfinished": 0, "last_start": None, "last_end": None, "error": None}
    ids = set()
    try:
        ids |= {str(s.get("swap_id")) for s in active_swaps()}
    except EditError as e:
        out["error"] = str(e).replace(I18N.tr("estado.srv.swaps_check", error=""), "")
    try:
        db_swaps, _x = RC.asb_db_swaps(swap_db())
        ids |= {str(s["swap_id"]) for s in db_swaps if not s.get("completed")}
        c = sqlite3.connect(f"file:{swap_db()}?mode=ro", uri=True, timeout=3)
        try:
            first, last = {}, {}
            for sid, at in c.execute("select swap_id, entered_at from swap_states order by id"):
                first.setdefault(sid, at)   # el primer estado de cada swap: cuándo empezó
                last[str(sid)] = at         # el último: cuándo terminó (si ya no está sin terminar)
        finally:
            c.close()
        starts = [t for t in map(PASOS.epoch, first.values()) if t]
        out["last_start"] = int(max(starts)) if starts else None
        ends = [t for t in (PASOS.epoch(at) for sid, at in last.items() if sid not in ids) if t]
        out["last_end"] = int(max(ends)) if ends else None
    except Exception as e:  # noqa: BLE001
        out["error"] = out["error"] or I18N.tr("identidad.srv.rot.db", error=scrub(str(e))[:120])
    out["unfinished"] = len(ids)
    return out


def rotation_tick(now=None):
    """Una vuelta del bucle: decide y, si toca, rota. Devuelve el estado que enseña la pestaña."""
    now = int(now if now is not None else time.time())
    cfg = ROTATION.load()
    order = [v for v, _r in peer_order()]
    if not cfg["enabled"]:
        st = RO.decide(cfg, now, order, None, None, {})
        _peerrot.update(status=st, checked=now)
        return st
    held = asb_held() is not None
    busy = _identity_busy.locked()
    current = None
    if not held:
        try:
            current = current_identity().get("peer_id")
        except Exception:  # noqa: BLE001
            current = None
    since = ROTATION.since(current, peer_applied_at(current) if current else None, now)
    swaps = rotation_swaps() if not held else {}
    st = RO.decide(cfg, now, order, current, since, swaps, held=held, busy=busy)
    if st["rotate"]:
        swaps_busy = I18N.tr("identidad.srv.pre.swaps")
        blockers = [b for b in peer_preconditions() if b != swaps_busy]
        if blockers:
            st = dict(st, rotate=False, to=None, reasons=[{"code": "blocked", "text": I18N.tr("identidad.srv.rot.bloqueado", lista=" · ".join(blockers))}])
        else:
            st = dict(st, done=rotate_peer(current, st["to"], cfg, now))
    _peerrot.update(status=st, checked=now)
    return st


def rotate_peer(old, new, cfg, now):
    """Aplica `new` por el camino de «Aplicar» a mano. True si se cambió."""
    rid = next((r["id"] for v, r in peer_order() if v == new), None)
    if not _identity_busy.acquire(blocking=False):
        return False
    try:
        if not rid:
            raise EditError(I18N.tr("identidad.srv.rot.no_guardado"))
        apply_identity(rid)
    except Exception as e:  # noqa: BLE001
        ROTATION.update(fail={"t": now, "error": scrub(str(e))[:300]})
        return False
    finally:
        _identity_busy.release()
    ROTATION.update(last={"t": now, "from": old, "to": new}, fail=None, seen_peer=new, seen_at=now)
    with open(HERE / "backups" / "cambios.log", "a") as fh:
        fh.write(json.dumps({"fecha": time.strftime("%Y%m%d-%H%M%S"), "rotacion_peer_id": {"de": old, "a": new},
                             "minutos": cfg["minutes"]}) + "\n")
    tags = {v: (r.get("text") or "") for v, r in peer_order()}
    lbl = lambda p: RO.tail(p) + (f" ({tags[p]})" if tags.get(p) else "")  # noqa: E731
    AVISOS.notify("peer_rotation", AT.render("peer_rotation", antes=lbl(old), despues=lbl(new)))
    STATUS.invalidate()
    return True


def rotation_loop():
    time.sleep(90)   # que el atomic_xmr y el RPC estén listos tras arrancar el panel
    while True:
        try:
            rotation_tick()
        except Exception as e:  # noqa: BLE001
            _peerrot.update(status={"rotate": False, "reasons": [{"code": "error", "text": scrub(str(e))[:200]}],
                                    "next_at": None}, checked=int(time.time()))
        _peerrot_wake.wait(ROTATION_EVERY)
        _peerrot_wake.clear()


def rotation_data(current=None):
    """Lo de la pestaña Rotación: ajustes, lista de Peer ID y el último estado del bucle."""
    cfg = ROTATION.load()
    lbl = lambda x: I18N.tr("identidad.srv.rot.anterior") if x == "anterior" else x  # noqa: E731  (import_current_peer)
    items = [{"peer": v, "tag": r.get("text") or "", "label": lbl(r.get("label") or ""), "found": r.get("found"),
              "current": v == current, "checked": v in cfg["pool"], "key": True} for v, r in peer_order()]
    if current and not any(i["current"] for i in items):
        items.insert(0, {"peer": current, "tag": "", "label": "", "found": None, "current": True,
                         "checked": current in cfg["pool"], "key": False})
    return {"enabled": cfg["enabled"], "minutes": cfg["minutes"], "min": RO.MIN_MINUTES, "max": RO.MAX_MINUTES,
            "items": items, "last": cfg["last"], "fail": cfg["fail"], "since": cfg["seen_at"] if cfg["seen_peer"] == current else None,
            "status": _peerrot["status"], "checked": _peerrot["checked"]}


def import_current_peer(expected):
    """Guarda la seed del Peer ID actual como un resultado más (para poder volver a él al rotar).
    Solo si corresponde al Peer ID que se ve en la pestaña."""
    secret = VC.seed_from_pem(id_paths()["seed"].read_text())
    value = VC.peer_id_from_seed(secret)
    if value != expected:
        raise EditError(I18N.tr("identidad.srv.rot.seed_no"))
    rid = time.strftime("%Y%m%d-%H%M%S") + "-actual-" + secrets.token_hex(2)
    (VANITY_DIR / "keys").mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(VANITY_DIR / "keys" / f"{rid}.secret", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(secret.hex())
    res = vanity_results()
    res.insert(0, {"id": rid, "kind": "peer", "value": value, "text": "", "label": "anterior", "pos": "",
                   "found": int(time.time()), "tries": 0, "seconds": 0, "engine": "importado"})
    (VANITY_DIR / "results.json").write_text(json.dumps(res))
    return rid


def rotation_save(data):
    """Guardar la pestaña Rotación (pide la contraseña del panel). Si el Peer ID actual está marcado y no está
    guardado (la seed de siempre), se guarda su clave con los demás para poder volver a él."""
    pool = data.get("pool")
    current = (current_identity().get("peer_id") if isinstance(pool, list) else None)
    imported = False
    if isinstance(pool, list) and current in pool and current not in [v for v, _r in peer_order()]:
        import_current_peer(current)
        imported = True
    try:
        cfg = ROTATION.save_settings(data.get("enabled") is True, data.get("minutes"), pool)
    except ValueError as e:
        raise EditError(str(e)) from None
    with open(HERE / "backups" / "cambios.log", "a") as fh:
        fh.write(json.dumps({"fecha": time.strftime("%Y%m%d-%H%M%S"), "rotacion_ajustes": {
            "activa": cfg["enabled"], "minutos": cfg["minutes"], "peer_ids": len(cfg["pool"])}}) + "\n")
    _peerrot_wake.set()
    msg = (I18N.tr("identidad.srv.rot.activada", min=cfg["minutes"], n=len(cfg["pool"])) if cfg["enabled"]
           else I18N.tr("identidad.srv.rot.desactivada")) + (I18N.tr("identidad.srv.rot.importado") if imported else "")
    return {"ok": True, "message": msg}


# ------------------------------------------------------- carteras minadas ---
# Colección en ~/wallets (distinta de la wallet activa del ASB en data/monero/wallets).
WALLETS_DIR = Path(os.environ.get("WALLETS_DIR", str(Path.home() / "wallets")))


# Donde lo instala el actualizador (root) en el paquete LXC y la imagen Docker (deploy/update.py, MONERO_DIR).
MONERO_PACKAGE_DIR = Path("/opt/atomic-market-monero-cli")
def monero_script_hint():
    return I18N.tr("identidad.srv.mcli.script")


# Los mensajes de la instalación (deploy/update.py → monero-cli.json) se escriben en español: en la web salen en el
# idioma del panel. Lo que no esté aquí (p. ej. el error de una descarga) sale tal cual.
_MCLI_MSGS = [
    (re.compile(r"^Arquitectura no soportada por el paquete de Monero: (?P<arch>.+)$"), "arch"),
    (re.compile(r"^Comprobando la firma de la versión actual de Monero…$"), "firma"),
    (re.compile(r"^monero-wallet-cli (?P<ver>\S+) ya está instalado\.$"), "ya"),
    (re.compile(r"^Descargando (?P<name>\S+) \(unos 85 MB\)…$"), "descargando"),
    (re.compile(r"^Descargando (?P<name>\S+): (?P<size>[\d.,/]+ MB)(?: \((?P<pct>\d+) %\))? · (?P<speed>.+)$"), "progreso"),
    (re.compile(r"^Instalando monero-wallet-cli (?P<ver>\S+)…$"), "instalando"),
    (re.compile(r"^hashes\.txt no trae el paquete (?P<name>\S+)\.$"), "hashes"),
    (re.compile(r"^El SHA-256 de (?P<name>\S+) no coincide con hashes\.txt\. No se instala nada\.$"), "sha"),
    (re.compile(r"^El paquete no contiene monero-wallet-cli\.$"), "sin_cli"),
    (re.compile(r"^La descarga de (?P<name>\S+) superó el límite de (?P<min>\d+) min \((?P<size>[\d.,/]+) MB\): la conexión es "
                r"demasiado lenta\. Vuelve a intentarlo más tarde\.$"), "lenta"),
    (re.compile(r"^monero-wallet-cli (?P<ver>\S+) instalado\.$"), "instalado"),
]


def mcli_message(msg):
    for rx, key in _MCLI_MSGS:
        m = rx.match(msg)
        if m:
            p = {k: v for k, v in m.groupdict().items() if v is not None}
            if key == "progreso":
                key = "progreso_pct" if "pct" in p else "progreso"
            return I18N.tr("identidad.srv.mcli.upd." + key, **p)
    return msg


def find_monero_cli():
    """monero-wallet-cli: variable MONERO_CLI, el del paquete LXC/Docker, el PATH o el monero-gui descomprimido en
    Descargas/Downloads/opt."""
    if os.environ.get("MONERO_CLI"):
        return os.environ["MONERO_CLI"]
    pkg = MONERO_PACKAGE_DIR / "monero-wallet-cli"
    if pkg.is_file():
        return str(pkg)
    found = shutil.which("monero-wallet-cli")
    if found:
        return found
    mine = Path.home() / "monero-cli" / "monero-wallet-cli"  # donde lo deja scripts/instalar-monero-cli.sh
    if mine.exists():
        return str(mine)
    app = Path("/Applications/monero-wallet-gui.app/Contents/MacOS/monero-wallet-cli")  # Monero GUI en macOS
    if app.exists():
        return str(app)
    for base in (Path.home() / "Descargas", Path.home() / "Downloads", Path("/opt"), Path.home()):
        hits = sorted(base.glob("monero*/**/monero-wallet-cli"), reverse=True) if base.is_dir() else []
        if hits:
            return str(hits[0])  # la versión más alta por nombre
    return "monero-wallet-cli"


MONERO_CLI = find_monero_cli()


def monero_cli():
    """Ruta actual de monero-wallet-cli; si no estaba al arrancar el panel, la vuelve a buscar (sin reiniciar)."""
    global MONERO_CLI
    if not Path(MONERO_CLI).exists():
        MONERO_CLI = find_monero_cli()
    return MONERO_CLI


_mcli = {"asked": 0.0}


def monero_cli_setup():
    """¿Está monero-wallet-cli? En el paquete LXC lo instala el actualizador (root) cuando el panel se lo pide
    («auto»); en Docker va en la imagen; en una instalación normal, con scripts/instalar-monero-cli.sh."""
    found = Path(monero_cli()).exists()
    auto = not Path("/.dockerenv").exists() and os.access(UPDATE_STATE / "request", os.W_OK)
    job = {}
    try:
        report = UPDATE_STATE / "monero-cli.json"
        job = json.loads(report.read_text())
        if not isinstance(job, dict):
            job = {}
        elif job.get("phase") == "running" and time.time() - report.stat().st_mtime > 1200:
            job = dict(job, phase="error", message=I18N.tr("identidad.srv.mcli.interrumpida"))
    except (OSError, ValueError):
        pass
    if auto and not found and time.time() - _mcli["asked"] < 90 and job.get("t", 0) < int(_mcli["asked"]) \
            and job.get("phase") != "running":
        job = {"phase": "queued", "message": I18N.tr("identidad.srv.mcli.en_cola")}
    job = {k: job[k] for k in ("phase", "message", "version", "t") if k in job}
    if isinstance(job.get("message"), str):
        job["message"] = mcli_message(job["message"])
    if found and not _mcli.get("seen"):  # recién instalado: crear ya los archivos de las carteras minadas
        _xmr_fill_wake.set()
    _mcli["seen"] = found
    return {"found": found, "auto": auto, "docker": Path("/.dockerenv").exists(), "job": job,
            "hint": monero_script_hint()}


def monero_cli_missing_hint():
    """Qué hacer si falta monero-wallet-cli, según el tipo de instalación."""
    if monero_cli_setup()["auto"]:
        return I18N.tr("identidad.srv.mcli.boton")
    return monero_script_hint()


def request_monero_cli():
    """Botón «Instalar monero-wallet-cli» (paquete LXC): pide al actualizador (root) que lo instale. Basta con la
    sesión del panel: solo instala el paquete oficial con su firma comprobada."""
    s = monero_cli_setup()
    if s["found"]:
        return {"ok": True, "message": I18N.tr("identidad.srv.mcli.ya"), "setup": s}
    if not s["auto"]:
        raise EditError(I18N.tr("identidad.srv.mcli.no_aqui", hint=monero_script_hint()))
    if s["job"].get("phase") in ("queued", "running"):
        return {"ok": True, "message": I18N.tr("identidad.srv.mcli.en_marcha"), "setup": s}
    if NYM.update_busy(time.time(), UPDATE_STATE):
        raise EditError(I18N.tr("identidad.srv.mcli.update"))
    try:
        (UPDATE_STATE / "request").write_text("monero-cli\n")
    except OSError as e:
        raise EditError(I18N.tr("identidad.srv.mcli.no_pedir", error=e)) from None
    _mcli["asked"] = time.time()
    return {"ok": True, "message": I18N.tr("identidad.srv.mcli.solicitada"), "setup": monero_cli_setup()}


def monero_cli_loop(waits=(45, 120, 600, 1800), sleep=None):
    """Al arrancar (p. ej. justo después de actualizar a esta versión, cuyo actualizador aún no lo instalaba), si
    falta monero-wallet-cli en el paquete LXC, se pide al actualizador sin que nadie toque nada. Si falló hace
    poco (p. ej. sin conexión), no se insiste: queda el botón."""
    sleep = sleep or time.sleep
    for w in waits:
        sleep(w)
        s = monero_cli_setup()
        if s["found"] or not s["auto"]:
            return s["found"]
        job = s["job"]
        if job.get("phase") in ("queued", "running"):
            continue
        if job.get("phase") == "error" and time.time() - job.get("t", 0) < 6 * 3600:
            return False
        try:
            request_monero_cli()
        except EditError:
            pass  # p. ej. una actualización en curso: en la siguiente vuelta
    return Path(monero_cli()).exists()
DEFAULT_RATE = {"peer": 27000, "onion": 27000, "btc": 10000, "xmr": 12000}


def _wdir(kind, wid):
    if kind not in ("btc", "xmr") or not re.match(r"^[\w-]{1,80}$", wid or ""):
        raise EditError(I18N.tr("identidad.srv.cartera_no_valida"))
    for d in (WALLETS_DIR, WALLETS_DIR / kind):  # solo tu usuario puede entrar en la colección
        d.mkdir(mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
    return WALLETS_DIR / kind / wid


def _write_secret(path, obj):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f, indent=1)


def wallets_state():
    try:
        return json.loads((WALLETS_DIR / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def save_wallets_state(st):
    WALLETS_DIR.mkdir(mode=0o700, exist_ok=True)
    (WALLETS_DIR / "state.json").write_text(json.dumps(st))
    os.chmod(WALLETS_DIR / "state.json", 0o600)


def xmr_wallet_files(dest_dir, spend_hex, restore_height):
    """Crea asb-wallet(.keys) con contraseña vacía (la que usa el ASB) con monero-wallet-cli sin conexión.

    Sin conexión, monero-wallet-cli calcula la altura actual por la fecha y le resta un mes. Una altura de
    inicio reciente (la de una dirección recién minada) queda por encima y pregunta «Still apply restore
    height?». Si no recibe respuesta, la pone a 0 y la wallet revisa la cadena entera desde 2014: horas de
    CPU que frenan el Tor del ASB. Por eso la altura va como argumento y se contesta «y» a esa pregunta."""
    if not Path(monero_cli()).exists():
        raise EditError(I18N.tr("identidad.srv.sin_cli", hint=monero_cli_missing_hint()))
    tmp = dest_dir / ".gen"
    tmp.mkdir(mode=0o700, exist_ok=True)
    try:
        r = subprocess.run([monero_cli(), "--offline", "--generate-from-spend-key", str(tmp / "asb-wallet"), "--password", "",
                            "--log-file", str(tmp / "cli.log"), "--mnemonic-language", "English",
                            "--restore-height", str(int(restore_height))],
                           input=f"{spend_hex}\ny\n", capture_output=True, text=True, timeout=120)
        out = re.sub(r"\x1b\[[0-9;]*m", "", r.stdout + r.stderr)
        if not (tmp / "asb-wallet.keys").exists():
            raise EditError(I18N.tr("identidad.srv.no_creo", salida=out.strip().splitlines()[-1][:160]) if out.strip() else I18N.tr("identidad.srv.sin_salida"))
        for f in ("asb-wallet", "asb-wallet.keys"):
            os.replace(tmp / f, dest_dir / f)
            os.chmod(dest_dir / f, 0o600)
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# Altura Monero conocida, para estimarla sin nodo: bloque 3818629 el 2026-12-01 19:47 UTC; un bloque cada 120 s.
XMR_CHECKPOINT = (3818629, 1796154420)


def xmr_height_estimate(ts=None):
    """Altura aproximada de la cadena Monero en el momento ts, siempre algo por debajo de la real
    (margen de 1 día más un 2 % del tiempo desde el punto conocido). Para la altura de inicio de una
    wallet nueva basta con no pasarse: empezar unos bloques antes solo cuesta segundos."""
    h0, t0 = XMR_CHECKPOINT
    blocks = ((ts or time.time()) - t0) / 120
    return max(0, int(h0 + blocks - 720 - abs(blocks) * 0.02))


def _xmr_keys_checked(d):
    kf = d / "keys.json"
    if not kf.exists():
        raise EditError(I18N.tr("identidad.srv.xmr_no_panel"))
    k = json.loads(kf.read_text())
    if VC.xmr_address(bytes.fromhex(k["spend_key"])) != k["address"]:
        raise EditError(I18N.tr("identidad.srv.xmr_danado"))
    return k


def _xmr_fixed_height(d, k):
    """Altura de inicio guardada; si es 0 (cartera minada sin nodo al que preguntar), la del día en que se creó."""
    h = int(k.get("restore_height") or 0)
    if h:
        return h
    info = json.loads((d / "info.json").read_text())
    return xmr_height_estimate(info.get("created") or (d / "keys.json").stat().st_mtime)


def _save_xmr_height(d, k, h):
    k["restore_height"] = h
    _write_secret(d / "keys.json", k)
    info = json.loads((d / "info.json").read_text())
    info["restore_height"] = h
    (d / "info.json").write_text(json.dumps(info))


_xmr_files_lock = threading.RLock()  # la creación en segundo plano y «Usar»/aplicar no comparten .gen a la vez


def ensure_xmr_files(wid):
    """Crea los archivos de wallet de una cartera Monero que se guardó sin ellos (faltaba monero-wallet-cli)."""
    d = _wdir("xmr", wid)
    with _xmr_files_lock:
        if (d / "asb-wallet.keys").exists():
            return False
        if not (d / "keys.json").exists():
            raise EditError(I18N.tr("identidad.srv.xmr_sin_claves"))
        k = _xmr_keys_checked(d)
        h = _xmr_fixed_height(d, k)
        xmr_wallet_files(d, k["spend_key"], h)
        if h != int(k.get("restore_height") or 0):
            _save_xmr_height(d, k, h)
        info = json.loads((d / "info.json").read_text())
        info["files"] = True
        info["height_ok"] = True
        info.pop("files_error", None)
        (d / "info.json").write_text(json.dumps(info))
        return True


_xmr_fill = {"busy": None, "failed": {}}  # cartera que se está creando ahora; fallos recientes (id → hora)
_xmr_fill_wake = threading.Event()
XMR_FILL_RETRY = 3600  # tras un fallo, no se reintenta esa cartera hasta pasada una hora


def xmr_missing_files():
    """Carteras Monero de la colección con claves guardadas y sin archivos de wallet, salvo la que usa el
    atomic_xmr (sus archivos están en la carpeta del atomic_xmr y no se tocan)."""
    active = wallets_state().get("xmr_active")
    out = []
    for d in sorted((WALLETS_DIR / "xmr").glob("*")):
        if d.name == active or not (d / "keys.json").exists() or (d / "asb-wallet.keys").exists():
            continue
        try:
            info = json.loads((d / "info.json").read_text())
        except (OSError, ValueError):
            continue
        if info.get("id", d.name) != active:
            out.append(d.name)
    return out


def fill_xmr_files(now=None):
    """Con monero-wallet-cli disponible, crea los archivos que faltan de las carteras Monero guardadas solo como
    claves (minadas cuando faltaba), con la altura de inicio de cada una; así desaparecen «sin archivos» y
    «revisar altura» sin aplicar ni cambiar nada. Nunca toca la wallet activa del atomic_xmr. Devuelve
    {id: "ok" | mensaje de error}; en el registro, solo ids y alturas (nunca claves)."""
    now = now or time.time()
    if not Path(monero_cli()).exists():
        return {}
    done = {}
    for wid in xmr_missing_files():
        if now - _xmr_fill["failed"].get(wid, 0) < XMR_FILL_RETRY:
            continue
        if wallets_state().get("xmr_active") == wid:  # se acaba de aplicar: sus archivos son del atomic_xmr
            continue
        _xmr_fill["busy"] = wid
        try:
            if ensure_xmr_files(wid):
                h = json.loads((_wdir("xmr", wid) / "info.json").read_text()).get("restore_height")
                print(f"Carteras: creados los archivos de la wallet Monero {wid} (altura de inicio {h})", flush=True)
                done[wid] = "ok"
                _xmr_fill["failed"].pop(wid, None)
        except Exception as e:  # noqa: BLE001
            msg = scrub(str(e))[:200] or e.__class__.__name__
            _xmr_fill["failed"][wid] = now
            done[wid] = msg
            try:
                d = _wdir("xmr", wid)
                info = json.loads((d / "info.json").read_text())
                info["files_error"] = msg
                (d / "info.json").write_text(json.dumps(info))
            except (OSError, ValueError, EditError):
                pass
            print(f"Carteras: no se pudieron crear los archivos de la wallet Monero {wid}: {msg}", flush=True)
        finally:
            _xmr_fill["busy"] = None
    if any(v == "ok" for v in done.values()):
        STATUS.invalidate()
    return done


def xmr_files_loop(period=120, wait=None):
    """Al arrancar, cada `period` s y en cuanto el panel ve monero-wallet-cli (p. ej. al terminar el botón de
    instalarlo), crea los archivos que falten de las carteras Monero guardadas solo como claves."""
    wait = wait or _xmr_fill_wake.wait
    while True:
        try:
            fill_xmr_files()
        except Exception as e:  # noqa: BLE001
            print("Carteras: creación de archivos Monero:", scrub(str(e))[:200], flush=True)
        wait(period)
        _xmr_fill_wake.clear()


def fix_xmr_height(wid):
    """Rehace los archivos de una cartera Monero minada con su altura de inicio. Con altura 0 la wallet revisa
    la cadena entera desde 2014 (horas de CPU y GB de descargas) sin poder encontrar nada, porque la clave no
    existía antes de minarla. Pasa con las guardadas sin altura y con las creadas antes de que
    xmr_wallet_files contestara a monero-wallet-cli (keys.json tiene la altura buena, pero los archivos
    de la wallet se quedaron con 0). Si la usa el ASB, se para, se cambian sus archivos (los anteriores
    quedan en backups/) y vuelve a arrancar solo."""
    d = _wdir("xmr", wid)
    k = _xmr_keys_checked(d)
    if json.loads((d / "info.json").read_text()).get("height_ok"):
        raise EditError(I18N.tr("identidad.srv.altura_ya", h=k.get("restore_height")))
    h = _xmr_fixed_height(d, k)
    active = wallets_state().get("xmr_active") == wid
    if active and active_swaps():
        raise EditError(I18N.tr("identidad.srv.swaps_wallet_asb"))
    tmp = d / ".altura"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(mode=0o700)
    try:
        xmr_wallet_files(tmp, k["spend_key"], h)  # antes de parar el ASB: tarda unos segundos
        if active:
            live = asb_data_dir() / "monero" / "wallets"
            bk = HERE / "backups" / f"xmr-altura-{time.strftime('%Y%m%d-%H%M%S')}"
            bk.mkdir(mode=0o700, parents=True)
            _stop_asb_and_wait()
            for f in ("asb-wallet", "asb-wallet.keys", "asb-wallet.address.txt"):
                if (live / f).exists():
                    os.replace(live / f, bk / f)
            for f in ("asb-wallet", "asb-wallet.keys"):
                os.replace(tmp / f, live / f)
        else:
            for f in ("asb-wallet", "asb-wallet.keys"):
                os.replace(tmp / f, d / f)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    _save_xmr_height(d, k, h)
    info = json.loads((d / "info.json").read_text())
    info["height_ok"] = True
    (d / "info.json").write_text(json.dumps(info))
    XP.restart()  # corta la sincronización que estaba haciendo con los archivos viejos
    with open(HERE / "backups" / "cambios.log", "a") as fh:
        fh.write(json.dumps({"fecha": time.strftime("%Y%m%d-%H%M%S"), "wallet_xmr_altura": wid, "altura": h,
                             "activa": active, "copia": bk.name if active else None}) + "\n")
    STATUS.invalidate()
    hs = f"{h:,}".replace(",", ".") if I18N.current() == "es" else f"{h:,}"
    if active:
        return {"ok": True, "message": I18N.tr("identidad.srv.altura_ok_activa", h=hs, copia=bk.name)}
    return {"ok": True, "message": I18N.tr("identidad.srv.altura_ok", h=hs)}


def save_mined_wallet(r):
    """Guarda en la colección una dirección BTC o XMR recién minada (y borra la clave de vanity/)."""
    sec_file = VANITY_DIR / "keys" / f"{r['id']}.secret"
    secret = sec_file.read_text().strip()
    kind, wid = r["kind"], f"{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^A-Za-z0-9]', '', r['text'])[:12] or 'x'}"
    d = _wdir(kind, wid)
    d.mkdir(mode=0o700, parents=True)
    info = {"id": wid, "kind": kind, "address": r["value"], "label": r["text"], "created": int(time.time()), "mined": True}
    if kind == "btc":
        k = int(secret, 16)
        if VC.btc_address(k) != r["value"]:
            raise EditError(I18N.tr("identidad.srv.clave_no_dir"))
        wif = VC.btc_wif(k)
        _write_secret(d / "key.json", {"address": r["value"], "wif": wif, "descriptor": f"wpkh({wif})", "private_key_hex": secret})
    else:
        sk = bytes.fromhex(secret)
        if VC.xmr_address(sk) != r["value"]:
            raise EditError(I18N.tr("identidad.srv.clave_no_dir"))
        _sk, vk, _ps, _pv = VC.xmr_keys(sk)
        h = None
        act = active_daemon_url()
        if act:
            pr = probe_node(act)
            h = max(0, (pr.get("height") or 0) - 20) if pr.get("ok") else None
        if not h:  # sin nodo al que preguntar: por la fecha (nunca 0, que haría revisar la cadena entera)
            h = xmr_height_estimate()
        info["restore_height"] = h
        _write_secret(d / "keys.json", {"address": r["value"], "spend_key": sk.hex(), "view_key": vk.hex(), "restore_height": info["restore_height"]})
        try:
            xmr_wallet_files(d, sk.hex(), info["restore_height"])
            info["files"] = True
            info["height_ok"] = True
        except EditError as e:
            info["files"] = False
            info["files_error"] = str(e)
    (d / "info.json").write_text(json.dumps(info))
    sec_file.unlink(missing_ok=True)
    return wid


_autosave_lock = threading.Lock()


def autosave_found():
    """Las direcciones BTC/XMR minadas se guardan solas en la colección de carteras."""
    with _autosave_lock:  # varias peticiones a la vez no deben guardar dos veces lo mismo
        res = vanity_results()
        changed = False
        for r in res:
            if r["kind"] in ("btc", "xmr") and not r.get("wallet") and (VANITY_DIR / "keys" / f"{r['id']}.secret").exists():
                dup = next((d.name for d in (WALLETS_DIR / r["kind"]).glob("*")
                            if (d / "info.json").exists() and json.loads((d / "info.json").read_text()).get("address") == r["value"]), None)
                try:
                    r["wallet"] = dup or save_mined_wallet(r)
                    if dup:
                        (VANITY_DIR / "keys" / f"{r['id']}.secret").unlink(missing_ok=True)
                except Exception as e:  # noqa: BLE001
                    r["wallet_error"] = str(e)[:200]
                changed = True
        if changed:
            (VANITY_DIR / "results.json").write_text(json.dumps(res))


def list_wallets():
    out = {"btc": [], "xmr": []}
    st = wallets_state()
    ext = None
    if PASSWORD_FILE.exists():
        ext = (rpc_call("get_external_bitcoin_redeem_address", PASSWORD_FILE.read_text().strip()).get("result") or {}).get("address")
    for kind in ("btc", "xmr"):
        for d in sorted((WALLETS_DIR / kind).glob("*"), reverse=True):
            try:
                info = json.loads((d / "info.json").read_text())
            except (OSError, ValueError):
                continue
            if kind == "btc":
                info["active"] = bool(ext) and ext == info["address"]
            else:
                info["active"] = st.get("xmr_active") == info["id"]
                if info.get("original") and info.get("label") == XMR_ORIGINAL_LABEL:
                    info["label"] = I18N.tr("identidad.srv.wallet_original")
                info["files"] = info["active"] or (d / "asb-wallet.keys").exists()
                if not info["files"] and (d / "keys.json").exists() and Path(monero_cli()).exists() \
                        and (_xmr_fill["busy"] == info["id"] or info["id"] not in _xmr_fill["failed"]):
                    info["files_pending"] = True  # se están creando en segundo plano (fill_xmr_files)
            out[kind].append(info)
    out["btc_external"] = ext
    out["xmr_active"] = st.get("xmr_active")
    out["monero_cli"] = Path(monero_cli()).exists()
    out["monero_cli_setup"] = monero_cli_setup()
    out["dir"] = str(WALLETS_DIR)
    return out


XMR_ORIGINAL_LABEL = "Wallet original del atomic_xmr"   # se guarda así en info.json; en la web, traducida


def use_btc_wallet(wid):
    info = json.loads((_wdir("btc", wid) / "info.json").read_text())
    return set_redeem_address(info["address"])


def _stop_asb_and_wait():
    """Para el proceso del ASB y espera a que termine. systemd/launchd lo relanza a los 10 s."""
    pid = SVC.pid(SERVICE)
    if not pid:
        return
    os.kill(pid, 15)
    for _ in range(80):
        time.sleep(0.1)
        try:
            os.kill(pid, 0)
        except OSError:
            return
    raise EditError(I18N.tr("identidad.srv.no_detuvo"))


def use_xmr_wallet(wid, stopped=False, orig_addr=None):
    """Pone la cartera elegida como wallet Monero del ASB; la actual vuelve a la colección.
    stopped=True: lo llama apply_group con el ASB ya parado (orig_addr se leyó antes de pararlo)."""
    target = _wdir("xmr", wid)
    tinfo = json.loads((target / "info.json").read_text())
    ensure_xmr_files(wid)
    if not stopped and active_swaps():
        raise EditError(I18N.tr("identidad.srv.swaps_wallet"))
    st = wallets_state()
    live = asb_data_dir() / "monero" / "wallets"
    cur_id = st.get("xmr_active")
    if not cur_id:  # primera vez: la wallet actual del ASB se guarda como «original»
        addr = orig_addr
        if not stopped and PASSWORD_FILE.exists():
            addr = (rpc_call("monero_address", PASSWORD_FILE.read_text().strip()).get("result") or {}).get("address")
        cur_id = f"{time.strftime('%Y%m%d-%H%M%S')}-original"
        cd = _wdir("xmr", cur_id)
        cd.mkdir(mode=0o700, parents=True)
        (cd / "info.json").write_text(json.dumps({"id": cur_id, "kind": "xmr", "address": addr, "label": XMR_ORIGINAL_LABEL,
                                                  "created": int(time.time()), "mined": False, "original": True}))
    cur_dir = _wdir("xmr", cur_id)
    if not stopped:
        _stop_asb_and_wait()
    # Con el ASB parado: la wallet activa vuelve a su carpeta y la elegida pasa a ser asb-wallet.
    for f in ("asb-wallet", "asb-wallet.keys", "asb-wallet.address.txt"):
        if (live / f).exists():
            os.replace(live / f, cur_dir / f)
    for f in ("asb-wallet", "asb-wallet.keys"):
        if (target / f).exists():
            os.replace(target / f, live / f)
    st["xmr_active"] = wid
    st["xmr_changed_at"] = int(time.time())
    save_wallets_state(st)
    # El panel tiene que olvidar la cartera anterior: su dirección (en caché 5 min) y los saldos de su copia.
    _asbaddr.update(v=None, t=0)
    XP.forget("asb")
    with open(HERE / "backups" / "cambios.log", "a") as fh:
        fh.write(json.dumps({"fecha": time.strftime("%Y%m%d-%H%M%S"), "wallet_xmr": wid, "anterior": cur_id, "direccion": tinfo.get("address")}) + "\n")
    STATUS.invalidate()
    return {"ok": True, "message": I18N.tr("identidad.srv.wallet_cambiada", addr=(tinfo.get("address") or "")[:12], dir=cur_dir)}


def reveal_wallet(kind, wid):
    d = _wdir(kind, wid)
    info = json.loads((d / "info.json").read_text())
    f = d / ("key.json" if kind == "btc" else "keys.json")
    if not f.exists():
        return {"info": info, "keys": None,
                "note": I18N.tr("identidad.srv.reveal_no", config=CONFIG_FILE)}
    return {"info": info, "keys": json.loads(f.read_text())}


def trash_wallet(kind, wid):
    d = _wdir(kind, wid)
    info = json.loads((d / "info.json").read_text())
    lw = list_wallets()
    if any(w["id"] == wid and w.get("active") for w in lw[kind]):
        raise EditError(I18N.tr("identidad.srv.en_uso"))
    trash = WALLETS_DIR / ".papelera"
    trash.mkdir(mode=0o700, exist_ok=True)
    shutil.move(str(d), str(trash / f"{kind}-{wid}"))
    return {"ok": True, "message": I18N.tr("identidad.srv.movida", dest=f"{trash}/{kind}-{wid}")}


# --------------------------------------------------- Wallets → Exportar ---
# Monero en los archivos de monero-wallet-cli/GUI y todas las claves BTC en un wallet.dat de Bitcoin Core
# (exportar.py, wallet_export.py). Siempre con la sesión del panel y la contraseña del panel confirmada.
import exportar as XE  # noqa: E402

EXPORT = XE.Exporter(
    wallets_dir=WALLETS_DIR, xmr_pool=XP, xmr_sources=lambda: xmr_sources(), wallets_state=lambda: wallets_state(),
    asb_data_dir=lambda: asb_data_dir(), compra_dir=HERE / "compra-xmr", btc_network=lambda: btc_network(),
    xmr_wallet_files=lambda d, spend, h: xmr_wallet_files(d, spend, h),
    external_address=lambda: _extaddr["v"] or DATOS.meta("btc_external"),
    wallet_height=lambda keys: XE.keys_refresh_height(monero_cli(), keys),
    asb_height=lambda: _asb_restore_height(), height_estimate=lambda ts: xmr_height_estimate(ts))
_export_lock = threading.Lock()


def _asb_restore_height():
    """Altura de inicio de la wallet Monero del atomic_xmr según él mismo (RPC monero_seed). Esa respuesta trae
    también la semilla: aquí solo se queda la altura y la respuesta no se guarda ni se registra."""
    if not PASSWORD_FILE.exists():
        return None
    r = rpc_call("monero_seed", PASSWORD_FILE.read_text().strip()).get("result")
    h = r.get("restore_height") if isinstance(r, dict) else None
    del r
    return int(h) if isinstance(h, int) else None
EXPORT_PASS_MIN = 8


def export_list():
    # en el idioma del panel: el nombre y la nota de la altura (el README del zip va en español)
    xmr = [{k: i.get(k) for k in ("id", "label", "address", "active", "restore_height", "source", "height_source", "height_note",
                                  "wallet_height", "height_zero")} | {"label": wallet_label_web(i.get("label")),
                                                                      "height_note": i.get("height_note_tr") or i.get("height_note")}
           for i in EXPORT.xmr_items()]
    return {"xmr": xmr, "btc": EXPORT.btc_items(), "btc_network": btc_network(), "wallet_name": XE.WALLET_NAME,
            "pass_min": EXPORT_PASS_MIN}


def export_build(data):
    """Prepara la descarga en una carpeta 0700 propia. Devuelve (carpeta, zip, nombre, nota para cambios.log)."""
    import tempfile
    kind = data.get("kind")
    if kind not in ("xmr", "btc"):
        raise EditError(I18N.tr("wallets.srv.exp.no_valida"))
    passphrase = None
    if kind == "xmr":
        wid = str(data.get("id") or "")
        if wid != "all" and not re.match(r"^[\w-]{1,80}$", wid):
            raise EditError(I18N.tr("wallets.srv.cartera_no_valida"))
    else:
        passphrase = data.get("passphrase") or ""
        if not isinstance(passphrase, str):
            raise EditError(I18N.tr("wallets.srv.exp.pw_no_valida"))
        if passphrase and len(passphrase) < EXPORT_PASS_MIN:
            raise EditError(I18N.tr("wallets.srv.exp.pw_corta", n=EXPORT_PASS_MIN))
        if not passphrase and data.get("unencrypted") is not True:
            raise EditError(I18N.tr("wallets.srv.exp.pw_falta"))
    if not _export_lock.acquire(blocking=False):
        raise EditError(I18N.tr("wallets.srv.exp.ocupado"))
    try:
        base = HERE / "backups" / ".tmp"
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        for old in base.glob("export-*"):   # restos de una exportación cortada (p. ej. reinicio del panel)
            if time.time() - old.stat().st_mtime > 3600:
                shutil.rmtree(old, ignore_errors=True)
        work = Path(tempfile.mkdtemp(prefix="export-", dir=base))
        os.chmod(work, 0o700)
        try:
            if kind == "xmr":
                f, name, summary = EXPORT.build_xmr(wid, work)
                note = {"exportar_wallets": "xmr", "carteras": [s["id"] for s in summary],
                        "archivos": {s["id"]: s["como"] for s in summary}}
            else:
                f, name, summary = EXPORT.build_btc(passphrase, work)
                note = {"exportar_wallets": "btc", "carteras": summary["carteras"], "descriptores": summary["descriptores"],
                        "cifrado": summary["cifrado"]}
        except (XE.ExportError, XE.WE.ExportError) as e:
            shutil.rmtree(work, ignore_errors=True)
            raise EditError(str(e)) from None
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        return work, f, name, dict(note, archivo=name)
    finally:
        _export_lock.release()


# ------------------------------------------------------------ minado en grupo ---
# Una palabra minada en los cuatro tipos (uno tras otro, del más rápido al más lento) y aplicada de una vez.
GROUPS_FILE = VANITY_DIR / "groups.json"
GROUP_KINDS = ("onion", "btc", "xmr", "peer")
_group_lock = threading.RLock()
# Sustituciones para que la palabra quepa en cada alfabeto (bech32 no tiene o/i/b/1; base32 no tiene 0/1/8/9).
SUBST = {"btc": {"o": "0", "i": "l", "b": "8", "1": "l"}, "onion": {"0": "o", "1": "l", "8": "b", "9": "g"}}


def groups_load():
    try:
        return json.loads(GROUPS_FILE.read_text())
    except (OSError, ValueError):
        return []


def groups_save(gs):
    VANITY_DIR.mkdir(mode=0o700, exist_ok=True)
    tmp = GROUPS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(gs))
    os.replace(tmp, GROUPS_FILE)


def _secs(kind, text, pos, icase):
    return estimate(kind, text, pos, icase) / max(1, vanity_rate(kind, pos))


def group_plan(word):
    """Propone para cada tipo la forma de la palabra que cabe y lo que tardaría."""
    word = (word or "").strip()
    if not word or len(word) > 12:
        raise EditError(I18N.tr("identidad.srv.palabra"))
    out = {}
    for kind in GROUP_KINDS:
        t = word
        if kind in SUBST:
            t = "".join(SUBST[kind].get(c, c) for c in word.lower())
        if kind == "peer":
            cands = [(t, "start", False), (t, "start", True), (t, "middle", False), (t, "middle", True), (t, "end", True)]
        elif kind == "xmr":
            cands = [(t, "start", False), (t, "start", True), (t, "middle", False), (t, "middle", True)]
        else:
            cands = [(t, "start", False), (t, "middle", False)]
        ok, first_err = [], None
        for text, pos, icase in cands:
            try:
                check_pattern(kind, text, pos, icase)
                ok.append({"text": text, "pos": pos, "icase": icase, "seconds": _secs(kind, text, pos, icase)})
            except EditError as e:
                first_err = first_err or str(e)
        # La primera que valga y no pase de una hora; si todas pasan, la más rápida.
        best = next((c for c in ok if c["seconds"] <= 3600), min(ok, key=lambda c: c["seconds"]) if ok else None)
        out[kind] = dict(best, ok=True, changed=best["text"] != word) if best else {"ok": False, "error": first_err, "text": t}
    return out


def start_group(word, items):
    with _group_lock:
        if any(g["status"] == "running" for g in groups_load()):
            raise EditError(I18N.tr("identidad.srv.ya_grupo"))
        j = job_state()
        if j and j.get("status") == "running":
            raise EditError(I18N.tr("identidad.srv.ya_minando"))
        clean = []
        for it in items or []:
            kind, text, pos, icase = str(it.get("kind")), str(it.get("text") or "").strip(), str(it.get("pos")), bool(it.get("icase"))
            if kind not in GROUP_KINDS or any(c["kind"] == kind for c in clean):
                raise EditError(I18N.tr("identidad.srv.tipo_repetido"))
            if kind == "onion":
                text = text.lower()
            check_pattern(kind, text, pos, icase)
            clean.append({"kind": kind, "text": text, "pos": pos, "icase": icase, "status": "pending",
                          "seconds": _secs(kind, text, pos, icase)})
        if not clean:
            raise EditError(I18N.tr("identidad.srv.elige_tipo"))
        clean.sort(key=lambda c: c["seconds"])
        g = {"id": time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2), "word": str(word or "").strip()[:12],
             "created": int(time.time()), "status": "running", "items": clean, "applied": None}
        gs = groups_load()
        gs.insert(0, g)
        groups_save(gs)
        group_tick()
        return {"ok": True, "id": g["id"]}


def group_tick():
    """Avanza el grupo en marcha: cuando termina un minado, guarda el resultado y lanza el siguiente."""
    with _group_lock:
        gs = groups_load()
        g = next((x for x in gs if x["status"] == "running"), None)
        if not g:
            return
        j = job_state()
        cur = next((i for i in g["items"] if i["status"] == "running"), None)
        if cur:
            same = j and j.get("kind") == cur["kind"] and j.get("text") == cur["text"] and j.get("pos") == cur["pos"]
            if same and j.get("id") != cur.get("job_id") and j.get("status") == "running":
                cur["job_id"] = j["id"]  # el panel se reinició y resume_job lo relanzó con otro id
            if not j or j.get("id") != cur.get("job_id"):
                groups_save(gs)
                return
            if j["status"] == "found":
                autosave_found()
                r = next((x for x in vanity_results() if x["id"] == j["id"]), {})
                cur.update(status="found", result_id=j["id"], value=r.get("value") or j.get("value"), wallet=r.get("wallet"))
                cur = None
            elif j["status"] == "cancelled":
                cur["status"] = "cancelled"
                g["status"] = "cancelled"
                groups_save(gs)
                return
            elif j["status"] == "stopped":  # el proceso murió: se relanza (la búsqueda no tiene memoria)
                try:
                    cur["job_id"] = start_job(cur["kind"], cur["text"], cur["pos"], cur["icase"])["id"]
                except EditError:
                    pass
                groups_save(gs)
                return
            else:
                return
        for nxt in [i for i in g["items"] if i["status"] == "pending"]:
            try:
                nxt["job_id"] = start_job(nxt["kind"], nxt["text"], nxt["pos"], nxt["icase"])["id"]
                nxt["status"] = "running"
                break
            except EditError as e:
                nxt.update(status="failed", error=str(e))
        if not any(i["status"] in ("pending", "running") for i in g["items"]):
            g["status"] = "done" if all(i["status"] == "found" for i in g["items"]) else "partial"
            g["finished"] = int(time.time())
        groups_save(gs)


def group_loop():
    while True:
        try:
            group_tick()
        except Exception as e:  # noqa: BLE001
            print("grupo: error:", e, flush=True)
        time.sleep(3)


def cancel_group(gid):
    with _group_lock:
        gs = groups_load()
        g = next((x for x in gs if x["id"] == gid), None)
        if not g or g["status"] != "running":
            return {"ok": True}
        g["status"] = "cancelled"
        for i in g["items"]:
            if i["status"] in ("pending", "running"):
                i["status"] = "cancelled"
        groups_save(gs)
    cancel_job()
    return {"ok": True}


def retry_group_item(gid, kind):
    """Vuelve a minar un tipo del grupo que no se encontró (falló o se canceló); si sale, queda en el grupo."""
    with _group_lock:
        gs = groups_load()
        g = next((x for x in gs if x["id"] == gid), None)
        if not g:
            raise EditError(I18N.tr("identidad.srv.grupo_no"))
        if g["status"] == "running":
            raise EditError(I18N.tr("identidad.srv.grupo_ya"))
        if any(x["status"] == "running" for x in gs):
            raise EditError(I18N.tr("identidad.srv.otro_grupo"))
        j = job_state()
        if j and j.get("status") == "running":
            raise EditError(I18N.tr("identidad.srv.ya_minando_espera"))
        it = next((i for i in g["items"] if i["kind"] == kind), None)
        if not it:
            raise EditError(I18N.tr("identidad.srv.tipo_no_grupo"))
        if it["status"] == "found":
            raise EditError(I18N.tr("identidad.srv.ya_encontrado"))
        check_pattern(it["kind"], it["text"], it["pos"], it["icase"])
        for k in ("error", "job_id"):
            it.pop(k, None)
        it["status"] = "pending"
        g["status"] = "running"
        g.pop("finished", None)
        groups_save(gs)
        group_tick()
    return {"ok": True}


def delete_group(gid):
    with _group_lock:
        gs = groups_load()
        g = next((x for x in gs if x["id"] == gid), None)
        if g and g["status"] == "running":
            raise EditError(I18N.tr("identidad.srv.cancela_antes"))
        groups_save([x for x in gs if x["id"] != gid])
    return {"ok": True, "message": I18N.tr("identidad.srv.grupo_borrado")}


def apply_group(gid):
    """Aplica de una vez todo lo encontrado del grupo: Peer ID, .onion, destino de cobro BTC y wallet XMR.
    Todo se comprueba antes de tocar nada, y el ASB se para una sola vez."""
    autosave_found()
    g = next((x for x in groups_load() if x["id"] == gid), None)
    if not g:
        raise EditError(I18N.tr("identidad.srv.grupo_no"))
    found = {i["kind"]: i for i in g["items"] if i["status"] == "found"}
    if not found:
        raise EditError(I18N.tr("identidad.srv.grupo_nada"))
    results = {r["id"]: r for r in vanity_results()}
    plan = {}
    for kind, it in found.items():
        r = results.get(it.get("result_id"))
        if kind in ("peer", "onion"):
            if not r or not (VANITY_DIR / "keys" / f"{r['id']}.secret").exists():
                raise EditError(I18N.tr("identidad.srv.falta_clave", kind=KIND_NAMES[kind]))
            plan[kind] = r["id"]
        else:
            wid = (r or {}).get("wallet") or it.get("wallet")
            if not wid or not (_wdir(kind, wid) / "info.json").exists():
                raise EditError(I18N.tr("identidad.srv.cartera_no_grupo", kind=KIND_NAMES[kind]))
            if kind == "xmr":
                ensure_xmr_files(wid)  # si se minó sin monero-wallet-cli, los crea ahora
            plan[kind] = wid
    # Comprobaciones (con el ASB en marcha): swaps, condiciones del Peer ID, claves correctas.
    if not PASSWORD_FILE.exists():
        raise EditError(I18N.tr("identidad.srv.pre.sin_pw"))
    if active_swaps():
        raise EditError(I18N.tr("identidad.srv.swaps_nada"))
    if "peer" in plan:
        blockers = peer_preconditions()
        if blockers:
            raise EditError(I18N.tr("identidad.srv.no_peer", lista=" · ".join(b.rstrip(".") for b in blockers)))
    for kind in ("peer", "onion"):
        if kind in plan:
            sec = bytes.fromhex((VANITY_DIR / "keys" / f"{plan[kind]}.secret").read_text().strip())
            val = results[plan[kind]]["value"]
            okk = (VC.peer_id_from_seed(sec) == val) if kind == "peer" else \
                (VC.onion_from_pub(VC.expanded_pub(sec)) == val if len(sec) == 64 else VC.onion_from_seed(sec) == val)
            if not okk:
                raise EditError(I18N.tr("identidad.srv.clave_danada", kind=KIND_NAMES[kind]))
    done, hecho = [], []   # done: para cambios.log (en español); hecho: para el mensaje, en el idioma del panel
    # 1) Destino de cobro BTC: por RPC, con el ASB en marcha.
    if "btc" in plan:
        use_btc_wallet(plan["btc"])
        done.append("destino de cobro BTC")
        hecho.append(I18N.tr("identidad.srv.hecho.btc"))
    # 2) Lo demás con el ASB parado una sola vez; systemd/launchd lo vuelve a arrancar a los 10 s.
    if any(k in plan for k in ("peer", "onion", "xmr")):
        cur = current_identity()
        orig_addr = None
        if "xmr" in plan and not wallets_state().get("xmr_active"):
            orig_addr = (rpc_call("monero_address", PASSWORD_FILE.read_text().strip()).get("result") or {}).get("address")
        _stop_asb_and_wait()
        try:
            if "peer" in plan:
                apply_identity(plan["peer"], stopped=True, cur=cur)
                done.append("Peer ID")
                hecho.append("Peer ID")
            if "onion" in plan:
                apply_identity(plan["onion"], stopped=True, cur=cur)
                done.append(".onion")
                hecho.append(".onion")
            if "xmr" in plan:
                use_xmr_wallet(plan["xmr"], stopped=True, orig_addr=orig_addr)
                done.append("wallet Monero")
                hecho.append(I18N.tr("identidad.srv.hecho.xmr"))
        except Exception as e:
            raise EditError(I18N.tr("identidad.srv.parcial", hecho=", ".join(hecho) or I18N.tr("identidad.srv.hecho.nada"),
                                    error=scrub(str(e)))) from e
    with _group_lock:
        gs = groups_load()
        for x in gs:
            if x["id"] == gid:
                x["applied"] = int(time.time())
        groups_save(gs)
    with open(HERE / "backups" / "cambios.log", "a") as fh:
        fh.write(json.dumps({"fecha": time.strftime("%Y%m%d-%H%M%S"), "grupo": g["word"], "aplicado": done}) + "\n")
    STATUS.invalidate()
    return {"ok": True, "message": I18N.tr("identidad.srv.grupo_aplicado", lista=", ".join(hecho))}



def _estimate_or_error(kind, text, pos, icase):
    try:
        check_pattern(kind, text, pos, icase)
    except EditError as e:
        return {"error": str(e), "rate": vanity_rate(kind, pos)}
    return {"tries": estimate(kind, text, pos, icase), "rate": vanity_rate(kind, pos)}


def _plan_or_error(word):
    try:
        return {"plan": group_plan(word)}
    except EditError as e:
        return {"error": str(e)}

KIND_NAMES = {"peer": "Peer ID", "onion": ".onion", "btc": "Bitcoin", "xmr": "Monero"}

# ---------------------------------------------------------------- updates ---
UPDATES_CACHE = HERE / "atomic-market-releases.json"
RELEASES_PAGE = "https://github.com/tit-for-that/asb_controlpanel/releases"
RELEASES_URL = "https://api.github.com/repos/tit-for-that/asb_controlpanel/releases/latest"
RELEASE_VERSION = Path("/opt/atomic-market/deploy/VERSION")
UPDATE_STATE = Path("/var/lib/atomic-market-updater")
_release_lock = threading.Lock()
_update_lock = threading.Lock()


def ver_tuple(tag):
    match = re.fullmatch(r"v([0-9]+)\.([0-9]+)\.([0-9]+)", str(tag))
    return tuple(map(int, match.groups())) if match else None


def root_release(wait=20, sleep=None, origin=""):
    """Si el panel no llega a GitHub (o al servidor local) (con el kill switch de Nym solo sale por el túnel), se lo pregunta al
    actualizador, que corre como root y sí sale. Devuelve la publicación o None."""
    sleep = sleep or time.sleep
    request, answer = UPDATE_STATE / "request", UPDATE_STATE / "release.json"
    if not os.access(request, os.W_OK) or NYM.update_busy(time.time(), UPDATE_STATE):
        return None
    asked = time.time()
    try:
        request.write_text(OU.request_text("check", origin))
    except OSError:
        return None
    end = asked + wait
    while time.time() < end:
        try:
            data = json.loads(answer.read_text())
            if data.get("origin", "") == origin and data.get("t", 0) >= int(asked) and answer.stat().st_mtime >= asked - 1:
                return data.get("release") if isinstance(data.get("release"), dict) else None
        except (OSError, ValueError):
            pass
        sleep(0.5)
    return None


LOCAL_BIN = Path("/usr/local/bin")


def links_outdated():
    """¿Faltan o apuntan a otro sitio /usr/local/bin/atomic_xmr y asb? Pasa tras actualizar desde v1.0.23 o antes:
    el actualizador de esa versión no los rehace y el enlace asb se queda apuntando a bin/asb, que ya no existe."""
    if not PACKAGE_BIN.is_file():
        return False
    for name in ("atomic_xmr", "asb"):
        try:
            if os.readlink(LOCAL_BIN / name) != str(PACKAGE_BIN):
                return True
        except OSError:
            return True
    return False


def links_loop(waits=(30, 120, 600, 1800), sleep=None):
    """Al arrancar, si hace falta, pide al actualizador (root) que rehaga los enlaces. Unos pocos intentos: la
    solicitud la puede pisar otra (p. ej. la de Nym) antes de que la lea."""
    sleep = sleep or time.sleep
    request = UPDATE_STATE / "request"
    for w in waits:
        sleep(w)
        if not links_outdated():
            return True
        if Path("/.dockerenv").exists() or not os.access(request, os.W_OK) or NYM.update_busy(time.time(), UPDATE_STATE):
            continue
        try:
            request.write_text("links\n")
        except OSError:
            pass
    return not links_outdated()


def fetch_release(origin):
    """La última publicación del origen elegido. Si el panel no llega, se lo pregunta al actualizador (root)."""
    try:
        if origin:
            return OU.fetch(origin)
        req = urllib.request.Request(RELEASES_URL, headers={"User-Agent": "Atomic-Market"})
        with urllib.request.urlopen(req, timeout=15) as response:
            return json.load(response)
    except (OSError, OU.OriginError) as exc:
        if isinstance(exc, OU.OriginError) and exc.code != "no_responde":
            raise ValueError(I18N.tr("updates.local." + exc.code)) from None
        release = root_release(origin=origin)  # p. ej. bloqueo sin VPN de Nym: root sí sale
        if release is not None:
            return release
        if origin:
            raise ValueError(I18N.tr("updates.local.no_responde")) from None
        raise


def updates_server(data):
    """Updates → engranaje: probar o guardar de dónde salen las actualizaciones."""
    a, kind = data.get("action"), data.get("kind")
    try:
        origin = OU.parse(data.get("address")) if kind == "local" else ""
        if a == "test" and origin:
            release = OU.fetch(origin)
            return {"ok": True, "origin": origin, "tag": release["tag_name"], "size": release["assets"][0]["size"]}
    except OU.OriginError as exc:
        raise EditError(I18N.tr("updates.local." + exc.code)) from None
    if a != "save" or kind not in ("github", "local"):
        raise EditError(I18N.tr("panelcfg.srv.accion_desconocida"))
    if NYM.update_busy(time.time(), UPDATE_STATE) and (UPDATE_STATE / "request").exists():
        raise EditError(I18N.tr("updates.srv.en_marcha"))
    if PS.get()["updates_origin"] != origin:
        PS.set({"updates_origin": origin})
        _log_change({"servidor_updates": origin or "github"})
    return {"ok": True, "origin": origin}


def updates_data(force=False):
    origin = PS.get()["updates_origin"]
    with _release_lock:
        try:
            cache = json.loads(UPDATES_CACHE.read_text())
        except (OSError, ValueError):
            cache = {}
        if cache.get("origin", "") != origin:
            cache = {}   # lo que se sabía era del otro servidor
        ttl = 60 if cache.get("error") else 3600
        if force or time.time() - cache.get("checked", 0) > ttl:
            try:
                release = fetch_release(origin)
                tag = release["tag_name"]
                if not ver_tuple(tag) or release["prerelease"] or release["draft"]:
                    raise ValueError(I18N.tr("updates.srv.no_estable"))
                ready = any(a["name"] == "atomic-market-amd64.tar.gz" and
                            re.fullmatch(r"sha256:[a-f0-9]{64}", a.get("digest") or "")
                            for a in release.get("assets", []))
                cache = {"latest": {"tag": tag, "ready": ready, "notes": (release.get("body") or "")[:20000]}}
            except (OSError, ValueError, KeyError) as exc:
                cache["error"] = str(exc)[:200]
            cache.update(checked=int(time.time()), origin=origin)
            tmp = UPDATES_CACHE.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache))
            tmp.replace(UPDATES_CACHE)
    try:
        installed = RELEASE_VERSION.read_text().strip()
    except OSError:
        installed = None
    latest = cache.get("latest") or {}
    current = ver_tuple(installed)
    newer = bool(current and ver_tuple(latest.get("tag")) and ver_tuple(latest["tag"]) > current)
    request = UPDATE_STATE / "request"
    job = {}
    try:
        status_file = UPDATE_STATE / "status.json"
        job = json.loads(status_file.read_text())
        if job.get("phase") in ("downloading", "applying") and time.time() - status_file.stat().st_mtime > 960:
            job = {**{k: job[k] for k in ("step", "percent") if k in job},  # el paso en el que se quedó
                   "phase": "error", "message": I18N.tr("updates.msg.err_interrumpida")}
    except (OSError, ValueError):
        pass
    if not isinstance(job, dict):
        job = {}
    # status.json guarda la última ejecución para siempre: no mostrar un resultado que ya no viene al caso
    if job.get("phase") == "done":
        if newer or not current or ver_tuple(job.get("tag")) != current:
            job = {}
        else:
            job = {**job, "message": I18N.tr("updates.msg.instalada", tag=job["tag"])}
    elif job.get("phase") == "error" and job.get("tag") and latest.get("tag") and job["tag"] != latest["tag"]:
        job = {}   # un error de una versión anterior a la que se ofrece ahora
    if request.exists():
        last = request.stat().st_mtime
        status_file = UPDATE_STATE / "status.json"
        try:
            asked_tag = (request.read_text()[:64].split() or [""])[0]
            asked = ver_tuple(asked_tag)  # «nym» es otra cosa: preparar el ayudante de Nym
        except OSError:
            asked = None
        if time.time() - last < 60 and (not status_file.exists() or last > status_file.stat().st_mtime) and asked:
            job = {"phase": "queued", "step": "queued", "percent": 0, "tag": asked_tag,
                   "message": I18N.tr("updates.msg.esperando")}
    native = os.access(request, os.W_OK)
    return {**cache, "origin": origin, "installed": installed, "update_available": newer, "native": native,
            "docker": Path("/.dockerenv").exists(), "job": job, "releases_page": RELEASES_PAGE,
            "can_update": bool(native and newer and latest.get("ready") and not cache.get("error")
                               and job.get("phase") not in ("queued", "downloading", "applying"))}


def request_update(tag):
    with _update_lock:
        state = updates_data(force=True)
        if not state["can_update"] or tag != state["latest"]["tag"]:
            raise EditError(I18N.tr("updates.srv.no_disponible"))
        restart_check_only()
        keep_sessions_for_update()
        (UPDATE_STATE / "request").write_text(OU.request_text(tag, state["origin"]))
    return {"message": I18N.tr("updates.srv.solicitada")}


# Las sesiones viven en memoria: al reiniciarse el panel durante una actualización se perderían y la página Updates
# no podría seguir la barra de progreso. Al pedir la actualización se guardan (solo el SHA-256 de cada cookie, 600)
# y el panel nuevo las recupera si arranca en los 20 minutos siguientes. Se borran al leerlas y al cerrar sesiones.
SESSIONS_RESUME = HERE / "sesiones-actualizacion.json"
SESSIONS_RESUME_SECS = 20 * 60
_resumed = {}


def _token_hash(tok):
    return hashlib.sha256(tok.encode()).hexdigest()


def keep_sessions_for_update():
    now = time.time()
    keep = {_token_hash(k): e for k, e in _sessions.items() if e > now}
    try:
        AJ.write_secret(SESSIONS_RESUME, json.dumps({"t": int(now), "s": keep}))
    except OSError:
        pass


def load_update_sessions(now=None):
    now = now or time.time()
    try:
        data = json.loads(SESSIONS_RESUME.read_text())
    except (OSError, ValueError):
        return 0
    finally:
        SESSIONS_RESUME.unlink(missing_ok=True)
    if not isinstance(data, dict) or not isinstance(data.get("s"), dict) or not 0 <= now - data.get("t", 0) < SESSIONS_RESUME_SECS:
        return 0
    _resumed.update({h: e for h, e in data["s"].items() if isinstance(e, (int, float)) and e > now})
    return len(_resumed)


def drop_sessions():
    """Cierra todas las sesiones (también las guardadas para después de una actualización)."""
    _sessions.clear()
    _resumed.clear()
    SESSIONS_RESUME.unlink(missing_ok=True)


# ---------------------------------------------------------------- avisos ---
import avisos as AV  # noqa: E402
import avisos_textos as AT  # noqa: E402

AT.configure(HERE)   # Configuración → Avisos SimpleX → Configuración: textos propios en avisos-textos.json

AVISOS_PORT = int(os.environ.get("SIMPLEX_PORT", "5225"))
AVISOS_SERVICE = os.environ.get("SIMPLEX_SERVICE", "simplex-bot")


def _rpc_num(method):
    if not PASSWORD_FILE.exists():
        return None
    r = rpc_call(method, PASSWORD_FILE.read_text().strip()).get("result")
    if isinstance(r, dict):
        r = r.get("balance")
    try:
        return int(r)
    except (TypeError, ValueError):
        return None


_extaddr = {"v": None}   # última dirección externa de cobro que dio el ASB


def btc_redeem_cached(r):
    """Para Estado y Wallets, sin bloquear. r: la respuesta de get_external_bitcoin_redeem_address que ya
    se pidió con las demás (no se hace otra llamada). Devuelve la dirección y su saldo en caché (si tiene
    más de 1 minuto se pide a Electrum en segundo plano), o None si el BTC se cobra en la wallet interna."""
    if isinstance(r, dict) and "error" not in r:   # con el ASB caído se sigue con la última dirección conocida
        res = r.get("result")
        _extaddr["v"] = res.get("address") if isinstance(res, dict) else None
    addr = _extaddr["v"]
    if not addr:
        return None
    b = btc_balances([addr]).get(addr) or {}
    return {"address": addr, "confirmed": b.get("confirmed"), "unconfirmed": b.get("unconfirmed"),
            "error": b.get("error"), "ok_at": b.get("ok_at")}


def btc_redeem_balance():
    """Para /saldo del bot: si el BTC de los swaps va a una dirección externa (p. ej. una minada), su saldo
    por Electrum. La wallet interna del ASB (bitcoin_balance) entonces se queda a 0 aunque cobres swaps."""
    if not PASSWORD_FILE.exists():
        return None
    r = rpc_call("get_external_bitcoin_redeem_address", PASSWORD_FILE.read_text().strip()).get("result") or {}
    addr = r.get("address") if isinstance(r, dict) else None
    if not addr:
        return None
    if time.time() - _btcbal.get(addr, {}).get("at", 0) > 60:
        _btc_balances_refresh([addr])  # el bot puede esperar unos segundos: mejor el dato de ahora
    b = _btcbal.get(addr) or {}
    return {"address": addr, "confirmed": b.get("confirmed"), "unconfirmed": b.get("unconfirmed"), "error": b.get("error")}


def wallet_rows(rpc, refresh=True):
    """Todas las carteras con su saldo: las de Wallets → Carteras (en uso o no), la dirección de cobro externa y el
    monedero de atomic_btc (Comprar XMR). Solo etiqueta, dirección, saldo, desglose y hora del dato: nunca claves ni
    seeds. refresh=True (el bot puede esperar): los saldos BTC de más de 1 minuto se piden ahora a Electrum; si no, se
    piden en segundo plano y sale el último conocido (Estado con el atomic_xmr apagado)."""
    ext = btc_redeem_cached(rpc.get("get_external_bitcoin_redeem_address"))
    if refresh:
        addrs = [m["address"] for m in mined_btc() if m.get("address")] + ([ext["address"]] if ext else [])
        stale = [a for a in addrs if time.time() - _btcbal.get(a, {}).get("at", 0) > 60]
        if stale:
            _btc_balances_refresh(stale)
    rows = all_wallets(rpc)
    if ext and not any(r.get("address") == ext["address"] for r in rows):
        b = _btcbal.get(ext["address"]) or {}
        conf, unc = b.get("confirmed"), b.get("unconfirmed")
        rows.append({"key": "btc:cobro", "kind": "btc", "label": "Dirección de cobro externa", "address": ext["address"],
                     "balance": conf + (unc or 0) if isinstance(conf, int) else None, "available": conf, "pending": unc,
                     "error": b.get("error"), "at": b.get("ok_at"), "tags": ["cobro"]})
    try:
        c = COMPRA.wallet_balance()
    except Exception:  # noqa: BLE001
        c = None
    if c and (isinstance(c.get("total"), int) or isinstance(c.get("spendable"), int)):
        tot = c["total"] if isinstance(c.get("total"), int) else c["spendable"]
        sp = c["spendable"] if isinstance(c.get("spendable"), int) else None
        rows.append({"key": "btc:atomic_btc", "kind": "btc", "label": "Monedero de atomic_btc (Comprar XMR)", "address": c.get("address"),
                     "balance": tot, "available": sp, "locked": tot - sp if sp is not None and tot > sp else None, "at": c.get("at"),
                     "tags": []})
    keep = ("key", "kind", "label", "address", "balance", "available", "pending", "locked", "error", "tags", "syncing", "at", "source")
    return [{k: r.get(k) for k in keep} for r in rows]


def saldo_wallets():
    """/saldo del bot: wallet_rows con los saldos de ahora."""
    rpc = {}
    if PASSWORD_FILE.exists():
        pw = PASSWORD_FILE.read_text().strip()
        rpc = {m: rpc_call(m, pw) for m in ("monero_address", "monero_balance", "bitcoin_balance", "get_external_bitcoin_redeem_address")}
    keep = ("key", "kind", "label", "address", "balance", "available", "pending", "locked", "error", "tags", "syncing")
    return [{k: r.get(k) for k in keep} for r in wallet_rows(rpc)]


AVISOS = AV.Avisos(HERE, {
    "service": service_status,
    "swaps": swaps_data,
    "balances": lambda: {"xmr": _rpc_num("monero_balance"), "btc": _rpc_num("bitcoin_balance")},
    "btc_redeem": btc_redeem_balance,
    "wallets": saldo_wallets,
    "node": lambda: _node_hist["primary"][-1] if _node_hist["primary"] else None,
    "quote": latest_log_quote,
    "quote_health": quote_health,
    "price_floor": price_floor_state,
    "job": job_state,
    "vanity": vanity_results,
    "disk_path": str(LOG_FILE.parent if LOG_FILE.parent.exists() else HERE),
    "gpu_expected": lambda: os.access(GPU_EXE, os.X_OK) or bool(GR.load()),
    "gpu_ok": lambda: bool(gpu_name()),
}, port=AVISOS_PORT, service=AVISOS_SERVICE)

# Configuración → Avisos del panel: los mismos avisos en el navegador (campana del menú, sonido, escritorio).
import avisos_panel as APN  # noqa: E402

PANEL_AVISOS = APN.PanelFeed(HERE, AV.EVENTS)
AVISOS.channels.append(PANEL_AVISOS)
# Idioma de los avisos (Avisos SimpleX → Configuración, avisos.json → «lang»): también para los que mandan otros módulos.
AT.set_lang_pref(lambda: AVISOS.settings().get("lang", "panel"))


def avisos_panel_data():
    st = PANEL_AVISOS.status()
    st["shared"] = {k: AVISOS.settings()[k] for k in ("xmr_min", "disk_pct", "detail")}
    return st


def avisos_panel_action(data):
    a = data.get("action")
    try:
        if a == "save":
            return {"ok": True, "settings": PANEL_AVISOS.save_settings(data.get("settings") or {})}
        if a == "read":
            ids = data.get("ids")
            return {"ok": True, "marked": PANEL_AVISOS.mark_read(ids if isinstance(ids, list) else None)}
        if a == "test":
            PANEL_AVISOS.push(AT.render("prueba"), test=True)
            return {"ok": True, "message": I18N.tr("avisos.srv.prueba_campana")}
        if a == "clear":
            PANEL_AVISOS.clear()
            return {"ok": True}
    except (TypeError, ValueError) as e:
        raise EditError(str(e))
    raise EditError(I18N.tr("comun.err.accion"))


# ------------------------------------------------------------- rendezvous ---
# Estado → Rendezvous: activar/desactivar cada nodo sin reiniciar el atomic_xmr (ver rendezvous.py).
import rendezvous as RV  # noqa: E402


def _rendezvous_points():
    import tomllib
    eff = effective_config()
    if eff:
        return flatten(eff).get("network.rendezvous_point") or []
    try:
        return (tomllib.loads(CONFIG_FILE.read_text()).get("network") or {}).get("rendezvous_point") or []
    except (OSError, ValueError):
        return []


# El Tor del panel (precios, rendezvous .onion y prueba propia): en el paquete, el programa tor de Supervisor
# (tor_panel.py). Si no está, las comprobaciones dicen por qué y qué hacer.
import tor_panel as TP  # noqa: E402


def panel_tor_state():
    """Estado del programa tor de Supervisor: «active», o «fatal», «backoff», «stopped»…"""
    i = SVC.info(TP.PROGRAM)
    return "active" if i.get("active") == "active" else (i.get("sub") or i.get("error") or "parado")


def panel_tor_problem(proxy):
    return TP.problem(proxy, panel_tor_state if TP.package() else None)


def panel_tor_loop():
    TP.loop(PR.tor_proxy, panel_tor_state, lambda: SVC.set_running(TP.PROGRAM, True),
            busy=lambda: NYM.update_busy(time.time(), UPDATE_STATE))


RENDEZVOUS = RV.Rendezvous(CONFIG_FILE, HERE / "rendezvous-comprobaciones.json", _rendezvous_points,
                           lambda text: AVISOS.notify("rendezvous", text), tor_problem=panel_tor_problem,
                           only_onion=lambda: PS.get()["rendezvous_only_onion"])

# Prueba propia del .onion: el panel llama por Tor a su .onion:<puerto P2P> (multistream-select + /noise).
import autoprueba as AP  # noqa: E402

_own_onion = {"t": 0, "v": None}


def own_onion_target():
    """(host.onion, puerto) que anuncia el atomic_xmr en marcha, o None. Se pregunta como mucho cada 5 min."""
    now = time.time()
    if not asb_online():
        return None
    if _own_onion["v"] and now - _own_onion["t"] < 300:
        return _own_onion["v"]
    v = None
    if PASSWORD_FILE.exists():
        ma = str(rpc_call("multiaddresses", PASSWORD_FILE.read_text().strip()).get("result"))
        m = re.search(r"/onion3/([a-z2-7]{56}):(\d{1,5})", ma)
        v = (m.group(1) + ".onion", int(m.group(2))) if m else None
    _own_onion.update(t=now, v=v)
    return v


SELFTEST = AP.SelfTest(HERE / "autoprueba-onion.json", own_onion_target,
                       lambda text: AVISOS.notify("onion_selftest", text), on_probe=selftest_mark,
                       tor_problem=panel_tor_problem)


def check_onion_points(points):
    try:
        RENDEZVOUS.check_only_onion(points)
    except RV.RendezvousError as e:
        raise EditError(str(e)) from None


def check_only_onion_config(text):
    """Un config.toml que deja sin ningún rendezvous .onion no se guarda con «Sólo rendezvous .onion» marcado. Sin la clave
    valen los de fábrica, que los tienen."""
    import tomllib
    points = (tomllib.loads(text).get("network") or {}).get("rendezvous_point")
    if points is not None and PS.get()["rendezvous_only_onion"]:
        check_onion_points(points)


def rendezvous_only_onion(on):
    """Casilla «Sólo rendezvous .onion»: el ajuste del panel y el archivo que lee el atomic_xmr."""
    if not isinstance(on, bool):
        raise EditError(I18N.tr("estado.srv.rv.accion"))
    with _edit_lock:   # que no se quite la última .onion de config.toml entre la comprobación y el ajuste
        before = PS.get()["rendezvous_only_onion"]
        if on:
            check_onion_points(_rendezvous_points())
        PS.set({"rendezvous_only_onion": on})
        try:
            RENDEZVOUS.sync_only_onion()
        except OSError as e:
            PS.set({"rendezvous_only_onion": before})
            raise EditError(I18N.tr("estado.srv.rv.no_escribir", file=RV.ONION_FILE, error=e)) from None
    if on != before:
        _log_change({"rendezvous_solo_onion": on})
    return RENDEZVOUS.state()


def rendezvous_action(data):
    a, peer = data.get("action"), str(data.get("peer_id") or "").strip()
    if a == "only_onion":
        return rendezvous_only_onion(data.get("on"))
    if a not in ("enable", "disable"):
        raise EditError(I18N.tr("estado.srv.rv.accion"))
    try:
        r = RENDEZVOUS.set_enabled(peer, a == "enable")
    except RV.RendezvousError as e:
        raise EditError(str(e)) from None
    _log_change({"rendezvous_" + ("activado" if a == "enable" else "desactivado"): peer})
    return r


# simplex-chat en el paquete LXC/Docker: lo instala el actualizador (root) en esta carpeta (deploy/update.py simplex) y
# el programa simplex-bot de Supervisor (deploy/simplex-start) arranca solo en cuanto está.
SIMPLEX_PACKAGE_DIR = Path("/opt/atomic-market-simplex")
_sxi = {"asked": 0.0}


def simplex_setup():
    """¿Está simplex-chat? Solo cuenta en el paquete (Supervisor); en una instalación normal lo deja
    scripts/instalar-simplex-bot.sh junto a su servicio. auto: el panel puede pedírselo al actualizador."""
    package = SVC.MANAGER == "supervisor"
    found = (SIMPLEX_PACKAGE_DIR / "simplex-chat").is_file() if package else True
    auto = package and not Path("/.dockerenv").exists() and os.access(UPDATE_STATE / "request", os.W_OK)
    job = {}
    try:
        report = UPDATE_STATE / "simplex.json"
        job = json.loads(report.read_text())
        if not isinstance(job, dict):
            job = {}
        elif job.get("phase") == "running" and time.time() - report.stat().st_mtime > 1200:
            job = dict(job, phase="error", message=I18N.tr("avisos.srv.interrumpida"))
    except (OSError, ValueError):
        pass
    if auto and not found and time.time() - _sxi["asked"] < 90 and job.get("t", 0) < int(_sxi["asked"]) \
            and job.get("phase") != "running":
        job = {"phase": "queued", "message": I18N.tr("avisos.srv.solicitada")}
    job = {k: job[k] for k in ("phase", "message", "version", "t") if k in job}
    if job.get("message") and I18N.current() != "es":   # lo escribe deploy/update.py en español: plantillas updates.det.*
        tr_msg = I18N.from_spanish("updates.det", job["message"])
        job["known"] = tr_msg != job["message"]
        job["message"] = tr_msg
    return {"package": package, "found": found, "auto": auto, "job": job}


def request_simplex():
    """Pide al actualizador (root) que instale simplex-chat (versión y SHA-256 fijados). Basta con la sesión."""
    s = simplex_setup()
    if s["found"]:
        return {"ok": True, "message": I18N.tr("avisos.srv.ya_instalado"), "setup": s}
    if not s["auto"]:
        raise EditError(I18N.tr("avisos.srv.no_puede"))
    if s["job"].get("phase") in ("queued", "running"):
        return {"ok": True, "message": I18N.tr("avisos.srv.en_marcha"), "setup": s}
    if NYM.update_busy(time.time(), UPDATE_STATE):
        raise EditError(I18N.tr("avisos.srv.actualizando"))
    try:
        (UPDATE_STATE / "request").write_text("simplex\n")
    except OSError as e:
        raise EditError(I18N.tr("avisos.srv.no_pedir", error=e)) from None
    _sxi["asked"] = time.time()
    return {"ok": True, "message": I18N.tr("avisos.srv.instalando"),
            "setup": simplex_setup()}


def simplex_start():
    """Configuración → Avisos SimpleX, «Iniciar el bot»: si falta simplex-chat en el paquete, lo pide (el programa arranca
    solo al terminar); si no, arranca el servicio con su gestor (Supervisor, systemd o launchd)."""
    s = simplex_setup()
    if not s["found"]:
        return request_simplex()
    if SVC.is_active(AVISOS_SERVICE) == "active":
        return {"ok": True, "message": I18N.tr("avisos.srv.ya_en_marcha")}
    try:
        if not SVC.managed(AVISOS_SERVICE):
            raise EditError(I18N.tr("avisos.srv.no_instalado"))
        SVC.set_running(AVISOS_SERVICE, True)
    except RuntimeError as e:
        raise EditError(I18N.tr("avisos.srv.no_arranca", error=e)) from None
    return {"ok": True, "message": I18N.tr("avisos.srv.arrancando")}


def simplex_loop(waits=(30, 120, 600, 1800, 3600), sleep=None):
    """Al arrancar el panel del paquete (p. ej. justo después de actualizar desde una versión cuyo actualizador aún
    no instalaba simplex-chat), si falta, se pide sin que nadie toque nada; si el programa simplex-bot está parado
    (FATAL tras fallar, o parado sin querer), se vuelve a arrancar. Tras un fallo reciente de la instalación no se
    insiste: queda el botón."""
    sleep = sleep or time.sleep
    for w in waits:
        sleep(w)
        s = simplex_setup()
        if not s["package"]:
            return False
        if s["found"]:
            if SVC.is_active(AVISOS_SERVICE) != "active":
                try:
                    SVC.set_running(AVISOS_SERVICE, True)
                except RuntimeError:
                    continue
            return True
        if not s["auto"]:
            return False
        job = s["job"]
        if job.get("phase") in ("queued", "running"):
            continue
        if job.get("phase") == "error" and time.time() - job.get("t", 0) < 6 * 3600:
            return False
        try:
            request_simplex()
        except EditError:
            pass
    return (SIMPLEX_PACKAGE_DIR / "simplex-chat").is_file()


def avisos_data():
    st = AVISOS.status()
    st["service_active"] = SVC.is_active(AVISOS_SERVICE)
    st["host"] = socket.gethostname()
    st["simplex"] = simplex_setup()
    st["texts_lang"] = AVISOS.lang()   # idioma efectivo de los avisos: el de los textos de fábrica del catálogo
    st["texts"] = AT.TEXTOS.catalog(st["texts_lang"])
    st["texts_max"] = AT.MAX_LEN
    if st["pending"]:
        st["pending"]["qr"] = qr_svg(st["pending"]["link"]).decode()
    return st


def avisos_action(data):
    a = data.get("action")
    if a == "start":
        return simplex_start()
    try:
        if a == "link":
            return AVISOS.link()
        if a == "unlink":
            return AVISOS.unlink()
        if a == "save":
            return {"ok": True, "settings": AVISOS.save_settings(data.get("settings") or {})}
        if a == "rename":
            r = AVISOS.rename(data.get("name"))
            _log_change({"bot_simplex_nombre": r["name"]})
            return r
        if a == "texts_save":   # Configuración → Avisos SimpleX → Configuración: {clave: texto, o null para el de fábrica}
            changes = data.get("changes") or {}
            lang = AVISOS.lang()
            AT.TEXTOS.save(changes, lang)
            _log_change({"avisos_textos": {k: ("de fábrica" if v is None else "propio") for k, v in changes.items()}})
            return {"ok": True, "texts": AT.TEXTOS.catalog(lang), "texts_lang": lang}
        if a == "texts_lang":   # Configuración: «Idioma de los avisos» (panel, es o en)
            s = AVISOS.save_settings({"lang": data.get("lang")})
            _log_change({"avisos_idioma": s["lang"]})
            lang = AVISOS.lang()
            return {"ok": True, "settings": s, "texts": AT.TEXTOS.catalog(lang), "texts_lang": lang}
        if a == "texts_reset":   # Configuración: «Restaurar textos por defecto» (borra todos los textos propios)
            n = AT.TEXTOS.reset()
            _log_change({"avisos_textos": "todos de fábrica", "propios_borrados": n})
            lang = AVISOS.lang()
            return {"ok": True, "removed": n, "texts": AT.TEXTOS.catalog(lang), "texts_lang": lang}
        if a == "texts_test":
            text = data.get("text")
            return AVISOS.test_text(str(data.get("key") or ""), None if text is None else str(text))
    except (RuntimeError, ValueError, AV.WSError) as e:
        raise EditError(str(e))
    raise EditError(I18N.tr("comun.err.accion"))

# ----------------------------------------------------------------- sesión ---
SESSION_SECS = 7 * 86400
_sessions = {}
_fails = {}
PANEL_PASSWORD_FILE = HERE / "panel-password"


def login_password():
    for p in (PANEL_PASSWORD_FILE, PASSWORD_FILE):
        if p.exists() and p.read_text().strip():
            return p.read_text().strip()
    return None


def login_ok(pw):
    import hmac
    real = login_password()
    return bool(real) and hmac.compare_digest(pw.encode(), real.encode())


# ------------------------------------------------- ajustes del panel ---
# Una sola contraseña: la de entrar al panel. La de asb-controller (rpc-password / rpc-auth) es interna:
# el panel la usa para hablar con el RPC del atomic_xmr y nunca la pide ni la enseña.
# Las acciones normales bastan con la sesión (más X-Panel contra CSRF); las críticas piden volver a escribir
# la contraseña del panel, que se comprueba igual que en el login (login_ok, con el mismo bloqueo por intentos).
NO_PW = "sin-contraseña"  # lo que mandan las páginas cuando no hay contraseña que confirmar
_rot = {"state": None, "msg": "", "at": None}
_rot_lock = threading.Lock()

# Acciones de /api/identity que cambian a dónde va el dinero, enseñan claves o borran una cartera, y los ajustes de
# la rotación del Peer ID (después el panel cambia el Peer ID solo, sin volver a preguntar).
IDENTITY_CRITICAL = ("use_wallet", "use_internal_btc", "reveal", "trash", "rotation_save")
# Las que paran el atomic_xmr para cambiar su identidad: de una en una, y nunca a la vez que la rotación.
IDENTITY_EXCLUSIVE = ("apply", "restore", "apply_group", "use_wallet", "fix_height")
# /api/compra: las que gastan BTC de la cartera de compra.
COMPRA_CRITICAL = ("compra", "retirar")
# /api/compra: las que no se pueden con el atomic_xmr apagado (compra_xmr.OFF_BLOCKED).
COMPRA_OFF_ACTIONS = ("compra", "reanudar", "buscar", "makers")


def _raw_changes_redeem(data):
    """config.toml a mano: ¿el texto que se guarda cambia la dirección de cobro?"""
    try:
        _old, _new, changed = _raw_candidate(data.get("text"), data.get("base_sha"))
    except EditError:
        return False  # el guardado fallará igual, con su propio mensaje
    return any("redeem_address" in k for k in changed)


# /api/nas (Configuración → Panel → Backups → Copia en NAS): cambiar o quitar sus ajustes, «Copia ahora» y restaurar
# una copia del NAS. Probar la conexión, ver la lista e instalar el cliente basta con la sesión.
NAS_CRITICAL = ("save", "forget", "run", "restore")


def needs_panel_password(path, data):
    """Acciones críticas, que piden volver a escribir la contraseña del panel:
    enviar o retirar fondos (BTC/XMR) y sus reglas, cambiar a dónde va el BTC cobrado, comprar XMR,
    ver o exportar claves (Wallets → Exportar, revelar, backups, copia en el NAS), borrar una cartera, restaurar un backup,
    relajar la seguridad del panel (activar retiradas, quitar el login) y la casilla «Sólo rendezvous .onion».
    Todo lo demás (config, reiniciar/detener/iniciar, rendezvous, nodo, updates, precios…) basta con la sesión."""
    a = data.get("action")
    if path in ("/api/wallets/export", "/api/backup", "/api/backup/restore", "/api/redeem-address", "/api/asb/xmr-rescan"):
        return True
    if path == "/api/nas":
        return a in NAS_CRITICAL
    if path == "/api/withdraw":
        return not str(a or "").startswith("preview")
    if path == "/api/identity":
        return a in IDENTITY_CRITICAL
    if path == "/api/compra":
        return a in COMPRA_CRITICAL
    if path == "/api/config":
        ch = data.get("changes")
        return isinstance(ch, dict) and any("redeem_address" in str(k) for k in ch)
    if path == "/api/rendezvous":
        return a == "only_onion"
    if path == "/api/config/raw":
        return a == "save" and _raw_changes_redeem(data)
    if path == "/api/updates/server":
        return a == "save" and data.get("kind") != "github"  # cambia de dónde se instala el panel; volver a GitHub, no
    if path == "/api/ajustes" and a == "cripto_apply":
        return True  # los nodos y el precio del atomic_xmr pasan a ser los que dice otro equipo
    if path == "/api/ajustes" and a == "panel_password":
        return True  # la contraseña actual («current») es la confirmación
    if path == "/api/ajustes" and a == "set":
        ch = data.get("changes") or {}
        return ch.get("withdraw_btc") is True or ch.get("withdraw_xmr") is True or ch.get("login") is False
    return False


def ajustes_data():
    st = PS.get()
    return {**st, "has_panel_password": PANEL_PASSWORD_FILE.exists() and bool(PANEL_PASSWORD_FILE.read_text().strip()),
            "has_rpc_password": PASSWORD_FILE.exists(), "auth_file": str(asb_auth_file() or ""),
            "rotation": dict(_rot), "sessions": sum(1 for e in _sessions.values() if e > time.time()),
            "backup": backup_info(), "tls": tls_data(), "web": web_admin_data(), "explorers": EXPLORERS.get(),
            "cripto": cripto_data(), "pending_restart": config_pending_restart(), "swaps": _datos.get("unfinished"), "logos": LOGOS.choices()}


# ---- cripto-nodo (criptonodo.py): Configuración → Nodo-cripto
def cripto_saved():
    try:
        d = json.loads(CRIPTO_FILE.read_text())
        CN.check(d["datos"])
        return d if isinstance(d.get("url"), str) and isinstance(d.get("leido"), int) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cripto_proposal(v):
    """Cambios de config.toml para usar los nodos del cripto-nodo: [{"key", "old", "new", "ok"}], sin credenciales."""
    flat, out = flatten(effective_config() or {}), []
    if v["electrum"]:
        old = [str(u) for u in flat.get("bitcoin.electrum_rpc_urls") or []]
        # El propio, el primero; los que ya hubiera quedan detrás, de reserva.
        new = [v["electrum"]] + [u for u in old if u.rstrip("/").lower() != v["electrum"].lower()]
        if new != old:
            out.append({"key": "bitcoin.electrum_rpc_urls", "old": old, "new": new, "ok": CN.usable(v, "btc")})
    if v["monero"]:
        old = active_daemon_url()
        if (split_url(old)[0] or "").rstrip("/").lower() != v["monero"].lower():   # el mismo con usuario y contraseña: se queda
            out.append({"key": "monero.daemon_url", "old": scrub(old) if old else None, "new": v["monero"], "ok": CN.usable(v, "xmr")})
    return out


CRIPTO_EVERY = 1800          # cada cuánto se vuelve a leer nodos.json una vez aplicado
_cripto_price = {}           # {"url", "price"}: los precios de la última lectura, para enseñarlos antes de aplicar
_cripto_lock = threading.Lock()


def cripto_applied(d=None):
    """Lo escrito del nodo-cripto que se está usando, o None. Lo guardado por el asistente de alta y hasta la v1.0.85 no
    lleva «precios»: ya se había aplicado."""
    d = d or cripto_saved()
    v = d.get("precios", d["url"]) if d else None
    return v if isinstance(v, str) and v else None


def cripto_prices_url():
    """De dónde saca precios.py los del nodo-cripto, o None."""
    v = cripto_applied()
    try:
        return CN.prices_url(v) if v else None
    except CN.CriptoError:
        return None


def cripto_scheme(ex):
    """Con qué esquema (https/http) usa el panel los exploradores del nodo-cripto, o None si usa otros."""
    now = {c: {k: v for k, v in e.items() if k != "custom"} for c, e in EXPLORERS.get().items()}
    return next((s for s in ("https", "http") if ex.get(s) and all(now.get(c) == e for c, e in ex[s].items())), None)


def cripto_price(d):
    """Precio del nodo-cripto para la página: el que ya usa el panel o, sin aplicar, el de la última lectura."""
    if cripto_applied(d) == d["url"]:
        st = PRECIOS.node_state()
        if st:
            return st
    return _cripto_price.get("price") if _cripto_price.get("url") == d["url"] else None


def cripto_read_price(url):
    try:
        out = PR.node_preview(PR.get_node_prices(CN.prices_url(url)), int(time.time()))
    except (PR.FetchError, CN.CriptoError) as e:
        out = {"ok": False, "error": str(e)}
    _cripto_price.update(url=url, price=out)


def cripto_data():
    """Lo último leído del cripto-nodo y lo que se puede aplicar, o None. id: identifica la propuesta que se enseña."""
    d = cripto_saved()
    if not d:
        return None
    v = CN.view(d["datos"], {"btc": btc_network(), "xmr": xmr_network()})
    prop = cripto_proposal(v)
    return {**v, "url": d["url"], "t": d["leido"], "config": prop, "applied": cripto_applied(d) == d["url"],
            "using": cripto_scheme(v["explorers"]), "price": cripto_price(d),
            "id": _sha(json.dumps([d["url"], v["explorers"], prop], sort_keys=True))}


def cripto_save(url, doc, applied):
    AJ.write_secret(CRIPTO_FILE, json.dumps({**CN.record(url, doc), "precios": applied}, ensure_ascii=False))


def cripto_apply(data):
    """«Aplicar»: con lo que se ha visto (id), los nodos marcados a config.toml, los exploradores al panel y los precios."""
    cur = cripto_data()
    if not cur or data.get("id") != cur["id"]:   # se aplica justo lo que se ha visto
        raise EditError(I18N.tr("panelcfg.cn.err.cambiado"))
    scheme, keys = data.get("scheme"), data.get("keys")
    ex = cur["explorers"].get(scheme) if isinstance(scheme, str) else None
    if cur["explorers"] and not ex:
        raise EditError(I18N.tr("panelcfg.cn.err.sin_exploradores"))
    ch = {c["key"]: c["new"] for c in cur["config"] if c["ok"] and isinstance(keys, list) and c["key"] in keys}
    r = save_config(ch) if ch else {}   # lo primero: si config.toml no vale, no se cambia nada
    if ex:
        try:
            got = EXPLORERS.set(ex)
        except ValueError as e:
            raise EditError(str(e)) from None
        _log_change({"exploradores": got})
    d = cripto_saved()
    before = cripto_applied(d)
    cripto_save(d["url"], d["datos"], d["url"])
    if before != d["url"]:
        _log_change({"precio_nodo_cripto": {"antes": before, "ahora": d["url"]}})
    PRECIOS.wake.set()
    return {"ok": True, "config_backup": r.get("backup"), "applied": list(ch), **ajustes_data()}


def cripto_action(a, data):
    with _cripto_lock:
        if a == "cripto_apply":
            return cripto_apply(data)
        if a != "cripto_read":
            raise EditError(I18N.tr("panelcfg.srv.accion_desconocida"))
        url = str(data.get("url") or "").strip()
        before = cripto_saved()
        try:
            doc = CN.fetch(url)
        except CN.CriptoError as e:
            raise EditError(I18N.tr("panelcfg.cn.err." + e.key, **e.params)) from None
        cripto_read_price(url)
        diff = CN.changes(before["datos"], doc) if before and before["url"] == url else None
        cripto_save(url, doc, cripto_applied(before) if before else "")
        return {"ok": True, "diff": diff, **ajustes_data()}


def cripto_refresh():
    """Relectura periódica del nodo-cripto que se está usando. Los exploradores se ponen al día solos (si se usaban los
    suyos); los nodos de config.toml no se tocan: si han cambiado, se avisa para aplicarlos a mano."""
    with _cripto_lock:
        d = cripto_saved()
        if not d or cripto_applied(d) != d["url"]:
            return
        doc = CN.fetch(d["url"])
        nets = {"btc": btc_network(), "xmr": xmr_network()}
        old, new = CN.view(d["datos"], nets), CN.view(doc, nets)
        scheme = cripto_scheme(old["explorers"])
        cripto_save(d["url"], doc, d["url"])
        ex = new["explorers"].get(scheme) if scheme else None
        if ex and ex != old["explorers"][scheme]:
            _log_change({"exploradores": EXPLORERS.set(ex)})
        notify = ((old["electrum"], old["monero"]) != (new["electrum"], new["monero"])
                  and any(c["ok"] for c in cripto_proposal(new)))
    if notify:
        AVISOS.emit("price_node", AT.render("cripto_cambio"))


def cripto_loop():
    while True:
        time.sleep(CRIPTO_EVERY)
        try:
            cripto_refresh()
        except Exception as e:  # noqa: BLE001  (apagado o sin red: ya avisa price_node_notice)
            print("nodo-cripto:", repr(e)[:200], flush=True)


NODE_SIMPLEX_AFTER = 600     # por SimpleX, si dura más de 10 min (o antes, si al precio le queda menos)


def price_node_notice(ok, st):
    """El nodo-cripto deja de dar precio o vuelve (precios.node_tick): a la campana al minuto; a SimpleX, si dura."""
    now = time.time()
    if ok:
        text = AT.render("precio_nodo_ok")
        if "panel" in st["sent"]:
            PANEL_AVISOS.deliver("price_node", text)
        if "simplex" in st["sent"]:
            AVISOS.send(text)
        return
    left = (st["expires"] or 0) - now
    for channel, after in (("panel", 60), ("simplex", 60 if left < NODE_SIMPLEX_AFTER else NODE_SIMPLEX_AFTER)):
        if channel in st["sent"] or now - st["since"] < after:
            continue
        why = (st["error"] or I18N.tr("precios.srv.err.nodo_viejo")).rstrip(".")
        hour = time.strftime("%H:%M", time.localtime(st["expires"])) if st["expires"] else "—"
        text = AT.render("precio_nodo_fin" if st["expired"] else "precio_nodo_mal", motivo=why, hora=hour,
                         minutos=int(((st["age"] or 0) if not st["hold"] else now - st["since"]) / 60), fuente=st["from"] or "—")
        st["sent"].append(channel)
        if channel == "panel":
            PANEL_AVISOS.deliver("price_node", text)
        elif AVISOS.settings()["events"].get("price_node", True):
            AVISOS.send(text)


def price_node_new(names):
    """El nodo-cripto trae exchanges o swaps que no estaban: entran desactivados, y se dice."""
    AVISOS.emit("price_node", AT.render("precio_nodo_nuevo", fuente=", ".join(names)))


def asb_cmdline(pid):
    try:
        return " ".join(shlex.quote(a) for a in Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0") if a)
    except OSError:
        r = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
        return r.stdout.strip()


def asb_auth_file():
    """El --rpc-auth-file con el que arranca el ASB (del proceso en marcha o, si no, de su servicio)."""
    pid = SVC.pid(SERVICE)
    f = AJ.auth_file_from_exec(asb_cmdline(pid)) if pid else None
    f = f or AJ.auth_file_from_exec(SVC.exec_line(SERVICE))
    return Path(f) if f else None


def change_panel_password(current, new, new2):
    if not login_ok(current):
        raise EditError(I18N.tr("panelcfg.srv.pw_actual_mal"))
    if new != new2:
        raise EditError(I18N.tr("panelcfg.srv.pw_no_coinciden"))
    if len(new) < 10:
        raise EditError(I18N.tr("panelcfg.srv.pw_corta"))
    if PASSWORD_FILE.exists() and hmac.compare_digest(new.encode(), PASSWORD_FILE.read_text().strip().encode()):
        raise EditError(I18N.tr("panelcfg.srv.pw_otra"))
    AJ.write_secret(PANEL_PASSWORD_FILE, new)
    drop_sessions()  # cierra todas las sesiones abiertas (también en otros navegadores)
    _log_change({"panel": "contraseña del panel cambiada"})
    _notify(AT.render("panel_password"))
    return {"ok": True, "message": I18N.tr("panelcfg.srv.pw_cambiada")}


def rotate_asb_password(force=False):
    """Genera otra contraseña interna del RPC (asb-controller): nuevo rpc-auth para el ASB, rpc-password para el
    panel y reinicio del ASB. Ya no se ofrece en la página (es interna y no se enseña); queda para uso interno.
    Si el ASB vuelve y acepta la nueva, listo; si la rechaza y acepta la anterior, se deshace solo."""
    with _rot_lock:
        if _rot["state"] == "esperando":
            raise EditError("Ya se está cambiando la contraseña: espera a que termine")
        auth = asb_auth_file()
        if not auth:
            raise EditError("El atomic_xmr no arranca con --rpc-auth-file, así que el panel no puede cambiar su contraseña. "
                            "Se cambia volviendo a ejecutar scripts/instalar-asb.sh.")
        if not auth.exists() or not os.access(auth, os.W_OK) or not os.access(auth.parent, os.W_OK):
            raise EditError(f"El panel no puede escribir {auth}")
        pid = SVC.pid(SERVICE)
        if not pid:
            raise EditError("El atomic_xmr no está en marcha: arráncalo antes para poder comprobar la contraseña nueva")
        sw = active_swaps()
        if sw and not force:
            raise EditError(f"Hay {len(sw)} swap(s) que podrían estar en curso y hay que reiniciar el atomic_xmr. Espera a que terminen.")
        old_pw = PASSWORD_FILE.read_text().strip()
        old_auth = auth.read_text()
        bk = HERE / "backups"
        bk.mkdir(mode=0o700, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        AJ.write_secret(bk / f"rpc-auth-{stamp}", old_auth.strip())
        AJ.write_secret(bk / f"rpc-password-{stamp}", old_pw)
        pw, verifier = AJ.new_rpc_password()
        AJ.write_secret(auth, verifier)
        AJ.write_secret(PASSWORD_FILE, pw)
        _rot.update(state="esperando", msg="reiniciando el atomic_xmr con la contraseña nueva…", at=int(time.time()))
        os.kill(pid, 15)
        STATUS.invalidate()
        _log_change({"panel": "contraseña interna del RPC regenerada", "copia": f"backups/rpc-*-{stamp}"})
    threading.Thread(target=_rot_verify, args=(pid, pw, old_pw, auth, old_auth), daemon=True).start()
    return {"ok": True, "message": "Contraseña interna del RPC regenerada. El atomic_xmr se está reiniciando para usarla."}


def _rot_verify(old_pid, pw, old_pw, auth, old_auth, secs=900):
    t0 = time.time()
    while time.time() - t0 < secs:
        time.sleep(5)
        npid = SVC.pid(SERVICE)
        if not npid or npid == old_pid:
            continue
        r = rpc_call("peer_id", pw)
        if "result" in r:
            _rot.update(state="ok", msg="El atomic_xmr ya usa la contraseña nueva", at=int(time.time()))
            _notify(AT.render("rpc_password"))
            return
        if "401" in r.get("error", "") and "result" in rpc_call("peer_id", old_pw):
            # el ASB sigue con la anterior: se deja todo como estaba
            AJ.write_secret(auth, old_auth.strip())
            AJ.write_secret(PASSWORD_FILE, old_pw)
            _rot.update(state="error", msg="El atomic_xmr no aceptó la contraseña nueva; se ha dejado la anterior", at=int(time.time()))
            return
    _rot.update(state="error", at=int(time.time()),
                msg="El atomic_xmr no ha respondido en 15 minutos. La contraseña nueva está guardada; si no funciona, la anterior está en panel/backups/.")


def gpu_remote_data():
    """Estado de la GPU remota para Configuración → Panel. Nunca devuelve la clave del enlace."""
    conf = GR.load()
    out = {"linked": bool(conf), "local": bool(os.access(GPU_EXE, os.X_OK) and os.path.exists("/dev/nvidia0")),
           "engine_env": os.environ.get("VANITY_ENGINE", "auto")}
    if conf:
        out.update(host=conf["host"], port=conf["port"], fingerprint=conf["fp"][:16])
        try:
            i = GR.info(conf, timeout=4)
            out.update(ok=True, gpu=i.get("gpu"), ready=bool(i.get("ready")), jobs=i.get("jobs"), version=i.get("version"),
                       worker_error=str(i.get("error") or "")[:300] or None)
        except GR.RemoteError as e:
            out.update(ok=False, error=str(e)[:200])
    j = job_state()
    if j and j.get("status") == "running":
        out["job"] = {"kind": j.get("kind"), "text": j.get("text"), "engine": j.get("engine"), "gpu": j.get("gpu"),
                      "started": j.get("started"), "gpu_error": j.get("gpu_error")}
    return out


def gpu_remote_action(a, data):
    if a == "gpu_link":
        try:
            conf = GR.parse_code(str(data.get("code") or ""))
            i = GR.info(conf, timeout=8)
        except GR.RemoteError as e:
            raise EditError(I18N.tr("panelcfg.srv.gpu_no_enlazar", error=e)) from None
        GR.save(conf)
        _gpu_cache.clear()
        _log_change({"gpu_remota": f"enlazada {conf['host']}:{conf['port']}", "gpu": i.get("gpu")})
        return {"ok": True, "message": I18N.tr("panelcfg.srv.gpu_enlazada", host=conf["host"], port=conf["port"], gpu=i.get("gpu") or "GPU")
                + ("" if i.get("ready") else I18N.tr("panelcfg.srv.gpu_sin_minero")), **gpu_remote_data()}
    if a == "gpu_unlink":
        conf = GR.load()
        if conf:
            bk = HERE / "backups"
            bk.mkdir(mode=0o700, exist_ok=True)
            AJ.write_secret(bk / f"gpu-remote-{time.strftime('%Y%m%d-%H%M%S')}.json", json.dumps(conf))
            GR.CONF.unlink(missing_ok=True)
            _gpu_cache.clear()
            _log_change({"gpu_remota": f"desvinculada {conf['host']}:{conf['port']}"})
        return {"ok": True, "message": I18N.tr("panelcfg.srv.gpu_desvinculada"), **gpu_remote_data()}
    raise EditError(I18N.tr("panelcfg.srv.accion_no_valida"))


def ajustes_action(data):
    a = data.get("action")
    if a == "set":
        ch = {k: v for k, v in (data.get("changes") or {}).items() if k in ("login", "xmr_sync", "withdraw_btc", "withdraw_xmr") and isinstance(v, bool)}
        before = PS.get()
        if before["withdraw_locked"] and (ch.get("withdraw_btc") or ch.get("withdraw_xmr")):
            raise EditError(I18N.tr("panelcfg.srv.wd_bloqueadas"))
        after = PS.set(ch)
        names = {"login": "pedir contraseña del panel", "xmr_sync": "sincronizar carteras Monero",
                 "withdraw_btc": "retiradas BTC", "withdraw_xmr": "retiradas XMR"}
        diff = {k: after[k] for k in ch if after[k] != before[k]}
        if diff:
            _log_change({"ajustes_panel": diff})
            txt = ", ".join(f"{names[k]}: {'sí' if v else 'no'}" for k, v in diff.items())
            relaxed = any((k.startswith("withdraw") and v) or (k == "login" and not v) for k, v in diff.items())
            if "xmr_sync" in diff:
                XP.sync_now()
            _notify(AT.render("ajustes_relajados" if relaxed else "ajustes", cambios=txt))
        return {"ok": True, **ajustes_data()}
    if a == "lang":
        code = data.get("lang")
        if not I18N.catalog().valid(code):
            raise EditError(I18N.tr("comun.err.idioma", "Idioma no disponible: {code}", code=str(code)[:20]))
        STATUS.invalidate()   # los textos del estado que genera el servidor, ya en el idioma nuevo
        return {"ok": True, **PS.set({"lang": code})}
    if a == "logo":
        if not LOGOS.valid(data.get("logo")):
            raise EditError(I18N.tr("panelcfg.logo.err"))
        if data["logo"] != PS.get()["logo"]:
            _log_change({"ajustes_panel": {"logo": data["logo"]}})
        return {"ok": True, **PS.set({"logo": data["logo"]}), "logos": LOGOS.choices()}
    if a == "panel_password":
        return change_panel_password(str(data.get("current") or ""), str(data.get("new") or ""), str(data.get("new2") or ""))
    if a == "rotate_asb":
        return rotate_asb_password(bool(data.get("force")))
    if a in ("gpu_link", "gpu_unlink"):
        return gpu_remote_action(a, data)
    if a == "web_set":
        return web_set(data.get("changes") or {})
    if a == "explorers_set":
        try:
            ex = EXPLORERS.set(data.get("changes"))
        except ValueError as e:
            raise EditError(str(e)) from e
        _log_change({"exploradores": ex})
        return {"ok": True, **ajustes_data()}
    if isinstance(a, str) and a.startswith("cripto_"):
        return cripto_action(a, data)
    if a == "tls_renew":
        return tls_renew(data.get("names"), bool(data.get("new_ca")))
    raise EditError(I18N.tr("panelcfg.srv.accion_desconocida"))


# ------------------------------------------------------------------ backups ---
SIMPLEX_DIR = Path(os.environ.get("SIMPLEX_DIR", str(Path.home() / "simplex-bot")))
_backup_lock = threading.Lock()


def make_withdrawals():
    return Withdrawals(
        rules=WD, settings=PS.get, xmr_pool=XP, password_file=PASSWORD_FILE,
        btc_network=btc_network, xmr_network=xmr_network, electrum_url=electrum_url,
        wallet_dir=_wdir, active_swaps=active_swaps, xmr_sources=xmr_sources,
        xmr_daemon=xmr_daemon, rpc_call=rpc_call, rpc_number=_rpc_num,
        log_change=_log_change, notify=_notify, invalidate_status=STATUS.invalidate,
        invalidate_btc_balance=lambda address: _btcbal.pop(address, None),
    )


WITHDRAWALS = make_withdrawals()


def backup_sources():
    return {"asb_home": ASB_HOME, "data_dir": asb_data_dir(), "auth_file": asb_auth_file() or (ASB_HOME / "rpc-auth"),
            "panel_dir": HERE, "wallets_dir": WALLETS_DIR, "simplex_dir": SIMPLEX_DIR, "config_file": CONFIG_FILE}


def _service_texts():
    out = {}
    for name in (SERVICE, "asb-panel", "simplex-bot"):
        if SVC.NAME == "systemd":
            r = subprocess.run(["systemctl", "cat", name], capture_output=True, text=True)
            if r.returncode == 0:
                out[name] = r.stdout
        else:
            f = Path.home() / "Library" / "LaunchAgents" / f"{SVC.LAUNCHD_PREFIX}{name}.plist"
            if f.exists():
                out[name] = f.read_text()
    return out


def backup_filename(host=None, stamp=None):
    """Nombre del backup que se descarga. Hasta v1.0.54 era asb-backup-…: la restauración no mira el nombre,
    así que esos archivos se siguen pudiendo restaurar. Dentro, la carpeta sigue siendo asb-backup/."""
    host = re.sub(r"[^A-Za-z0-9-]", "", socket.gethostname() if host is None else host)[:24] or "asb"
    return f"atomicmarket-backup-{host}-{stamp or time.strftime('%Y%m%d-%H%M%S')}.tar.bz2"


def make_backup():
    """Crea el .tar.bz2 en backups/.tmp y devuelve (ruta, nombre para descargar, manifiesto)."""
    if not _backup_lock.acquire(blocking=False):
        raise EditError(I18N.tr("panelcfg.srv.bk_ya"))
    try:
        tmp = HERE / "backups" / ".tmp"
        tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
        for old in tmp.glob("*.tar.bz2"):
            old.unlink(missing_ok=True)
        name = backup_filename()
        meta = _backup_meta()
        DATOS.checkpoint()   # que datos.sqlite tenga todo (sin depender del -wal)
        man = BK.create(tmp / name, meta, _service_texts(), **backup_sources())
        _log_change({"backup": name, "archivos": len(man["files"]), "bytes": man["total_bytes"]})
        _notify(AT.render("backup", archivo=name))
        return tmp / name, name, man
    finally:
        _backup_lock.release()


MAX_UPLOAD = 2 * 1024 ** 3
RESTORE_LOCK_WAIT = 20  # segundos que se espera a una retirada o a una sincronización Monero antes de avisar
_restore = {}           # token -> {"work", "man", "root", "t"}: backup subido, extraído y comprobado, pendiente de confirmar


def _restore_cleanup(keep=None):
    for t in [t for t, v in _restore.items() if t != keep or time.time() - v["t"] > 1800]:
        shutil.rmtree(_restore.pop(t)["work"], ignore_errors=True)


def restore_upload(rfile, length, password=None):
    """Guarda el archivo subido, lo extrae y lo comprueba (sin tocar nada todavía). Devuelve el resumen y un código.
    password: la contraseña de las copias, si es una copia cifrada (del NAS)."""
    if not 0 < length <= MAX_UPLOAD:
        raise EditError(I18N.tr("panelcfg.srv.up_tamano"))
    if not _backup_lock.acquire(blocking=False):
        raise EditError(I18N.tr("panelcfg.srv.up_ocupado"))
    try:
        _restore_cleanup()
        tmp = HERE / "backups" / ".tmp"
        tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
        if length >= shutil.disk_usage(tmp).free:
            raise EditError(I18N.tr("panelcfg.srv.up_espacio"))
        up = tmp / f"subida-{secrets.token_hex(6)}.tar.bz2"
        fd = os.open(up, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            left = length
            with os.fdopen(fd, "wb") as f:
                while left:
                    b = rfile.read(min(left, 1 << 20))
                    if not b:
                        break
                    f.write(b)
                    left -= len(b)
            if left:
                raise EditError(I18N.tr("panelcfg.srv.up_cortada"))
            if BK.is_encrypted(up) and not password:
                raise EditError(I18N.tr("panelcfg.srv.up_cifrado"))
            work, man, root = BK.stage(up, ASB_HOME.parent, password)
        except (BK.BackupError, tarfile.TarError, EOFError, OSError, ValueError, KeyError) as e:
            raise EditError(I18N.tr("panelcfg.srv.up_invalido", error=e)) from None
        finally:
            up.unlink(missing_ok=True)
        tok = secrets.token_urlsafe(18)
        _restore[tok] = {"work": work, "man": man, "root": root, "t": time.time()}
    finally:
        _backup_lock.release()
    return _restore_summary(tok, man, root)


def _restore_summary(tok, man, root):
    """Lo que se enseña de un backup ya extraído y comprobado, junto a lo que hay ahora, antes de confirmar."""
    pw = PASSWORD_FILE.read_text().strip() if PASSWORD_FILE.exists() else ""
    cur_peer = (rpc_call("peer_id", pw).get("result") or {}).get("peer_id") if pw else None
    try:
        sw = active_swaps()
        swaps = len(sw) if sw is not None else None
    except EditError:
        swaps = None
    count = lambda kind: len([d for d in (root / "wallets" / kind).glob("*") if d.is_dir()]) if (root / "wallets" / kind).is_dir() else 0  # noqa: E731
    return {"ok": True, "token": tok, "host": man.get("host"), "created": man.get("created"), "platform": man.get("platform"),
            "files": len(man["files"]), "bytes": man.get("total_bytes"),
            "btc_network": man.get("btc_network"), "xmr_network": man.get("xmr_network"),
            "peer_id": man.get("peer_id"), "xmr_address": man.get("xmr_address"),
            "has": {k: (root / k).exists() for k in ("asb", "panel", "wallets", "simplex")},
            "seed": (root / "asb" / "data" / "seed.pem").exists(), "mined_btc": count("btc"), "mined_xmr": count("xmr"),
            "current": {"host": socket.gethostname(), "btc_network": btc_network(), "xmr_network": xmr_network(),
                        "peer_id": cur_peer, "xmr_address": _asb_xmr_address(), "swaps": swaps},
            "previous_dir": str(Path.home() / "restaurar-anterior-FECHA")}


def restore_apply(tok, force=False):
    """Restaura con los servicios detenidos hasta completar o revertir los cambios."""
    if not _backup_lock.acquire(blocking=False):
        raise EditError(I18N.tr("panelcfg.srv.rs_otra"))
    try:
        if not WITHDRAWALS.lock.acquire(timeout=RESTORE_LOCK_WAIT):
            raise EditError(I18N.tr("panelcfg.srv.rs_retirada"))
        try:
            if not XP.lock.acquire(timeout=RESTORE_LOCK_WAIT):
                raise EditError(I18N.tr("panelcfg.srv.rs_sync"))
            try:
                return _restore_apply(str(tok or ""), force)
            finally:
                XP.lock.release()
        finally:
            WITHDRAWALS.lock.release()
    finally:
        _backup_lock.release()


def _restore_apply(tok, force):
    r = _restore.get(tok)
    if not r or time.time() - r["t"] > 1800:
        if r:
            _restore.pop(tok)
            shutil.rmtree(r["work"], ignore_errors=True)
        raise EditError(I18N.tr("panelcfg.srv.rs_caducado"))
    try:
        sw = active_swaps()
    except EditError:
        if not force:
            raise
        sw = None
    if sw and not force:
        raise EditError(I18N.tr("panelcfg.srv.rs_swaps", n=len(sw)))

    src = backup_sources()
    prev = Path.home() / f"restaurar-anterior-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"

    def before_apply():
        XP.stop()
        XP.paused = True
        DATOS.shutdown()   # sin -wal pendiente que se aplicara luego a la datos.sqlite restaurada
        WITHDRAWALS.clear_reviews()
        _restore.pop(tok)

    try:
        logs, warning = restoration.restore(r, services=(SERVICE, "simplex-bot"), required=(SERVICE,), previous_dir=prev,
                                            sources=src, before_apply=before_apply,
                                            keep_stopped=(SERVICE,) if asb_held() else ())
    except BK.RollbackError as exc:
        DATOS.reopen()
        raise EditError(str(exc)) from exc
    except restoration.RestoreError as exc:
        XP.paused = False
        DATOS.reopen()
        raise EditError(str(exc)) from exc
    finally:
        if tok not in _restore:
            shutil.rmtree(r["work"], ignore_errors=True)

    drop_sessions()
    threading.Timer(2, lambda: os._exit(0)).start()
    _log_change({"backup_restaurado": r["man"].get("host"), "del": r["man"].get("created"), "anterior": str(prev)})
    message = I18N.tr("panelcfg.srv.rs_ok")
    if warning:
        message += " " + warning
    return {"ok": True, "previous_dir": str(prev), "log": logs, "message": message}


def backup_info():
    try:
        parts = BK.estimate(**backup_sources())
    except OSError as e:
        return {"error": str(e)}
    return {"parts": parts, "total": sum(parts.values()), "simplex": (SIMPLEX_DIR / "data").is_dir()}


# ------------------------------------------------------------ copia en el NAS ---
# nas.py: el mismo backup, cifrado con la contraseña de las copias, a una carpeta compartida (SMB o SFTP); a mano
# («Copia ahora», con la contraseña del panel) o automática (sin contraseña: la programación ya está guardada).
import nas as NASM  # noqa: E402


def _backup_meta():
    pw = PASSWORD_FILE.read_text().strip() if PASSWORD_FILE.exists() else ""
    return {"btc_network": btc_network(), "xmr_network": xmr_network(),
            "peer_id": ((rpc_call("peer_id", pw).get("result") or {}).get("peer_id") if pw else None),
            "xmr_address": _asb_xmr_address(), "xmr_active": wallets_state().get("xmr_active")}


def nas_create(path, password):
    """El backup para el NAS (cifrado). Se llama con el cerrojo de los backups ya cogido (nas.Nas.run)."""
    meta = _backup_meta()
    DATOS.checkpoint()
    return BK.create(path, meta, _service_texts(), password=password, **backup_sources())


def nas_notify(err):
    """Fallo de la copia automática: campana del panel y SimpleX («Qué avisar» → copia en el NAS)."""
    AVISOS.notify("nas_fail", AT.render("nas_fallo", error=err.text(AT.effective_lang())))


NAS = NASM.Nas(HERE, nas_create, _backup_lock, notify=nas_notify, log=_log_change)


def nas_data():
    return NAS.view()


def nas_action(data):
    """POST /api/nas. save/forget/run/restore llegan aquí con la contraseña del panel ya confirmada."""
    a = data.get("action")
    try:
        if a == "save":
            changed = NAS.save(data.get("settings") if isinstance(data.get("settings"), dict) else {})
            _log_change({"nas_ajustes": changed})
            return {"ok": True, "message": I18N.tr("panelcfg.nas.guardado"), **NAS.view()}
        if a == "forget":
            NAS.forget()
            _log_change({"nas_ajustes": "quitados"})
            return {"ok": True, **NAS.view()}
        if a == "test":
            return NAS.test(data.get("settings") if isinstance(data.get("settings"), dict) else None)
        if a == "list":
            NAS.refresh_list()
            return NAS.view()
        if a == "run":
            NAS.start(auto=False)
            return NAS.view()
        if a == "install":
            if not NASM.request_install():
                raise EditError(I18N.tr("panelcfg.nas.no_instala"))
            return {"ok": True, "message": I18N.tr("panelcfg.nas.instalando"), **NAS.view()}
        if a == "restore":
            return nas_restore(str(data.get("name") or ""), data.get("backup_password"))
    except NASM.NasError as e:
        raise EditError(str(e)) from None
    raise EditError(I18N.tr("panelcfg.srv.accion_desconocida"))


def nas_restore(name, password):
    """Restaurar una copia del NAS: se baja, se descifra con la contraseña que se escribe y se comprueba; luego sigue
    el flujo de siempre (resumen y «restaurar» con la contraseña del panel)."""
    if not isinstance(password, str) or not password:
        raise EditError(I18N.tr("panelcfg.nas.pide_pw_copias"))
    if not _backup_lock.acquire(blocking=False):
        raise EditError(I18N.tr("panelcfg.srv.up_ocupado"))
    try:
        _restore_cleanup()
        tmp = HERE / "backups" / ".tmp"
        tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
        down = tmp / f"nas-{secrets.token_hex(6)}.tar.bz2.enc"
        try:
            NAS.fetch(name, down)
            work, man, root = BK.stage(down, ASB_HOME.parent, password)
        except NASM.NasError as e:
            raise EditError(str(e)) from None
        except (BK.BackupError, tarfile.TarError, EOFError, OSError, ValueError, KeyError) as e:
            raise EditError(I18N.tr("panelcfg.srv.up_invalido", error=e)) from None
        finally:
            down.unlink(missing_ok=True)
        tok = secrets.token_urlsafe(18)
        _restore[tok] = {"work": work, "man": man, "root": root, "t": time.time()}
    finally:
        NAS.rs_progress = None
        _backup_lock.release()
    _log_change({"nas_restaurar_preparado": name})
    return _restore_summary(tok, man, root)


def nas_loop():
    """Copia automática en el NAS (cada 30 s mira si toca) y, en el paquete LXC, el cliente SMB/SFTP: si falta (tras
    actualizar desde una versión cuyo actualizador no lo instalaba), se pide una vez al actualizador."""
    time.sleep(90)
    c = NASM.clients()
    job = c.get("job") or {}
    if c["can_request"] and not (job.get("phase") == "error" and time.time() - (job.get("t") or 0) < 6 * 3600):
        if not NYM.update_busy(time.time(), UPDATE_STATE):
            NASM.request_install()
    NAS.loop()


def blocked(ip):
    now = time.time()
    lst = [t for t in _fails.get(ip, []) if now - t < 600]
    _fails[ip] = lst
    return len(lst) >= 5


ICONS = {"/favicon.svg": None, "/favicon.ico": 32, "/favicon-32.png": 32, "/apple-touch-icon.png": 180, "/apple-touch-icon-precomposed.png": 180}
PUBLIC = {"/login", "/style.css", "/ca.crt", "/i18n.js", *ICONS}
PAGES = {"/": "index.html", "/index.html": "index.html", "/config/panel": "panel.html",
         "/config/atomic-xmr": "config.html", "/config/nodo-cripto": "nodo-cripto.html", "/wallets": "wallets.html",
         "/swaps": "swaps.html", "/nodo": "node.html", "/logs": "logs.html", "/login": "login.html",
         "/identidad": "identity.html", "/updates": "updates.html", "/avisos": "avisos.html",
         "/avisos/panel": "avisos-panel.html",
         "/red": "conexiones.html", "/mercado": "mercado.html", "/swaps/comprar": "compra.html",
         "/swaps/estadisticas": "swaps-estadisticas.html", "/swaps/contabilidad": "contabilidad.html",
         "/precios": "precios.html"}
# Idiomas: cada página lleva /i18n.js lo primero (T(), formatos y el diccionario del idioma elegido). Todas las páginas
# llevan <html lang="es" data-i18n-ready>: se les pone el lang del idioma elegido (tests/test_i18n_paginas.cjs exige
# que todas las de PAGES estén traducidas).
_I18N_TAG = '<script src="/i18n.js"></script>'
_ICON_TAG = '<link rel="icon" type="image/svg+xml" href="/favicon.svg?v=5">'   # en su sitio van los del logo elegido


def page_html(file, lang=None):
    """lang: idioma propio de la página (la de entrar, que no tiene sesión): /i18n.js?lang=… en vez del del panel."""
    html = file.read_text(encoding="utf-8")
    tag = _I18N_TAG if lang is None else f'<script src="/i18n.js?lang={lang}"></script>'
    if _I18N_TAG in html:
        html = html.replace(_I18N_TAG, tag, 1)
    else:
        html = html.replace("<head>", "<head>\n" + tag, 1)
    if 'data-i18n-ready' in html:
        html = html.replace('<html lang="es" data-i18n-ready>', f'<html lang="{lang or I18N.current()}" data-i18n-ready>', 1)
    logo = PS.get()["logo"]
    html = html.replace(_ICON_TAG, LOGOS.links(logo), 1).replace("<!--logo-->", LOGOS.svg(logo), 1)
    return html.encode()


def i18n_js(lang=None):
    cat = I18N.catalog()
    meta = cat.meta(lang)
    setup = {"lang": meta["code"], "locale": meta["locale"], "langs": cat.languages(), "dict": cat.merged(lang)}
    return ((HERE / "i18n.js").read_text(encoding="utf-8") + "\nI18N.setup(" + json.dumps(setup, ensure_ascii=False)
            .replace("</", "<\\/") + ");\nI18N.boot();\n").encode()


LANG_COOKIE = "am_lang"   # idioma elegido en este navegador (selector de la página de entrar o del menú; no es secreto)


def login_lang(headers):
    """Idioma de la página de entrar (y de sus errores): el elegido en este navegador (cookie am_lang), si no el
    guardado en el panel (asistente de instalación o Configuración), si no el del navegador (Accept-Language)."""
    cat = I18N.catalog()
    for part in headers.get("Cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == LANG_COOKIE and cat.valid(v):
            return v
    saved = PS.saved_lang()
    if saved and cat.valid(saved):
        return saved
    return cat.browser(headers.get("Accept-Language"))


# Direcciones antiguas: Estado → Conexiones es ahora Red (/red).
# El navegador conserva el #ancla al redirigir: /config#backup acaba en /config/atomic-xmr#backup.
MOVED = {"/conexiones": "/red", "/config": "/config/atomic-xmr", "/panel": "/config/panel"}


# --------------------------------------------------- web pública (.onion) ---
# El asb parcheado reenvía el puerto 80 de su .onion a 127.0.0.1:PUBLIC_PORT (ASB_ONION_HTTP_FORWARD en su servicio).
import web_publica as WP  # noqa: E402
import captcha as CAP  # noqa: E402

PUBLIC_PORT = int(os.environ.get("PANEL_PUBLIC_PORT", "8099"))  # 0 = sin web pública
WP_SETTINGS = WP.Settings(HERE / "web-publica.json")
WP_UPTIME = WP.Uptime(HERE / "uptime.json")
WP_INBOX = WP.Inbox(HERE / "backups" / "mensajes-web.jsonl", lambda text: _notify(text))
WP_CAPTCHA = CAP.Captchas()   # captcha de imagen del formulario de contacto (en memoria)
VISITAS = DB.Visits(HERE / "web-visitas.sqlite")   # Red → Onion website: cada petición a la web pública
_wp_cache = {"t": 0, "data": None, "ident_t": 0, "ident": {}}
_wp_lock = threading.Lock()
NOTICES = ("sent", "short", "long", "busy")


def _btc_num(v):
    m = re.match(r"\s*([\d.]+)", str(v if v is not None else ""))
    try:
        return float(m.group(1)) if m else None
    except ValueError:
        return None


def _fmt_btc(x):
    return f"{x:.8f}".rstrip("0").rstrip(".") if isinstance(x, float) else None


def asb_online():
    try:
        return service_status().get("active") == "active"
    except Exception:  # noqa: BLE001
        return False


def public_data():
    """Lo que enseña la web pública. Solo datos públicos (los mismos que ve cualquiera en eigenwallet)."""
    now = time.time()
    with _wp_lock:
        if _wp_cache["data"] and now - _wp_cache["t"] < 60:
            return _wp_cache["data"]
        st = WP_SETTINGS.get()
        d = {"generated": now, "online": asb_online(), "uptime": WP_UPTIME.summary(now)}
        if now - _wp_cache["ident_t"] > 300 or not _wp_cache["ident"].get("onion"):
            try:
                _wp_cache["ident"] = current_identity()
            except Exception:  # noqa: BLE001
                pass
            _wp_cache["ident_t"] = now
        d.update({k: v for k, v in _wp_cache["ident"].items() if k in ("onion", "peer_id")})
        ask = maxq = ver = None
        for line in newest_log_lines(LOG_FILE, 3_000_000):
            if ask is None and "Computed quote" in line:
                try:
                    f = json.loads(line).get("fields", {})
                    ask, maxq = _btc_num(f.get("ask_price")), _btc_num(f.get("max_bitcoin_for_monero"))
                except ValueError:
                    pass
            if ver is None and "Setting up context" in line:
                m = re.search(r'"version":"([0-9A-Za-z.\-]+)"', line)
                ver = m.group(1) if m else None
            if ask is not None and ver is not None:
                break
        d["version"] = ver
        d["price"] = _fmt_btc(ask)
        maker = (effective_config() or {}).get("maker") or {}
        mn, mx = _btc_num(maker.get("min_buy_btc")), _btc_num(maker.get("max_buy_btc"))
        if maxq is not None:
            mx = min(mx, maxq) if mx is not None else maxq
        d["min_btc"], d["max_btc"] = _fmt_btc(mn), _fmt_btc(mx)
        if st["show_swaps"] and PASSWORD_FILE.exists():
            r = rpc_call("get_swaps", PASSWORD_FILE.read_text().strip())
            lst = r.get("result")
            if isinstance(lst, dict):
                lst = next((v for v in lst.values() if isinstance(v, list)), [])
            if isinstance(lst, list):
                d["swaps_done"] = sum(1 for x in lst if re.search(r"redeemed|done|complete", json.dumps(x), re.I))
        _wp_cache.update(t=now, data=d)
        return d


def uptime_loop():
    """Cada minuto apunta si el asb está en marcha. Al primer arranque estima lo anterior con los logs del asb."""
    def backfill():
        if WP_UPTIME.load().get("backfilled"):
            return
        mins, first = WP.minutes_from_logs(list(LOG_DIR.glob("swap-all*.log*")))
        today = WP._day(time.time())
        mins.pop(today, None)  # hoy lo cuenta el muestreo
        WP_UPTIME.backfill(mins, first)
    threading.Thread(target=backfill, daemon=True).start()
    while True:
        try:
            WP_UPTIME.sample(asb_online())
        except Exception as e:  # noqa: BLE001
            print("uptime:", e, flush=True)
        time.sleep(60)


_fwd_cache = {"t": 0, "pid": None, "state": None}
FORWARD_ON_LOG = "Onion port 80 is forwarded to a local web page"
FORWARD_OFF_LOG = "the onion web page stays off"


def onion_forward_state(pid=None, now=None):
    """«on» / «off» / «unknown»: si el asb en marcha reenvía el puerto 80 de la .onion a esta web.
    Mira ASB_ONION_HTTP_FORWARD en /proc/<pid>/environ (mismo usuario en el paquete LXC/Docker); si no
    se puede leer, lo último que dijo el asb en su log desde que arrancó (lo dice con la primera visita)."""
    now = time.time() if now is None else now
    if pid is None:
        try:
            pid = SVC.pid(SERVICE)
        except Exception:  # noqa: BLE001
            pid = None
    c = _fwd_cache
    if c["state"] and c["pid"] == pid and now - c["t"] < 30:
        return c["state"]
    state = None
    if pid:
        try:
            env = Path(f"/proc/{int(pid)}/environ").read_bytes().split(b"\0")
        except (OSError, ValueError):
            env = None
        if env is not None:
            want = f"ASB_ONION_HTTP_FORWARD=127.0.0.1:{PUBLIC_PORT}".encode()
            state = "on" if PUBLIC_PORT and want in env else "off"
    if state is None:
        state = "unknown"
        for line in newest_log_lines(LOG_FILE, 2_000_000):
            if FORWARD_ON_LOG in line:
                state = "on"
                break
            if FORWARD_OFF_LOG in line:
                state = "off"
                break
            if "Setting up context" in line:   # arranque del asb: lo anterior es de otra ejecución
                break
    c.update(t=now, pid=pid, state=state)
    return state


def web_admin_data():
    return {"settings": WP_SETTINGS.get(), "uptime": WP_UPTIME.summary(), "messages": WP_INBOX.recent(8),
            "port": PUBLIC_PORT, "forward_env": f"ASB_ONION_HTTP_FORWARD=127.0.0.1:{PUBLIC_PORT}",
            "forward": onion_forward_state(), "managed": SVC.MANAGER == "supervisor",
            "onion": (_wp_cache["ident"] or {}).get("onion")}


VISIT_PERIODS = (86400, 7 * 86400, 30 * 86400, 0)


def web_visits_data(qs):
    """Red → Onion website: estadísticas y registro de la web pública (web-visitas.sqlite)."""
    enabled = WP_SETTINGS.get()["enabled"]
    if qs.get("solo", [""])[0] == "estado":   # solo el estado (la pestaña ya no depende de esto)
        return {"enabled": enabled}
    def num(k, default):
        try:
            return int(qs.get(k, [default])[0])
        except (TypeError, ValueError):
            return int(default)
    period = num("period", 7 * 86400)
    period = period if period in VISIT_PERIODS else 7 * 86400
    per = num("per", 50)
    per = per if per in (25, 50, 100) else 50
    page = max(0, num("page", 0))
    who = qs.get("visitor", [""])[0]
    who = who if re.fullmatch(r"[0-9a-f]{32}", who) else None
    now = time.time()
    since = now - period if period else 0
    rows, total = VISITAS.rows(since, who, per, page * per)
    stats = VISITAS.stats(since)
    for col in ("browser", "os"):
        stats[col] = [[visit_label(r[0]), *r[1:]] for r in stats.get(col) or []]
    rows = [dict(r, browser=visit_label(r.get("browser")), os=visit_label(r.get("os"))) for r in rows]
    return {"enabled": enabled, "period": period, "per": per, "page": page, "visitor": who,
            "stats": stats, "rows": rows, "total": total, "generated_at": now}


# Navegador y sistema de cada visita (web_publica.browser_info): se guardan en español; estos, en el idioma del panel.
_VISIT_LABELS = {"Desconocido": "desconocido", "Otro": "otro", "oculto por Tor Browser": "oculto_tor", "Bot (otro)": "bot_otro"}


def visit_label(v):
    k = _VISIT_LABELS.get(v)
    return I18N.tr("red.srv.visita." + k, default=v) if k else v


def web_set(changes):
    before = WP_SETTINGS.get()
    try:
        after = WP_SETTINGS.set(changes)
    except ValueError as e:
        raise EditError(str(e)) from None
    diff = {k: after[k] for k in after if after[k] != before[k]}
    if diff:
        _log_change({"web_publica": {k: (v if isinstance(v, bool) else f"{len(v)} caracteres") for k, v in diff.items()}})
        if "enabled" in diff:
            _notify(AT.render("web_publica", activada="activada" if after["enabled"] else "desactivada"))
    with _wp_lock:
        _wp_cache["t"] = 0
    return {"ok": True, **ajustes_data()}


class PublicHandler(BaseHTTPRequestHandler):
    """La web de la .onion. Solo atiende a 127.0.0.1 (lo que llega por Tor lo trae el asb) y solo pinta la página."""
    timeout = 20
    server_version = "web"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def setup(self):
        super().setup()
        try:
            self.loopback = ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError:
            self.loopback = False

    def parse_request(self):
        self._t0, self._note, self._lang = time.monotonic(), None, None
        return super().parse_request()

    def _out(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        # Cada petición se apunta (Red → Onion website), también con la web desactivada (nota web_off).
        # El visitante va por una cookie al azar.
        track = self.loopback
        if track:
            vid, new = WP.visitor(self.headers.get("Cookie"))
            if new:
                extra = {**(extra or {}), "Set-Cookie": WP.visitor_cookie(vid)}
        if track:   # antes de enviar nada: así cuenta aunque el cliente corte a mitad
            self._record(vid, new, code, len(body))
        self.send_response(code)
        for k, v in {"Content-Type": ctype, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                     "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'; "
                                                "frame-ancestors 'none'; base-uri 'none'",
                     "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                     "X-Frame-Options": "DENY", **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        # Lo que responde la propia librería (método no admitido, petición mal formada, URL larguísima…) también se apunta.
        try:
            if self.loopback:
                h = getattr(self, "headers", None)
                vid, new = WP.visitor(h.get("Cookie") if h else None)
                self._record(vid, new, code, 0)
        except Exception as e:  # noqa: BLE001
            print("web pública, registro:", e, flush=True)
        super().send_error(code, message, explain)

    def _record(self, vid, new, code, size):
        """Apunta la petición en web-visitas.sqlite. Nunca rompe la página: si falla, se pierde ese registro y ya está."""
        try:
            h = getattr(self, "headers", None)
            get = h.get if h else (lambda _k: None)
            ua = get("User-Agent") or ""
            br, osname = WP.browser_info(ua)
            t0 = getattr(self, "_t0", None)
            note = getattr(self, "_note", None)
            VISITAS.save({"at": time.time(), "visitor": vid, "new": int(new),
                          "method": getattr(self, "command", None) or "?", "path": getattr(self, "path", None) or "",
                          "status": code, "bytes": size, "ms": int((time.monotonic() - t0) * 1000) if t0 else None,
                          "lang": getattr(self, "_lang", None), "browser": br, "os": osname, "ua": ua,
                          "accept_language": get("Accept-Language"),
                          "note": note or ("not_found" if code == 404 else None)})
        except Exception as e:  # noqa: BLE001
            print("web pública, registro:", e, flush=True)

    def _page(self, notice=None, form=None):
        st = WP_SETTINGS.get()
        if not self.loopback:
            return self._out(404, WP.NOT_FOUND)
        if not st["enabled"]:
            self._note = "web_off"
            return self._out(404, WP.NOT_FOUND)
        q = parse_qs(urlsplit(self.path).query)
        lang = WP.pick_lang(q.get("lang", [""])[0], self.headers.get("Accept-Language"))
        n = q.get("n", [""])[0]
        notice = notice or (n if n in NOTICES else None)
        self._lang, self._note = lang, self._note or notice
        cap = WP_CAPTCHA.new() if st["contact"] else None
        # «Probar conexión»: tras pulsarlo (?p=t) se enseña el último resultado con su hora; ?p=busy, el límite.
        p = q.get("p", [""])[0]
        test = {"result": SELFTEST.public_result() if p == "t" else None, "notice": "test_busy" if p == "busy" else None}
        return self._out(200, WP.render(public_data(), st, lang, notice, captcha=cap, form=form, test=test).encode())

    def do_GET(self):
        if urlsplit(self.path).path != "/":
            return self._out(404, WP.NOT_FOUND)
        return self._page()

    do_HEAD = do_GET

    def do_POST(self):
        self.close_connection = True
        st = WP_SETTINGS.get()
        if self.loopback and not st["enabled"]:
            self._note = "web_off"
        if self.loopback and st["enabled"] and urlsplit(self.path).path == "/probar":
            return self._probar()
        if not self.loopback or not st["enabled"] or not st["contact"] or urlsplit(self.path).path != "/contact":
            return self._out(404, WP.NOT_FOUND)
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if n < 0 or n > 24576:   # 1500 + 200 caracteres en chino o japonés ya son ~15 KB al codificarlos
            return self._out(413, b"Too large", "text/plain")
        form = WP.parse_form(self.rfile.read(n))
        # El campo trampa lo trata submit() (finge que se envió); si no, hace falta el captcha. Si falla,
        # se vuelve a pintar la página con lo escrito y un captcha nuevo, para no perder el mensaje.
        q = parse_qs(urlsplit(self.path).query)
        if not (form.get("website") or "").strip():
            res = WP_CAPTCHA.check(form.get("c"), form.get("answer"))
            if res == CAP.AGAIN:      # doble clic: el primer envío ya llegó
                self._note = "contact_repeat"
                return self._out(303, b"", "text/plain", {"Location": f"/?lang={self._post_lang(q)}&n=sent#contact"})
            if res != CAP.OK:
                self._note = "captcha_bad"
                return self._page("captcha_bad", {"message": WP.clean_text(form.get("message"), WP.MSG_MAX),
                                                  "contact": WP.clean_text(form.get("contact"), WP.CONTACT_MAX)})
        else:
            self._note = "honeypot"
        ok, code = WP_INBOX.submit(form)
        if self._note != "honeypot":
            self._note = f"contact_{code}"
        self._lang = self._post_lang(q)
        # Redirige (POST → GET) para que recargar la página no reenvíe el mensaje.
        return self._out(303, b"", "text/plain", {"Location": f"/?lang={self._post_lang(q)}&n={code}#contact"})

    def _probar(self):
        """Botón «Probar conexión»: una prueba de verdad a la vez, el resultado vale 60 s para todos y cada
        visitante (cookie «v») puede pedir 3 cada 10 min. Nunca enseña errores internos: solo el código."""
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = 0
        if 0 < n <= 1024:
            self.rfile.read(n)
        q = parse_qs(urlsplit(self.path).query)
        lang = self._lang = self._post_lang(q)
        vid, _new = WP.visitor(self.headers.get("Cookie"))
        if not SELFTEST.allow_visitor(vid):
            self._note = "test_busy"
            return self._out(303, b"", "text/plain", {"Location": f"/?lang={lang}&p=busy#probar"})
        try:
            r = SELFTEST.run("web", max_age=AP.CACHE_S)
            self._note = "test_" + ("cached" if r.get("cached") else "ok" if r.get("ok") else "fail" if r.get("ok") is False else "na")
        except Exception as e:  # noqa: BLE001
            print("web pública, prueba:", e, flush=True)
            self._note = "test_error"
        return self._out(303, b"", "text/plain", {"Location": f"/?lang={lang}&p=t#probar"})

    @staticmethod
    def _post_lang(q):
        lang = q.get("lang", ["en"])[0]
        return lang if lang in WP.T else "en"


def public_server():
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", PUBLIC_PORT), PublicHandler)
    except OSError as e:
        print(f"Web pública: no se pudo abrir 127.0.0.1:{PUBLIC_PORT}: {e}", flush=True)
        return
    httpd.daemon_threads = True
    httpd.serve_forever()


# ------------------------------------------------------------------ HTTPS ---
import ipaddress  # noqa: E402
import ssl  # noqa: E402

TLS_DIR = Path(os.environ.get("PANEL_TLS_DIR", HERE / "tls"))
TLS_PORT = int(os.environ.get("PANEL_TLS_PORT", "8443"))
TLS_ON = os.environ.get("PANEL_TLS", "1") != "0" and (TLS_DIR / "server.crt").exists() and (TLS_DIR / "server.key").exists()
# Solo se atiende a la red local 192.168.x.x y a la propia VM.
ALLOWED_NETS = [ipaddress.ip_network(n) for n in os.environ.get("PANEL_ALLOW", "192.168.0.0/16,127.0.0.0/8,::1/128").split(",")]
COOKIE_FLAGS = "HttpOnly; SameSite=Strict" + ("; Secure" if TLS_ON else "")
TLS_CTX = None  # el SSLContext del servidor: al renovar el certificado se recarga en caliente (vale para las conexiones nuevas)
import tls_cert as TC  # noqa: E402


def tls_data():
    """Certificado HTTPS para la tarjeta de Configuración → Panel."""
    try:
        d = TC.info(TLS_DIR, TLS_PORT, active=TLS_CTX is not None)
    except Exception as e:  # noqa: BLE001  (la página sigue funcionando sin esta tarjeta)
        return {"error": scrub(str(e)), "port": TLS_PORT, "active": TLS_CTX is not None, "machine_ips": []}
    d["outside_allow"] = [ip for ip in d.get("machine_ips", []) if not client_allowed(ip)]
    return d


def _tls_reload():
    if TLS_CTX is not None:
        TLS_CTX.load_cert_chain(TLS_DIR / "server.crt", TLS_DIR / "server.key")


def tls_renew(names, new_ca):
    """Genera un certificado nuevo con generar-certs.sh y lo carga sin reiniciar el panel."""
    had_ca = (TLS_DIR / "ca.key").exists()
    old_fp = ((TC.info(TLS_DIR, TLS_PORT).get("ca") or {}).get("fingerprint")) if had_ca else None
    try:
        ips, hosts, _out = TC.renew(TLS_DIR, names if names is not None else [], new_ca, TLS_PORT)
    except TC.CertError as e:
        raise EditError(str(e)) from None
    except subprocess.TimeoutExpired:
        raise EditError(I18N.tr("panelcfg.srv.tls_tarda")) from None
    fp = (TC.info(TLS_DIR, TLS_PORT).get("ca") or {}).get("fingerprint")
    ca_changed = bool(fp and fp != old_fp)
    try:
        _tls_reload()
    except (ssl.SSLError, OSError) as e:
        TC.restore_previous(TLS_DIR, ca=ca_changed and had_ca)
        try:
            _tls_reload()
        except (ssl.SSLError, OSError):
            pass
        raise EditError(I18N.tr("panelcfg.srv.tls_no_carga", error=e)) from None
    entry = {"tls": "certificado HTTPS renovado", "para": ips + hosts}
    if ca_changed:
        entry["autoridad"] = f"nueva ({fp})"
    _log_change(entry)
    _notify(AT.render("tls_nueva_ca" if ca_changed and had_ca else "tls", nombres=", ".join(ips + hosts)))
    return {"ok": True, "urls": [f"https://{h}:{TLS_PORT}/" for h in ips + hosts], "new_ca": ca_changed,
            "ca_fingerprint": fp, "reloaded": TLS_CTX is not None, **ajustes_data()}


def client_allowed(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return any(a in n for n in ALLOWED_NETS)


class LanOnly:
    """Corta la conexión antes de leer nada si el cliente no es de la red local."""
    timeout = 30  # una conexión que no habla (o no termina el TLS) no bloquea un hilo para siempre

    def handle(self):
        if not client_allowed(self.client_address[0]):
            try:
                self.connection.close()
            except OSError:
                pass
            return
        try:
            super().handle()
        except (ssl.SSLError, ConnectionError, TimeoutError):
            pass


class RedirectHandler(LanOnly, BaseHTTPRequestHandler):
    """El puerto HTTP antiguo solo redirige a HTTPS (y sirve la autoridad para instalarla)."""
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if urlsplit(self.path).path == "/ca.crt":
            body = (TLS_DIR / "ca.crt").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/x-x509-ca-cert")
            self.send_header("Content-Disposition", 'attachment; filename="panel-asb-ca.crt"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        m = re.fullmatch(r"(\[[0-9a-fA-F:]+\]|[0-9A-Za-z.\-]+)(:\d+)?", self.headers.get("Host") or "")
        host = m.group(1) if m else "localhost"
        path = self.path if self.path.startswith("/") else "/"
        self.send_response(301)
        self.send_header("Location", f"https://{host}:{TLS_PORT}{path}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_HEAD = do_GET

    def do_POST(self):
        self.send_response(403)
        self.send_header("Content-Length", "0")
        self.end_headers()


class Handler(LanOnly, BaseHTTPRequestHandler):
    # ---- utilidades
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj, headers=None):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode(),
                   "application/json; charset=utf-8", headers)

    def _session(self):
        if not login_password():
            return False
        if not PS.get()["login"]:
            return True  # desactivada explícitamente en Configuración → Panel
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "asb_session":
                exp = _sessions.get(v)
                if not exp and _resumed:
                    exp = _resumed.pop(_token_hash(v), None)  # sesión de antes del reinicio de una actualización
                    if exp:
                        _sessions[v] = exp
                if exp and exp > time.time():
                    return True
                _sessions.pop(v, None)
        return False

    # ---- GET
    def do_GET(self):
        u = urlsplit(self.path)
        path = u.path
        if path == "/ca.crt" and (TLS_DIR / "ca.crt").exists():
            return self._send(200, (TLS_DIR / "ca.crt").read_bytes(), "application/x-x509-ca-cert",
                              {"Content-Disposition": 'attachment; filename="panel-asb-ca.crt"'})
        if path in ICONS:
            # ?l=<logo> lo ponen las páginas; sin él (el navegador lo pide por su cuenta), el elegido y sin guardarlo.
            asked = parse_qs(u.query).get("l", [None])[0]
            fixed = LOGOS.valid(asked)
            logo, size = asked if fixed else PS.get()["logo"], ICONS[path]
            body = LOGOS.png(logo, size) if size else LOGOS.favicon(logo).encode()
            return self._send(200, body, "image/png" if size else "image/svg+xml",
                              {"Cache-Control": "max-age=86400"} if fixed else None)
        if path == "/login" and not PS.get()["login"]:
            return self._send(302, b"", "text/plain", {"Location": "/"})
        if path not in PUBLIC and not self._session():
            if path.startswith("/api/"):
                return self._json(401, {"error": I18N.tr("comun.err.sesion"), "login": True})
            return self._send(302, b"", "text/plain", {"Location": "/login"})
        if path.startswith("/api/"):
            NYM.browser_seen()  # Red → Nym: el navegador sigue llegando al panel → confirma el último cambio de Nym
        if path == "/logout":
            for part in self.headers.get("Cookie", "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == "asb_session":
                    _sessions.pop(v, None)
                    _resumed.pop(_token_hash(v), None)
            if SESSIONS_RESUME.exists():
                keep_sessions_for_update()  # que el panel nuevo no recupere la sesión que se acaba de cerrar
            return self._send(302, b"", "text/plain", {"Location": "/login",
                              "Set-Cookie": "asb_session=; Path=/; Max-Age=0; " + COOKIE_FLAGS})
        if path in MOVED:
            return self._send(302, b"", "text/plain", {"Location": MOVED[path]})
        if path == "/login":
            return self._send(200, page_html(HERE / PAGES[path], login_lang(self.headers)), "text/html; charset=utf-8")
        if path in PAGES:
            return self._send(200, page_html(HERE / PAGES[path]), "text/html; charset=utf-8")
        if path == "/i18n.js":
            # ?lang=…: el de la página de entrar (los textos son públicos); sin él, el idioma del panel.
            q = parse_qs(u.query).get("lang", [None])[0]
            return self._send(200, i18n_js(q if q and I18N.catalog().valid(q) else None), "text/javascript; charset=utf-8")
        if path in ("/style.css", "/nav.js", "/charts.js", "/timeline.js"):
            ct = "text/css" if path.endswith(".css") else "text/javascript"
            return self._send(200, (HERE / path[1:]).read_bytes(), ct + "; charset=utf-8")
        qs = parse_qs(u.query)
        if path == "/api/contabilidad.csv":
            try:
                body = CT.to_csv(contabilidad_libro()[0], qs).encode()
            except SST.BadRange as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"error": scrub(str(e))[:300]})
            return self._send(200, body, "text/csv; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="contabilidad-{time.strftime("%Y%m%d-%H%M")}.csv"'})
        routes = {
            "/api/status": STATUS.get,
            "/api/config": config_data,
            "/api/wallets": wallets_data,
            "/api/monero-cli": monero_cli_setup,
            "/api/wallets/export": export_list,
            "/api/swaps": swaps_data,
            "/api/swaps/activos": swaps_activos,
            "/api/swaps/estadisticas": lambda: swaps_estadisticas(qs),
            "/api/contabilidad": lambda: contabilidad_data(qs),
            "/api/movimientos": lambda: movimientos_data(qs),
            "/api/precios": lambda: precios_data(qs),
            "/api/precio-fuentes": lambda: precio_fuentes_data(),
            "/api/precio-nodo": lambda: price_node_history(qs),
            "/api/node": node_data,
            "/api/conexiones": lambda: conexiones_data(qs.get("publica", ["0"])[0] == "1"),
            "/api/red/info": RI.local_info,
            "/api/red/test": RI.SPEED.status,
            "/api/red/nym": NYM.state,
            "/api/red/nym/gateways": lambda: NYM.gateways(qs.get("mode", ["dvpn"])[0], qs.get("force", ["0"])[0] == "1"),
            "/api/red/nym/account": NYM.account_info,
            "/api/mercado": lambda: market_data(qs.get("force", ["0"])[0] == "1"),
            "/api/compra": _compra_state,
            "/api/identity": identity_data,
            "/api/avisos": avisos_data,
            "/api/avisos/panel": avisos_panel_data,
            "/api/avisos/feed": lambda: PANEL_AVISOS.feed(qs.get("after", ["0"])[0], qs.get("full", ["0"])[0] == "1"),
            "/api/rendezvous": RENDEZVOUS.state,
            "/api/onion-autoprueba": SELFTEST.summary,
            "/api/ajustes": ajustes_data,
            "/api/gpu": gpu_remote_data,
            "/api/nas": nas_data,
            "/api/updates": lambda: updates_data(qs.get("force", ["0"])[0] == "1"),
            "/api/identity/group-plan": lambda: _plan_or_error(qs.get("word", [""])[0]),
            "/api/identity/estimate": lambda: _estimate_or_error(qs.get("kind", ["peer"])[0], qs.get("text", ["a"])[0] or "a",
                                                                qs.get("pos", ["start"])[0], qs.get("icase", ["0"])[0] == "1"),
            "/api/logs": lambda: logs_data(qs),
            "/api/logs/conexiones": lambda: conn_logs_data(qs),
            "/api/web-visitas": lambda: web_visits_data(qs),
            "/api/prices": lambda: LOGIDX.prices(*({"7d": (7 * 86400, 3600)}.get(qs.get("range", ["24h"])[0], (86400, 600)))),
        }
        if path in routes:
            return self._json(200, routes[path]())
        if path == "/web-publica":  # vista previa de la web de la .onion (con sesión del panel)
            lang = WP.pick_lang(qs.get("lang", [""])[0], self.headers.get("Accept-Language"))
            body = WP.render(public_data(), WP_SETTINGS.get(), lang, base="/web-publica",
                             captcha=CAP.Captchas().new(), test={"result": None}).replace(
                'action="/contact', 'onsubmit="return false" action="/contact').replace(
                'action="/probar', 'onsubmit="return false" action="/probar').encode()
            return self._send(200, body, "text/html; charset=utf-8")
        if path == "/api/qr/xmr":
            r = rpc_call("monero_address", PASSWORD_FILE.read_text().strip()) if PASSWORD_FILE.exists() else {}
            addr = (r.get("result") or {}).get("address")
            if not addr:
                return self._send(404, b"", "text/plain")
            return self._send(200, qr_svg("monero:" + addr), "image/svg+xml")
        if path == "/api/qr/compra":    # la dirección de depósito elegida en Swaps → BTC → XMR
            addr = COMPRA.st.get("deposit")
            if not addr:
                return self._send(404, b"", "text/plain")
            return self._send(200, qr_svg("bitcoin:" + addr), "image/svg+xml")
        return self._send(404, b"not found", "text/plain")

    def _upload_backup(self):
        """Subida del backup a restaurar: el cuerpo es el archivo; la contraseña del panel (confirmada) va en X-Password."""
        self.close_connection = True
        if self.headers.get("X-Panel") != "1" or self.headers.get("Content-Type") != "application/octet-stream":
            return self._json(403, {"error": I18N.tr("comun.err.peticion")})
        if not self._session():
            return self._json(401, {"error": I18N.tr("comun.err.sesion"), "login": True})
        ip = self.client_address[0]
        if blocked(ip):
            return self._json(429, {"error": I18N.tr("comun.err.intentos")})
        pw = self.headers.get("X-Password", "")
        if not pw or pw == NO_PW:
            return self._json(401, {"error": I18N.tr("panelcfg.srv.pw_confirma"), "need_password": True})
        if not login_ok(pw):
            _fails.setdefault(ip, []).append(time.time())
            time.sleep(1.5)
            return self._json(401, {"error": I18N.tr("panelcfg.srv.pw_incorrecta"), "need_password": True, "wrong": True})
        _fails.pop(ip, None)
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = 0
        bpw = None
        if self.headers.get("X-Backup-Password"):   # copia cifrada (del NAS): base64 del UTF-8
            try:
                bpw = base64.b64decode(self.headers["X-Backup-Password"], validate=True).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": I18N.tr("panelcfg.srv.up_cifrado")})
        try:
            return self._json(200, restore_upload(self.rfile, n, bpw))
        except EditError as e:
            return self._json(400, {"error": str(e)})

    # ---- POST
    def _export_download(self, data, ip):
        """Wallets → Exportar: el zip, sin caché, y se borra la carpeta de trabajo al terminar (aunque se corte)."""
        work, f, name, note = export_build(data)
        try:
            _log_change(dict(note, ip=ip))
            what = "las carteras Monero" if note["exportar_wallets"] == "xmr" else "el wallet.dat de Bitcoin Core"
            _notify(AT.render("claves_descargadas", que=what, archivo=name))
            self.send_response(200)
            for k, v in (("Content-Type", "application/zip"), ("Content-Length", str(f.stat().st_size)),
                         ("Content-Disposition", f'attachment; filename="{name}"'),
                         ("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0"), ("Pragma", "no-cache"),
                         ("Expires", "0"), ("X-Content-Type-Options", "nosniff")):
                self.send_header(k, v)
            self.end_headers()
            with open(f, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile, 1 << 20)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return None

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/api/backup/upload":
            return self._upload_backup()
        # La cabecera propia obliga a una petición del mismo origen (sin CSRF desde otras webs).
        if self.headers.get("X-Panel") != "1" or "application/json" not in self.headers.get("Content-Type", ""):
            return self._json(403, {"error": I18N.tr("comun.err.peticion")})
        try:
            n = min(int(self.headers.get("Content-Length", "0")), 65536)
            data = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._json(400, {"error": I18N.tr("comun.err.json")})
        ip = self.client_address[0]

        if path == "/login":
            lang = login_lang(self.headers)
            if blocked(ip):
                return self._json(429, {"error": I18N.catalog().t("comun.err.intentos", lang=lang)})
            if not login_ok(str(data.get("password", ""))):
                _fails.setdefault(ip, []).append(time.time())
                time.sleep(1.5)
                return self._json(401, {"error": I18N.catalog().t("comun.err.contrasena", lang=lang)})
            _fails.pop(ip, None)
            tok = secrets.token_urlsafe(32)
            now = time.time()
            for k in [k for k, e in _sessions.items() if e < now]:
                _sessions.pop(k, None)
            _sessions[tok] = now + SESSION_SECS
            return self._json(200, {"ok": True}, {
                "Set-Cookie": f"asb_session={tok}; Path=/; Max-Age={SESSION_SECS}; {COOKIE_FLAGS}"})

        if not self._session():
            return self._json(401, {"error": I18N.tr("comun.err.sesion"), "login": True})
        if path == "/api/identity" and data.get("action") in ("start", "cancel", "start_group", "cancel_group", "retry_group_item"):
            try:
                if data["action"] == "start_group":
                    return self._json(200, start_group(data.get("word"), data.get("items")))
                if data["action"] == "retry_group_item":
                    return self._json(200, retry_group_item(str(data.get("id")), str(data.get("kind"))))
                if data["action"] == "cancel_group":
                    return self._json(200, cancel_group(str(data.get("id"))))
                if data["action"] == "cancel":
                    return self._json(200, cancel_job())
                return self._json(200, start_job(str(data.get("kind")), str(data.get("text") or "").strip(),
                                                 str(data.get("pos")), bool(data.get("icase"))))
            except EditError as e:
                return self._json(400, {"error": str(e)})
        if path == "/api/backup/cancel":  # descarta un backup subido sin restaurar
            with _backup_lock:
                r = _restore.pop(str(data.get("token") or ""), None)
                if r:
                    shutil.rmtree(r["work"], ignore_errors=True)
            return self._json(200, {"ok": True})
        # Red → Información: solo cuando se pulsa el botón; sale por internet (no por Tor) y no cambia nada.
        if path == "/api/red/externo":
            return self._json(200, RI.external(bool(data.get("force"))))
        if path == "/api/red/test":
            return self._json(200, RI.SPEED.start())
        # Red → Nym: basta con la sesión del panel.
        if path == "/api/red/nym":
            try:
                return self._json(200, NYM.act(data))
            except NYM.NymError as e:
                return self._json(400, {"error": str(e)})
        # Identidad / Wallets → «Instalar monero-wallet-cli» (paquete LXC): el paquete oficial, firma comprobada.
        if path == "/api/monero-cli":
            try:
                return self._json(200, request_monero_cli())
            except EditError as e:
                return self._json(400, {"error": str(e)})
        # BTC → XMR con el atomic_xmr apagado: comprar, reanudar y buscar makers se rechazan antes de pedir la
        # contraseña (Compra lo rechaza también por su cuenta).
        if path == "/api/compra" and data.get("action") in COMPRA_OFF_ACTIONS:
            why = compra_asb_off()
            if why:
                return self._json(409, {"error": why, "asb_off": True})
        if path == "/api/wallets/sync":  # solo vuelve a leer saldos: no cambia nada
            XP.sync_now()
            btc_balances([m["address"] for m in mined_btc()], force=True)
            _btc_wake.set()     # historial BTC por Electrum
            _datos_wake.set()   # swaps
            return self._json(200, {"ok": True})
        # Estado → Rendezvous: comprobar un nodo desactivado u ocultar su aviso no cambia nada del atomic_xmr.
        if path == "/api/rendezvous" and data.get("action") in ("check", "dismiss"):
            try:
                if data["action"] == "check":
                    return self._json(200, RENDEZVOUS.check_now(data.get("peer_id")))
                return self._json(200, RENDEZVOUS.dismiss(data.get("peer_id")))
            except RV.RendezvousError as e:
                return self._json(400, {"error": str(e)})
        # Estado / Red → «Probar ahora»: prueba propia del .onion por Tor (no cambia nada).
        if path == "/api/onion-autoprueba":
            SELFTEST.start("panel")
            return self._json(200, SELFTEST.summary())
        if path == "/api/avisos" and data.get("action") == "test":
            try:
                return self._json(200, AVISOS.test())
            except RuntimeError as e:
                return self._json(400, {"error": str(e)})
        if blocked(ip):
            return self._json(429, {"error": I18N.tr("comun.err.intentos")})
        if needs_panel_password(path, data):
            # Cambiar la contraseña del panel: la actual («current») hace de confirmación y la pide su formulario.
            own_form = path == "/api/ajustes" and data.get("action") == "panel_password"
            pw = data.get("current" if own_form else "password")
            ask = {} if own_form else {"need_password": True}
            if not isinstance(pw, str) or not pw or pw == NO_PW:
                return self._json(401, {"error": I18N.tr("comun.err.confirmar"), **ask})
            if not login_ok(pw):
                _fails.setdefault(ip, []).append(time.time())
                time.sleep(1.5)
                return self._json(401, {"error": I18N.tr("panelcfg.srv.pw_actual_mal") if own_form
                                        else I18N.tr("panelcfg.srv.pw_incorrecta"), **ask, "wrong": True})
            _fails.pop(ip, None)
        try:
            if path == "/api/config":
                return self._json(200, save_config(data.get("changes")))
            if path == "/api/config/raw":
                return self._json(200, config_raw_action(data))
            if path == "/api/precio-url":
                return self._json(200, price_url_action(data))
            if path == "/api/precio-fuentes":
                return self._json(200, price_sources_action(data))
            if path == "/api/withdraw":
                return self._json(200, withdraw_action(data))
            if path == "/api/compra":
                try:
                    return self._json(200, COMPRA.act(data))
                except CPX.CompraError as e:
                    return self._json(400, {"error": str(e)})
            if path == "/api/ajustes":
                return self._json(200, ajustes_action(data))
            if path == "/api/backup/restore":
                return self._json(200, restore_apply(data.get("token"), bool(data.get("force"))))
            if path == "/api/nas":
                return self._json(200, nas_action(data))
            if path == "/api/backup":
                f, name, man = make_backup()
                try:
                    self.send_response(200)
                    for k, v in (("Content-Type", "application/x-bzip2"), ("Content-Length", str(f.stat().st_size)),
                                 ("Content-Disposition", f'attachment; filename="{name}"'), ("Cache-Control", "no-store"),
                                 ("X-Content-Type-Options", "nosniff"), ("X-Backup-Files", str(len(man["files"])))):
                        self.send_header(k, v)
                    self.end_headers()
                    with open(f, "rb") as fh:
                        shutil.copyfileobj(fh, self.wfile, 1 << 20)
                finally:
                    f.unlink(missing_ok=True)
                return None
            if path == "/api/wallets/export":
                return self._export_download(data, ip)
            if path == "/api/redeem-address":
                return self._json(200, set_redeem_address(str(data.get("address") or "").strip()))
            if path == "/api/updates/server":
                return self._json(200, updates_server(data))
            if path == "/api/updates/apply":
                return self._json(202, request_update(data.get("tag")))
            if path == "/api/restart":
                return self._json(200, restart_asb(bool(data.get("force"))))
            if path == "/api/asb/stop":
                return self._json(200, asb_stop(bool(data.get("force"))))
            if path == "/api/asb/start":
                return self._json(200, asb_start())
            if path == "/api/asb/xmr-rescan":
                return self._json(200, xmr_rescan_action())
            if path == "/api/grant-mercy":
                return self._json(200, grant_mercy(str(data.get("swap_id") or "").strip()))
            if path == "/api/node":
                return self._json(200, node_action(data))
            if path == "/api/avisos":
                return self._json(200, avisos_action(data))
            if path == "/api/avisos/panel":
                return self._json(200, avisos_panel_action(data))
            if path == "/api/rendezvous":
                return self._json(200, rendezvous_action(data))
            if path == "/api/identity" and data.get("action") in IDENTITY_EXCLUSIVE:
                with identity_change():
                    return self._identity_action(data)
            if path == "/api/identity":
                return self._identity_action(data)
        except EditError as e:
            return self._json(400, {"error": str(e), **({"line": e.line} if getattr(e, "line", None) else {})})
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"error": scrub(str(e))})
        return self._json(404, {"error": I18N.tr("comun.err.no_encontrado")})

    def _identity_action(self, data):
        """Acciones de /api/identity (las que paran el atomic_xmr llegan aquí ya con identity_change)."""
        a = data.get("action")
        if a == "rotation_save":
            return self._json(200, rotation_save(data))
        if a == "start":
            return self._json(200, start_job(str(data.get("kind")), str(data.get("text") or "").strip(),
                                             str(data.get("pos")), bool(data.get("icase"))))
        if a == "cancel":
            return self._json(200, cancel_job())
        if a == "delete":
            return self._json(200, delete_result(str(data.get("id"))))
        if a == "apply":
            return self._json(200, apply_identity(str(data.get("id"))))
        if a == "restore":
            return self._json(200, restore_identity(str(data.get("name"))))
        if a == "apply_group":
            return self._json(200, apply_group(str(data.get("id"))))
        if a == "delete_group":
            return self._json(200, delete_group(str(data.get("id"))))
        kind, wid = str(data.get("kind")), str(data.get("id"))
        if a == "use_wallet":
            return self._json(200, use_btc_wallet(wid) if kind == "btc" else use_xmr_wallet(wid))
        if a == "use_internal_btc":
            return self._json(200, set_redeem_address(""))
        if a == "fix_height" and kind == "xmr":
            return self._json(200, fix_xmr_height(wid))
        if a == "reveal":
            return self._json(200, reveal_wallet(kind, wid))
        if a == "trash":
            return self._json(200, trash_wallet(kind, wid))
        return self._json(404, {"error": I18N.tr("comun.err.no_encontrado")})


if __name__ == "__main__":
    if not login_password():
        sys.exit("Falta la contraseña del panel. Ejecuta install.sh para configurarla.")
    if not TLS_ON:
        sys.exit(f"El panel requiere HTTPS. Activa PANEL_TLS y configura server.crt y server.key en {TLS_DIR}.")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(TLS_DIR / "server.crt", TLS_DIR / "server.key")
    TLS_CTX = ctx
    load_update_sessions()

    threading.Thread(target=node_loop, daemon=True).start()
    LOGIDX.update()
    threading.Thread(target=price_loop, daemon=True).start()
    threading.Thread(target=retired_keys_loop, daemon=True).start()
    threading.Timer(3, resume_job).start()
    threading.Thread(target=group_loop, daemon=True).start()
    threading.Thread(target=rotation_loop, daemon=True).start()  # Identidad → Rotación del Peer ID
    shutil.rmtree(HERE / "xmr-retiro", ignore_errors=True)  # copia de la versión anterior (ahora xmr-sync/)
    XP.start(_xp_config)
    if os.environ.get("AVISOS", "1") != "0":
        AVISOS.start()
    threading.Thread(target=uptime_loop, daemon=True).start()
    threading.Thread(target=datos_loop, daemon=True).start()
    threading.Thread(target=PRECIOS.loop, daemon=True).start()
    threading.Thread(target=cripto_loop, daemon=True).start()
    threading.Thread(target=RENDEZVOUS.loop, daemon=True).start()  # desactivados: comprobación cada hora
    threading.Thread(target=SELFTEST.loop, daemon=True).start()  # prueba propia del .onion cada 30 min
    # Vigilante de la compra de XMR: reanuda los swaps sin terminar (tras un reinicio o un corte), con margen al arrancar.
    threading.Thread(target=lambda: (CPX.ensure_bin(HERE), time.sleep(45), COMPRA.supervise()), daemon=True).start()
    threading.Thread(target=btc_loop, daemon=True).start()
    threading.Thread(target=swap_chain_loop, daemon=True).start()   # confirmaciones de las tx BTC de los swaps
    threading.Thread(target=NYM.setup_loop, daemon=True).start()  # Red → Nym: ayudante root vía el actualizador
    threading.Thread(target=links_loop, daemon=True).start()  # /usr/local/bin/atomic_xmr tras el cambio de nombre
    threading.Thread(target=monero_cli_loop, daemon=True).start()  # monero-wallet-cli en el paquete LXC
    threading.Thread(target=simplex_loop, daemon=True).start()  # bot de avisos (simplex-chat) en el paquete LXC
    threading.Thread(target=panel_tor_loop, daemon=True).start()  # Tor del panel (programa tor) en el paquete LXC
    threading.Thread(target=xmr_files_loop, daemon=True).start()  # archivos de las carteras minadas sin ellos
    threading.Thread(target=NYM.asb_loop, daemon=True).start()  # Red → Nym: «asb fuera de Nym» al día
    threading.Thread(target=nas_loop, daemon=True).start()  # copia automática en el NAS (y su cliente en el LXC)
    if PUBLIC_PORT:
        threading.Thread(target=public_server, daemon=True).start()
    httpd = ThreadingHTTPServer((BIND, TLS_PORT), Handler)
    # El saludo TLS se hace en el hilo de cada conexión (no en el bucle que acepta), así nadie lo bloquea.
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=ThreadingHTTPServer((BIND, PORT), RedirectHandler).serve_forever, daemon=True).start()
    print(f"Atomic Market en https://{BIND}:{TLS_PORT} (http://{BIND}:{PORT} redirige)", flush=True)
    httpd.serve_forever()
