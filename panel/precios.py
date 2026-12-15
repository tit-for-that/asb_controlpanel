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
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from decimal import ROUND_HALF_EVEN, Decimal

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
            raise FetchError("El proxy Tor cerró la conexión")
        buf += c
    return buf


def socks5_connect(proxy, host, port, timeout=40):
    """Conexión TCP a host:port a través de un proxy SOCKS5 (el nombre lo resuelve Tor, no el sistema)."""
    s = socket.create_connection(proxy, timeout=timeout)
    try:
        s.sendall(b"\x05\x01\x00")
        if _recv(s, 2) != b"\x05\x00":
            raise FetchError("El proxy Tor no acepta la conexión")
        h = host.encode("idna")
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(h)]) + h + struct.pack(">H", port))
        rep = _recv(s, 4)
        if rep[1] != 0:
            raise FetchError(f"Tor no pudo llegar a {host} (SOCKS {rep[1]})")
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
        raise FetchError("CoinGecko pide esperar (demasiadas peticiones)", retry_after=max(60, min(wait, 3600)))
    if r.status != 200:
        raise FetchError(f"CoinGecko respondió {r.status}", retry_after=120)
    try:
        return json.loads(body)
    except ValueError:
        raise FetchError("CoinGecko devolvió algo que no es JSON (¿bloqueo a la salida de Tor?)", retry_after=120) from None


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
        raise FetchError(f"{name} pide esperar (demasiadas peticiones)")
    if r.status != 200:
        raise FetchError(f"{name} respondió {r.status}")
    if len(raw_body) > max_bytes:
        raise FetchError(f"La respuesta de {name} es demasiado grande")
    try:
        return json.loads(raw_body)
    except ValueError:
        raise FetchError(f"{name} devolvió algo que no es JSON (¿bloqueo a la salida de Tor?)") from None


def _sats(btc_per_xmr, name):
    """BTC por 1 XMR (texto o número) → satoshis por XMR, entero y en un rango posible."""
    try:
        v = Decimal(str(btc_per_xmr))
    except (ArithmeticError, ValueError):
        raise FetchError(f"{name} no dio un precio numérico") from None
    if not v.is_finite():
        raise FetchError(f"{name} no dio un precio numérico")
    sats = int((v / SAT).to_integral_value(rounding=ROUND_HALF_EVEN))
    if not 1 <= sats < 100_000_000:
        raise FetchError(f"Precio de {name} fuera de rango ({v} BTC por XMR)")
    return sats


def parse_kraken(d):
    """Ticker público de Kraken, par XMR/BTC: el último precio negociado («c»)."""
    if not isinstance(d, dict):
        raise FetchError("Respuesta inesperada de Kraken")
    if d.get("error"):
        raise FetchError("Kraken: " + "; ".join(str(e) for e in d["error"])[:150])
    res = d.get("result")
    if not isinstance(res, dict) or not res:
        raise FetchError("Kraken no devolvió el par XMR/BTC (¿no disponible en esta región?)")
    keys = [k for k in res if "XMR" in str(k) and ("XBT" in str(k) or "BTC" in str(k))]
    if not keys and len(res) > 1:
        raise FetchError("Kraken no devolvió el par XMR/BTC (¿no disponible en esta región?)")
    t = res[keys[0]] if keys else next(iter(res.values()))
    try:
        last = t["c"][0]
    except (TypeError, KeyError, IndexError):
        raise FetchError("Kraken no trae el último precio del par XMR/BTC") from None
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
        raise FetchError("Respuesta inesperada de Wagyu")
    if d.get("error") or d.get("code"):
        raise FetchError(f"Wagyu: {str(d.get('error') or d.get('code'))[:150]}")
    if d.get("fromSymbol") not in (None, "XMR") or d.get("toSymbol") not in (None, "BTC") \
            or str(d.get("fromAmount")) != str(WAGYU_ONE_XMR):
        raise FetchError("Wagyu cotizó otro par u otra cantidad")
    to = d.get("toAmount")
    if not isinstance(to, (str, int)) or not str(to).isdigit():
        raise FetchError("Wagyu no trae toAmount")
    return _sats(Decimal(int(to)) * SAT, "Wagyu")


