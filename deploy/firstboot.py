"""Asistente local de alta. Solo publica la configuración tras validarla con ASB.

Idiomas: los textos del asistente y de sus errores son los de panel/i18n/<idioma>.json (claves «setup.*», los mismos
archivos que el panel, leídos con panel/i18n.py). Van dentro de la página (setup.html no carga nada más). El idioma
inicial es el del navegador (Accept-Language) y el elegido se guarda como idioma del panel (ajustes.json → lang).

Peticiones (todas con el token del enlace en X-Setup): POST /token lo comprueba, POST /probar prueba los nodos
escritos, POST /cripto lee los datos de un cripto-nodo (panel/criptonodo.py) para rellenarlos y POST /setup guarda. Solo se pide la contraseña del panel: la del RPC de atomic_xmr es interna y se genera.
"""
import base64
import hashlib
import hmac
import http.client
import importlib.util
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import ssl
import subprocess
import string
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import tomlkit

HOME = Path.home()
APP = HOME / "panel"
ASB = HOME / "asb"
READY = HOME / "configured"
ATOMIC_XMR = "/opt/atomic-market/bin/atomic_xmr"  # el maker (antes «asb»); ruta directa, sin el enlace de /usr/local/bin
# Textos: los del paquete (/opt/atomic-market/panel), o la copia del panel (~/panel) si faltaran.
I18N_DIRS = (Path(__file__).resolve().parent.parent / "panel", APP)
GENESIS_BTC = "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"
MAX_TESTS = 30   # nodos que se prueban de una vez
_catalog = []
_saving = threading.Lock()


