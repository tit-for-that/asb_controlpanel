"""Asistente local de alta. Solo publica la configuración tras validarla con ASB."""
import hmac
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

import tomlkit

HOME = Path.home()
APP = HOME / "panel"
ASB = HOME / "asb"
READY = HOME / "configured"


def store(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        f.write(value)
    os.replace(f.name, path)


def configure(fields):
    pw = fields["password"]
    rpc = fields["rpc"]
    if not all(isinstance(x, str) and 12 <= len(x) <= 256 and x.strip() == x and x.isprintable() for x in (pw, rpc)) or pw == rpc:
        raise ValueError("Usa dos contraseñas distintas de al menos 12 caracteres.")
    if (len(rpc) < 16 or any(c not in string.ascii_letters + string.digits + string.punctuation for c in rpc)
            or not all(any(c in group for c in rpc) for group in
                       (string.ascii_lowercase, string.ascii_uppercase, string.digits, string.punctuation))):
        raise ValueError("Contraseña RPC débil")
    uploaded = fields.get("config")
    doc = tomlkit.parse(uploaded or Path(__file__).with_name("default.toml").read_text())
    if not uploaded:
        import math
        minimum, maximum, spread = (float(fields[k]) for k in ("minimum", "maximum", "spread"))
        if not (0 < minimum <= maximum <= 100 and 0 <= spread <= 100 and math.isfinite(maximum)):
            raise ValueError("Revisa el mínimo, máximo y margen.")
        doc["maker"].update(min_buy_btc=minimum, max_buy_btc=maximum, ask_spread=spread / 100)
    if doc["bitcoin"]["network"] != "Mainnet" or doc["monero"]["network"] != "Mainnet":
        raise ValueError("Esta instalación requiere una configuración Mainnet.")
    doc["data"]["dir"] = str(ASB / "data")
    with tempfile.TemporaryDirectory(dir=ASB) as tmp:
        candidate = Path(tmp) / "config.toml"
        candidate.write_text(tomlkit.dumps(doc))
        r = subprocess.run(["/usr/local/bin/asb", "--config", candidate, "config"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        if r.returncode:
            raise ValueError("ASB ha rechazado el TOML. Revisa sus secciones y valores.")
        import hashlib
        salt = secrets.token_hex(16)
        verifier = hmac.new(salt.encode(), rpc.encode(), hashlib.sha256).hexdigest()
        store(ASB / "rpc-auth", f"{salt}:{verifier}\n")
        store(APP / "rpc-password", rpc + "\n")
        store(APP / "panel-password", pw + "\n")
        os.replace(candidate, ASB / "config.toml")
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
        self.reply(200, Path(__file__).with_name("setup.html").read_bytes(), "text/html; charset=utf-8")

    def do_POST(self):
        if self.path != "/setup" or not hmac.compare_digest(self.headers.get("X-Setup", "").encode(), self.server.token.encode()):
            return self.reply(403, b"Abre el enlace completo de la instalacion.")
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 131072:
                return self.reply(413, b"Archivo demasiado grande.")
            configure(json.loads(self.rfile.read(n)))
        except (ValueError, TypeError, KeyError, tomlkit.exceptions.TOMLKitError, subprocess.TimeoutExpired):
            return self.reply(400, "Revisa las contraseñas, los importes y el TOML de Mainnet.".encode())
        self.reply(200, b"Configuracion guardada.")


def main():
    host = os.environ["PANEL_BIND"]
    port = int(os.environ["PANEL_TLS_PORT"])
    url = f"https://{host}:{port}/"
    token_path = HOME / "setup-token"
    if not READY.is_file():
        if not token_path.exists():
            store(token_path, secrets.token_urlsafe(32))
        net = ipaddress.ip_network(os.environ["PANEL_ALLOW"].split(",")[0])
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(APP / "tls/server.crt", APP / "tls/server.key")

        class Server(HTTPServer):
            def get_request(self):
                sock, peer = super().get_request()
                try:
                    if ipaddress.ip_address(peer[0]) not in net:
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
