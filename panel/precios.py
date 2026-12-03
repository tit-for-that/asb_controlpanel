"""Precios de BTC y XMR en euros (CoinGecko) para la pestaña Precios de Mercado.

- Se piden por Tor (SOCKS5 en 127.0.0.1:9050, o ASB_PANEL_TOR) si está en marcha; si no, directamente.
- Cada 5 min los datos de mercado (precio, cambio 24 h / 7 d, máximo y mínimo 24 h, capitalización, volumen,
  máximo histórico) y cada 30 min la gráfica de 7 días. La primera vez, además, un año de historial diario.
- Todo se guarda en la base de datos del panel (tabla prices): el historial no se pierde y crece sin límite.
- XMR/BTC no lo da CoinGecko directamente: es XMR/EUR ÷ BTC/EUR.
- Fuente de precio para el ASB: un servidor solo en 127.0.0.1 que contesta como la API de Exolix
  (GET /api/v2/rate → {"fromAmount": BTC por 1 XMR}). El ASB lo usa si en config.toml su URL de Exolix
  apunta aquí y tiene una clave puesta. Solo se da un precio reciente: el ASB pone la hora al recibirlo,
  así que uno viejo lo tomaría por nuevo. Si no lo hay, se contesta con error: el ASB deja de recibir precios
  nuevos de aquí, pero (como con cualquier fuente) sigue contando el último que recibió durante su tiempo de
  validez (price_ticker_validity_duration_secs, 600 s por defecto). Lo peor posible: FEED_MAX_AGE + validez.
"""
import calendar
import http.client
import ipaddress
import json
import math
import os
import socket
import ssl
import struct
import threading
import time
from decimal import ROUND_HALF_EVEN, Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

API_HOST = "api.coingecko.com"
COINS = {"btc": "bitcoin", "xmr": "monero"}
VS = "eur"
MARKETS_EVERY = 300
CHARTS_EVERY = 1800
BACKFILL_DAYS = 365          # lo máximo que da la API pública
FORCE_MIN = 30               # «Actualizar» no pide a CoinGecko más de una vez cada 30 s
RANGES = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "1y": 365 * 86400, "all": None}
MAX_POINTS = 400             # puntos por serie que se mandan a la página
UA = "Mozilla/5.0"           # genérico: no se manda nada que identifique el nodo
FEED_PATH = "/api/v2/rate"   # la ruta de la API de Exolix, que es lo que pide el ASB
FEED_KEY = "coingecko-panel"  # la «clave» que se pone en config.toml: el ASB no usa Exolix sin una
FEED_MAX_AGE = 480           # el precio que se da al ASB tiene como mucho 8 min (según la hora de CoinGecko)
FEED_EVERY = 60              # mientras el ASB lo lee, los datos de mercado se piden cada minuto (no cada 5):
                             # CoinGecko ya da el de XMR con unos minutos de retraso, y con 3 min se pasaba de 6

