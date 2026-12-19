"""Página «Conexiones»: qué conexiones de red tiene el ASB, a quién, y si van por Tor.

Fuentes (todas locales; nada sale del equipo salvo la consulta opcional de la IP de internet):
- Sockets TCP del proceso del ASB: `ss` en Linux, `lsof` en macOS (los del propio usuario no necesitan root).
- Relés de Tor: el consenso que guarda arti en su caché (data/tor/cache/dir_blobs). Si la IP y el puerto
  remotos son los de un relé, esa conexión es de Tor.
- Servidores conocidos: los que salen en la configuración efectiva del ASB (nodo Monero, Electrum,
  puntos de encuentro, fuentes de precio…), resueltos por DNS.
"""
import ipaddress
import json
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import i18n

_C = {"LC_ALL": "C", "LANG": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin:/opt/homebrew/bin:/usr/local/bin"}


def _run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_C).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _split_hostport(s):
    """'1.2.3.4:443' / '[2a01::1]:443' / '*:9939' -> (host, port)."""
    m = re.match(r"^\[?([^\]]*?)\]?:(\d+|\*)$", s.strip())
    if not m:
        return s, None
    host = m.group(1).split("%")[0]
    return host, (int(m.group(2)) if m.group(2).isdigit() else None)


# ----------------------------------------------------------------- sockets ---
def sockets(pid):
    """Conexiones TCP establecidas del proceso: [(ip_local, puerto_local, ip_remota, puerto_remoto)]."""
    if not pid:
        return []
    out = []
    if sys.platform == "darwin":
        for ln in _run(["lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:ESTABLISHED", "-Fn"]).splitlines():
            if ln.startswith("n") and "->" in ln:
                a, b = ln[1:].split("->", 1)
                la, lp = _split_hostport(a)
                ra, rp = _split_hostport(b)
                out.append((la, lp, ra, rp))
        return out
    for ln in _run(["ss", "-tnpH", "state", "established"]).splitlines():
        if f"pid={pid}," not in ln:
            continue
        parts = ln.split()
        if len(parts) >= 4:
            la, lp = _split_hostport(parts[2])
            ra, rp = _split_hostport(parts[3])
            out.append((la, lp, ra, rp))
    return out


def listening(pid):
    """Puertos TCP en los que escucha el proceso: [(ip, puerto)]."""
    if not pid:
        return []
    out = set()
    if sys.platform == "darwin":
        for ln in _run(["lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"]).splitlines():
            if ln.startswith("n"):
                out.add(_split_hostport(ln[1:]))
    else:
        for ln in _run(["ss", "-tlnpH"]).splitlines():
            if f"pid={pid}," in ln:
                parts = ln.split()
                if len(parts) >= 4:
                    out.add(_split_hostport(parts[3]))
    return sorted(out, key=lambda x: (x[1] or 0, x[0]))


# --------------------------------------------------------------- relés Tor ---
_relays = {"key": None, "map": {}, "valid_after": None, "count": 0}


def tor_relays(dir_blobs):
    """{(ip, puerto): apodo} de los relés de los consensos que tiene arti en su caché (los junta todos:
    el más reciente puede ser parcial, y los relés de entrada suelen salir en los anteriores)."""
    try:
        files = sorted((f for f in Path(dir_blobs).glob("con_*") if f.is_file()), key=lambda f: f.stat().st_mtime)
    except OSError:
        files = []
    if not files:
        return _relays
    key = tuple((f.name, f.stat().st_mtime_ns) for f in files)
    if _relays["key"] == key:
        return _relays
    m, va = {}, None
    for f in files:
        last = None
        try:
            with open(f, errors="replace") as fh:
                for ln in fh:
                    if ln.startswith("r "):
                        # microdesc: r apodo identidad fecha hora IP puerto_or puerto_dir (8 campos)
                        # completo:  r apodo identidad resumen fecha hora IP puerto_or puerto_dir (9 campos)
                        p = ln.split()
                        i = 5 if len(p) == 8 else 6
                        if len(p) >= 8 and p[i + 1].isdigit():
                            last = p[1]
                            m[(p[i], int(p[i + 1]))] = last
                    elif ln.startswith("a [") and last:  # dirección IPv6 adicional del relé anterior
                        h, pt = _split_hostport(ln[2:].strip())
                        if pt:
                            m[(h, pt)] = last
                    elif ln.startswith("valid-after "):
                        va = max(va or "", ln.split(" ", 1)[1].strip())
        except OSError:
            continue
    _relays.update(key=key, map=m, valid_after=va, count=len(set(m.values())))
    return _relays


# ------------------------------------------------------- servidores conocidos ---
URL_RE = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.-]*)://(?:[^@/\s]*@)?(?P<host>\[[^\]]+\]|[^:/\s]+)(?::(?P<port>\d+))?", re.I)
MADDR_RE = re.compile(r"^/(?P<proto>ip4|ip6|dns|dns4|dns6)/(?P<host>[^/]+)/tcp/(?P<port>\d+)(?P<rest>/.*)?$")
DEFAULT_PORT = {"http": 80, "https": 443, "ws": 80, "wss": 443, "ssl": 50002, "tcp": 50001}


def _label(key):
    k = key.lower()
    if "daemon_url" in k:
        return i18n.tr("red.srv.cx.nodo_monero")
    if "electrum" in k:
        return "Electrum (Bitcoin)"
    if "rendezvous" in k:
        return i18n.tr("red.srv.cx.rendezvous")
    if "bitcoin_rpc" in k or k.startswith("bitcoin."):
        return "Bitcoin"
    if "price" in k:
        return i18n.tr("red.srv.cx.precio")
    return key.split(".")[-1]


def config_endpoints(flat):
    """[{label, key, host, port, scheme, onion}] a partir de la configuración efectiva aplanada {clave: valor}."""
    out = []
    for key, val in flat.items():
        if key.startswith("maker.price_ticker_") and key != "maker.price_ticker_validity_duration_secs":  # Configuraciones antiguas
            continue
        for v in (val if isinstance(val, list) else [val]):
            if not isinstance(v, str):
                continue
            m = URL_RE.match(v.strip())
            if m:
                host = m.group("host").strip("[]")
                port = int(m.group("port")) if m.group("port") else DEFAULT_PORT.get(m.group("scheme").lower())
                out.append({"label": _label(key), "key": key, "host": host, "port": port, "scheme": m.group("scheme").lower()})
                continue
            m = MADDR_RE.match(v.strip())
            if m and "listen" not in key and "external" not in key:
                out.append({"label": _label(key), "key": key, "host": m.group("host"), "port": int(m.group("port")),
                            "scheme": "wss" if "/wss" in (m.group("rest") or "") else "tcp"})
    for e in out:
        e["onion"] = e["host"].endswith(".onion")
    return out


_dns = {}
_dns_lock = threading.Lock()


def resolve(hosts, ttl=600):
    """{host: [ip, …]} con caché; resuelve en paralelo y no espera más de ~3 s."""
    now = time.time()
    todo = [h for h in hosts if h and not h.endswith(".onion") and (h not in _dns or now - _dns[h][0] > ttl)]

    def one(h):
        try:
            ips = sorted({ai[4][0].split("%")[0] for ai in socket.getaddrinfo(h, None, proto=socket.IPPROTO_TCP)})
        except OSError:
            ips = []
        with _dns_lock:
            _dns[h] = (time.time(), ips)

    ts = [threading.Thread(target=one, args=(h,), daemon=True) for h in todo]
    for t in ts:
        t.start()
    for t in ts:
        t.join(3)
    return {h: _dns.get(h, (0, []))[1] for h in hosts}


def is_private(ip):
    try:
        a = ipaddress.ip_address(ip)
        return (a.is_private or a.is_loopback or a.is_link_local) and not a.is_unspecified
    except ValueError:
        return False


def is_blackhole(ip):
    """0.0.0.0, ::, 127.x: lo que devuelve un DNS que bloquea un nombre."""
    try:
        a = ipaddress.ip_address(ip)
        return a.is_unspecified or a.is_loopback
    except ValueError:
        return False


