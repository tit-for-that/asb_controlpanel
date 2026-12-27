"""Diagnóstico de los puntos de encuentro (rendezvous) del atomic_btc, para saber si falla el DNS, la red de este equipo,
Tor o solo el Tor propio de la herramienta. Solo lectura: abre conexiones y las cierra, sin hablar libp2p.

Cada dirección se prueba por dos caminos, a la vez y por pasos:
- directo, sin Tor: DNS, TCP y TLS. El punto de encuentro ve la IP de este equipo, así que solo se hace si se permite.
- por el Tor del panel (el programa «tor», no el de la herramienta): el SOCKS y TLS.
"""
import concurrent.futures as futures
import re
import socket
import ssl
import time

import precios as PR

DIRECT_TIMEOUT, TOR_TIMEOUT, WORKERS = 10, 45, 6
ADDR_RE = re.compile(r"^/(dns4|dns6|dns|ip4|ip6)/([^/]+)/tcp/(\d+)(/.*)?$")
ONION_RE = re.compile(r"^/onion3/([a-z2-7]{56}):(\d+)(?:/|$)")


def parse(addr):
    """Dirección libp2p → {host, port, onion, tls, name (¿hay que resolverla?)} o None."""
    m = ONION_RE.match(addr)
    if m:
        return {"host": m.group(1) + ".onion", "port": int(m.group(2)), "onion": True, "tls": False, "name": False}
    m = ADDR_RE.match(addr)
    if not m:
        return None
    return {"host": m.group(2), "port": int(m.group(3)), "onion": False, "name": m.group(1).startswith("dns"),
            "tls": "wss" in (m.group(4) or "").split("/")}


def _why(exc):
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    return (str(getattr(exc, "strerror", None) or exc) or type(exc).__name__)[:200]


def _steps(steps):
    """Ejecuta los pasos [(nombre, función)] hasta que uno falla. Cada función recibe lo que devolvió la anterior.
    → {nombre: {"ok", "ms", "error"}}; los que no llegan a hacerse no salen."""
    out, value = {}, None
    for name, step in steps:
        start = time.monotonic()
        try:
            new, error = step(value), None
        except (OSError, ValueError, PR.FetchError) as exc:     # ssl.SSLError y gaierror son OSError
            new, error = None, _why(exc)
        out[name] = {"ok": error is None, "ms": int((time.monotonic() - start) * 1000), "error": error}
        if error is not None:
            break
        value = new
    if hasattr(value, "close"):
        value.close()
    return out


def _tls(host, timeout):
    def step(sock):
        try:
            sock.settimeout(timeout)
            return ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        except BaseException:
            sock.close()
            raise
    return step


def direct(a):
    steps = []
    if a["name"]:
        steps.append(("dns", lambda _: socket.getaddrinfo(a["host"], a["port"], type=socket.SOCK_STREAM)))
    steps.append(("tcp", lambda _: socket.create_connection((a["host"], a["port"]), timeout=DIRECT_TIMEOUT)))
    if a["tls"]:
        steps.append(("tls", _tls(a["host"], DIRECT_TIMEOUT)))
    return _steps(steps)


def by_tor(a, proxy):
    steps = [("tor", lambda _: PR.socks5_connect(proxy, a["host"], a["port"], TOR_TIMEOUT))]
    if a["tls"]:
        steps.append(("tls", _tls(a["host"], TOR_TIMEOUT)))
    return _steps(steps)


def _worked(steps):
    return bool(steps) and all(s["ok"] for s in steps.values())


def verdict(rows, direct_allowed, proxy_ok):
    """Qué falla, según lo que contestó: dns | red | tls | tor_panel | tor | sin_directo | bien.
    Basta con que una dirección conteste por un camino para dar ese camino por bueno."""
    tor_ok = any(_worked(r["tor"]) for r in rows)
    tried = [r["direct"] for r in rows if r["direct"]]
    if tor_ok:
        return "bien"                # la red y Tor van: si la búsqueda no conecta, es el Tor de la herramienta
    if tried and not any(_worked(d) for d in tried):
        last = [list(d)[-1] for d in tried]
        return "dns" if all(s == "dns" for s in last) else "tls" if all(s == "tls" for s in last) else "red"
    if not proxy_ok:
        return "tor_panel"           # sin el Tor del panel no se puede comparar
    return "tor" if tried else "sin_directo"


def run(addrs, direct_allowed, proxy):
    rows = [{"addr": addr, "parsed": parse(addr)} for addr in addrs]
    rows = [r for r in rows if r["parsed"]]
    proxy_ok = PR.tor_up(proxy)
    with futures.ThreadPoolExecutor(WORKERS) as pool:
        for r in rows:
            a = r["parsed"]
            r["d"] = pool.submit(direct, a) if direct_allowed and not a["onion"] else None
            r["t"] = pool.submit(by_tor, a, proxy) if proxy_ok else None
        out = [{"addr": r["addr"], "direct": r["d"].result() if r["d"] else None,
                "tor": r["t"].result() if r["t"] else None} for r in rows]
    return {"rows": out, "direct": direct_allowed, "tor_panel": proxy_ok, "verdict": verdict(out, direct_allowed, proxy_ok)}