def store(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        f.write(value)
    os.replace(f.name, path)


def panel_module(name):
    """Un módulo suelto del panel (solo biblioteca estándar), o None si no está."""
    for folder in I18N_DIRS:
        if (folder / f"{name}.py").is_file():
            spec = importlib.util.spec_from_file_location("panel_" + name, folder / f"{name}.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None


CN = panel_module("criptonodo")


def catalog():
    """El catálogo de idiomas del panel (panel/i18n.py), o None si no está (entonces todo sale en español)."""
    if not _catalog:
        cat = None
        for folder in I18N_DIRS:
            if (folder / "i18n.py").is_file() and (folder / "i18n" / "es.json").is_file():
                spec = importlib.util.spec_from_file_location("panel_i18n", folder / "i18n.py")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                cat = mod.Catalog(folder / "i18n")
                break
        _catalog.append(cat)
    return _catalog[0]


def tr(lang, key, **params):
    """Texto «setup.<key>» en el idioma (lo que falte, en español)."""
    cat = catalog()
    return cat.t("setup." + key, params, lang=lang) if cat else key


def page(accept_language=None):
    """setup.html con los textos de todos los idiomas (solo «setup.*») y el idioma inicial, el del navegador."""
    html = Path(__file__).with_name("setup.html").read_text(encoding="utf-8")
    cat = catalog()
    if cat is None:
        return html.encode()
    langs = cat.languages()
    lang = cat.browser(accept_language)
    data = {"lang": lang, "langs": [{"code": m["code"], "name": m["name"]} for m in langs],
            "dicts": {m["code"]: {k: v for k, v in cat.merged(m["code"]).items() if k.startswith("setup.")} for m in langs}}
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace('<script type="application/json" id="i18n">{"lang":"es","langs":[],"dicts":{}}</script>',
                        f'<script type="application/json" id="i18n">{blob}</script>', 1)
    return html.replace('<html lang="es">', f'<html lang="{lang}">', 1).encode()


def save_lang(code):
    """El idioma elegido en el asistente pasa a ser el del panel (panel/ajustes.json → lang, como en Configuración)."""
    cat = catalog()
    if not cat or not isinstance(code, str) or not cat.valid(code):
        return
    path = APP / "ajustes.json"
    try:
        current = json.loads(path.read_text())
    except (OSError, ValueError):
        current = {}
    current = current if isinstance(current, dict) else {}
    current["lang"] = code
    store(path, json.dumps(current, indent=1))


class SetupError(ValueError):
    """Error del formulario: «key» es la clave del texto (setup.err.*), field el campo de setup.html que hay que
    señalar (si se sabe) y params los marcadores del texto."""

    def __init__(self, key, field="", **params):
        super().__init__(key)
        self.key = key
        self.field = field
        self.params = params


def endpoint(value, schemes, label, field=""):
    try:
        url = urlsplit(value)
        if (url.scheme in schemes and url.hostname and not any(c.isspace() for c in value)
                and (url.port is not None or url.scheme in ("http", "https"))):
            return value
    except ValueError:
        pass
    raise SetupError(label, field)


def monero_url(value):
    """La URL del nodo Monero; sin esquema (192.168.1.10:18089), http://."""
    value = value.strip()
    return value if not value or "://" in value else "http://" + value


def configure_network(doc, fields):
    electrum = fields.get("electrum", "").split()
    if electrum:
        doc["bitcoin"]["electrum_rpc_urls"] = [endpoint(v, ("tcp", "ssl"), "err.dir_electrum", "electrum") for v in electrum]
    daemon = monero_url(fields.get("daemon", ""))
    if daemon:
        doc["monero"]["daemon_url"] = endpoint(daemon, ("http", "https"), "err.dir_monero", "daemon")
    if fields.get("trusted") and not daemon:
        raise SetupError("err.trusted", "daemon")
    doc["monero"]["trusted_daemon"] = fields.get("trusted") == "on"
    for section, key, field, maximum in (
        ("bitcoin", "target_block", "target", 1008),
        ("bitcoin", "finality_confirmations", "btc_conf", 100),
        ("monero", "finality_confirmations", "xmr_conf", 1000),
        ("tor", "hidden_service_num_intro_points", "intro", 20),
        ("tor", "max_concurrent_rend_requests", "rend", 10000),
        ("tor", "wormhole_num_intro_points", "worm_intro", 20),
        ("tor", "wormhole_max_concurrent_rend_requests", "worm_rend", 10000),
        ("tor", "wormhole_swap_freshness_hours", "freshness", 87600),
    ):
        if fields.get(field):
            n = int(fields[field])
            if not 1 <= n <= maximum:
                raise SetupError("err.rango", field, campo=f"{section}.{key}", max=maximum)
            doc[section][key] = n
    for key in ("listen", "rendezvous_point"):
        if fields.get(key, "").strip():
            doc["network"][key] = fields[key].split()
    for section, key in (("tor", "register_hidden_service"), ("tor", "wormhole_enabled")):
        if key in fields:
            if fields[key] not in ("true", "false"):
                raise SetupError("err.valor", key, campo=key)
            doc[section][key] = fields[key] == "true"
    if fields.get("get_price_url", "").strip():
        doc["maker"]["get_price_url"] = endpoint(fields["get_price_url"].strip(), ("http", "https"), "err.dir_precios", "get_price_url")
    address = fields.get("redeem", "").strip()
    if address:
        doc["maker"]["external_bitcoin_redeem_address"] = address
    tip = float(fields.get("tip", 0))
    if not 0 <= tip <= 100:
        raise SetupError("err.propina", "tip")
    doc["maker"]["developer_tip"] = tip / 100


def new_rpc_password():
    """Contraseña interna del RPC de atomic_xmr (mayúscula, minúscula, número y signo), que nadie tiene que escribir."""
    alphabet = string.ascii_letters + string.digits + "!-_"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(32))
        if all(any(c in group for c in pw) for group in (string.ascii_lowercase, string.ascii_uppercase, string.digits, "!-_")):
            return pw


def rejection(stderr):
    """Lo que dice atomic_xmr al rechazar la configuración (lo que sigue a «Caused by:»), en una línea y sin rutas."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", stderr.decode("utf-8", "replace"))
    text = text.split("Caused by:", 1)[-1] if "Caused by:" in text else ""
    text = re.sub(r"\s+in /\S+", "", " ".join(text.split()))
    return text[:300]


def read_cripto(value, lang):
    """Los datos del cripto-nodo para rellenar el formulario, con sus avisos en el idioma elegido. No guarda nada."""
    cat = catalog()

    def text(key, **params):
        return cat.t("panelcfg.cn." + key, params, lang=lang) if cat else key
    try:
        doc = CN.fetch(value)
    except CN.CriptoError as exc:
        return None, text("err." + exc.key, **exc.params)
    v = CN.view(doc, {"btc": "mainnet", "xmr": "mainnet"})
    names = {"btc": "Bitcoin", "xmr": "Monero"}
    return {"datos": doc, "explorers": v["explorers"], "scheme": v["scheme"], "electrum": v["electrum"], "monero": v["monero"],
            "text": tr(lang, "cn.encontrado", nombre=v["name"] or v["ip"] or value),
            "warnings": [text("warn." + w["code"], moneda=names[w["coin"]], red=w.get("network", ""), mia=w.get("mine", ""))
                         for w in v["warnings"]]}, None


def cripto_files(cripto):
    """{archivo del panel: contenido} con lo leído del cripto-nodo y los exploradores elegidos."""
    if not cripto or CN is None:
        return {}
    try:
        url, doc = str(cripto["url"])[:300], CN.check(cripto["datos"])
        CN.address(url)
    except (CN.CriptoError, KeyError, TypeError):
        raise SetupError("err.campos") from None
    out = {"cripto-nodo.json": json.dumps(CN.record(url, doc), ensure_ascii=False)}
    ex = CN.view(doc, {"btc": "mainnet", "xmr": "mainnet"})["explorers"].get(str(cripto.get("scheme") or ""))
    if ex:
        out["exploradores.json"] = json.dumps(ex, indent=1)
    return out


def configure(fields):
    pw = fields["password"]
    if not isinstance(pw, str) or not 12 <= len(pw) <= 256 or not pw.isprintable() or pw != pw.strip():
        raise SetupError("err.pw_panel", "password")
    rpc = new_rpc_password()
    uploaded = fields.get("config")
    extra = {} if uploaded else cripto_files(fields.get("cripto"))
    doc = tomlkit.parse(uploaded or Path(__file__).with_name("default.toml").read_text())
    if uploaded:
        for key in list(doc["maker"]):
            if key.startswith(("price_ticker_source_", "price_ticker_rest_url_", "price_ticker_ws_url_", "price_ticker_rest_poll_interval_")):
                del doc["maker"][key]
        if "bitcoin" in doc:
            doc["bitcoin"].pop("use_mempool_space_fee_estimation", None)
    if not uploaded:
        configure_network(doc, fields)
        minimum, maximum, spread = (float(fields[k]) for k in ("minimum", "maximum", "spread"))
        if not (0 < minimum <= maximum <= 100 and 0 <= spread <= 100 and math.isfinite(maximum)):
            raise SetupError("err.limites", "minimum")
        doc["maker"]["min_buy_btc"] = minimum
        doc["maker"]["max_buy_btc"] = maximum
        doc["maker"]["ask_spread"] = spread / 100
    if doc["bitcoin"]["network"] != "Mainnet" or doc["monero"]["network"] != "Mainnet":
        raise SetupError("err.mainnet")
    doc["data"]["dir"] = str(ASB / "data")
    with tempfile.TemporaryDirectory(dir=ASB) as tmp:
        candidate = Path(tmp) / "config.toml"
        candidate.write_text(tomlkit.dumps(doc))
        r = subprocess.run([ATOMIC_XMR, "--config", candidate, "config"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=30)
        if r.returncode:
            why = rejection(r.stderr or b"")
            if uploaded:
                raise SetupError("err.toml", "config", detalle=why or "—")
            if fields.get("redeem", "").strip() and re.search("base58|bech32|address", why, re.I):
                raise SetupError("err.redeem", "redeem")
            raise SetupError("err.config", detalle=why or "—")
        salt = secrets.token_hex(16)
        verifier = hmac.new(salt.encode(), rpc.encode(), hashlib.sha256).hexdigest()
        store(ASB / "rpc-auth", f"{salt}:{verifier}\n")
        store(APP / "rpc-password", rpc + "\n")
        store(APP / "panel-password", pw + "\n")
        os.replace(candidate, ASB / "config.toml")
        for name, text in extra.items():
            store(APP / name, text + "\n")
        save_lang(fields.get("lang"))
        store(READY, "1\n")


# ---- prueba de los nodos escritos en el formulario (no guarda nada ni impide guardar)

def failure(exc):
    """Clave del texto (setup.prueba.*) para un fallo de conexión."""
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, Exception):
        exc = exc.reason
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "prueba.certificado"
    if isinstance(exc, ssl.SSLError):
        return "prueba.tls"
    if isinstance(exc, socket.gaierror):
        return "prueba.dns"
    if isinstance(exc, ConnectionRefusedError):
        return "prueba.rechazada"
    if isinstance(exc, TimeoutError):
        return "prueba.tiempo"
    return "prueba.sin_respuesta"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def test_monero(value):
    url = urlsplit(endpoint(monero_url(value), ("http", "https"), "err.dir_monero"))
    if url.hostname.endswith(".onion"):
        return False, "prueba.onion", {}
    host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
    base = f"{url.scheme}://{host}" + (f":{url.port}" if url.port else "")
    # Sin validar el certificado: los nodos Monero suelen llevar uno propio y aquí solo se lee su estado.
    ctx = ssl._create_unverified_context()
    handlers = [urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx), NoRedirect()]
    if url.username:
        passwords = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        passwords.add_password(None, base, unquote(url.username), unquote(url.password or ""))
        handlers.append(urllib.request.HTTPDigestAuthHandler(passwords))
    try:
        with urllib.request.build_opener(*handlers).open(base + "/get_info", timeout=8) as r:
            info = json.loads(r.read(200000))
        height = int(info["height"])
    except urllib.error.HTTPError as exc:
        return False, "prueba.clave" if exc.code == 401 else "prueba.no_monero", {}
    except (OSError, http.client.HTTPException) as exc:
        return False, failure(exc), {}
    except (ValueError, KeyError, TypeError):
        return False, "prueba.no_monero", {}
    if info.get("mainnet") is False or info.get("nettype", "mainnet") != "mainnet":
        return False, "prueba.otra_red", {}
    if info.get("synchronized") is False:
        return False, "prueba.sincronizando", {"altura": height}
    return True, "prueba.ok", {"altura": height}


def test_electrum(value):
    url = urlsplit(endpoint(value, ("tcp", "ssl"), "err.dir_electrum"))
    if url.hostname.endswith(".onion"):
        return False, "prueba.onion", {}
    try:
        with socket.create_connection((url.hostname, url.port), timeout=8) as sock:
            if url.scheme == "ssl":   # atomic_xmr sí comprueba el certificado: con uno propio no conecta
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=url.hostname)
            with sock, sock.makefile("rwb") as f:
                answers = []
                for method, params in (("server.version", ["atomic-market", "1.4"]), ("blockchain.headers.subscribe", []),
                                       ("server.features", [])):
                    f.write(json.dumps({"id": len(answers), "method": method, "params": params}).encode() + b"\n")
                    f.flush()
                    while True:   # entre medias puede llegar un aviso del servidor (sin id)
                        line = f.readline(100000)
                        if not line:
                            raise ConnectionResetError
                        answer = json.loads(line)
                        if answer.get("id") == len(answers):
                            break
                    answers.append(answer.get("result"))
        height = int(answers[1]["height"])
        genesis = (answers[2] or {}).get("genesis_hash", GENESIS_BTC)
    except OSError as exc:
        return False, failure(exc), {}
    except (ValueError, KeyError, TypeError, AttributeError):
        return False, "prueba.no_electrum", {}
    if genesis != GENESIS_BTC:
        return False, "prueba.otra_red", {}
    return True, "prueba.ok", {"altura": height}


def test_nodes(fields, lang):
    """[{ok, url, text}] de los nodos de un campo del formulario ({"kind": "monero"|"electrum", "value": …})."""
    test = {"monero": test_monero, "electrum": test_electrum}[fields["kind"]]
    values = fields["value"].split()[:MAX_TESTS]

    def one(value):
        try:
            ok, key, params = test(value)
        except SetupError as exc:
            ok, key, params = False, exc.key, exc.params
        # La dirección vuelve sin usuario ni contraseña.
        return {"ok": ok, "url": re.sub(r"//[^/]*@", "//", value), "text": tr(lang, key, **params)}
    if not values:
        return []
    with ThreadPoolExecutor(10) as pool:
        return list(pool.map(one, values))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, content="text/plain; charset=utf-8", headers=()):
        self.send_response(status)
        for k, v in (("Content-Type", content), ("Cache-Control", "no-store"), ("Content-Length", str(len(body))),
                     ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer"), *headers):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/":
            return self.reply(404, b"")
        self.reply(200, page(self.headers.get("Accept-Language")), "text/html; charset=utf-8")

    def do_POST(self):
        # Los mensajes salen en el idioma elegido en la página (cabecera X-Setup-Lang; sin ella, español).
        lang = self.headers.get("X-Setup-Lang", "")[:20]

        def say(status, key, field="", **params):
            self.reply(status, tr(lang, key, **params).encode(), headers=[("X-Setup-Field", field)] if field else ())
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        # Se lee siempre: responder y cerrar con datos sin leer corta la conexión y la respuesta se pierde.
        body = self.rfile.read(n) if 0 < n <= 131072 else b""
        if self.path not in ("/setup", "/token", "/probar", "/cripto") or not hmac.compare_digest(
                self.headers.get("X-Setup", "").encode(), self.server.token.encode()):
            return say(403, "err.token")
        if self.path == "/token":
            return self.reply(200, b"")
        try:
            if not body:
                return say(413, "err.grande")
            fields = json.loads(body)
            if self.path == "/probar":
                return self.reply(200, json.dumps(test_nodes(fields, lang)).encode(), "application/json")
            if self.path == "/cripto":
                if CN is None:
                    return say(404, "err.campos")
                got, error = read_cripto(fields["url"], lang)
                if error:
                    return self.reply(400, error.encode())
                return self.reply(200, json.dumps(got).encode(), "application/json")
            with _saving:   # dos envíos a la vez (doble clic, dos pestañas): el segundo no cambia nada
                if READY.is_file():
                    return say(409, "err.hecho")
                configure(fields)
        except SetupError as exc:
            return say(400, exc.key, exc.field, **exc.params)
        except (tomlkit.exceptions.TOMLKitError, KeyError, TypeError, AttributeError):
            return say(400, "err.campos")
        except ValueError:
            return say(400, "err.formato")
        except subprocess.TimeoutExpired:
            return say(503, "err.tiempo")
        try:
            say(200, "msg.ok")
        finally:
            self.server.done.set()


class Server(ThreadingHTTPServer):
    """Un hilo por conexión: las que abre el navegador por adelantado y deja sin usar no bloquean la página.
    Sin ctx, HTTP (pruebas). done: configuración guardada y respuesta enviada."""

    def __init__(self, address, ctx=None, nets=None, token="", url=""):
        super().__init__(address, Handler)
        self.ctx, self.nets, self.token, self.url = ctx, nets, token, url
        self.done = threading.Event()

    def verify_request(self, request, client_address):
        return self.nets is None or any(ipaddress.ip_address(client_address[0]) in net for net in self.nets)

    def finish_request(self, request, client_address):
        request.settimeout(8)
        if self.ctx is None:
            return super().finish_request(request, client_address)
        if request.recv(1, socket.MSG_PEEK) not in (b"", b"\x16"):   # http:// en vez de https:// (el # se conserva)
            request.recv(65536)
            return request.sendall(f"HTTP/1.0 302 Found\r\nLocation: {self.url}\r\nContent-Length: 0\r\n\r\n".encode())
        with self.ctx.wrap_socket(request, server_side=True) as sock:
            sock.settimeout(90)   # guardar y probar nodos tardan más que el saludo TLS
            super().finish_request(sock, client_address)

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):   # cortes y saludos TLS a medias: nada que contar
            super().handle_error(request, client_address)


def main():
    host = os.environ["PANEL_BIND"]
    port = int(os.environ["PANEL_TLS_PORT"])
    url = f"https://{host}:{port}/"
    # El asistente y el panel que lo reemplaza comparten el mismo filtro de origen.
    networks = os.environ["PANEL_ALLOW"].split(",")
    if "192.168.0.0/16" not in networks:
        networks.append("192.168.0.0/16")
    os.environ["PANEL_ALLOW"] = ",".join(networks)
    token_path = HOME / "setup-token"
    if not READY.is_file():
        if not token_path.exists():
            store(token_path, secrets.token_urlsafe(32))
        nets = [ipaddress.ip_network(n) for n in networks]
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(APP / "tls/server.crt", APP / "tls/server.key")

        with Server((host, port), ctx, nets, token_path.read_text().strip(), url) as server:
            server.timeout = 1
            print(url + "#" + server.token, flush=True)
            while not server.done.is_set():
                server.handle_request()
    token_path.unlink(missing_ok=True)
    print(url, flush=True)
    os.execv(sys.executable, [sys.executable, "-I", str(APP / "panel.py")])


if __name__ == "__main__":
    main()