def parse_changenow(d):
    """Estimación de ChangeNOW para cambiar 1 XMR a BTC (estimatedAmount en BTC, ya con su comisión)."""
    if not isinstance(d, dict):
        raise FetchError("Respuesta inesperada de ChangeNOW")
    if d.get("error"):
        raise FetchError(f"ChangeNOW: {str(d.get('message') or d.get('error'))[:150]}")
    v = d.get("estimatedAmount")
    if not isinstance(v, (int, float, str)) or isinstance(v, bool):
        raise FetchError("ChangeNOW no trae estimatedAmount")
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
ALL_SOURCES = ["url", "coingecko", *SOURCES]
LABELS = {"url": "URL propia", "coingecko": "CoinGecko", **{k: v[0] for k, v in SOURCES.items()}}
SOURCE_EVERY = 300         # cada fuente extra, cada 5 min mientras esté activada
SOURCE_RETRY = 120         # tras un fallo
STALE_AFTER = 1800         # un precio de más de 30 min no se elige si otra fuente lo tiene más reciente
SPREAD_WARN = 3.0          # % de diferencia con la mediana a partir del que se avisa
# Cada cuánto se pide cada fuente (Estado → Precios → Configuración): (mínimo, máximo, por defecto) en segundos.
# Los mínimos respetan los límites de las API públicas (y por Tor la salida la comparten muchos): CoinGecko corta
# con pocas peticiones por minuto; a Kraken le sobra con 30 s; Wagyu y ChangeNOW piden una cotización cada vez.
INTERVALS = {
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
        raise SourcesError("Los intervalos tienen que ir por fuente.")
    out = {}
    for k, v in intervals.items():
        if k not in INTERVALS:
            raise SourcesError(f"Fuente desconocida: {k}")
        lo, hi, _ = INTERVALS[k]
        if isinstance(v, bool) or not isinstance(v, (int, float, str)):
            raise SourcesError(f"{LABELS[k]}: el intervalo tiene que ser un número de segundos.")
        try:
            n = float(str(v).strip())
        except ValueError:
            raise SourcesError(f"{LABELS[k]}: el intervalo tiene que ser un número de segundos.") from None
        if not math.isfinite(n) or n != int(n):
            raise SourcesError(f"{LABELS[k]}: el intervalo tiene que ser un número entero de segundos.")
        n = int(n)
        if not lo <= n <= hi:
            raise SourcesError(f"{LABELS[k]}: el intervalo tiene que estar entre {lo} y {hi} segundos.")
        out[k] = n
    return out


def check_url_conf(url, every):
    """(url, every) válidos o PriceUrlError. URL vacía: CoinGecko."""
    url = str(url or "").strip()
    if url:
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname or len(url) > 500
                or any(c.isspace() or ord(c) < 32 for c in url)):
            raise PriceUrlError("La URL de precio tiene que ser http:// o https:// con un servidor (como mucho 500 caracteres).")
        try:
            parts.port
        except ValueError:
            raise PriceUrlError("El puerto de la URL de precio no es válido.") from None
    try:
        every = int(every)
    except (TypeError, ValueError):
        raise PriceUrlError("El intervalo tiene que ser un número de segundos.") from None
    if not URL_EVERY_MIN <= every <= URL_EVERY_MAX:
        raise PriceUrlError(f"El intervalo tiene que estar entre {URL_EVERY_MIN} y {URL_EVERY_MAX} segundos.")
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
        raise FetchError(f"La URL de precio respondió {r.status}")
    if len(body) > URL_MAX_BYTES:
        raise FetchError("La respuesta de la URL de precio pasa de 4 KB")
    try:
        d = json.loads(body)
    except ValueError:
        raise FetchError("La URL de precio no devolvió JSON") from None
    if not isinstance(d, dict):
        raise FetchError("La URL de precio no devolvió un objeto JSON")
    sats, at = d.get("sats_per_xmr"), d.get("observed_at")
    if type(sats) is not int or type(at) is not int or not 1 <= sats < 100_000_000 or at <= 0:
        raise FetchError("La URL de precio no trae sats_per_xmr y observed_at válidos (enteros)")
    return {"sats_per_xmr": sats, "observed_at": at}


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _ratio(a, b):
    return a / b if a is not None and b else None


def _ts(iso):
    try:
        return calendar.timegm(time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return None


class Prices:
    def __init__(self, store, proxy=tor_proxy, fetch=get_json, price_file=None, fetch_url=get_price_url,
                 fetch_source=fetch_quote, validity=lambda: 3600, direct_label=lambda: "directamente"):
        self.store, self.proxy, self.fetch, self.fetch_url = store, proxy, fetch, fetch_url
        self.fetch_source, self.validity, self.direct_label = fetch_source, validity, direct_label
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
        if not conf["url"]:
            return None
        if now >= self.url_st["next"]:
            host = urllib.parse.urlsplit(conf["url"]).hostname or ""
            proxy = None if local_host(host) else self.proxy()
            onion = host.lower().rstrip(".").endswith(".onion")
            try:
                if proxy and tor_up(proxy):
                    self.url_st["route"] = f"Tor ({proxy[0]}:{proxy[1]})"
                elif onion:
                    raise FetchError("Para una dirección .onion hace falta Tor en marcha")
                else:
                    self.url_st["route"] = "directamente" if local_host(host) else \
                        "directamente (no hay Tor en " + (f"{proxy[0]}:{proxy[1]}" if proxy else "este nodo") + ")"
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

    # ------------------------------------------------ fuentes y respaldo ---
    def sources_conf(self):
        """{"order": todas las fuentes en el orden elegido, "off": las desactivadas}."""
        c = self.store.meta("precio_fuentes") or {}
        order = [k for k in c.get("order") or [] if k in ALL_SOURCES]
        order += [k for k in ALL_SOURCES if k not in order]
        off = sorted(k for k in c.get("off") or [] if k in ALL_SOURCES and k != "coingecko")
        return {"order": order, "off": off}

    def set_sources_conf(self, order=None, off=None):
        cur = self.sources_conf()
        order = cur["order"] if order is None else order
        off = cur["off"] if off is None else off
        if not isinstance(order, list) or sorted(order) != sorted(ALL_SOURCES):
            raise SourcesError("El orden tiene que tener cada fuente una vez.")
        if not isinstance(off, list) or any(k not in ALL_SOURCES for k in off):
            raise SourcesError("Fuente desconocida.")
        if "coingecko" in off:
            raise SourcesError("CoinGecko no se puede desactivar: también da los datos de Mercado.")
        self.store.set_meta("precio_fuentes", {"order": order, "off": sorted(set(off))})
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
        return {k: self.every(k) for k in INTERVALS}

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
            if k in SOURCES:   # si ya toca con el intervalo nuevo, se pide en la próxima vuelta
                st = self.src_st[k]
                st["next"] = min(st["next"], st["at"] + v) if st["at"] else 0
        self.store.set_meta("precio_intervalos", {k: v for k, v in stored.items() if k in INTERVALS and k != "url"})
        self.wake.set()
        return self.intervals()

    def sample(self, name):
        """{"sats", "at"} del último precio de una fuente, o None."""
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
        every = self.every(name)
        return max(60, min(max(STALE_AFTER, 2 * every), int(self.validity() or 3600)))

    def candidates(self):
        """Fuentes activas y con precio, en el orden elegido (la URL propia, solo si está puesta)."""
        conf = self.sources_conf()
        return [k for k in conf["order"] if k not in conf["off"] and self.sample(k)]

    def choose(self, now=None):
        """(fuente, muestra, motivo): la primera de la lista con precio reciente; si ninguna lo tiene, la primera
        con algún precio (el ASB decide por la fecha). (None, None, motivo) si no hay ninguno."""
        now = now or time.time()
        cands = self.candidates()
        if not cands:
            return None, None, "ninguna fuente activada tiene precio todavía"
        for k in cands:
            smp = self.sample(k)
            if now - smp["at"] <= self.stale_after(k):
                return k, smp, None
        k = cands[0]
        return k, self.sample(k), "ninguna fuente tiene un precio reciente: se deja el último de " + LABELS[k]

    def publish_price(self, now=None):
        if self.price_file is None:
            return
        name, smp, _ = self.choose(now)
        if not smp:
            return
        source = url_label(self.url_conf()["url"]) if name == "url" else name
        snapshot = {"sats_per_xmr": smp["sats"], "observed_at": smp["at"], "source": source}
        if snapshot != self.published or not self.price_file.exists():
            self.write_snapshot(snapshot)
            self.published = snapshot
            self.published_at = int(now or time.time())

    def sources_round(self, now=None):
        """Pide a las fuentes extra activadas a las que les toque. → segundos hasta la próxima (None si ninguna)."""
        now = now or time.time()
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
                    st["route"] = self.direct_label() + " (no hay Tor en " + (
                        f"{proxy[0]}:{proxy[1]}" if proxy else "este nodo") + ")"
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
        for k in conf["order"]:
            smp = self.sample(k)
            age = max(0, int(now - smp["at"])) if smp else None
            if k == "coingecko":
                st = {"error": self.st["error"], "route": self.st["route"], "at": self.st["markets_at"] or None,
                      "every": self.every(k)}
                note = "XMR/EUR ÷ BTC/EUR (media de mercados); también da los datos de Mercado"
            elif k == "url":
                st = {"error": self.url_st["error"], "route": self.url_st["route"], "at": self.url_st["at"] or None,
                      "every": url["every"]}
                note = url_label(url["url"]) if url["url"] else "sin URL"
            else:
                s = self.src_st[k]
                st = {"error": s["error"], "route": s["route"], "at": s["at"] or None, "every": self.every(k)}
                note = SOURCES[k][3]
            on = k not in conf["off"] and (k != "url" or bool(url["url"]))
            stale = smp is not None and age > self.stale_after(k)
            if on and smp and not stale:
                fresh[k] = smp["sats"]
            rows.append({"id": k, "label": LABELS[k], "enabled": k not in conf["off"], "available": k != "url" or bool(url["url"]),
                         "sats_per_xmr": smp["sats"] if smp else None,
                         "btc_per_xmr": format((Decimal(smp["sats"]) * SAT).quantize(SAT), "f") if smp else None,
                         "observed_at": smp["at"] if smp else None, "age": age, "stale": stale,
                         "stale_after": self.stale_after(k), "note": note, "chosen": k == chosen, **st})
        med = _median(list(fresh.values()))
        for r in rows:
            r["deviation"] = (round((r["sats_per_xmr"] / med - 1) * 100, 2)
                              if med and r["sats_per_xmr"] and r["id"] in fresh else None)
        dev = next((r["deviation"] for r in rows if r["chosen"]), None)
        warn = None
        if dev is not None and len(fresh) >= 2 and abs(dev) > SPREAD_WARN:
            warn = (f"El precio que usa el atomic_xmr ({LABELS[chosen]}) se separa un {abs(dev):.1f} % de la mediana "
                    f"de las fuentes (más de {SPREAD_WARN:g} %).")
        return {"sources": rows, "order": conf["order"], "off": conf["off"], "chosen": chosen, "why": why,
                "median_sats": med, "warning": warn, "published": self.published, "validity": int(self.validity() or 3600),
                "every": SOURCE_EVERY, "spread_warn": SPREAD_WARN, "now": now,
                "intervals": {k: {"every": self.every(k), "min": lo, "max": hi, "default": d}
                              for k, (lo, hi, d) in INTERVALS.items()}}

    def next_at(self, name):
        """Cuándo toca volver a pedir una fuente (unix). 0 = en cuanto pase el bucle (aún no se ha pedido)."""
        if name == "coingecko":
            st = self.st
            return int(max(st["markets_at"] + self.every(name), st["retry_at"]) if st["markets_at"] else st["retry_at"])
        if name == "url":
            return int(self.url_st["next"])
        return int(self.src_st[name]["next"])

    def fetched_at(self, name):
        """Última vez que la fuente respondió bien (unix) o None."""
        at = (self.st["markets_at"] if name == "coingecko" else self.url_st["at"] if name == "url"
              else self.src_st[name]["at"])
        return int(at) if at else None

    def offer_timing(self, now=None):
        """Estado → «Tu oferta»: de cuándo es el precio que lee el atomic_xmr (observed_at del archivo, lo que mira
        para darlo por válido), cuándo se escribió, de qué fuente, cada cuánto se pide esa fuente y cuándo toca.
        Sin nada publicado todavía: la fuente que se publicaría. None si no hay ningún precio."""
        now = int(now or time.time())
        pub = self.published
        if pub:
            src = pub["source"]
            name = src if src in ALL_SOURCES else "url"
            obs, sats, at = int(pub["observed_at"]), pub["sats_per_xmr"], self.published_at
        else:
            name, smp, _ = self.choose(now)
            if not smp:
                return None
            obs, sats, at = smp["at"], smp["sats"], None
        nxt = self.next_at(name)
        return {"source": name, "label": url_label(self.url_conf()["url"]) if name == "url" else LABELS[name],
                "sats": sats, "observed_at": obs, "age": max(0, now - obs), "published_at": at,
                "fetched_at": self.fetched_at(name), "every": self.every(name), "next_at": nxt or None,
                "next_in": nxt - now if nxt else None, "validity": int(self.validity() or 3600)}

    def _src_error(self, name):
        return (self.st["error"] if name == "coingecko" else self.url_st["error"] if name == "url"
                else self.src_st[name]["error"])

    def cards(self, now=None):
        """Estado → tarjetas de saldo: el precio de cada fuente activada, sin pedir nada (lo que ya se recogió).
        "xmr": € y BTC por 1 XMR por fuente (el € «directo» si la fuente lo da; si no, BTC × el BTC/EUR de
        referencia); "btc": € por 1 BTC de las fuentes que lo dan (CoinGecko y Kraken); "ref": ese BTC/EUR."""
        now = int(now or time.time())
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
        self.st["route"] = "directamente (no hay Tor en " + (f"{proxy[0]}:{proxy[1]}" if proxy else "este nodo") + ")"
        return self.fetch(path, None)

    def fetch_markets(self, now=None):
        now = int(now or time.time())
        lst = self._get(f"/api/v3/coins/markets?vs_currency={VS}&ids={','.join(COINS.values())}"
                        "&price_change_percentage=24h,7d&precision=full")
        if not isinstance(lst, list):
            raise FetchError("Respuesta inesperada de CoinGecko")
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
            raise FetchError("CoinGecko no dio precios de BTC ni de XMR")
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
                raise FetchError("Respuesta inesperada de CoinGecko")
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
            for rnd in (self.url_round, self.sources_round):
                try:
                    nxt = rnd()
                    if nxt is not None:
                        wait = max(1, min(wait, nxt))
                except Exception:  # noqa: BLE001
                    pass
            try:
                self.round(force=force)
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
        b, x = coins["btc"], coins["xmr"]
        day = self.store.prices("xmr", now - 86400, 300), dict(self.store.prices("btc", now - 86400, 300))
        r24 = [p / day[1][t] for t, p in day[0] if day[1].get(t)]
        rate = _ratio(x.get("price"), b.get("price"))
        ch = lambda k: (((1 + x[k] / 100) / (1 + b[k] / 100) - 1) * 100 if x.get(k) is not None and b.get(k) is not None else None)  # noqa: E731
        coins["xmrbtc"] = {"price": rate, "ch24": ch("ch24"), "ch7": ch("ch7"),
                           "high24": max(r24 + ([rate] if rate else [])) if r24 or rate else None,
                           "low24": min(r24 + ([rate] if rate else [])) if r24 or rate else None}
        every = self.markets_every(now)
        due = max(self.st["markets_at"] + every, self.st["retry_at"]) if self.st["markets_at"] else self.st["retry_at"]
        return {"range": rng, "coins": coins, "series": series, "updated": self.st["markets_at"] or None,
                "charts_at": self.st["charts_at"] or None, "route": self.st["route"], "error": self.st["error"],
                "next_in": max(0, int(due - now)), "since": first, "every": every, "charts_every": CHARTS_EVERY,
                "asb_feed": self.feed_status(now), "cards": self.cards(now)}

    # ------------------------------------------------ fuente para el ASB ---
    def feed_ask(self, now=None):
        """BTC por 1 XMR, con 8 decimales, para el ASB: el de la fuente que se publica (la primera de la lista con
        precio reciente; si ninguna, el último que hay, sea de cuando sea). → (texto, edad en s).
        FeedStale solo si no hay ningún precio (o sale uno imposible)."""
        now = now or time.time()
        name, smp, _ = self.choose(now)
        if not smp:
            if self.url_conf()["url"] and "url" not in self.sources_conf()["off"]:
                err = self.url_st.get("error")
                raise FeedStale("todavía no hay precio de la URL configurada" + (f" (último error: {err})" if err else ""))
            return self.coingecko_ask(now)
        return format((Decimal(smp["sats"]) * SAT).quantize(SAT), "f"), max(0, int(now - smp["at"]))

    def coingecko_ask(self, now=None):
        now = now or time.time()
        f = self.feed
        if not f:
            err = self.st.get("error")
            raise FeedStale("todavía no hay precio de CoinGecko" + (f" (último error: {err})" if err else " (el panel acaba de arrancar)"))
        age = max(0, int(now - f["src_at"]))
        ask = (Decimal(repr(f["xmr"])) / Decimal(repr(f["btc"]))).quantize(SAT, rounding=ROUND_HALF_EVEN)
        if not SAT <= ask < 1:
            raise FeedStale(f"precio XMR/BTC fuera de rango ({ask})")
        return format(ask, "f"), age

    def feed_status(self, now=None):
        now = now or time.time()
        conf = self.url_conf()
        name, _, _ = self.choose(now)
        name = name or ("url" if conf["url"] else "coingecko")
        out = {"every": self.every(name),
               "ask": None, "age": None, "why": None,
               "source": url_label(conf["url"]) if name == "url" else name, "label": LABELS[name],
               "url_every": conf["every"], "url_error": self.url_st["error"] if conf["url"] else None,
               "url_at": self.url_st["at"] or None, "url_route": self.url_st["route"] if conf["url"] else None}
        try:
            out["ask"], out["age"] = self.feed_ask(now)
        except FeedStale as e:
            out["why"] = str(e)
        return out


class FeedStale(Exception):
    pass
