"""Cripto-nodo: lee el JSON de un nodo propio (http://<ip>:8090/api/nodos.json) y saca de él los exploradores de
bloques, el servidor Electrum y el nodo Monero.

Lo usan el panel (Configuración → Nodo-cripto) y el asistente de alta (deploy/firstboot.py, que lo
carga suelto): solo biblioteca estándar y nada de textos, los errores llevan su clave (panelcfg.cn.err.*).
Lo leído se guarda en panel/cripto-nodo.json: {"url": lo escrito, "leido": segundos, "datos": el JSON}.
"""
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

VERSION = 1
PORT, PATH = 8090, "/api/nodos.json"
PRICES = "prices.json"   # los precios, junto al anterior (precios.py)
MAX_BYTES = 64 * 1024
TIMEOUT = 5       # segundos sin recibir nada
DEADLINE = 12     # y en total
CHAINS = ("bitcoin", "monero", "knots", "ethereum")   # knots y ethereum: solo se enseñan
COINS = {"btc": "bitcoin", "xmr": "monero"}
NETWORKS = {"main": "mainnet", "test": "testnet", "stage": "stagenet"}
_HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9._-]{0,251}[A-Za-z0-9])?")
_ROOT = re.compile(r"https?://[^\s\"'<>\\`{}?#@]{1,190}")
_PATH = re.compile(r"[A-Za-z0-9._~-]+(/[A-Za-z0-9._~-]+)*")


class CriptoError(ValueError):
    """key: clave del texto (panelcfg.cn.err.<key>) y params, sus marcadores."""

    def __init__(self, key, **params):
        super().__init__(key)
        self.key, self.params = key, params


def _dict(v):
    return v if isinstance(v, dict) else {}


def _text(v, size=80):
    """Un dato del JSON como texto corto de una línea, o None."""
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        return None
    return "".join(c for c in str(v) if c.isprintable()).strip()[:size] or None


def _host(v):
    """Host limpio (IPv6 entre corchetes), o None."""
    v = str(v or "").strip().strip("[]")
    try:
        return f"[{v}]" if ipaddress.ip_address(v).version == 6 else v
    except ValueError:
        return v if _HOST.fullmatch(v) else None


