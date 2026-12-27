"""Precios de BTC y XMR en euros (CoinGecko) para la pestaña Precios de Mercado.

- Se piden por el Tor del panel (SOCKS5: ASB_PANEL_TOR, o 127.0.0.1:9052 en el paquete LXC/Docker y 127.0.0.1:9050 en
  una instalación a mano; ver tor_panel.py) si está en marcha; si no, directamente.
- Cada 20 min (por defecto; se cambia en Estado → Precios → Configuración, mínimo 1 min) los datos de mercado (precio, cambio 24 h / 7 d, máximo y mínimo 24 h, capitalización, volumen,
  máximo histórico) y cada 6 h la gráfica de 7 días. La primera vez, además, un año de historial diario.
- Todo se guarda en la base de datos del panel (tabla prices): el historial no se pierde y crece sin límite.
- XMR/BTC no lo da CoinGecko directamente: es XMR/EUR ÷ BTC/EUR.
- Para ASB se publica el último par completo en un archivo privado junto al config.toml (coingecko-price.json:
  sats_per_xmr, observed_at y source). El ASB no pide precios: solo lee ese archivo.
- URL de precio propia (Estado → Precios → Configuración; antes maker.get_price_url del ASB): si está puesta, el panel
  la consulta cada «every» segundos (900 por defecto; 30 s después de un fallo) y publica lo que da en vez de
  CoinGecko. Devuelve el mismo JSON que antes aceptaba el ASB: {"sats_per_xmr": N, "observed_at": unix}, como mucho
  4 KB, sin redirecciones. Va por Tor si está en marcha (directa a la red local y a localhost); las .onion, solo por Tor.
- Nodo-cripto (Configuración → Nodo-cripto): si hay uno, todos los precios salen de él y no se pide nada a nadie más. Se
  lee su /api/prices.json, directo y sin Tor: trae lo que da cada exchange y cada swap. El precio del atomic_xmr es el de
  la primera fuente del nodo, en el orden elegido, con un precio reciente (node_picks, _node_use). Si no hay ninguna, se
  sigue con el último hasta que caduca para el atomic_xmr, y se avisa. Al dejar de usar el nodo vuelven las fuentes
  propias, con la configuración que tenían.
- Los swaps del nodo cotizan distinto en cada dirección (la comisión va en contra en las dos). Se elige una para todos
  (SWAP_DIRS): lo que dan por 1 XMR, o 1 ÷ los XMR que dan por 1 BTC. Si un swap no la trae, no tiene precio: nunca se
  usa la otra en su lugar (_swap_row).
- Estado → Precios: más fuentes de XMR/BTC (Kraken, Wagyu, ChangeNOW; ninguna pide clave), cada 5 min por defecto
  (intervalo de cada una en INTERVALS) mientras estén activadas y por la misma ruta que CoinGecko. El atomic_xmr usa la primera fuente de la lista (la URL propia, si la hay,
  y luego CoinGecko, por defecto) que tenga un precio reciente; si falla o se queda vieja, la siguiente. El archivo se
  sigue llamando coingecko-price.json; su «source» dice de qué fuente es.
"""
import base64
import ipaddress
import calendar
import http.client
import tempfile
import json
import math
import os
import re
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from decimal import ROUND_HALF_EVEN, Decimal

import criptonodo as CN
import i18n


def _tr(key, **kw):
    """Texto que se ve en la web (Estado → Precios, Mercado), en el idioma del panel: claves precios.srv.*."""
    return i18n.tr("precios.srv." + key, **kw)

API_HOST = "api.coingecko.com"
COINS = {"btc": "bitcoin", "xmr": "monero"}
VS = "eur"
MARKETS_EVERY = 1200         # a CoinGecko, cada 20 min (lo pidió ismael)
CHARTS_EVERY = 6 * 3600
BACKFILL_DAYS = 365          # lo máximo que da la API pública
FORCE_MIN = 30               # «Actualizar» no pide a CoinGecko más de una vez cada 30 s
RANGES = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "1y": 365 * 86400, "all": None}
MAX_POINTS = 400             # puntos por serie que se mandan a la página
UA = "Mozilla/5.0"           # genérico: no se manda nada que identifique el nodo
SAT = Decimal("0.00000001")
URL_EVERY = 900              # la URL de precio propia, cada 15 min por defecto (como hacía el ASB)
URL_EVERY_MIN, URL_EVERY_MAX = 10, 86400
URL_RETRY = 30               # tras un fallo, se reintenta a los 30 s
URL_MAX_BYTES = 4096


class FetchError(Exception):
    def __init__(self, msg, retry_after=None):
        super().__init__(msg)
        self.retry_after = retry_after


def tor_proxy():
    """El SOCKS del Tor del panel: ASB_PANEL_TOR o, por defecto, el programa tor del paquete LXC/Docker (Supervisor,
    127.0.0.1:9052, ver tor_panel.py) o el tor del sistema (127.0.0.1:9050) en una instalación a mano."""
    default = "127.0.0.1:9052" if os.environ.get("ASB_SERVICE_MANAGER") == "supervisor" else "127.0.0.1:9050"
    v = os.environ.get("ASB_PANEL_TOR", default).strip()
    if not v or v.lower() in ("0", "no", "off"):
        return None
    host, _, port = v.rpartition(":")
    try:
        return (host or "127.0.0.1", int(port))
    except ValueError:
        return None


def _recv(s, n):
    buf = b""
    while len(buf) < n:
        c = s.recv(n - len(buf))
        if not c:
            raise FetchError(_tr("err.proxy_cerro"))
        buf += c
    return buf


def socks5_connect(proxy, host, port, timeout=40):
    """Conexión TCP a host:port a través de un proxy SOCKS5 (el nombre lo resuelve Tor, no el sistema)."""
    s = socket.create_connection(proxy, timeout=timeout)
    try:
        s.sendall(b"\x05\x01\x00")
        if _recv(s, 2) != b"\x05\x00":
            raise FetchError(_tr("err.proxy_no_acepta"))
        h = host.encode("idna")
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(h)]) + h + struct.pack(">H", port))
        rep = _recv(s, 4)
        if rep[1] != 0:
            raise FetchError(_tr("err.tor_no_llega", host=host, code=rep[1]))
        skip = {1: 4, 4: 16}.get(rep[3])
        if skip is None:
            skip = _recv(s, 1)[0]
        _recv(s, skip + 2)
        return s
    except BaseException:
        s.close()
        raise


def tor_up(proxy):
    if not proxy:
        return False
    try:
        socket.create_connection(proxy, timeout=2).close()
        return True
    except OSError:
        return False


def get_json(path, proxy=None, timeout=40):
    ctx = ssl.create_default_context()
    raw = socks5_connect(proxy, API_HOST, 443, timeout) if proxy else socket.create_connection((API_HOST, 443), timeout=timeout)
    try:
        conn = http.client.HTTPSConnection(API_HOST, 443, timeout=timeout, context=ctx)
        conn.sock = ctx.wrap_socket(raw, server_hostname=API_HOST)
        conn.request("GET", path, headers={"Accept": "application/json", "User-Agent": UA})
        r = conn.getresponse()
        body = r.read(8_000_000)
    finally:
        raw.close()
    if r.status == 429:
        try:
            wait = int(r.getheader("Retry-After") or 0)
        except ValueError:
            wait = 0
        raise FetchError(_tr("err.espera", fuente="CoinGecko"), retry_after=max(60, min(wait, 3600)))
    if r.status != 200:
        raise FetchError(_tr("err.respondio", fuente="CoinGecko", status=r.status), retry_after=120)
    try:
        return json.loads(body)
    except ValueError:
        raise FetchError(_tr("err.no_json", fuente="CoinGecko"), retry_after=120) from None


def https_json(host, path, proxy=None, method="GET", body=None, timeout=30, max_bytes=65536, name=None):
    """JSON de https://host/path (por Tor si hay proxy). Sin redirecciones; como mucho max_bytes."""
    name = name or host
    ctx = ssl.create_default_context()
    raw = socks5_connect(proxy, host, 443, timeout) if proxy else socket.create_connection((host, 443), timeout=timeout)
    try:
        conn = http.client.HTTPSConnection(host, 443, timeout=timeout, context=ctx)
        conn.sock = ctx.wrap_socket(raw, server_hostname=host)
        headers = {"Accept": "application/json", "User-Agent": UA}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        r = conn.getresponse()
        raw_body = r.read(max_bytes + 1)
    finally:
        raw.close()
    if r.status == 429:
        raise FetchError(_tr("err.espera", fuente=name))
    if r.status != 200:
        raise FetchError(_tr("err.respondio", fuente=name, status=r.status))
    if len(raw_body) > max_bytes:
        raise FetchError(_tr("err.grande", fuente=name))
    try:
        return json.loads(raw_body)
    except ValueError:
        raise FetchError(_tr("err.no_json", fuente=name)) from None


def _sats(btc_per_xmr, name):
    """BTC por 1 XMR (texto o número) → satoshis por XMR, entero y en un rango posible."""
    try:
        v = Decimal(str(btc_per_xmr))
    except (ArithmeticError, ValueError):
        raise FetchError(_tr("err.no_numerico", fuente=name)) from None
    if not v.is_finite():
        raise FetchError(_tr("err.no_numerico", fuente=name))
    sats = int((v / SAT).to_integral_value(rounding=ROUND_HALF_EVEN))
    if not 1 <= sats < 100_000_000:
        raise FetchError(_tr("err.fuera_rango", fuente=name, v=v))
    return sats


def parse_kraken(d):
    """Ticker público de Kraken, par XMR/BTC: el último precio negociado («c»)."""
    if not isinstance(d, dict):
        raise FetchError(_tr("err.inesperada", fuente="Kraken"))
    if d.get("error"):
        raise FetchError("Kraken: " + "; ".join(str(e) for e in d["error"])[:150])
    res = d.get("result")
    if not isinstance(res, dict) or not res:
        raise FetchError(_tr("err.kraken_sin_par"))
    keys = [k for k in res if "XMR" in str(k) and ("XBT" in str(k) or "BTC" in str(k))]
    if not keys and len(res) > 1:
        raise FetchError(_tr("err.kraken_sin_par"))
    t = res[keys[0]] if keys else next(iter(res.values()))
    try:
        last = t["c"][0]
    except (TypeError, KeyError, IndexError):
        raise FetchError(_tr("err.kraken_sin_ultimo")) from None
    return _sats(last, "Kraken")