# ------------------------------------------------------------- red del equipo ---
def network_info():
    info = {"hostname": socket.gethostname(), "ips": [], "gateway": None}
    if sys.platform == "darwin":
        cur = None
        for ln in _run(["ifconfig"]).splitlines():
            if ln and not ln[0].isspace():
                cur = ln.split(":")[0]
            m = re.match(r"\s+inet6? ([0-9a-f.:]+)", ln)
            if m and cur and not cur.startswith(("lo", "utun", "awdl", "llw", "bridge")):
                ip = m.group(1)
                if not ip.startswith("fe80"):
                    info["ips"].append({"iface": cur, "ip": ip})
        m = re.search(r"gateway: (\S+)", _run(["route", "-n", "get", "default"]))
        info["gateway"] = m.group(1) if m else None
    else:
        for ln in _run(["ip", "-o", "addr", "show", "scope", "global"]).splitlines():
            p = ln.split()
            if len(p) >= 4 and not p[1].startswith(("docker", "br-", "veth", "virbr")):
                info["ips"].append({"iface": p[1], "ip": p[3].split("/")[0]})
        m = re.search(r"default via (\S+)", _run(["ip", "route", "show", "default"]))
        info["gateway"] = m.group(1) if m else None
    return info


_pub = {"t": 0, "v": None}
OPENDNS = "DNS de OpenDNS"   # «vía»: se guarda así y panel.py lo enseña en el idioma del panel


def _opendns_myip(server="208.67.222.222", qtype=1):
    """Pregunta «myip.opendns.com» directamente al DNS de OpenDNS (por IP, sin pasar por el DNS de la red,
    que a veces bloquea los servicios de «cuál es mi IP»). Devuelve la IP con la que se sale a internet."""
    import os
    import struct
    qid = int.from_bytes(os.urandom(2), "big")
    q = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    q += b"".join(bytes([len(p)]) + p.encode() for p in "myip.opendns.com".split(".")) + b"\0" + struct.pack(">HH", qtype, 1)
    fam = socket.AF_INET6 if ":" in server else socket.AF_INET
    with socket.socket(fam, socket.SOCK_DGRAM) as s:
        s.settimeout(3)
        s.sendto(q, (server, 53))
        data = s.recv(512)
    rid, _fl, qd, an = struct.unpack(">HHHH", data[:8])
    if rid != qid or not an:
        return None
    i = 12
    for _ in range(qd):  # saltar la pregunta
        while data[i]:
            i += data[i] + 1
        i += 5
    for _ in range(an):
        i += 2 if data[i] & 0xC0 == 0xC0 else data.index(b"\0", i) + 1 - i
        t, _c, _ttl, ln = struct.unpack(">HHIH", data[i:i + 10])
        i += 10
        if t == qtype and ln in (4, 16):
            return socket.inet_ntop(socket.AF_INET if ln == 4 else socket.AF_INET6, data[i:i + ln])
        i += ln
    return None


def public_ip():
    """IP con la que el equipo sale a internet (solo si se pide). Primero api.ipify.org; si el DNS de la red
    bloquea ese nombre, se pregunta al DNS de OpenDNS por su IP."""
    if time.time() - _pub["t"] < 600 and _pub["v"]:
        return _pub["v"]
    res = {"via": None}
    for fam, url in (("ipv4", "https://api.ipify.org?format=json"), ("ipv6", "https://api6.ipify.org?format=json")):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "panel-asb"})
            with urllib.request.urlopen(req, timeout=6) as r:
                res[fam] = json.loads(r.read().decode()).get("ip")
                res["via"] = "api.ipify.org"
        except Exception:  # noqa: BLE001
            res[fam] = None
    if not res["ipv4"]:
        try:
            res["ipv4"] = _opendns_myip("208.67.222.222", 1)
            res["via"] = res["via"] or (OPENDNS if res["ipv4"] else None)
        except (OSError, ValueError, IndexError):
            pass
    if not res["ipv6"]:
        try:
            res["ipv6"] = _opendns_myip("2620:119:35::35", 28)
        except (OSError, ValueError, IndexError):
            pass
    res["t"] = int(time.time())
    _pub.update(t=time.time(), v=res)
    return res