def _port(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 65535 else None


def address(value):
    """Lo escrito → la URL del JSON. Una IP o un host van a http://<ip>:8090/api/nodos.json; una URL con ruta, tal cual."""
    v = str(value or "").strip()
    if not v:
        raise CriptoError("falta")
    if len(v) > 300 or any(c.isspace() or not c.isprintable() for c in v):
        raise CriptoError("direccion")
    full = "://" in v
    if not full and v.count(":") > 1 and not v.startswith("["):   # IPv6 suelta
        v = f"[{v}]"
    try:
        u = urlsplit(v if full else "http://" + v)
        host, port = _host(u.hostname), u.port
    except ValueError:
        raise CriptoError("direccion") from None
    if u.scheme not in ("http", "https") or not host or u.username is not None or u.fragment:
        raise CriptoError("direccion")
    if full and u.path not in ("", "/"):
        return v
    return f"{u.scheme}://{host}:{port or PORT}" + (PATH if u.path in ("", "/") else u.path) + (f"?{u.query}" if u.query else "")


def prices_url(value):
    """La URL de los precios del mismo nodo: la de nodos.json con prices.json al final."""
    return urljoin(address(value), PRICES)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download(url, limit=MAX_BYTES):
    """Descarga un JSON (sin proxy ni redirecciones, con tamaño y tiempo máximos) y lo devuelve sin comprobar."""
    # El certificado del cripto-nodo suele ser propio. Por http tampoco habría comprobación, y lo leído se revisa antes de usarlo.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                                         urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    end, body = time.monotonic() + DEADLINE, b""
    try:
        with opener.open(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=TIMEOUT) as r:
            while chunk := r.read1(16384):
                body += chunk
                if len(body) > limit:
                    raise CriptoError("grande", url=url)
                if time.monotonic() > end:
                    raise CriptoError("tiempo", url=url)
    except urllib.error.HTTPError as e:
        e.close()
        raise CriptoError("no_404" if e.code == 404 else "redirige" if 300 <= e.code < 400 else "http",
                          url=url, code=e.code) from None
    except (OSError, http.client.HTTPException, ValueError) as e:
        if isinstance(e, CriptoError):
            raise
        why = getattr(e, "reason", e)
        raise CriptoError("tiempo" if isinstance(why, TimeoutError) else "dns" if isinstance(why, socket.gaierror)
                          else "rechazada" if isinstance(why, ConnectionRefusedError) else "sin_respuesta", url=url) from None
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise CriptoError("no_json", url=url) from None


def fetch(value):
    """El JSON de los nodos (nodos.json), ya comprobado."""
    return check(download(address(value)))


def check(doc):
    """El JSON es de un cripto-nodo y de un formato conocido, o CriptoError."""
    if not isinstance(doc, dict) or "version" not in doc or not any(isinstance(doc.get(c), dict) for c in COINS.values()):
        raise CriptoError("no_cripto")
    if doc["version"] != VERSION or isinstance(doc["version"], bool):
        raise CriptoError("version", version=_text(doc["version"], 20) or "?")
    return doc


def _template(value, placeholder):
    """«https://ip/btc/tx/{txid}» → «https://ip/btc/tx», o None si no acaba en su marcador."""
    end = "/{" + placeholder + "}"
    if not isinstance(value, str) or not value.endswith(end) or not _ROOT.fullmatch(value[:-len(end)]):
        return None
    return value[:-len(end)]


def explorer(links, coin):
    """Las plantillas de un explorador → {"root", "tx"[, "address"]} del panel (raíz y ruta de cada enlace), o None."""
    links = _dict(links)
    tx, addr = _template(links.get("tx"), "txid"), _template(links.get("direccion"), "direccion")
    if not tx:
        return None
    web = links.get("web").rstrip("/") if isinstance(links.get("web"), str) else ""
    root = web if web and tx.startswith(web + "/") else tx.rsplit("/", 1)[0]
    out = {"root": root, "tx": tx[len(root) + 1:]}
    if coin == "btc":   # en Monero no hay enlaces de dirección
        out["address"] = addr[len(root) + 1:] if addr and addr.startswith(root + "/") else "address"
    try:
        ok = bool(urlsplit(root).hostname) and all(len(p) <= 60 and _PATH.fullmatch(p) and not {".", ".."} & set(p.split("/"))
                                                    for k, p in out.items() if k != "root")
    except ValueError:
        ok = False
    return out if ok else None


def view(doc, networks):
    """Lo que se enseña y se puede aplicar. networks: {"btc": red, "xmr": red} del atomic_xmr.
    warnings: [{"code", "coin", …}]; blocked: monedas de otra red, de las que no se aplica nada."""
    node, tls = _dict(doc.get("nodo")), _dict(doc.get("tls"))
    chains, warnings, blocked = {}, [], []
    for name in CHAINS:
        c = doc.get(name)
        if isinstance(c, dict):
            net = (_text(c.get("red"), 20) or "").lower()
            blocks = c.get("bloques")
            chains[name] = {"active": c.get("activo") is not False, "network": NETWORKS.get(net, net) or None,
                            "synced": c["sincronizado"] if isinstance(c.get("sincronizado"), bool) else None,
                            "blocks": blocks if isinstance(blocks, int) and not isinstance(blocks, bool) else None}
    for coin, name in COINS.items():
        c, mine = chains.get(name), str(networks.get(coin) or "mainnet").lower()
        if c is None:
            warnings.append({"code": "falta", "coin": coin})
            continue
        if c["network"] is None:
            warnings.append({"code": "sin_red", "coin": coin})
        elif c["network"] != mine:
            blocked.append(coin)
            warnings.append({"code": "otra_red", "coin": coin, "network": c["network"], "mine": mine})
        if not c["active"]:
            warnings.append({"code": "inactivo", "coin": coin})
        elif c["synced"] is False:
            warnings.append({"code": "no_sync", "coin": coin})
    btc, xmr = _dict(doc.get("bitcoin")), _dict(doc.get("monero"))
    explorers = {}
    for scheme in ("https", "http"):
        for coin, name in COINS.items():
            ex = explorer(_dict(_dict(doc.get(name)).get("explorador")).get(scheme), coin)
            if ex and coin not in blocked:
                explorers.setdefault(scheme, {})[coin] = ex
    # Electrum: por tcp si lo hay. Con ssl:// el atomic_xmr rechaza un certificado propio, que es lo normal en casa.
    el, electrum = _dict(btc.get("electrum")), None
    host = _host(el.get("host"))
    if host and "btc" not in blocked:
        for scheme, port in (("tcp", _port(el.get("puerto_tcp"))), ("ssl", _port(el.get("puerto_ssl")))):
            if port and not electrum:
                electrum = f"{scheme}://{host}:{port}"
    rpc, monero = _dict(xmr.get("rpc")), None
    if "xmr" not in blocked and isinstance(rpc.get("url"), str):
        try:
            u = urlsplit(rpc["url"].strip())
            if u.scheme in ("http", "https") and _host(u.hostname) and u.username is None and u.path in ("", "/") and not u.query:
                monero = f"{u.scheme}://{_host(u.hostname)}" + (f":{u.port}" if u.port else "")
        except ValueError:
            pass
    if monero and rpc.get("requiere_password") is True:
        warnings.append({"code": "clave", "coin": "xmr"})
        monero = None
    fp = _text(tls.get("sha256"), 100)
    return {"name": _text(node.get("nombre")), "ip": _text(node.get("ip")), "chains": chains,
            "tls": {"sha256": fp, "expires": _text(tls.get("caduca"), 40)} if fp else None,
            "explorers": explorers, "scheme": "https" if "https" in explorers and (fp or "http" not in explorers) else
            "http" if explorers.get("http") else None,
            "electrum": electrum, "monero": monero, "warnings": warnings, "blocked": blocked}


def usable(v, coin):
    """¿El nodo de esa moneda sirve ahora (activo, sincronizado o sin decirlo, y de la misma red)?"""
    c = v["chains"].get(COINS[coin])
    return bool(c and c["active"] and c["synced"] is not False and coin not in v["blocked"])


def _flat(obj, prefix=""):
    out = {}
    for k, v in obj.items():
        name = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, name + "."))
        else:
            out[name] = v
    return out


def changes(old, new, limit=30):
    """Diferencias entre dos lecturas, sin lo que cambia solo (fechas y altura) ni lo que no se usa."""
    def pick(d):
        d = {k: v for k, v in _dict(d).items() if k in ("version", "nodo", "tls", *COINS.values())}
        return {k: v for k, v in _flat(d).items() if not k.endswith(".bloques")}
    a, b = pick(old), pick(new)

    def show(d, k):
        return (_text(d[k], 120) if not isinstance(d[k], bool) else str(d[k]).lower()) if d.get(k) is not None else None
    return [{"key": k[:80], "old": show(a, k), "new": show(b, k)} for k in sorted({*a, *b}) if a.get(k) != b.get(k)][:limit]


def record(url, doc):
    return {"url": str(url).strip(), "leido": int(time.time()), "datos": doc}