def parse_kraken_eur(d):
    """Del mismo ticker de Kraken: el último precio en euros de BTC (XBTEUR) y de XMR (XMREUR), los que vengan.
    → {"btc": €, "xmr": €} (puede quedar vacío: los euros son un extra y nunca hacen fallar la fuente)."""
    out = {}
    res = d.get("result") if isinstance(d, dict) else None
    for k, t in (res or {}).items() if isinstance(res, dict) else ():
        k = str(k)
        coin = "btc" if ("XBT" in k or "BTC" in k) and "XMR" not in k else "xmr" if "XMR" in k else None
        if coin is None or not k.endswith("EUR"):
            continue
        try:
            v = float(t["c"][0])
        except (TypeError, KeyError, IndexError, ValueError):
            continue
        if math.isfinite(v) and v > 0:
            out[coin] = v
    return out


def parse_wagyu(d):
    """Cotización de Wagyu para cambiar 1 XMR a BTC: toAmount en satoshis (ya con su comisión)."""
    if not isinstance(d, dict):
        raise FetchError(_tr("err.inesperada", fuente="Wagyu"))
    if d.get("error") or d.get("code"):
        raise FetchError(f"Wagyu: {str(d.get('error') or d.get('code'))[:150]}")
    if d.get("fromSymbol") not in (None, "XMR") or d.get("toSymbol") not in (None, "BTC") \
            or str(d.get("fromAmount")) != str(WAGYU_ONE_XMR):
        raise FetchError(_tr("err.wagyu_otro"))
    to = d.get("toAmount")
    if not isinstance(to, (str, int)) or not str(to).isdigit():
        raise FetchError(_tr("err.sin_campo", fuente="Wagyu", campo="toAmount"))
    return _sats(Decimal(int(to)) * SAT, "Wagyu")


def parse_changenow(d):
    """Estimación de ChangeNOW para cambiar 1 XMR a BTC (estimatedAmount en BTC, ya con su comisión)."""
    if not isinstance(d, dict):
        raise FetchError(_tr("err.inesperada", fuente="ChangeNOW"))
    if d.get("error"):
        raise FetchError(f"ChangeNOW: {str(d.get('message') or d.get('error'))[:150]}")
    v = d.get("estimatedAmount")
    if not isinstance(v, (int, float, str)) or isinstance(v, bool):
        raise FetchError(_tr("err.sin_campo", fuente="ChangeNOW", campo="estimatedAmount"))
    return _sats(v, "ChangeNOW")


WAGYU_ONE_XMR = 10 ** 12   # 1 XMR en piconeros
# En la misma petición a Kraken, también los pares en euros (para las tarjetas de saldo de Estado): si Kraken no
# reconoce alguno, se repite solo con XMRXBT, que es el que importa para el precio.
KRAKEN_PAIRS = "XMRXBT,XBTEUR,XMREUR"
# name → (nombre visible, petición, lector, nota). Ninguna pide clave de API.
SOURCES = {
    "kraken": ("Kraken", ("api.kraken.com", "/0/public/Ticker?pair=" + KRAKEN_PAIRS, "GET", None), parse_kraken,
               "último precio negociado del par XMR/BTC (mercado)"),
    "wagyu": ("Wagyu", ("api.wagyu.xyz", "/v2/swaps/quote", "POST",
                        {"fromChainId": 0, "toChainId": 20000000000001, "fromToken": "XMR", "toToken": "bitcoin",
                         "fromAmount": str(WAGYU_ONE_XMR)}), parse_wagyu,
              "cotización de swap de 1 XMR a BTC: ya lleva su comisión"),
    "changenow": ("ChangeNOW", ("api.changenow.io", "/v1/exchange-amount/1/xmr_btc", "GET", None), parse_changenow,
                  "estimación de cambio de 1 XMR a BTC: ya lleva su comisión"),
}
NODE = "nodo"   # el nodo-cripto: si está en uso, la única (no va en ALL_SOURCES, que son las propias)
ALL_SOURCES = ["url", "coingecko", *SOURCES]
LABELS = {NODE: "Nodo-cripto", "url": "URL propia", "coingecko": "CoinGecko", **{k: v[0] for k, v in SOURCES.items()}}


def label(k):
    """Nombre de una fuente para la web, en el idioma del panel (LABELS, en español, va a cambios.log)."""
    return _tr("label." + k) if k in ("url", NODE) else LABELS[k]


def _sin_tor(via, proxy):
    """Ruta sin Tor: «directamente (no hay Tor en 127.0.0.1:9050)» / «… (no hay Tor en este nodo)»."""
    return _tr("ruta.sin_tor", via=via, donde=f"{proxy[0]}:{proxy[1]}" if proxy else _tr("ruta.este_nodo"))
SOURCE_EVERY = 300         # cada fuente extra, cada 5 min mientras esté activada
SOURCE_RETRY = 120         # tras un fallo
STALE_AFTER = 1800         # un precio de más de 30 min no se elige si otra fuente lo tiene más reciente
NODE_STALE = 900           # una fuente del nodo con el precio más viejo que esto (o que 3 veces su intervalo) no vale
NODE_JUMP = 0.10           # un salto mayor que este no se usa hasta confirmarlo…
NODE_AGREE = 0.05          # …con las demás fuentes del nodo, si se parece tanto a su mediana,
NODE_SEEN = 3              # …o, si no hay más fuentes, con este número de lecturas nuevas seguidas
NODE_EXTREMES = 300        # cada cuánto se leen los máximos y mínimos
NODE_RANGES = ("24h", "7d", "30d", "1y", "all")
NODE_BYTES = 512 * 1024    # tamaño máximo del historial del nodo
NODE_SCHEMA = 1
SWAP_DIRS = {"sell": "1 XMR → BTC", "buy": "1 BTC → XMR"}   # de qué dirección de los swaps del nodo sale el precio
SPREAD_WARN = 3.0          # % de diferencia con la mediana a partir del que se avisa
# Cada cuánto se pide cada fuente (Estado → Precios → Configuración): (mínimo, máximo, por defecto) en segundos.
# Los mínimos respetan los límites de las API públicas (y por Tor la salida la comparten muchos): CoinGecko corta
# con pocas peticiones por minuto; a Kraken le sobra con 30 s; Wagyu y ChangeNOW piden una cotización cada vez.
INTERVALS = {
    NODE: (60, 300, 120),
    "url": (URL_EVERY_MIN, URL_EVERY_MAX, URL_EVERY),
    "coingecko": (60, 86400, MARKETS_EVERY),
    "kraken": (30, 86400, SOURCE_EVERY),
    "wagyu": (60, 86400, SOURCE_EVERY),
    "changenow": (60, 86400, SOURCE_EVERY),
}


def fetch_source(name, proxy=None):
    """Satoshis por 1 XMR de una de las fuentes extra."""
    label, (host, path, method, body), parse, _ = SOURCES[name]
    return parse(https_json(host, path, proxy, method, body, name=label))


def fetch_quote(name, proxy=None):
    """Como fetch_source, pero con los euros que dé la fuente en la misma respuesta (solo Kraken):
    → {"sats": satoshis por XMR, "eur": {"btc": €, "xmr": €}}."""
    if name != "kraken":
        return {"sats": fetch_source(name, proxy), "eur": {}}
    label, (host, path, method, body), parse, _ = SOURCES[name]
    d = https_json(host, path, proxy, method, body, name=label)
    if isinstance(d, dict) and d.get("error"):
        d = https_json(host, "/0/public/Ticker?pair=XMRXBT", proxy, method, body, name=label)
    return {"sats": parse(d), "eur": parse_kraken_eur(d)}


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return None if not n else xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


class SourcesError(ValueError):
    pass


class PriceUrlError(ValueError):
    pass


def check_intervals(intervals):
    """{fuente: segundos} válido (enteros dentro de INTERVALS) o SourcesError."""
    if not isinstance(intervals, dict):
        raise SourcesError(_tr("err.iv_por_fuente"))
    out = {}
    for k, v in intervals.items():
        if k not in INTERVALS:
            raise SourcesError(_tr("err.fuente_desconocida_x", x=k))
        lo, hi, _ = INTERVALS[k]
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise SourcesError(_tr("err.iv_numero", fuente=label(k)))
        try:
            n = float(str(v).strip())
        except ValueError:
            raise SourcesError(_tr("err.iv_numero", fuente=label(k))) from None
        if not math.isfinite(n) or n != int(n):
            raise SourcesError(_tr("err.iv_entero", fuente=label(k)))
        n = int(n)
        if not lo <= n <= hi:
            raise SourcesError(_tr("err.iv_rango", fuente=label(k), lo=lo, hi=hi))
        out[k] = n
    return out


def check_url_conf(url, every):
    """(url, every) válidos o PriceUrlError. URL vacía: CoinGecko."""
    url = str(url or "").strip()
    if url:
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname or len(url) > 500
                or any(c.isspace() or ord(c) < 32 for c in url)):
            raise PriceUrlError(_tr("err.url_esquema"))
        try:
            parts.port
        except ValueError:
            raise PriceUrlError(_tr("err.url_puerto")) from None
    try:
        every = int(every)
    except (TypeError, ValueError):
        raise PriceUrlError(_tr("err.url_iv_numero")) from None
    if not URL_EVERY_MIN <= every <= URL_EVERY_MAX:
        raise PriceUrlError(_tr("err.url_iv_rango", lo=URL_EVERY_MIN, hi=URL_EVERY_MAX))
    return url, every


def url_label(url):
    """Lo que se apunta como fuente: esquema, servidor y puerto (sin ruta ni credenciales, que pueden llevar claves)."""
    p = urllib.parse.urlsplit(url)
    host = p.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    return f"{p.scheme}://{host}" + (f":{p.port}" if p.port else "")


def local_host(host):
    """localhost, IP privadas/locales y .local van directas (Tor no llega a la red local)."""
    host = (host or "").lower().rstrip(".")
    if host == "localhost" or host.endswith((".local", ".lan", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def get_price_url(url, proxy=None, timeout=10):
    """{"sats_per_xmr", "observed_at"} de la URL configurada. Sin redirecciones y como mucho 4 KB."""
    p = urllib.parse.urlsplit(url)
    host, https = p.hostname, p.scheme == "https"
    port = p.port or (443 if https else 80)
    raw = socks5_connect(proxy, host, port, timeout) if proxy else socket.create_connection((host, port), timeout=timeout)
    try:
        if https:
            ctx = ssl.create_default_context()
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
            conn.sock = ctx.wrap_socket(raw, server_hostname=host)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.sock = raw
        headers = {"Accept": "application/json", "User-Agent": UA}
        if p.username is not None:
            cred = f"{urllib.parse.unquote(p.username)}:{urllib.parse.unquote(p.password or '')}"
            headers["Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
        conn.request("GET", path, headers=headers)
        r = conn.getresponse()
        body = r.read(URL_MAX_BYTES + 1)
    finally:
        raw.close()
    if r.status != 200:
        raise FetchError(_tr("err.url_respondio", status=r.status))
    if len(body) > URL_MAX_BYTES:
        raise FetchError(_tr("err.url_grande"))
    try:
        d = json.loads(body)
    except ValueError:
        raise FetchError(_tr("err.url_no_json")) from None
    if not isinstance(d, dict):
        raise FetchError(_tr("err.url_no_objeto"))
    sats, at = d.get("sats_per_xmr"), d.get("observed_at")
    if type(sats) is not int or type(at) is not int or not 1 <= sats < 100_000_000 or at <= 0:
        raise FetchError(_tr("err.url_campos"))
    return {"sats_per_xmr": sats, "observed_at": at}


def _pos(v):
    v = _num(v)
    return v if v is not None and math.isfinite(v) and v > 0 else None


def _node_at(v, now):
    """Una hora del nodo → segundos, o None si no la trae o es futura (el reloj del nodo va mal)."""
    t = _ts(v)
    return int(min(t, now)) if t and t <= now + 300 else None


def _xmr_btc(prices):
    """(satoshis por XMR, calculado) con los pares de una fuente: el directo o, si no lo da, XMR/EUR ÷ BTC/EUR (o en USD)."""
    p, calc = prices.get("xmr_btc"), False
    if not p:
        fiat = next((c for c in ("eur", "usd") if prices.get("xmr_" + c) and prices.get("btc_" + c)), None)
        if not fiat:
            return None, False
        p, calc = prices["xmr_" + fiat] / prices["btc_" + fiat], True
    try:
        return _sats(p, "nodo"), calc
    except FetchError:
        return None, calc


def _dict(v):
    return v if isinstance(v, dict) else {}


def _list(v, n=40):
    return [x for x in v if isinstance(x, dict)][:n] if isinstance(v, list) else []


def parse_node(d, now):
    """prices.json del nodo-cripto (PRICES-API.md del nodo), limpio: lo que falta o no vale sale como None, nunca como 0.
    "pairs": el precio del nodo de cada par; "sources": cada exchange y swap con sus precios y, si puede, sus satoshis por
    XMR; "swaps": las cotizaciones en los dos sentidos."""
    if not isinstance(d, dict) or not isinstance(d.get("prices"), dict):
        raise FetchError(_tr("err.nodo_formato"))
    pairs = {}
    for k, x in list(d["prices"].items())[:20]:
        x = _dict(x)
        if not re.fullmatch(r"[a-z]{3}_[a-z]{3}", str(k)) or not _pos(x.get("price")):
            continue
        ac = _dict(x.get("across_exchanges"))
        ends = {m: {"price": _pos(_dict(ac.get(m)).get("price")), "source": CN._text(_dict(ac.get(m)).get("source"), 40)} for m in ("max", "min")}
        pairs[k] = {"price": _pos(x["price"]), "source": CN._text(x.get("source"), 40), "at": _node_at(x.get("updated"), now),
                    "computed": x.get("computed") is True,
                    "across": {"n": ac["sources"], **ends, "pct": _num(ac.get("spread_pct"))}
                    if type(ac.get("sources")) is int and ends["max"]["price"] and ends["min"]["price"] else None}
    general = d.get("interval_seconds")
    general = int(general) if _pos(general) and general <= 86400 else SOURCE_EVERY
    swaps = []
    for w in _list(d.get("swaps")):
        sell, buy = _dict(w.get("sell_xmr")), _dict(w.get("buy_xmr"))
        swaps.append({"id": CN._text(w.get("id"), 30), "name": CN._text(w.get("name"), 40) or CN._text(w.get("id"), 30) or "?",
                      "sell": _pos(sell.get("btc_per_xmr")), "sell_pct": _num(sell.get("vs_market_pct")),
                      "buy": _pos(buy.get("xmr_per_btc")), "buy_cost": _pos(buy.get("btc_cost_per_xmr")), "buy_pct": _num(buy.get("vs_market_pct")),
                      "spread": _num(w.get("buy_sell_spread_pct")), "at": _node_at(w.get("updated"), now), "error": CN._text(w.get("error"), 200)})
    sources, seen = [], set()
    for f in _list(d.get("sources")):
        k = f.get("id")
        if not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,30}", k) or k in seen:
            continue
        seen.add(k)
        gives = [p for p in f["pairs"] if isinstance(p, str)][:20] if isinstance(f.get("pairs"), list) else []
        prices = {p: _pos(v) for p, v in list(_dict(f.get("prices")).items())[:20] if re.fullmatch(r"[a-z]{3}_[a-z]{3}", str(p)) and _pos(v)}
        sats, calc = _xmr_btc(prices)
        web, mins = CN._text(f.get("website"), 200), _pos(f.get("interval_minutes"))
        sources.append({
            "id": k, "name": CN._text(f.get("name"), 40) or k, "web": web if re.match(r"https?://[^\s\"'<>]+$", web or "") else None,
            "note": CN._text(f.get("note"), 200), "swap": f.get("swap") is True, "active": f.get("active") is not False,
            "priority": f["priority"] if type(f.get("priority")) is int else None, "custom": f.get("custom_interval") is True,
            "every": int(mins * 60) if mins and mins <= 1440 else general, "prices": prices, "sats": sats, "computed": calc,
            "xmr": sats is not None or "xmr_btc" in gives or any({"xmr_" + c, "btc_" + c} <= set(gives) for c in ("eur", "usd")),
            "at": _node_at(f.get("updated"), now), "error": CN._text(f.get("error"), 200),
            "error_at": _node_at(f.get("error_at"), now)})
    schema = d.get("schema")
    return {"schema": schema if type(schema) is int else NODE_SCHEMA, "generated": _node_at(d.get("generated"), now),
            "connection": d.get("connection") if d.get("connection") in ("tor", "internet", "off") else None,
            "every": general, "next": _ts(d.get("next_update")), "pairs": pairs, "swaps": swaps, "sources": sources}


def _swap_row(x, quotes, way):
    """Una fuente de swap del nodo con el precio de la dirección elegida; "ways" lleva las dos, en satoshis por XMR."""
    q = next((w for w in quotes if w["id"] == x["id"]), None) or {"sell": x["prices"].get("xmr_btc"), "buy": x["prices"].get("btc_xmr")}
    ways = {}
    for k in SWAP_DIRS:
        v = q[k]
        try:
            sats = _sats(1 / v if k == "buy" else v, "nodo") if v else None
        except FetchError:
            sats = None
        ways[k] = {"sats": sats, "btc": _btc8(sats) if sats else None, "raw": v if sats else None}
    return {**x, "sats": ways[way]["sats"], "computed": False, "xmr": x["xmr"] or any(w["sats"] for w in ways.values()), "way": way, "ways": ways}


def _invert(points):
    """[[segundos, XMR por BTC]] → [[segundos, BTC por XMR]]."""
    return [[t, 1 / p] for t, p in points if _pos(1 / p)]


def _from(s):
    """De dónde sale el precio aceptado: el exchange, o el swap con su dirección."""
    return f"{s['from']} · {SWAP_DIRS[s.get('way') or 'sell']}" if s.get("swap") and s.get("from") else s.get("from")


def _node_get(url, limit=None):
    """Un JSON del nodo-cripto, directo (Tor no llega a la red local)."""
    try:
        return CN.download(url, limit) if limit else CN.download(url)
    except CN.CriptoError as e:
        raise FetchError(i18n.tr("panelcfg.cn.err." + e.key, **e.params)) from None


def get_node_prices(url, now=None):
    return parse_node(_node_get(url), int(now or time.time()))


def node_preview(doc, now):
    """El precio general del nodo, para enseñarlo antes de usarlo (Configuración → Nodo-cripto)."""
    g = doc["pairs"].get("xmr_btc")
    if not g:
        raise FetchError(_tr("err.nodo_apagado" if doc["connection"] == "off" else "err.nodo_sin_par"))
    names = {x["id"]: x["name"] for x in doc["sources"]}
    return {"ok": True, "sats": _sats(g["price"], label(NODE)), "eur": {c: doc["pairs"][c + "_eur"]["price"] for c in COINS if c + "_eur" in doc["pairs"]},
            "from": names.get(g["source"], g["source"]), "age": max(0, now - g["at"]) if g["at"] else None, "error": None}


def _points(v):
    return [[int(p[0] // 1000), p[1]] for p in (v if isinstance(v, list) else [])[:2000]
            if isinstance(p, list) and len(p) == 2 and _pos(p[0]) and _pos(p[1])]


def get_node_history(url, pair, rng, source=None):
    """Historial guardado en el nodo de un par: {fuente: [[segundos, precio]]}."""
    q = {"pair": pair, "range": rng if rng in NODE_RANGES else "7d", **({"source": source} if source else {})}
    d = _dict(_node_get(urllib.parse.urljoin(url, "prices/history?" + urllib.parse.urlencode(q)), NODE_BYTES))
    return {x["source"]: _points(x.get("points")) for x in _list(d.get("series"))
            if isinstance(x.get("source"), str) and x.get("pair", pair) == pair}


def get_node_extremes(url, rng):
    """Máximo y mínimo de cada par y fuente: {par: {fuente: {"max": [segundos, precio], "min": …}}}."""
    d = _dict(_node_get(urllib.parse.urljoin(url, "prices/extremes?" + urllib.parse.urlencode({"range": rng})), NODE_BYTES))
    out = {}
    for pair, xs in _dict(d.get("extremes")).items():
        for x in _list(xs):
            hi, lo = _points([x.get("max")]), _points([x.get("min")])
            if hi and lo and isinstance(x.get("source"), str):
                out.setdefault(pair, {})[x["source"]] = {"max": hi[0], "min": lo[0]}
    return out


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _ratio(a, b):
    return a / b if a is not None and b else None


def _ts(iso):
    try:
        return calendar.timegm(time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def _btc8(sats):
    return format((Decimal(sats) * SAT).quantize(SAT), "f")


class Prices:
    def __init__(self, store, proxy=tor_proxy, fetch=get_json, price_file=None, fetch_url=get_price_url,
                 fetch_source=fetch_quote, validity=lambda: 3600, direct_label=lambda: _tr("ruta.directa"),
                 node_url=lambda: None, fetch_node=get_node_prices, on_node=lambda ok, info: None,
                 fetch_history=get_node_history, fetch_extremes=get_node_extremes, on_node_new=lambda names: None):
        self.store, self.proxy, self.fetch, self.fetch_url = store, proxy, fetch, fetch_url
        self.fetch_source, self.validity, self.direct_label = fetch_source, validity, direct_label
        self.node_url, self.fetch_node, self.on_node, self.on_node_new = node_url, fetch_node, on_node, on_node_new
        self.fetch_history, self.fetch_extremes = fetch_history, fetch_extremes
        self.node_st = {"next": 0, "at": 0, "error": None, "route": None}
        self.node_doc = self.store.meta("precio_nodo_doc") or None   # lo último leído (parse_node), con su "url"
        self.node_sample = self.store.meta("precio_nodo") or None    # el precio aceptado, con la "url" de la que salió
        self.node_hold = None       # salto brusco sin confirmar: {"sample", "seen"}
        self.node_why = None        # por qué no vale ninguna fuente del nodo
        self.node_jumps = set()     # fuentes que se han saltado por un salto brusco
        self.node_ext = {}          # máximos y mínimos: {"next", "data": {"24h": …, "7d": …, "30d": …}}
        self.node_cache = {}        # historial pedido desde la página
        self.node_down = self.store.meta("precio_nodo_respaldo") or None   # {"since", "sent"} mientras no da precio
        self.samples = {k: v for k, v in (self.store.meta("precio_fuentes_muestras") or {}).items() if k in SOURCES}
        self.src_st = {k: {"next": 0, "at": 0, "error": None, "route": None} for k in SOURCES}
        self.published = None
        self.published_at = None    # cuándo se escribió en el archivo el precio que hay ahora (unix)
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.force_pending = False
        self.fill_days = None        # días de historial que faltan (se mira una vez al arrancar)
        self.st = {"markets_at": 0, "charts_at": 0, "retry_at": 0, "error": None, "route": None}
        self.price_file = price_file
        self.feed = self.store.meta("coingecko_pair") or None
        self.url_st = {"next": 0, "at": 0, "error": None, "route": None}
        self.url_sample = self.store.meta("precio_url_sample") or None

    # ------------------------------------------------- URL de precio propia ---
    def url_conf(self):
        c = self.store.meta("precio_url") or {}
        try:
            url, every = check_url_conf(c.get("url", ""), c.get("every", URL_EVERY))
        except PriceUrlError:
            url, every = "", URL_EVERY
        return {"url": url, "every": every, "migrated": bool(c.get("migrated"))}

    def set_url_conf(self, url, every, migrated=True):
        url, every = check_url_conf(url, every)
        old = self.url_conf()
        self.store.set_meta("precio_url", {"url": url, "every": every, "migrated": migrated or old["migrated"]})
        if url != old["url"]:
            self.url_sample = None
            self.store.set_meta("precio_url_sample", None)
            self.url_st.update(next=0, at=0, error=None)
            try:
                self.publish_price()   # p. ej. vuelta a CoinGecko: el archivo del ASB, ya con su precio
            except OSError:
                pass
        elif every != old["every"]:
            self.url_st["next"] = min(self.url_st["next"], self.url_st["at"] + every) if self.url_st["at"] else 0
        self.wake.set()
        return self.url_conf()

    def url_round(self, now=None):
        """Consulta la URL si toca. → segundos hasta la próxima (None si no hay URL)."""
        now = now or time.time()
        conf = self.url_conf()
        if not conf["url"] or self.node_on():
            return None
        if now >= self.url_st["next"]:
            host = urllib.parse.urlsplit(conf["url"]).hostname or ""
            proxy = None if local_host(host) else self.proxy()
            onion = host.lower().rstrip(".").endswith(".onion")
            try:
                if proxy and tor_up(proxy):
                    self.url_st["route"] = f"Tor ({proxy[0]}:{proxy[1]})"
                elif onion:
                    raise FetchError(_tr("err.onion_sin_tor"))
                else:
                    self.url_st["route"] = _tr("ruta.directa") if local_host(host) else _sin_tor(_tr("ruta.directa"), proxy)
                    proxy = None
                sample = self.fetch_url(conf["url"], proxy)
                if conf["url"] != self.url_conf()["url"]:   # cambiada mientras se consultaba
                    return 0
                self.url_sample = {"sats_per_xmr": sample["sats_per_xmr"], "observed_at": sample["observed_at"]}
                self.store.set_meta("precio_url_sample", self.url_sample)
                self.publish_price(now)
                self.url_st.update(at=int(now), error=None, next=now + conf["every"])
            except Exception as e:  # noqa: BLE001
                self.url_st.update(error=str(e)[:200], next=now + URL_RETRY)
        return max(0, self.url_st["next"] - now)

    # ------------------------------------------------------- nodo-cripto ---
    def node_on(self):
        """La URL de los precios del nodo-cripto, si hay uno y se usa; si no, None (y valen las fuentes propias)."""
        url = self.node_url()
        return url if url and NODE not in (self.store.meta("precio_fuentes") or {}).get("off", []) else None

    def set_node(self, on):
        """Usar o no el nodo-cripto. La configuración de las fuentes propias no se toca."""
        c = dict(self.store.meta("precio_fuentes") or {})
        off = set(c.get("off") or [])
        (off.discard if on else off.add)(NODE)
        self.store.set_meta("precio_fuentes", {**c, "off": sorted(off)})
        self.node_st["next"] = 0
        try:
            self.publish_price()   # ya, si la otra parte tiene un precio reciente
        except OSError:
            pass
        self.wake.set()

    def _node_sample(self):
        s = self.node_sample
        return s if s and s.get("url") == self.node_url() else None

    def _node_doc(self):
        d, way = self.node_doc, self.swap_dir()
        if not d or d.get("url") != self.node_url():
            return None
        return {**d, "sources": [_swap_row(x, d["swaps"], way) if x["swap"] else x for x in d["sources"]]}

    def swap_dir(self):
        """La dirección elegida para los swaps del nodo: "sell" (1 XMR → BTC, la de siempre) o "buy" (1 BTC → XMR)."""
        return "buy" if self.store.meta("precio_nodo_swap") == "buy" else "sell"

    def set_swap_dir(self, way, now=None):
        if not isinstance(way, str) or way not in SWAP_DIRS:
            raise SourcesError(_tr("err.nodo_swap"))
        self.store.set_meta("precio_nodo_swap", way)
        self._node_use(int(now or time.time()))
        self.wake.set()

    def _node_limit(self, every):
        """Edad máxima de un precio del nodo: 15 min o 3 veces lo que tarda en pedirse, y nunca más de lo que admite el atomic_xmr."""
        return max(60, min(max(NODE_STALE, 3 * (every or 0)), int(self.validity() or 3600)))

    def node_ok(self, now=None):
        """¿Alguna fuente del nodo da ahora un precio válido? Si no, se sigue con el último hasta que caduque."""
        s = self._node_sample() if self.node_on() else None
        if s and s.get("swap") and (s.get("way") or "sell") != self.swap_dir():
            return False   # es de la otra dirección: solo se sigue con él hasta que caduque
        return bool(s and not self.node_hold and (now or time.time()) - s["at"] <= self._node_limit(s.get("every")))

    def node_conf(self):
        """Orden y fuentes desactivadas del nodo: {"order", "off", "new", "saved"}. Sin nada guardado, el orden del nodo: la que
        él usa, los demás exchanges por su prioridad y los swaps al final. Una fuente nueva entra al final y desactivada."""
        doc = self._node_doc() or {"sources": [], "pairs": {}}
        rows = [x for x in doc["sources"] if x["xmr"]]
        first = (doc["pairs"].get("xmr_btc") or {}).get("source")
        rows = sorted(rows, key=lambda x: (x["swap"], x["id"] != first, not x["active"], x["priority"] or 99))
        ids, c = [x["id"] for x in rows], self.store.meta("precio_nodo_fuentes") or {}
        if not c.get("order"):
            return {"order": ids, "off": [], "new": [], "saved": False}
        new = [k for k in ids if k not in c["order"]]
        return {"order": [k for k in c["order"] if k in ids] + new, "off": [k for k in ids if k in (c.get("off") or []) or k in new],
                "new": new, "saved": True}

    def set_node_conf(self, order=None, off=None, now=None, way=None):
        """Guarda el orden y las desactivadas (order None: vuelve al orden del nodo), y la dirección de los swaps si se
        da, y aplica ya la elegida."""
        if way is not None and (not isinstance(way, str) or way not in SWAP_DIRS):
            raise SourcesError(_tr("err.nodo_swap"))
        if order is None:
            self.store.set_meta("precio_nodo_fuentes", None)
        else:
            known = {x["id"] for x in (self._node_doc() or {"sources": []})["sources"]}
            if not isinstance(order, list) or not order or not all(isinstance(k, str) for k in order) or len(set(order)) != len(order) \
                    or not set(order) <= known:
                raise SourcesError(_tr("err.orden"))
            if not isinstance(off, list) or not all(isinstance(k, str) for k in off) or not set(off) <= set(order):
                raise SourcesError(_tr("err.fuente_desconocida"))
            if set(order) == set(off):
                raise SourcesError(_tr("err.nodo_una"))
            old = self.store.meta("precio_nodo_fuentes") or {}
            gone = [k for k in old.get("order") or [] if k not in known]   # las que el nodo ya no trae, por si vuelven
            self.store.set_meta("precio_nodo_fuentes", {"order": order + gone, "off": sorted({*off, *(k for k in old.get("off") or [] if k in gone)})})
        if way is not None:
            self.store.set_meta("precio_nodo_swap", way)
        self._node_use(int(now or time.time()))
        self.wake.set()
        return self.node_conf()

    def _node_eur(self, doc, row=None):
        p = (row or {}).get("prices") or {}
        if p.get("btc_eur") and p.get("xmr_eur"):
            return {c: p[c + "_eur"] for c in COINS}
        return {c: doc["pairs"][c + "_eur"]["price"] for c in COINS if c + "_eur" in doc["pairs"]}

    def _node_fresh(self, x, now):
        return bool(x["active"] and x["sats"] and x["at"] and now - x["at"] <= self._node_limit(x["every"]))

    def node_picks(self, now):
        """Los precios que se pueden usar, en el orden elegido: el primero es el del atomic_xmr."""
        doc = self._node_doc()
        if not doc:
            return []
        conf, by = self.node_conf(), {x["id"]: x for x in doc["sources"]}
        if not conf["order"]:   # un nodo que no detalla sus fuentes: su precio
            g = doc["pairs"].get("xmr_btc")
            sats, _ = _xmr_btc({"xmr_btc": g["price"]}) if g else (None, False)
            ok = sats and g["at"] and now - g["at"] <= self._node_limit(doc["every"])
            return [{"src": None, "from": g["source"], "sats": sats, "at": g["at"], "every": doc["every"],
                     "eur": self._node_eur(doc), "swap": False}] if ok else []
        return [{"src": k, "from": by[k]["name"], "sats": by[k]["sats"], "at": by[k]["at"], "every": by[k]["every"],
                 "eur": self._node_eur(doc, by[k]), "swap": by[k]["swap"], "way": by[k].get("way")}
                for k in conf["order"] if k not in conf["off"] and self._node_fresh(by[k], now)]

    def _node_use(self, now):
        """Elige entre lo leído. Un salto brusco respecto al último precio no se usa si las demás fuentes del nodo no lo
        confirman: se pasa a la siguiente. Sin más fuentes, tiene que repetirse. Así un dato malo no hace vender barato."""
        doc, picks, self.node_jumps = self._node_doc(), self.node_picks(now), set()
        if not picks:
            self.node_hold = None
            self.node_why = (None if not doc else _tr("err.nodo_apagado") if doc["connection"] == "off" else _tr("err.nodo_ninguna"))
            return
        ref = self._node_sample()
        if not ref:   # recién puesto: el último precio de las fuentes propias, si aún vale
            ref = next((x for k in ALL_SOURCES if (x := self.sample(k)) and now - x["at"] <= self.stale_after(k)), None)
        def others(p):
            return [x["sats"] for x in doc["sources"] if x["id"] != p["src"] and not x["swap"] and self._node_fresh(x, now)]
        for p in picks:
            rest = others(p)
            if not ref or abs(p["sats"] / ref["sats"] - 1) <= NODE_JUMP or (rest and abs(p["sats"] / _median(rest) - 1) <= NODE_AGREE):
                return self._node_accept(p, now)
            self.node_jumps.add(p["src"])
        p, old = picks[0], self.node_hold
        same = old and old["sample"]["src"] == p["src"] and abs(p["sats"] / old["sample"]["sats"] - 1) <= NODE_AGREE
        seen = old["seen"] + (p["at"] > old["sample"]["at"]) if same else 1
        if seen >= NODE_SEEN and (not others(p) or now - ref["at"] > int(self.validity() or 3600)):   # sin quien lo confirme o con el anterior caducado
            return self._node_accept(p, now)
        self.node_hold = {"sample": p, "seen": seen}
        self.node_why = _tr("err.nodo_salto", nuevo=p["sats"], antes=ref["sats"])

    def _node_accept(self, p, now):
        p = {**p, "url": self.node_url()}
        self.node_hold = self.node_why = None
        self.node_jumps.discard(p["src"])
        if p != self.node_sample:
            self.node_sample = p
            self.store.set_meta("precio_nodo", p)
            for coin, eur in p["eur"].items():
                self.store.save_prices(coin, [(p["at"], eur, None, None)])
        self.publish_price(now)

    def node_round(self, now=None):
        """Lee el nodo-cripto si toca y elige el precio. → segundos hasta la próxima (None si no hay)."""
        now = now or time.time()
        url, st = self.node_on(), self.node_st
        if not url:
            self.node_hold = None
            return None
        if st.get("url") != url:
            st.update(url=url, next=0, at=0, error=None)
            self.node_hold, self.node_ext, self.node_cache = None, {}, {}
        if self.fill_days is None:
            self.fill_days = self._gap(now)
        if now >= st["next"]:
            st["route"] = _tr("ruta.directa")
            try:
                doc = {**self.fetch_node(url, now=now), "url": url}
                if url != self.node_on():   # cambiado mientras se leía
                    return 0
                st.update(at=int(now), next=now + self.every(NODE), error=None)
                before = set(self.node_conf()["new"])
                self.node_doc = doc
                self.store.set_meta("precio_nodo_doc", doc)
                new = [x["name"] for x in doc["sources"] if x["id"] in set(self.node_conf()["new"]) - before]
                if new:
                    self.on_node_new(new)
            except Exception as e:  # noqa: BLE001
                st.update(error=str(e)[:200], next=now + URL_RETRY)
        if not st["error"]:   # si no responde, se sigue con el elegido: lo demás que se leyó es igual de viejo
            self._node_use(int(now))
            self._node_extras(url, now)
        return max(0, st["next"] - now)

    def _node_extras(self, url, now):
        """Los máximos y mínimos y, si faltan días en el historial del panel, los que tenga el nodo. Si fallan, no pasa nada."""
        if now >= self.node_ext.get("next", 0):
            try:
                self.node_ext = {"data": {r: self.fetch_extremes(url, r) for r in ("24h", "7d", "30d")}, "next": now + NODE_EXTREMES}
            except Exception:  # noqa: BLE001
                self.node_ext = {**self.node_ext, "next": now + NODE_EXTREMES}
        if self.fill_days and now >= self.node_st.get("fill", 0):
            try:
                rng = "1y" if self.fill_days > 30 else "30d" if self.fill_days > 7 else "7d"
                for coin in COINS:
                    got = self.fetch_history(url, coin + "_eur", rng)
                    pts = max(got.values(), key=len, default=[])
                    self.store.save_prices(coin, [(t, p, None, None) for t, p in pts])
                self.fill_days = 0
                self.store.set_meta("precios_backfill", int(now))
            except Exception:  # noqa: BLE001
                self.node_st["fill"] = now + 3600

    def node_tick(self, now=None):
        """Tras cada vuelta: si el nodo no da precio, on_node(False, datos) cada vez (apunta en "sent" lo que ya ha avisado);
        cuando vuelve, on_node(True, datos) una vez."""
        now, was = int(now or time.time()), self.node_down
        if not self.node_on() or self.node_ok(now):
            self.node_down = None
            if was:
                self.store.set_meta("precio_nodo_respaldo", None)
                if self.node_on():
                    self.on_node(True, was)
            return
        if not was:
            self.node_down = {"since": now, "sent": []}
        self.on_node(False, {**self.node_down, **self.node_state(now)})
        self.store.set_meta("precio_nodo_respaldo", self.node_down)

    def node_state(self, now=None):
        """Cómo va el nodo-cripto y qué precio se usa. None si no se usa. "expires": hasta cuándo sirve ese precio al atomic_xmr."""
        now = int(now or time.time())
        if not self.node_on():
            return None
        s, doc = self._node_sample(), self._node_doc() or {}
        expires = s["at"] + int(self.validity() or 3600) if s else None
        return {"ok": self.node_ok(now), "since": (self.node_down or {}).get("since"), "last": s["at"] if s else None,
                "age": max(0, now - s["at"]) if s else None, "sats": s["sats"] if s else None, "btc": _btc8(s["sats"]) if s else None,
                "eur": s["eur"] if s else {}, "from": _from(s) if s else None, "src": s.get("src") if s else None,
                "swap": bool(s and s.get("swap")), "way": (s.get("way") or "sell") if s and s.get("swap") else None, "error": self.node_st["error"] or self.node_why,
                "hold": self.node_hold["sample"]["sats"] if self.node_hold else None,
                "expires": expires, "expired": bool(not s or now > expires), "read_at": self.node_st["at"] or None,
                "schema": doc["schema"] if doc and doc["schema"] > NODE_SCHEMA else None}

    def node_sources(self, now=None):
        """Estado → Precios con el nodo: todo lo que da, con el orden elegido. None si no se usa o aún no se ha leído."""
        now, doc = int(now or time.time()), self._node_doc() if self.node_on() else None
        if not doc:
            return None
        conf, s = self.node_conf(), self._node_sample()
        fresh = {x["id"]: x["sats"] for x in doc["sources"] if x["id"] in conf["order"] and x["id"] not in conf["off"] and self._node_fresh(x, now)}
        med = _median([v for k, v in fresh.items() if not next(x["swap"] for x in doc["sources"] if x["id"] == k)] or list(fresh.values()))
        def row(x):
            return {**x, "btc": _btc8(x["sats"]) if x["sats"] else None, "age": max(0, now - x["at"]) if x["at"] else None,
                    "enabled": x["id"] not in conf["off"], "new": x["id"] in conf["new"], "fresh": self._node_fresh(x, now),
                    "recent": self._node_fresh({**x, "sats": 1}, now), "chosen": bool(s and s.get("src") == x["id"] and (not x["swap"] or (s.get("way") or "sell") == x["way"])), "jump": x["id"] in self.node_jumps,
                    "deviation": round((x["sats"] / med - 1) * 100, 2) if med and x["id"] in conf["order"] and self._node_fresh(x, now) else None}
        by = {x["id"]: row(x) for x in doc["sources"]}
        names = {k: x["name"] for k, x in by.items()}
        return {**{k: doc[k] for k in ("connection", "generated", "every", "next", "pairs")}, "saved": conf["saved"], "median": med,
                "swap_dir": self.swap_dir(), "extremes": {r: self._node_extremes(r, "xmr_btc", doc) for r in self.node_ext.get("data") or {}},
                "list": [by[k] for k in conf["order"]], "others": [x for k, x in by.items() if k not in conf["order"]], "names": names,
                "swaps": [{**w, "age": max(0, now - w["at"]) if w["at"] else None} for w in doc["swaps"]]}

    def _node_extremes(self, r, pair, doc):
        """Máximos y mínimos de un par en el nodo; los de XMR/BTC de los swaps, en la dirección elegida."""
        d = (self.node_ext.get("data") or {}).get(r) or {}
        out = dict(d.get(pair) or {})
        for x in doc["sources"] if pair == "xmr_btc" and self.swap_dir() == "buy" else []:
            if x["swap"]:
                out.pop(x["id"], None)
                y = (d.get("btc_xmr") or {}).get(x["id"])
                hi, lo = (_invert([y["min"]]), _invert([y["max"]])) if y else ([], [])
                if hi and lo:
                    out[x["id"]] = {"max": hi[0], "min": lo[0]}
        return out

    def node_history(self, source, rng):
        """El gráfico de la página: XMR/BTC de una fuente del nodo, según lo que él tiene guardado."""
        url, doc, now = self.node_on(), self._node_doc(), time.time()
        if not url or not doc or source not in {x["id"] for x in doc["sources"]} or rng not in NODE_RANGES:
            raise SourcesError(_tr("err.fuente_desconocida"))
        buy = self.swap_dir() == "buy" and next(x["swap"] for x in doc["sources"] if x["id"] == source)
        key = (url, source, rng, buy)
        got = self.node_cache.get(key)
        if not got or now - got[0] > 120:
            if len(self.node_cache) > 60:
                self.node_cache.clear()
            points = self.fetch_history(url, "btc_xmr" if buy else "xmr_btc", rng, source).get(source, [])
            got = self.node_cache[key] = (now, _invert(points) if buy else points)
        return {"source": source, "range": rng, "points": got[1]}

    # ------------------------------------------------ fuentes y respaldo ---
    def sources_conf(self):
        """Las fuentes propias: {"order": todas en el orden elegido, "off": las desactivadas}."""
        c = self.store.meta("precio_fuentes") or {}
        order = [k for k in c.get("order") or [] if k in ALL_SOURCES]
        order += [k for k in ALL_SOURCES if k not in order]
        off = sorted(k for k in c.get("off") or [] if k in order and k != "coingecko")
        return {"order": order, "off": off}

    def set_sources_conf(self, order=None, off=None):
        cur = self.sources_conf()
        order = cur["order"] if order is None else order
        off = cur["off"] if off is None else off
        if not isinstance(order, list) or sorted(order) != sorted(ALL_SOURCES):
            raise SourcesError(_tr("err.orden"))
        if not isinstance(off, list) or any(k not in ALL_SOURCES for k in off):
            raise SourcesError(_tr("err.fuente_desconocida"))
        if "coingecko" in off:
            raise SourcesError(_tr("err.coingecko_fija"))
        node = [k for k in (self.store.meta("precio_fuentes") or {}).get("off") or [] if k == NODE]   # si el nodo está sin usar
        self.store.set_meta("precio_fuentes", {"order": order, "off": sorted({*off, *node})})
        for k in SOURCES:
            if k not in off and k in cur["off"]:
                self.src_st[k]["next"] = 0   # recién activada: se pide ya
        self.wake.set()
        try:
            self.publish_price()
        except OSError:
            pass
        return self.sources_conf()

    def every(self, name):
        """Cada cuánto se pide una fuente (segundos): lo guardado en el panel o el valor por defecto."""
        if name == "url":
            return self.url_conf()["every"]
        lo, hi, default = INTERVALS[name]
        v = (self.store.meta("precio_intervalos") or {}).get(name)
        return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default

    def intervals(self):
        return {k: self.every(k) for k in INTERVALS if k != NODE or self.node_url()}

    def set_intervals(self, intervals):
        """Guarda los intervalos que vengan ({fuente: segundos}); el de la URL propia va con su URL."""
        new = check_intervals(intervals)
        cur = self.intervals()
        if "url" in new and new["url"] != cur["url"]:
            c = self.url_conf()
            self.set_url_conf(c["url"], new["url"], migrated=c["migrated"])
        stored = dict(self.store.meta("precio_intervalos") or {})
        for k, v in new.items():
            if k == "url" or v == cur[k]:
                continue
            stored[k] = v
            if k in SOURCES or k == NODE:   # si ya toca con el intervalo nuevo, se pide en la próxima vuelta
                st = self._st(k)
                st["next"] = min(st["next"], st["at"] + v) if st["at"] else 0
        self.store.set_meta("precio_intervalos", {k: v for k, v in stored.items() if k in INTERVALS and k != "url"})
        self.wake.set()
        return self.intervals()

    def sample(self, name):
        """{"sats", "at"} del último precio de una fuente, o None."""
        if name == NODE:
            return self._node_sample()
        if name == "coingecko":
            try:
                ask, _ = self.coingecko_ask()
            except FeedStale:
                return None
            return {"sats": int(Decimal(ask) / SAT), "at": int(self.feed["src_at"])}
        if name == "url":
            u = self.url_sample if self.url_conf()["url"] else None
            return {"sats": u["sats_per_xmr"], "at": int(u["observed_at"])} if u else None
        return self.samples.get(name)

    def stale_after(self, name):
        """Edad a partir de la que el precio de una fuente se da por viejo: el que tenga más margen entre 30 min y
        dos veces su intervalo, pero nunca más que lo que admite el atomic_xmr."""
        if name == NODE:   # sin otra fuente, el último precio vale hasta que lo rechace el atomic_xmr
            return int(self.validity() or 3600)
        return max(60, min(max(STALE_AFTER, 2 * self.every(name)), int(self.validity() or 3600)))

    def candidates(self):
        """Fuentes activas y con precio, en el orden elegido (la URL propia, solo si está puesta). Con el nodo, solo él."""
        if self.node_on():
            return [NODE] if self._node_sample() else []
        conf = self.sources_conf()
        return [k for k in conf["order"] if k not in conf["off"] and self.sample(k)]

    def choose(self, now=None):
        """(fuente, muestra, motivo): la primera de la lista con precio reciente; si ninguna lo tiene, la primera
        con algún precio (el ASB decide por la fecha). (None, None, motivo) si no hay ninguno."""
        now = now or time.time()
        cands = self.candidates()
        if not cands:
            return None, None, _tr("why.ninguna")
        for k in cands:
            smp = self.sample(k)
            if now - smp["at"] <= self.stale_after(k):
                return k, smp, None
        k = cands[0]
        return k, self.sample(k), _tr("why.vieja", fuente=label(k))

    def publish_price(self, now=None):
        if self.price_file is None:
            return
        name, smp, why = self.choose(now)
        if not smp:
            return
        if why and self.published and self.published["source"] == NODE and name != NODE and self.published["observed_at"] > smp["at"]:
            return   # recién quitado el nodo: su último precio, hasta que llegue uno nuevo de las fuentes propias
        source = url_label(self.url_conf()["url"]) if name == "url" else name
        snapshot = {"sats_per_xmr": smp["sats"], "observed_at": smp["at"], "source": source}
        if snapshot != self.published or not self.price_file.exists():
            self.write_snapshot(snapshot)
            self.published = snapshot
            self.published_at = int(now or time.time())

    def sources_round(self, now=None):
        """Pide a las fuentes extra activadas a las que les toque. → segundos hasta la próxima (None si ninguna)."""
        now = now or time.time()
        if self.node_on():   # con el nodo-cripto no se pide nada a nadie más
            return None
        off = self.sources_conf()["off"]
        waits = []
        for k in SOURCES:
            if k in off:
                continue
            st = self.src_st[k]
            if now >= st["next"]:
                proxy = self.proxy()
                if proxy and tor_up(proxy):
                    st["route"] = f"Tor ({proxy[0]}:{proxy[1]})"
                else:
                    st["route"] = _sin_tor(self.direct_label(), proxy)
                    proxy = None
                try:
                    got = self.fetch_source(k, proxy)
                    sats, eur = (got.get("sats"), got.get("eur")) if isinstance(got, dict) else (got, None)
                    self.samples[k] = {"sats": int(sats), "at": int(now)}
                    if eur:
                        self.samples[k]["eur"] = {c: float(v) for c, v in eur.items() if c in COINS}
                    self.store.set_meta("precio_fuentes_muestras", self.samples)
                    st.update(at=int(now), error=None, next=now + self.every(k))
                    self.publish_price(now)
                except Exception as e:  # noqa: BLE001
                    st.update(error=str(e)[:200], next=now + SOURCE_RETRY)
            waits.append(max(0, st["next"] - now))
        return min(waits) if waits else None

    def sources_data(self, now=None):
        """Estado → Precios: cada fuente con su precio, edad, estado y ruta; la elegida y la diferencia con la mediana."""
        now = int(now or time.time())
        conf = self.sources_conf()
        url = self.url_conf()
        chosen, _, why = self.choose(now)
        fresh = {}
        rows = []
        for k in [] if self.node_on() else conf["order"]:   # con el nodo, las propias ni se piden ni se enseñan
            smp = self.sample(k)
            age = max(0, int(now - smp["at"])) if smp else None
            if k == "coingecko":
                st = {"error": self.st["error"], "route": self.st["route"], "at": self.st["markets_at"] or None,
                      "every": self.every(k)}
                note = _tr("nota.coingecko")
            elif k == "url":
                st = {"error": self.url_st["error"], "route": self.url_st["route"], "at": self.url_st["at"] or None,
                      "every": url["every"]}
                note = url_label(url["url"]) if url["url"] else _tr("nota.sin_url")
            else:
                s = self._st(k)
                st = {"error": s["error"], "route": s["route"], "at": s["at"] or None, "every": self.every(k)}
                note = _tr("nota." + k)
            on = k not in conf["off"] and (k != "url" or bool(url["url"]))
            stale = smp is not None and age > self.stale_after(k)
            if on and smp and not stale:
                fresh[k] = smp["sats"]
            rows.append({"id": k, "label": label(k), "enabled": k not in conf["off"], "available": k != "url" or bool(url["url"]),
                         "sats_per_xmr": smp["sats"] if smp else None,
                         "btc_per_xmr": format((Decimal(smp["sats"]) * SAT).quantize(SAT), "f") if smp else None,
                         "observed_at": smp["at"] if smp else None, "age": age, "stale": stale,
                         "stale_after": self.stale_after(k), "note": note, "chosen": k == chosen, **st})
        med = _median(list(fresh.values()))
        for r in rows:
            r["deviation"] = (round((r["sats_per_xmr"] / med - 1) * 100, 2)
                              if med and r["sats_per_xmr"] and r["id"] in fresh else None)
        dev = next((r["deviation"] for r in rows if r["chosen"]), None)
        ns, name, warn = self.node_sources(now), label(chosen) if chosen else None, None
        if ns:
            med = ns["median"]
            fresh = [x for x in ns["list"] if x["enabled"] and x["fresh"]]
            dev, name = next(((x["deviation"], x["name"]) for x in ns["list"] if x["chosen"] and not x["swap"]), (None, None))
        if dev is not None and len(fresh) >= 2 and abs(dev) > SPREAD_WARN:
            warn = _tr("aviso_mediana", fuente=name, pct=f"{abs(dev):.1f}", max=f"{SPREAD_WARN:g}")
        return {"sources": rows, "order": conf["order"], "off": conf["off"], "chosen": chosen, "why": why,
                "median_sats": med, "warning": warn, "published": self.published, "validity": int(self.validity() or 3600),
                "node": self.node_state(now), "node_configured": bool(self.node_url()), "node_sources": ns,
                "every": SOURCE_EVERY, "spread_warn": SPREAD_WARN, "now": now,
                "intervals": {k: {"every": self.every(k), "min": lo, "max": hi, "default": d}
                              for k, (lo, hi, d) in INTERVALS.items() if k != NODE or self.node_url()}}

    def _st(self, name):
        """El estado de una fuente que no es CoinGecko (next, at, error, route)."""
        return self.node_st if name == NODE else self.url_st if name == "url" else self.src_st[name]

    def next_at(self, name):
        """Cuándo toca volver a pedir una fuente (unix). 0 = en cuanto pase el bucle (aún no se ha pedido)."""
        if name == "coingecko":
            st = self.st
            return int(max(st["markets_at"] + self.every(name), st["retry_at"]) if st["markets_at"] else st["retry_at"])
        return int(self._st(name)["next"])

    def fetched_at(self, name):
        """Última vez que la fuente respondió bien (unix) o None."""
        at = self.st["markets_at"] if name == "coingecko" else self._st(name)["at"]
        return int(at) if at else None

    def offer_timing(self, now=None):
        """Estado → «Tu oferta»: de cuándo es el precio que lee el atomic_xmr (observed_at del archivo, lo que mira
        para darlo por válido), cuándo se escribió, de qué fuente, cada cuánto se pide esa fuente y cuándo toca.
        Sin nada publicado todavía: la fuente que se publicaría. None si no hay ningún precio."""
        now = int(now or time.time())
        pub = self.published
        if pub:
            src = pub["source"]
            name = src if src in LABELS else "url"
            obs, sats, at = int(pub["observed_at"]), pub["sats_per_xmr"], self.published_at
        else:
            name, smp, _ = self.choose(now)
            if not smp:
                return None
            obs, sats, at = smp["at"], smp["sats"], None
        nxt = self.next_at(name)
        return {"source": name, "label": self.full_label(name),
                "sats": sats, "observed_at": obs, "age": max(0, now - obs), "published_at": at,
                "fetched_at": self.fetched_at(name), "every": self.every(name), "next_at": nxt or None,
                "next_in": nxt - now if nxt else None, "validity": int(self.validity() or 3600)}

    def full_label(self, name):
        """El nombre de la fuente que se usa; con el nodo-cripto, el exchange del que sale."""
        if name == NODE:
            s = self._node_sample()
            return _tr("label.nodo_de", x=_from(s)) if s and s.get("from") else label(NODE)
        return url_label(self.url_conf()["url"]) if name == "url" else LABELS[name]

    def _node_cards(self, now):
        """cards() con el nodo-cripto: las fuentes suyas que están activadas."""
        ns, st, s = self.node_sources(now), self.node_state(now), self._node_sample()
        ref = {"eur": s["eur"]["btc"], "source": s.get("src"), "label": s["from"]} if s and s["eur"].get("btc") else None
        out = {"xmr": [], "btc": [], "ref": ref, "chosen": s.get("src") if s else None, "now": now, "offer": self.offer_timing(now), "node": st}
        rows = [x for x in ns["list"] if x["enabled"] and x["active"]] if ns else []
        if not rows and s:   # sin el detalle de sus fuentes: su precio
            rows = [{"id": s.get("src"), "name": s["from"] or label(NODE), "sats": s["sats"], "at": s["at"], "age": st["age"], "every": s.get("every"),
                     "prices": {c + "_eur": v for c, v in s["eur"].items()}, "chosen": True, "error": None, "swap": False}]
        for x in rows:
            p, limit = x["prices"], self._node_limit(x["every"])
            base = {"id": x["id"], "label": x["name"], "error": x["error"], "at": x["at"], "age": x["age"], "stale_after": limit,
                    "stale": x["age"] is not None and x["age"] > limit, "note": _tr("nota.nodo_swap", way=SWAP_DIRS[x["way"]]) if x.get("way") else _tr("nota.nodo")}
            if p.get("btc_eur"):
                out["btc"].append({**base, "eur": p["btc_eur"]})
            eur, direct = p.get("xmr_eur"), "xmr_eur" in p
            if eur is None and x["sats"] and ref:
                eur = x["sats"] / 1e8 * ref["eur"]
            out["xmr"].append({**base, "sats": x["sats"], "btc": _btc8(x["sats"]) if x["sats"] else None,
                               "eur": round(eur, 2) if eur is not None else None, "eur_direct": direct, "chosen": x["chosen"]})
        return out

    def _src_error(self, name):
        return self.st["error"] if name == "coingecko" else self._st(name)["error"]

    def cards(self, now=None):
        """Estado → tarjetas de saldo: el precio de cada fuente activada, sin pedir nada (lo que ya se recogió).
        "xmr": € y BTC por 1 XMR por fuente (el € «directo» si la fuente lo da; si no, BTC × el BTC/EUR de
        referencia); "btc": € por 1 BTC de las fuentes que lo dan (CoinGecko y Kraken); "ref": ese BTC/EUR."""
        now = int(now or time.time())
        if self.node_on():
            return self._node_cards(now)
        conf, url = self.sources_conf(), self.url_conf()
        on = [k for k in conf["order"] if k not in conf["off"] and (k != "url" or url["url"])]
        chosen, _, _ = self.choose(now)

        def when(name, at):
            age = max(0, int(now - at)) if at else None
            return {"at": at or None, "age": age, "stale_after": self.stale_after(name),
                    "stale": age is not None and age > self.stale_after(name)}

        btc = []
        for k in on:
            if k == "coingecko":
                f = self.feed
                btc.append({"id": k, "label": LABELS[k], "eur": f["btc"] if f else None,
                            "error": self._src_error(k), **when(k, int(f["src_at"]) if f else None)})
            elif k == "kraken":
                smp = self.samples.get(k)
                e = ((smp or {}).get("eur") or {}).get("btc")
                if e is None and smp:
                    continue   # Kraken responde, pero sin el par en euros: no es fuente de BTC/EUR
                btc.append({"id": k, "label": LABELS[k], "eur": e, "error": self._src_error(k),
                            **when(k, smp["at"] if e is not None else None)})
        live = [r for r in btc if r["eur"] is not None]
        pick = next((r for r in live if not r["stale"]), live[0] if live else None)
        ref = {"eur": pick["eur"], "source": pick["id"], "label": pick["label"]} if pick else None

        xmr = []
        for k in on:
            smp = self.sample(k)
            eur, direct = None, False
            if smp and k == "coingecko" and self.feed:
                eur, direct = self.feed["xmr"], True
            elif smp and k == "kraken" and (smp.get("eur") or {}).get("xmr") is not None:
                eur, direct = smp["eur"]["xmr"], True
            elif smp and ref:
                eur = smp["sats"] / 1e8 * ref["eur"]
            xmr.append({"id": k, "label": url_label(url["url"]) if k == "url" else LABELS[k],
                        "sats": smp["sats"] if smp else None,
                        "btc": format((Decimal(smp["sats"]) * SAT).quantize(SAT), "f") if smp else None,
                        "eur": round(eur, 2) if eur is not None else None, "eur_direct": direct,
                        "chosen": k == chosen, "error": self._src_error(k),
                        "note": SOURCES[k][3] if k in SOURCES else None,
                        **when(k, smp["at"] if smp else None)})
        return {"xmr": xmr, "btc": btc, "ref": ref, "chosen": chosen, "now": now, "offer": self.offer_timing(now)}

    def write_snapshot(self, snapshot):
        if self.price_file is None:
            return
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=self.price_file.parent, delete=False) as f:
                tmp = f.name
                json.dump(snapshot, f)
            os.replace(tmp, self.price_file)
        finally:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)

    def request_refresh(self):
        """El botón «Actualizar»: en la próxima vuelta se piden ya los datos de mercado."""
        self.node_st["next"] = 0
        self.force_pending = True
        self.wake.set()

    def _gap(self, now):
        """Al arrancar: cuántos días de historial pedir. Un año la primera vez; si el panel estuvo parado más de
        una semana (o se restauró una copia antigua), lo que falta desde el último precio guardado."""
        last = self.store.price_last()
        if not self.store.meta("precios_backfill") or last is None:
            return BACKFILL_DAYS
        days = (now - last) / 86400
        return min(BACKFILL_DAYS, math.ceil(days) + 1) if days > 6 else 0

    # ------------------------------------------------------------- pedir ---
    def _get(self, path):
        proxy = self.proxy()
        if proxy and tor_up(proxy):
            self.st["route"] = f"Tor ({proxy[0]}:{proxy[1]})"
            return self.fetch(path, proxy)
        self.st["route"] = _sin_tor(_tr("ruta.directa"), proxy)
        return self.fetch(path, None)

    def fetch_markets(self, now=None):
        now = int(now or time.time())
        lst = self._get(f"/api/v3/coins/markets?vs_currency={VS}&ids={','.join(COINS.values())}"
                        "&price_change_percentage=24h,7d&precision=full")
        if not isinstance(lst, list):
            raise FetchError(_tr("err.inesperada", fuente="CoinGecko"))
        by_id = {x.get("id"): x for x in lst if isinstance(x, dict)}
        out = {}
        for coin, cid in COINS.items():
            x = by_id.get(cid)
            if not x or _num(x.get("current_price")) is None:
                continue
            out[coin] = {
                "price": _num(x.get("current_price")),
                "ch24": _num(x.get("price_change_percentage_24h_in_currency", x.get("price_change_percentage_24h"))),
                "ch7": _num(x.get("price_change_percentage_7d_in_currency")),
                "high24": _num(x.get("high_24h")), "low24": _num(x.get("low_24h")),
                "market_cap": _num(x.get("market_cap")), "rank": x.get("market_cap_rank") if isinstance(x.get("market_cap_rank"), int) else None,
                "volume": _num(x.get("total_volume")), "ath": _num(x.get("ath")), "ath_date": _ts(x.get("ath_date")),
                "updated": _ts(x.get("last_updated")),
            }
            self.store.save_prices(coin, [(now, out[coin]["price"], out[coin]["market_cap"], out[coin]["volume"])])
        if not out:
            raise FetchError(_tr("err.coingecko_vacio"))
        if all(c in out and out[c]["price"] > 0 and 0 < (out[c]["updated"] or 0) <= now for c in ("btc", "xmr")):
            src = min(out[c]["updated"] for c in ("btc", "xmr"))
            self.feed = {"src_at": src, "btc": out["btc"]["price"], "xmr": out["xmr"]["price"]}
            self.publish_price(now)
            self.store.set_meta("coingecko_pair", self.feed)
        self.store.set_meta("precios_markets", {**(self.store.meta("precios_markets") or {}), **out})
        self.st["markets_at"] = now

    def fetch_chart(self, days):
        for coin, cid in COINS.items():
            d = self._get(f"/api/v3/coins/{cid}/market_chart?vs_currency={VS}&days={days}")
            if not isinstance(d, dict):
                raise FetchError(_tr("err.inesperada", fuente="CoinGecko"))
            caps = {int(p[0] // 1000): _num(p[1]) for p in d.get("market_caps") or [] if isinstance(p, list) and len(p) == 2}
            vols = {int(p[0] // 1000): _num(p[1]) for p in d.get("total_volumes") or [] if isinstance(p, list) and len(p) == 2}
            pts = []
            for p in d.get("prices") or []:
                if isinstance(p, list) and len(p) == 2 and _num(p[0]) is not None and _num(p[1]) is not None:
                    t = int(p[0] // 1000)
                    pts.append((t, _num(p[1]), caps.get(t), vols.get(t)))
            self.store.save_prices(coin, pts)

    def markets_every(self, now=None):
        """Cada cuánto se piden los datos de mercado (igual lea o no el ASB el precio)."""
        return self.every("coingecko")

    def round(self, force=False, now=None):
        """Lo que toque pedir ahora. → True si se pidió algo."""
        now = now or time.time()
        if self.node_on():
            return False   # con el nodo-cripto no se pide nada a CoinGecko
        if now < self.st["retry_at"]:
            return False   # CoinGecko pidió esperar: ni con «Actualizar»
        if force and now - self.st["markets_at"] < FORCE_MIN:
            force = False
        did = False
        with self.lock:
            if self.fill_days is None:
                self.fill_days = self._gap(now)
            # Una cosa por vuelta (cada 30 s): por Tor la salida la comparten muchos y CoinGecko corta si van
            # muchas peticiones seguidas.
            try:
                if force or now - self.st["markets_at"] >= self.markets_every(now):
                    self.fetch_markets(now)
                    did = True
                elif self.fill_days:
                    self.fetch_chart(self.fill_days)
                    self.store.set_meta("precios_backfill", int(now))
                    self.fill_days = 0
                    did = True
                elif now - self.st["charts_at"] >= CHARTS_EVERY:
                    self.fetch_chart(7)
                    self.st["charts_at"] = now
                    did = True
                self.st["error"] = None
            except Exception as e:  # noqa: BLE001
                self.st["error"] = str(e)[:200]
                self.st["retry_at"] = now + (getattr(e, "retry_after", None) or 120)
        return did

    def loop(self):
        try:   # al arrancar: el archivo del atomic_xmr con el mejor precio guardado, sin esperar a la primera consulta
            self.publish_price()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(10)
        while True:
            force, self.force_pending = self.force_pending, False
            wait = 30
            for rnd in (self.node_round, self.url_round, self.sources_round):
                try:
                    nxt = rnd()
                    if nxt is not None:
                        wait = max(1, min(wait, nxt))
                except Exception:  # noqa: BLE001
                    pass
            for rnd in (lambda: self.round(force=force), self.node_tick):
                try:
                    rnd()
                except Exception:  # noqa: BLE001
                    pass
            self.wake.wait(wait)
            self.wake.clear()

    # ------------------------------------------------------------- datos ---
    def data(self, rng="7d", now=None):
        now = int(now or time.time())
        span = RANGES.get(rng, RANGES["7d"])
        rng = rng if rng in RANGES else "7d"
        first = self.store.price_first()
        since = now - span if span else (first or now - 86400)
        bucket = max(60, (now - since) // MAX_POINTS)
        series = {c: self.store.prices(c, since, bucket) for c in COINS}
        bx = dict(series["btc"])
        series["xmrbtc"] = [[t, p / bx[t]] for t, p in series["xmr"] if bx.get(t)]
        m = self.store.meta("precios_markets") or {}
        coins = {c: dict(m.get(c) or {}) for c in COINS}
        for c in COINS:   # sin datos de mercado aún: el último precio guardado
            if coins[c].get("price") is None and series[c]:
                coins[c]["price"] = series[c][-1][1]
        node = self.node_on() and (self._node_sample() or {"eur": {}, "sats": None, "src": None})
        if node:
            coins = {c: self._node_coin(c, node["eur"].get(c), node.get("src"), now) for c in COINS}
        b, x = coins["btc"], coins["xmr"]
        day = self.store.prices("xmr", now - 86400, 300), dict(self.store.prices("btc", now - 86400, 300))
        r24 = [p / day[1][t] for t, p in day[0] if day[1].get(t)]
        rate = node["sats"] / 1e8 if node and node["sats"] else _ratio(x.get("price"), b.get("price"))
        ch = lambda k: (((1 + x[k] / 100) / (1 + b[k] / 100) - 1) * 100 if x.get(k) is not None and b.get(k) is not None else None)  # noqa: E731
        coins["xmrbtc"] = {"price": rate, "ch24": ch("ch24"), "ch7": ch("ch7"),
                           "high24": max(r24 + ([rate] if rate else [])) if r24 or rate else None,
                           "low24": min(r24 + ([rate] if rate else [])) if r24 or rate else None}
        if node:
            coins["xmrbtc"].update(self._node_range("xmr_btc", node.get("src")))
            return {"range": rng, "coins": coins, "series": series, "updated": self.node_st["at"] or None, "charts_at": None,
                    "route": self.node_st["route"], "error": self.node_st["error"] or self.node_why, "next_in": max(0, int(self.node_st["next"] - now)),
                    "since": first, "every": self.every(NODE), "charts_every": None, "node": self.node_state(now),
                    "asb_feed": self.feed_status(now), "cards": self.cards(now)}
        every = self.markets_every(now)
        due = max(self.st["markets_at"] + every, self.st["retry_at"]) if self.st["markets_at"] else self.st["retry_at"]
        return {"range": rng, "coins": coins, "series": series, "updated": self.st["markets_at"] or None,
                "charts_at": self.st["charts_at"] or None, "route": self.st["route"], "error": self.st["error"],
                "next_in": max(0, int(due - now)), "since": first, "every": every, "charts_every": CHARTS_EVERY,
                "node": None, "asb_feed": self.feed_status(now), "cards": self.cards(now)}

    def _node_range(self, pair, src):
        """Máximos y mínimos de un par en el nodo: los de la fuente en uso o, si no lo tiene, los de la que usa el nodo."""
        out, doc = {}, self._node_doc() or {"pairs": {}, "sources": []}
        for r, k in (("24h", "24"), ("7d", "7"), ("30d", "30")):
            got = self._node_extremes(r, pair, doc)
            x = got.get(src) or got.get((doc["pairs"].get(pair) or {}).get("source"))
            if x:
                out.update({"high" + k: x["max"][1], "low" + k: x["min"][1]})
        return out

    def _node_coin(self, coin, price, src, now):
        if price is None:
            last = self.store.price_latest(coin)
            price = last[1] if last else None
        out = {"price": price}
        for k, secs, window in (("ch24", 86400, 7200), ("ch7", 7 * 86400, 43200)):
            old = self.store.price_near(coin, now - secs, window) if price else None
            out[k] = (price / old[1] - 1) * 100 if old else None
        return {**out, **self._node_range(coin + "_eur", src)}

    # ------------------------------------------------ fuente para el ASB ---
    def feed_ask(self, now=None):
        """BTC por 1 XMR, con 8 decimales, para el ASB: el de la fuente que se publica (la primera de la lista con
        precio reciente; si ninguna, el último que hay, sea de cuando sea). → (texto, edad en s).
        FeedStale solo si no hay ningún precio (o sale uno imposible)."""
        now = now or time.time()
        name, smp, _ = self.choose(now)
        if not smp:
            if self.node_on():
                raise FeedStale(_tr("feed.sin_nodo") + (_tr("feed.ultimo_error", error=self.node_st["error"] or self.node_why)
                                                        if self.node_st["error"] or self.node_why else _tr("feed.arrancando")))
            if self.url_conf()["url"] and "url" not in self.sources_conf()["off"]:
                err = self.url_st.get("error")
                raise FeedStale(_tr("feed.sin_url") + (_tr("feed.ultimo_error", error=err) if err else ""))
            return self.coingecko_ask(now)
        return format((Decimal(smp["sats"]) * SAT).quantize(SAT), "f"), max(0, int(now - smp["at"]))

    def coingecko_ask(self, now=None):
        now = now or time.time()
        f = self.feed
        if not f:
            err = self.st.get("error")
            raise FeedStale(_tr("feed.sin_coingecko") + (_tr("feed.ultimo_error", error=err) if err else _tr("feed.arrancando")))
        age = max(0, int(now - f["src_at"]))
        ask = (Decimal(repr(f["xmr"])) / Decimal(repr(f["btc"]))).quantize(SAT, rounding=ROUND_HALF_EVEN)
        if not SAT <= ask < 1:
            raise FeedStale(_tr("feed.fuera_rango", ask=ask))
        return format(ask, "f"), age

    def feed_status(self, now=None):
        now = now or time.time()
        conf = self.url_conf()
        name, _, _ = self.choose(now)
        name = name or (NODE if self.node_on() else "url" if conf["url"] else "coingecko")
        out = {"every": self.every(name),
               "ask": None, "age": None, "why": None,
               "source": url_label(conf["url"]) if name == "url" else name, "label": self.full_label(name) if name == NODE else LABELS[name],
               "url_every": conf["every"], "url_error": self.url_st["error"] if conf["url"] else None,
               "url_at": self.url_st["at"] or None, "url_route": self.url_st["route"] if conf["url"] else None}
        try:
            out["ask"], out["age"] = self.feed_ask(now)
        except FeedStale as e:
            out["why"] = str(e)
        return out


class FeedStale(Exception):
    pass
