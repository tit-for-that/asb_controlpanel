"""Asistente local de alta. Solo publica la configuración tras validarla con ASB.

Idiomas: los textos del asistente y de sus errores son los de panel/i18n/<idioma>.json (claves «setup.*», los mismos
archivos que el panel, leídos con panel/i18n.py). Van dentro de la página (setup.html no carga nada más). El idioma
inicial es el del navegador (Accept-Language) y el elegido se guarda como idioma del panel (ajustes.json → lang).
"""
import hmac
import importlib.util
import ipaddress
import json
import os
import secrets
import ssl
import subprocess
import string
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import tomlkit

HOME = Path.home()
APP = HOME / "panel"
ASB = HOME / "asb"
READY = HOME / "configured"
ATOMIC_XMR = "/opt/atomic-market/bin/atomic_xmr"  # el maker (antes «asb»); ruta directa, sin el enlace de /usr/local/bin
# Textos: los del paquete (/opt/atomic-market/panel), o la copia del panel (~/panel) si faltaran.
I18N_DIRS = (Path(__file__).resolve().parent.parent / "panel", APP)
_catalog = []


def store(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        f.write(value)
    os.replace(f.name, path)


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
    """Error del formulario: «key» es la clave del texto (setup.err.*) y params sus marcadores."""

    def __init__(self, key, **params):
        super().__init__(key)
        self.key = key
        self.params = params


def endpoint(value, schemes, label):
    try:
        url = urlsplit(value)
        if (url.scheme in schemes and url.hostname and not any(c.isspace() for c in value)
                and (url.port is not None or url.scheme in ("http", "https"))):
            return value
    except ValueError:
        pass
    raise SetupError(label)


def configure_network(doc, fields):
    electrum = fields.get("electrum", "").split()
    if electrum:
        doc["bitcoin"]["electrum_rpc_urls"] = [endpoint(v, ("tcp", "ssl"), "err.dir_electrum") for v in electrum]
    daemon = fields.get("daemon", "").strip()
    if daemon:
        doc["monero"]["daemon_url"] = endpoint(daemon, ("http", "https"), "err.dir_monero")
    if fields.get("trusted") and not daemon:
        raise SetupError("err.trusted")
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
                raise SetupError("err.rango", campo=f"{section}.{key}", max=maximum)
            doc[section][key] = n
    for key in ("listen", "rendezvous_point"):
        if fields.get(key, "").strip():
            doc["network"][key] = fields[key].split()
    for section, key in (("tor", "register_hidden_service"), ("tor", "wormhole_enabled")):
        if key in fields:
            if fields[key] not in ("true", "false"):
                raise SetupError("err.valor", campo=key)
            doc[section][key] = fields[key] == "true"
    if fields.get("get_price_url", "").strip():
        doc["maker"]["get_price_url"] = endpoint(fields["get_price_url"].strip(), ("http", "https"), "err.dir_precios")
    address = fields.get("redeem", "").strip()
    if address:
        doc["maker"]["external_bitcoin_redeem_address"] = address
    tip = float(fields.get("tip", 0))
    if not 0 <= tip <= 100:
        raise SetupError("err.propina")
    doc["maker"]["developer_tip"] = tip / 100


def configure(fields):
    pw = fields["password"]
    rpc = fields["rpc"]
    if not isinstance(pw, str) or not 12 <= len(pw) <= 256 or not pw.isprintable() or pw != pw.strip():
        raise SetupError("err.pw_panel")
    if pw == rpc:
        raise SetupError("err.pw_iguales")
    if (not isinstance(rpc, str) or not 16 <= len(rpc) <= 256
            or any(c not in string.ascii_letters + string.digits + string.punctuation for c in rpc)
            or not all(any(c in group for c in rpc) for group in
                       (string.ascii_lowercase, string.ascii_uppercase, string.digits, string.punctuation))):
        raise SetupError("err.pw_rpc")
    uploaded = fields.get("config")
    doc = tomlkit.parse(uploaded or Path(__file__).with_name("default.toml").read_text())
    if uploaded:
        for key in list(doc["maker"]):
            if key.startswith(("price_ticker_source_", "price_ticker_rest_url_", "price_ticker_ws_url_", "price_ticker_rest_poll_interval_")):
                del doc["maker"][key]
        if "bitcoin" in doc:
            doc["bitcoin"].pop("use_mempool_space_fee_estimation", None)
    if not uploaded:
        configure_network(doc, fields)
        import math
        minimum, maximum, spread = (float(fields[k]) for k in ("minimum", "maximum", "spread"))
        if not (0 < minimum <= maximum <= 100 and 0 <= spread <= 100 and math.isfinite(maximum)):
            raise SetupError("err.limites")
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
                           stderr=subprocess.DEVNULL, timeout=30)
        if r.returncode:
            raise SetupError("err.toml")
        import hashlib
        salt = secrets.token_hex(16)
        verifier = hmac.new(salt.encode(), rpc.encode(), hashlib.sha256).hexdigest()
        store(ASB / "rpc-auth", f"{salt}:{verifier}\n")
        store(APP / "rpc-password", rpc + "\n")
        store(APP / "panel-password", pw + "\n")
        os.replace(candidate, ASB / "config.toml")
        save_lang(fields.get("lang"))
        store(READY, "1\n")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, content="text/plain; charset=utf-8"):
        self.send_response(status)
        for k, v in (("Content-Type", content), ("Cache-Control", "no-store"), ("Content-Length", str(len(body))),
                     ("X-Frame-Options", "DENY"), ("Referrer-Policy", "no-referrer")):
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
        say = lambda status, key, **params: self.reply(status, tr(lang, key, **params).encode())  # noqa: E731
        if self.path != "/setup" or not hmac.compare_digest(self.headers.get("X-Setup", "").encode(), self.server.token.encode()):
            return say(403, "err.token")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 131072:
                return say(413, "err.grande")
            configure(json.loads(self.rfile.read(n)))
        except SetupError as exc:
            return say(400, exc.key, **exc.params)
        except (tomlkit.exceptions.TOMLKitError, KeyError, TypeError):
            return say(400, "err.campos")
        except ValueError:
            return say(400, "err.formato")
        except subprocess.TimeoutExpired:
            return say(503, "err.tiempo")
        say(200, "msg.ok")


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

        class Server(HTTPServer):
            def get_request(self):
                sock, peer = super().get_request()
                try:
                    if not any(ipaddress.ip_address(peer[0]) in net for net in nets):
                        raise OSError("Cliente fuera de la LAN")
                    sock.settimeout(8)
                    return ctx.wrap_socket(sock, server_side=True), peer
                except BaseException:
                    sock.close()
                    raise

        with Server((host, port), Handler) as server:
            server.token = token_path.read_text().strip()
            print(url + "#" + server.token, flush=True)
            while not READY.exists():
                server.handle_request()
    token_path.unlink(missing_ok=True)
    print(url, flush=True)
    os.execv(sys.executable, [sys.executable, "-I", str(APP / "panel.py")])


if __name__ == "__main__":
    main()
