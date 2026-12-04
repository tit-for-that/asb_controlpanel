"""Precios de BTC y XMR en euros (CoinGecko) para la pestaña Precios de Mercado.

- Se piden por Tor (SOCKS5 en 127.0.0.1:9050, o ASB_PANEL_TOR) si está en marcha; si no, directamente.
- Cada 20 min los datos de mercado (precio, cambio 24 h / 7 d, máximo y mínimo 24 h, capitalización, volumen,
  máximo histórico) y cada 6 h la gráfica de 7 días. La primera vez, además, un año de historial diario.
- Todo se guarda en la base de datos del panel (tabla prices): el historial no se pierde y crece sin límite.
- XMR/BTC no lo da CoinGecko directamente: es XMR/EUR ÷ BTC/EUR.
- Para ASB se publica el último par completo en un archivo privado junto al config.toml (coingecko-price.json:
  sats_per_xmr, observed_at y source). El ASB no pide precios: solo lee ese archivo.
- URL de precio propia (Configuración → Precio del ASB; antes maker.get_price_url del ASB): si está puesta, el panel
  la consulta cada «every» segundos (900 por defecto; 30 s después de un fallo) y publica lo que da en vez de
  CoinGecko. Devuelve el mismo JSON que antes aceptaba el ASB: {"sats_per_xmr": N, "observed_at": unix}, como mucho
  4 KB, sin redirecciones. Va por Tor si está en marcha (directa a la red local y a localhost); las .onion, solo por Tor.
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
    v = os.environ.get("ASB_PANEL_TOR", "127.0.0.1:9050").strip()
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


class PriceUrlError(ValueError):
    pass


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
    def __init__(self, store, proxy=tor_proxy, fetch=get_json, price_file=None, fetch_url=get_price_url):
        self.store, self.proxy, self.fetch, self.fetch_url = store, proxy, fetch, fetch_url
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
            if not url and self.feed:
                try:
                    self.publish_price()   # vuelta a CoinGecko: el archivo del ASB, ya con su precio
                except (OSError, FeedStale):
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
                self.write_snapshot({**self.url_sample, "source": url_label(conf["url"])})
                self.url_st.update(at=int(now), error=None, next=now + conf["every"])
            except Exception as e:  # noqa: BLE001
                self.url_st.update(error=str(e)[:200], next=now + URL_RETRY)
        return max(0, self.url_st["next"] - now)

    def publish_price(self):
        if self.price_file is None:
            return
        if self.url_conf()["url"]:
            return   # el ASB lee lo que da la URL configurada
        ask, _ = self.coingecko_ask()
        self.write_snapshot({"sats_per_xmr": int(Decimal(ask) / SAT), "observed_at": self.feed["src_at"],
                             "source": "coingecko"})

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
            self.publish_price()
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
        return MARKETS_EVERY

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
        time.sleep(10)
        while True:
            force, self.force_pending = self.force_pending, False
            wait = 30
            try:
                nxt = self.url_round()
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
                "asb_feed": self.feed_status(now)}

    # ------------------------------------------------ fuente para el ASB ---
    def feed_ask(self, now=None):
        """BTC por 1 XMR, con 8 decimales, para el ASB: el último que hay, sea de cuando sea. → (texto, edad en s).
        Es el de la URL configurada si la hay; si no, el de CoinGecko.
        FeedStale solo si nunca hubo precio (o sale uno imposible)."""
        now = now or time.time()
        if self.url_conf()["url"]:
            u = self.url_sample
            if not u:
                err = self.url_st.get("error")
                raise FeedStale("todavía no hay precio de la URL configurada" + (f" (último error: {err})" if err else ""))
            return format((Decimal(u["sats_per_xmr"]) * SAT).quantize(SAT), "f"), max(0, int(now - u["observed_at"]))
        return self.coingecko_ask(now)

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
        out = {"every": conf["every"] if conf["url"] else MARKETS_EVERY, "ask": None, "age": None, "why": None,
               "source": url_label(conf["url"]) if conf["url"] else "coingecko",
               "url_every": conf["every"], "url_error": self.url_st["error"] if conf["url"] else None,
               "url_at": self.url_st["at"] or None, "url_route": self.url_st["route"] if conf["url"] else None}
        try:
            out["ask"], out["age"] = self.feed_ask(now)
        except FeedStale as e:
            out["why"] = str(e)
        return out


class FeedStale(Exception):
    pass