FEED_ACTIVE = 120            # «lo está leyendo»: el ASB preguntó en los últimos 2 min (lo hace cada 10 s)
SAT = Decimal("0.00000001")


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
    def __init__(self, store, proxy=tor_proxy, fetch=get_json):
        self.store, self.proxy, self.fetch = store, proxy, fetch
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.force_pending = False
        self.fill_days = None        # días de historial que faltan (se mira una vez al arrancar)
        self.st = {"markets_at": 0, "charts_at": 0, "retry_at": 0, "error": None, "route": None}
        self.feed = None             # último precio de BTC y XMR que llegó junto: {at, src_at, btc, xmr}
        self.feed_read_at = 0        # última vez que el ASB pidió el precio
        self.feed_error = None       # si no se pudo abrir el puerto del servidor para el ASB
        self.feed = self._saved_feed()

    def _saved_feed(self):
        """Al arrancar, el último precio guardado: así un reinicio del panel no deja al ASB sin él mientras llega
        el primero nuevo. Si ya es viejo, feed_ask lo rechaza igual que siempre (cuenta la hora de CoinGecko)."""
        try:
            m = self.store.meta("precios_markets") or {}
            b, x = m.get("btc") or {}, m.get("xmr") or {}
            if not all(_num(c.get("price")) and _num(c.get("price")) > 0 and _num(c.get("updated")) for c in (b, x)):
                return None
            src = int(min(_num(b["updated"]), _num(x["updated"])))
            return {"at": src, "src_at": src, "btc": _num(b["price"]), "xmr": _num(x["price"])}
        except Exception:  # noqa: BLE001
            return None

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
                "updated": _ts(x.get("last_updated")) or now,
            }
            self.store.save_prices(coin, [(now, out[coin]["price"], out[coin]["market_cap"], out[coin]["volume"])])
        if not out:
            raise FetchError("CoinGecko no dio precios de BTC ni de XMR")
        if "btc" in out and "xmr" in out and out["btc"]["price"] > 0 and out["xmr"]["price"] > 0:
            # La hora del precio es la más antigua de las dos según CoinGecko (nunca posterior a ahora).
            src = min(min(out[c]["updated"], now) for c in ("btc", "xmr"))
            self.feed = {"at": now, "src_at": src, "btc": out["btc"]["price"], "xmr": out["xmr"]["price"]}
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
        """Cada cuánto se piden los datos de mercado: más a menudo mientras el ASB usa el precio."""
        now = now or time.time()
        return FEED_EVERY if now - self.feed_read_at < FEED_ACTIVE else MARKETS_EVERY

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
            try:
                self.round(force=force)
            except Exception:  # noqa: BLE001
                pass
            self.wake.wait(30)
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
        """BTC por 1 XMR, con 8 decimales, para el ASB. → (texto, edad en s). FeedStale si no hay uno reciente."""
        now = now or time.time()
        f = self.feed
        if not f:
            err = self.st.get("error")
            raise FeedStale("todavía no hay precio de CoinGecko" + (f" (último error: {err})" if err else " (el panel acaba de arrancar)"))
        age = max(0, int(now - f["src_at"]))
        if age > FEED_MAX_AGE:
            raise FeedStale(f"el último precio de CoinGecko es de hace {age // 60} min {age % 60} s (máximo {FEED_MAX_AGE // 60} min)")
        ask = (Decimal(repr(f["xmr"])) / Decimal(repr(f["btc"]))).quantize(SAT, rounding=ROUND_HALF_EVEN)
        if not SAT <= ask < 1:
            raise FeedStale(f"precio XMR/BTC fuera de rango ({ask})")
        return format(ask, "f"), age

    def feed_status(self, now=None):
        now = now or time.time()
        out = {"read_at": int(self.feed_read_at) or None, "reading": now - self.feed_read_at < FEED_ACTIVE,
               "max_age": FEED_MAX_AGE, "ask": None, "age": None, "why": None, "error": self.feed_error}
        try:
            out["ask"], out["age"] = self.feed_ask(now)
        except FeedStale as e:
            out["why"] = str(e)
        return out


class FeedStale(Exception):
    pass


def _loopback(ip):
    try:
        return ipaddress.ip_address(ip.split("%")[0]).is_loopback
    except ValueError:
        return False


def feed_handler(prices):
    class FeedHandler(BaseHTTPRequestHandler):
        server_version = "panel"
        sys_version = ""

        def log_message(self, *a):
            pass

        def _out(self, code, obj):
            body = (obj if isinstance(obj, str) else json.dumps(obj)).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not _loopback(self.client_address[0]):
                return self._out(403, {"message": "solo desde este equipo"})
            u = urlsplit(self.path)
            if u.path.rstrip("/") != FEED_PATH:
                return self._out(404, {"message": "not found"})
            q = parse_qs(u.query)
            try:
                amount = Decimal(q.get("withdrawalAmount", ["1"])[0])
            except ArithmeticError:
                amount = None
            if (q.get("coinFrom", ["BTC"])[0].upper(), q.get("coinTo", ["XMR"])[0].upper()) != ("BTC", "XMR") or amount != 1:
                return self._out(400, {"message": "solo BTC → 1 XMR"})
            prices.feed_read_at = time.time()
            try:
                ask, _ = prices.feed_ask()
            except FeedStale as e:
                return self._out(503, {"message": str(e)})
            return self._out(200, f'{{"fromAmount":{ask},"toAmount":1,"source":"coingecko"}}')

        def do_POST(self):
            self._out(405, {"message": "solo GET"})

    return FeedHandler


def serve_feed(prices, port, host="127.0.0.1"):
    """El servidor para el ASB, solo en 127.0.0.1 (no se ve desde la red ni desde la .onion)."""
    try:
        httpd = ThreadingHTTPServer((host, port), feed_handler(prices))
    except (OSError, OverflowError) as e:
        prices.feed_error = f"no se pudo abrir {host}:{port}: {getattr(e, 'strerror', None) or e}"
        print(f"Precio para el ASB: {prices.feed_error}", flush=True)
        return None
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd
