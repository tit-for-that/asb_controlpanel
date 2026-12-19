"""Red → Información: la conexión del servidor vista desde dentro y desde fuera (como ipleak.net).

- local_info(): red local del equipo, sin salir a internet: interfaces (`ip -j addr`), puertas de enlace
  (`ip -j route`), servidores DNS (/etc/resolv.conf, systemd-resolved) y DHCP (concesiones de
  systemd-networkd, dhclient o NetworkManager). Todo es «lo que se pueda»: el panel no corre como root.
- external(): solo al pulsar el botón. IP pública v4/v6 con su proveedor y país (ipleak.net) y los
  resolvedores DNS que ve ipleak.net al resolver nombres al azar. Sale por internet, NUNCA por Tor
  (se ignora cualquier proxy del entorno): lo que se quiere ver es la conexión directa.
- SPEED: test de conexión (latencia TCP, bajada y subida contra speed.cloudflare.com) en un hilo, de uno en uno.
"""
import calendar
import ipaddress
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.request
from glob import glob
from pathlib import Path

import i18n

_ENV = {"LC_ALL": "C", "LANG": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
UA = "panel-asb"
TIMEOUT = 10
EXT_TTL = 300  # caché de las comprobaciones externas (s)

# Sin proxies: aunque el entorno tenga HTTP(S)_PROXY/ALL_PROXY (p. ej. hacia Tor), esto sale directo.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _run(cmd, timeout=5):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_ENV)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _read(path):
    try:
        return Path(path).read_text(errors="replace")
    except OSError:
        return ""


def _json_list(text):
    try:
        v = json.loads(text or "[]")
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def is_private(ip):
    try:
        a = ipaddress.ip_address(str(ip).split("%")[0])
        return a.is_private or a.is_loopback or a.is_link_local
    except ValueError:
        return False


def _mask(prefix):
    try:
        return str(ipaddress.IPv4Network(f"0.0.0.0/{int(prefix)}").netmask)
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------- parsers ---
def parse_ip_addr(text):
    """Salida de `ip -j addr` -> [{name, index, state, mac, type, ipv4:[…], ipv6:[…]}] (sin lo ni veth*)."""
    out = []
    for it in _json_list(text):
        name = it.get("ifname") or ""
        if not name or name == "lo" or name.startswith("veth"):
            continue
        v4, v6 = [], []
        for a in it.get("addr_info") or []:
            ip, pl = a.get("local"), a.get("prefixlen")
            if not ip:
                continue
            e = {"ip": ip, "prefix": pl, "scope": a.get("scope"), "dynamic": bool(a.get("dynamic"))}
            lt = a.get("valid_life_time")
            if isinstance(lt, int) and 0 <= lt < 4294967295:
                e["valid_secs"] = lt
            if a.get("family") == "inet":
                e["mask"] = _mask(pl)
                v4.append(e)
            elif a.get("family") == "inet6":
                v6.append(e)
        out.append({"name": name, "index": it.get("ifindex"), "state": it.get("operstate"),
                    "mac": it.get("address") if it.get("link_type") == "ether" else None,
                    "type": it.get("link_type"), "mtu": it.get("mtu"), "ipv4": v4, "ipv6": v6})
    return out


def parse_routes(text):
    """Salida de `ip -j route` (o -6) -> rutas por defecto [{gateway, dev, protocol, metric}]."""
    out = []
    for r in _json_list(text):
        if r.get("dst") == "default" and (r.get("gateway") or r.get("dev")):
            out.append({"gateway": r.get("gateway"), "dev": r.get("dev"), "protocol": r.get("protocol"),
                        "metric": r.get("metric")})
    return out


STUBS = ("127.0.0.53", "127.0.0.54")


def parse_resolv(text):
    """resolv.conf -> {nameservers, search, stub}. stub: apunta al resolvedor local de systemd-resolved."""
    ns, search = [], []
    for ln in (text or "").splitlines():
        p = ln.split("#", 1)[0].split()
        if len(p) >= 2 and p[0] == "nameserver":
            ns.append(p[1])
        elif len(p) >= 2 and p[0] in ("search", "domain"):
            search += [s for s in p[1:] if s not in search]
    return {"nameservers": ns, "search": search, "stub": any(n in STUBS for n in ns)}


def parse_resolvectl_dns(text):
    """`resolvectl dns` -> [{link, servers}] («Global: …», «Link 2 (eth0): a b»)."""
    out = []
    for ln in (text or "").splitlines():
        m = re.match(r"^\s*(Global|Link \d+ \(([^)]+)\)):\s*(.*)$", ln)
        if m:
            servers = [s.split("#")[0] for s in m.group(3).split()]
            if servers:
                out.append({"link": m.group(2) or "global", "servers": servers})
    return out


def parse_networkd_lease(text):
    """Concesión de systemd-networkd (/run/systemd/netif/leases/N, CLAVE=valor)."""
    d = {}
    for ln in (text or "").splitlines():
        k, sep, v = ln.partition("=")
        if sep and not ln.lstrip().startswith("#"):
            d[k.strip()] = v.strip()
    if not d.get("ADDRESS"):
        return None
    try:
        life = int(d.get("LIFETIME", ""))
    except ValueError:
        life = None
    return {"address": d.get("ADDRESS"), "router": (d.get("ROUTER") or "").split()[0] if d.get("ROUTER") else None,
            "server": d.get("SERVER_ADDRESS"), "dns": (d.get("DNS") or "").split(), "lifetime": life,
            "domain": d.get("DOMAINNAME")}


def parse_dhclient_leases(text):
    """dhclient.leases -> {interfaz: última concesión {address, router, server, dns, expires}}."""
    out = {}
    for block in re.findall(r"lease\s*\{(.*?)\}", text or "", re.S):
        def opt(name):
            m = re.search(rf"^\s*option {name} ([^;]+);", block, re.M)
            return m.group(1).strip().strip('"') if m else None
        iface = re.search(r'interface "([^"]+)"', block)
        addr = re.search(r"^\s*fixed-address ([^;]+);", block, re.M)
        exp = re.search(r"^\s*expire \d+ (\d{4})/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d);", block, re.M)
        expires = None
        if exp:
            expires = calendar.timegm(tuple(int(x) for x in exp.groups()) + (0, 0, 0))
        out[iface.group(1) if iface else "?"] = {
            "address": addr.group(1).strip() if addr else None,
            "router": (opt("routers") or "").split(",")[0].strip() or None,
            "server": opt("dhcp-server-identifier"),
            "dns": [s.strip() for s in (opt("domain-name-servers") or "").split(",") if s.strip()],
            "expires": expires, "lifetime": int(opt("dhcp-lease-time")) if (opt("dhcp-lease-time") or "").isdigit() else None,
        }
    return out


def parse_nmcli_dhcp4(text):
    """`nmcli -t -f GENERAL.DEVICE,DHCP4 device show` -> {dispositivo: {address, router, server, dns, expires, lifetime}}."""
    out, dev = {}, None
    for ln in (text or "").splitlines():
        if ln.startswith("GENERAL.DEVICE:"):
            dev = ln.split(":", 1)[1].strip()
            continue
        m = re.match(r"^DHCP4\.OPTION\[\d+\]:(\w+) = (.*)$", ln)
        if m and dev:
            out.setdefault(dev, {})[m.group(1)] = m.group(2).strip()
    res = {}
    for dev, o in out.items():
        def num(k):
            return int(o[k]) if o.get(k, "").isdigit() else None
        res[dev] = {"address": o.get("ip_address"), "router": (o.get("routers") or "").split()[0] if o.get("routers") else None,
                    "server": o.get("dhcp_server_identifier"), "dns": (o.get("domain_name_servers") or "").split(),
                    "expires": num("expiry"), "lifetime": num("dhcp_lease_time")}
    return res


# ------------------------------------------------------------- red local ---
def _dhcp(ifaces, routes):
    """{interfaz: {dhcp: True/False/None, fuente, servidor, router, dns, expires, lifetime}}."""
    nm = parse_nmcli_dhcp4(_run(["nmcli", "-t", "-f", "GENERAL.DEVICE,DHCP4", "device", "show"])) if _which("nmcli") else {}
    dh = {}
    for f in glob("/var/lib/dhcp/dhclient*.leases") + glob("/var/lib/dhclient/*.lease*") + glob("/var/lib/dhcp/*.leases"):
        for k, v in parse_dhclient_leases(_read(f)).items():
            dh.setdefault(k, v)
    by_proto = {r["dev"]: r.get("protocol") for r in routes}
    res = {}
    now = int(time.time())
    for it in ifaces:
        name, info = it["name"], None
        f = Path(f"/run/systemd/netif/leases/{it.get('index')}")
        lease = parse_networkd_lease(_read(f)) if it.get("index") is not None else None
        if lease:
            info = dict(lease, source="systemd-networkd")
            if lease.get("lifetime"):
                try:
                    info["expires"] = int(f.stat().st_mtime) + lease["lifetime"]
                except OSError:
                    pass
        elif nm.get(name) and nm[name].get("address"):
            info = dict(nm[name], source="NetworkManager")
        elif dh.get(name) and dh[name].get("address"):
            info = dict(dh[name], source="dhclient")
        dyn4 = [a for a in it["ipv4"] if a.get("dynamic")]
        if info:
            info["dhcp"] = True
        elif dyn4 or by_proto.get(name) == "dhcp":
            info = {"dhcp": True, "source": i18n.tr("red.srv.info.dhcp_kernel"), "router": None, "server": None, "dns": []}
            if dyn4 and dyn4[0].get("valid_secs") is not None:
                info["expires"] = now + dyn4[0]["valid_secs"]
        elif it["ipv4"]:
            info = {"dhcp": False, "source": i18n.tr("red.srv.info.ipv4_fija")}
        else:
            info = {"dhcp": None}
        if info.get("dhcp") and not info.get("expires") and dyn4 and dyn4[0].get("valid_secs") is not None:
            info["expires"] = now + dyn4[0]["valid_secs"]
        res[name] = info
    return res


def _which(cmd):
    return any(os.access(os.path.join(d, cmd), os.X_OK) for d in _ENV["PATH"].split(":"))


def dns_config():
    """Servidores DNS configurados. Si resolv.conf apunta a systemd-resolved (127.0.0.53), los de verdad."""
    rc = parse_resolv(_read("/etc/resolv.conf"))
    res = {"resolv_conf": rc["nameservers"], "search": rc["search"], "stub": rc["stub"], "upstream": [], "servers": []}
    if rc["stub"]:
        links = parse_resolvectl_dns(_run(["resolvectl", "dns"])) if _which("resolvectl") else []
        if links:
            res["upstream"] = links
            res["upstream_source"] = "resolvectl"
        else:
            up = parse_resolv(_read("/run/systemd/resolve/resolv.conf"))["nameservers"]
            if up:
                res["upstream"] = [{"link": "global", "servers": up}]
                res["upstream_source"] = "/run/systemd/resolve/resolv.conf"
    seen = []
    for s in [s for lk in res["upstream"] for s in lk["servers"]] or [n for n in rc["nameservers"] if n not in STUBS]:
        if s not in seen:
            seen.append(s)
    res["servers"] = seen
    return res


def local_info():
    """Red local del equipo (nada sale a internet)."""
    ifaces = parse_ip_addr(_run(["ip", "-j", "addr"]))
    gw4 = parse_routes(_run(["ip", "-j", "route", "show", "default"]))
    gw6 = parse_routes(_run(["ip", "-j", "-6", "route", "show", "default"]))
    dhcp = _dhcp(ifaces, gw4)
    for it in ifaces:
        it["dhcp"] = dhcp.get(it["name"])
    main = next((it for it in ifaces if gw4 and it["name"] == gw4[0]["dev"]), None) \
        or next((it for it in ifaces if it["ipv4"] and it["state"] == "UP"), None)
    return {"t": int(time.time()), "hostname": socket.gethostname(), "fqdn": socket.getfqdn(),
            "interfaces": ifaces, "gateways4": gw4, "gateways6": gw6, "dns": dns_config(),
            "main": main["name"] if main else None, "available": bool(ifaces)}


# --------------------------------------------------- comprobaciones externas ---
def _get(url, timeout=TIMEOUT, data=None, headers=None):
    """GET/POST directo (sin proxy). Devuelve el cuerpo en bytes."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with _OPENER.open(req, timeout=timeout) as r:
        return r.read()


def _get_json(url, timeout=TIMEOUT):
    v = json.loads(_get(url, timeout).decode("utf-8", "replace"))
    if not isinstance(v, dict):
        raise ValueError(i18n.tr("red.srv.info.respuesta_inesperada"))
    return v


def _geo(d):
    asn = d.get("as_number")
    return {"ip": d.get("ip") or d.get("query_text"), "isp": d.get("isp_name"), "asn": f"AS{asn}" if asn else None,
            "country": d.get("country_name"), "country_code": d.get("country_code"),
            "region": d.get("region_name"), "city": d.get("city_name")}


def _err(e):
    s = str(getattr(e, "reason", None) or e) or e.__class__.__name__
    return s[:160]


def lookup(ip):
    """Proveedor y país de una IP (ipleak.net)."""
    try:
        g = _geo(_get_json(f"https://ipleak.net/json/{ip}"))
        g["ip"] = ip
        return g
    except Exception as e:  # noqa: BLE001
        return {"ip": ip, "error": _err(e)}


def public_ip():
    """IP pública v4 y v6 con proveedor/país. v4: ipv4.ipleak.net y, si no, el /cdn-cgi/trace de 1.1.1.1 (sin DNS)."""
    res = {}
    try:
        res["ipv4"] = dict(_geo(_get_json("https://ipv4.ipleak.net/json/")), via="ipleak.net")
    except Exception as e:  # noqa: BLE001
        err = _err(e)
        try:
            txt = _get("https://1.1.1.1/cdn-cgi/trace").decode("utf-8", "replace")
            ip = re.search(r"^ip=(\S+)$", txt, re.M).group(1)
            g = lookup(ip)
            res["ipv4"] = dict(g, via="1.1.1.1 (Cloudflare)" + (" + ipleak.net" if not g.get("error") else ""))
        except Exception as e2:  # noqa: BLE001
            res["ipv4"] = {"ip": None, "error": f"{err}; 1.1.1.1: {_err(e2)}"}
    try:
        res["ipv6"] = dict(_geo(_get_json("https://ipv6.ipleak.net/json/")), via="ipleak.net")
    except Exception as e:  # noqa: BLE001
        res["ipv6"] = {"ip": None, "error": _err(e)}
    return res


def dns_leak(rounds=3):
    """Resolvedores DNS que ve ipleak.net: resuelve <40 hex al azar>.ipleak.net y pregunta qué IPs hicieron la consulta."""
    seen, errors = {}, []
    lock = threading.Lock()

    def one():
        try:
            d = _get_json(f"https://{os.urandom(20).hex()}.ipleak.net/dnsdetection/", timeout=15)
            with lock:
                for ip, n in (d.get("ip") or {}).items():
                    seen[ip] = seen.get(ip, 0) + (n if isinstance(n, int) else 1)
        except Exception as e:  # noqa: BLE001
            with lock:
                errors.append(_err(e))

    ts = [threading.Thread(target=one, daemon=True) for _ in range(rounds)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    ips = sorted(seen, key=lambda k: -seen[k])[:8]
    out = []
    for ip in ips:
        g = lookup(ip)
        g["queries"] = seen[ip]
        out.append(g)
    return {"resolvers": out, "rounds": rounds, "errors": errors,
            "error": None if out else (errors[0] if errors else i18n.tr("red.srv.info.sin_consultas"))}


def dns_verdict(configured, resolvers):
    """Compara los DNS configurados con los que se ven desde fuera -> {level, text}."""
    seen = [r["ip"] for r in resolvers if r.get("ip")]
    if not seen:
        return {"level": "warn", "text": i18n.tr("red.srv.info.dns_sin_ver")}
    pub_conf = [c for c in configured if not is_private(c)]
    if pub_conf and all(ip in pub_conf for ip in seen):
        return {"level": "ok", "text": i18n.tr("red.srv.info.dns_ok")}
    if configured and not pub_conf:
        return {"level": "info", "text": i18n.tr("red.srv.info.dns_local")}
    isps = sorted({r.get("isp") for r in resolvers if r.get("isp")})
    if isps:
        return {"level": "warn", "text": i18n.tr("red.srv.info.dns_otros_isp", isps=", ".join(isps))}
    return {"level": "warn", "text": i18n.tr("red.srv.info.dns_otros")}


_ext = {"t": 0, "v": None}
_ext_lock = threading.Lock()


def external(force=False):
    """IP pública + fuga de DNS, con caché de 5 min. Una sola comprobación a la vez."""
    with _ext_lock:
        if not force and _ext["v"] and time.time() - _ext["t"] < EXT_TTL:
            v = _ext["v"]   # el veredicto, en el idioma de ahora (se guardó en el de entonces)
            dns = dict(v["dns"], verdict=dns_verdict(v["dns"].get("configured") or [], v["dns"].get("resolvers") or []))
            return dict(v, dns=dns, cached=True)
        pub = {}
        th = threading.Thread(target=lambda: pub.update(public_ip()), daemon=True)
        th.start()
        dns = dns_leak()
        th.join(40)
        configured = dns_config()["servers"]
        dns["configured"] = configured
        dns["verdict"] = dns_verdict(configured, dns["resolvers"])
        v = {"t": int(time.time()), "ipv4": pub.get("ipv4") or {"ip": None, "error": i18n.tr("red.srv.info.sin_respuesta")},
             "ipv6": pub.get("ipv6") or {"ip": None, "error": i18n.tr("red.srv.info.sin_respuesta")}, "dns": dns,
             "services": ["ipleak.net", "1.1.1.1 (solo si ipleak.net no responde)"]}
        _ext.update(t=time.time(), v=v)
        return dict(v, cached=False)


# ---------------------------------------------------------- test de conexión ---
SPEED_HOST = "speed.cloudflare.com"
LAT_TARGETS = (("1.1.1.1", 443), ("8.8.8.8", 443), (SPEED_HOST, 443))
MB = 1_000_000


def tcp_ms(ip, port, timeout=3):
    t0 = time.perf_counter()
    with socket.create_connection((ip, port), timeout=timeout):
        return (time.perf_counter() - t0) * 1000


def latency(targets=LAT_TARGETS, tries=3):
    out = []
    for host, port in targets:
        e = {"host": host, "port": port}
        try:
            ip = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]  # fuera del tiempo medido
            e["ip"] = ip
            ms = []
            for _ in range(tries):
                try:
                    ms.append(tcp_ms(ip, port))
                except OSError as ex:
                    e["error"] = _err(ex)
            if ms:
                e.update(min=round(min(ms), 1), avg=round(sum(ms) / len(ms), 1), ok=len(ms), tries=tries)
        except OSError as ex:
            e["error"] = _err(ex)
        out.append(e)
    return out


def download(limit_s=10, sizes=(5 * MB, 25 * MB, 25 * MB)):
    """Bajada en Mbps: va pidiendo trozos hasta que pasan limit_s (corta a medias el último)."""
    total, secs, start = 0, 0.0, time.perf_counter()
    for n in sizes:
        if time.perf_counter() - start >= limit_s:
            break
        req = urllib.request.Request(f"https://{SPEED_HOST}/__down?bytes={n}", headers={"User-Agent": UA})
        with _OPENER.open(req, timeout=TIMEOUT) as r:
            t0 = time.perf_counter()
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if time.perf_counter() - start >= limit_s:
                    break
            secs += time.perf_counter() - t0
    if not total or secs <= 0:
        raise RuntimeError(i18n.tr("red.srv.info.nada_bajado"))
    return {"mbps": round(total * 8 / secs / MB, 2), "bytes": total, "secs": round(secs, 2)}


def upload(limit_s=10, first=1 * MB, max_each=10 * MB, max_total=15 * MB):
    """Subida en Mbps: un primer envío pequeño y los siguientes del tamaño que quepa en el tiempo que queda."""
    total, secs, start, n = 0, 0.0, time.perf_counter(), first
    while n >= 128 * 1024 and total < max_total:
        body = os.urandom(n)
        t0 = time.perf_counter()
        _get(f"https://{SPEED_HOST}/__up", timeout=limit_s + 5, data=body,
             headers={"Content-Type": "application/octet-stream"})
        dt = time.perf_counter() - t0
        total += n
        secs += dt
        left = limit_s - (time.perf_counter() - start)
        if left < 1:
            break
        n = int(min(max_each, max_total - total, n / max(dt, 1e-3) * left * 0.7))
    if not total or secs <= 0:
        raise RuntimeError(i18n.tr("red.srv.info.nada_subido"))
    return {"mbps": round(total * 8 / secs / MB, 2), "bytes": total, "secs": round(secs, 2)}


def run_test(progress=lambda phase: None):
    res = {}
    for key, fn in (("latency", latency), ("download", download), ("upload", upload)):
        progress(key)
        try:
            res[key] = fn()
        except Exception as e:  # noqa: BLE001
            res[key] = {"error": _err(e)}
    return res


class SpeedTest:
    """Un test a la vez en un hilo; guarda el último resultado en memoria."""

    def __init__(self, runner=run_test):
        self.runner = runner
        self._lock = threading.Lock()
        self._st = {"running": False, "phase": None, "started": None, "finished": None, "result": None, "error": None}

    def status(self):
        with self._lock:
            return dict(self._st)

    def start(self):
        with self._lock:
            if self._st["running"]:
                return {"ok": False, "running": True, "message": i18n.tr("red.srv.info.test_en_curso")}
            self._st.update(running=True, phase="start", started=int(time.time()), error=None)
        threading.Thread(target=self._work, daemon=True, name="red-speedtest").start()
        return {"ok": True, "running": True}

    def _phase(self, p):
        with self._lock:
            self._st["phase"] = p

    def _work(self):
        res, err = None, None
        try:
            res = self.runner(progress=self._phase)
        except Exception as e:  # noqa: BLE001
            err = _err(e)
        with self._lock:
            self._st.update(running=False, phase=None, finished=int(time.time()),
                            result=res if res is not None else self._st["result"], error=err)


SPEED = SpeedTest()
