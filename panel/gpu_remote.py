#!/usr/bin/env python3
"""Cliente de la GPU en red (gpu_server.py en otra máquina). Lo usan el panel y el minero.

El enlace se guarda en panel/gpu-remote.json (permisos 600): dirección, huella del certificado del
servidor y clave compartida. La conexión es HTTPS y, antes de enviar nada, se comprueba que la huella
SHA-256 del certificado coincide con la guardada: así no hace falta autoridad y nadie puede hacerse
pasar por el servidor.

Uso:
  gpu_remote.py enlazar 'asbgpu://IP:PUERTO/HUELLA/CLAVE'   comprueba y guarda el enlace
  gpu_remote.py probar                                     muestra el estado del servidor enlazado
  gpu_remote.py quitar                                     borra el enlace
"""
import hashlib
import hmac
import http.client
import json
import os
import re
import ssl
import sys
from pathlib import Path
from urllib.parse import urlsplit

try:
    from i18n import tr   # textos para la web en el idioma del panel (panel/i18n)
except ImportError:  # suelto, sin panel/i18n.py al lado
    def tr(key, default="", **params):
        return default.format(**params)

HERE = Path(__file__).resolve().parent
CONF = Path(os.environ.get("GPU_REMOTE_FILE", HERE / "gpu-remote.json"))


class RemoteError(Exception):
    pass


def parse_code(code):
    u = urlsplit(code.strip())
    parts = u.path.strip("/").split("/")
    if u.scheme != "asbgpu" or not u.hostname or not u.port or len(parts) != 2 \
            or not re.fullmatch(r"[0-9a-f]{64}", parts[0]) or not re.fullmatch(r"[A-Za-z0-9_-]{20,}", parts[1]):
        raise RemoteError(tr("panelcfg.srv.gpu_codigo", "Código de enlace no válido. Tiene la forma asbgpu://IP:PUERTO/HUELLA/CLAVE"))
    return {"host": u.hostname, "port": u.port, "fp": parts[0], "token": parts[1]}


def load():
    try:
        c = json.loads(CONF.read_text())
        return c if {"host", "port", "fp", "token"} <= c.keys() else None
    except (OSError, ValueError):
        return None


def save(conf):
    tmp = CONF.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(conf, f)
    os.replace(tmp, CONF)


def request(conf, method, path, body=None, timeout=10):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # la confianza viene de la huella fijada, que se comprueba abajo
    conn = http.client.HTTPSConnection(conf["host"], conf["port"], timeout=timeout, context=ctx)
    try:
        try:
            conn.connect()
        except (OSError, ssl.SSLError) as e:
            raise RemoteError(tr("panelcfg.srv.gpu_conectar", "No se pudo conectar con {host}:{port}: {error}",
                                    host=conf["host"], port=conf["port"], error=e)) from None
        der = conn.sock.getpeercert(binary_form=True) or b""
        if not hmac.compare_digest(hashlib.sha256(der).hexdigest(), conf["fp"]):
            raise RemoteError(tr("panelcfg.srv.gpu_huella", "La huella del certificado del servidor GPU no coincide: no se envía nada"))
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": "Bearer " + conf["token"]}
        if data is not None:
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=data, headers=headers)
            r = conn.getresponse()
            raw = r.read(65536)
        except (OSError, http.client.HTTPException) as e:
            raise RemoteError(tr("panelcfg.srv.gpu_no_respondio", "El servidor GPU no respondió: {error}", error=e)) from None
        try:
            obj = json.loads(raw) if raw else {}
        except ValueError:
            obj = {}
        if r.status >= 400:
            raise RemoteError(obj.get("error") or tr("panelcfg.srv.gpu_http", "Error {status} del servidor GPU", status=r.status))
        return obj
    finally:
        conn.close()


def info(conf=None, timeout=5):
    conf = conf or load()
    if not conf:
        raise RemoteError(tr("panelcfg.srv.gpu_no_enlazada", "No hay ninguna GPU remota enlazada"))
    return request(conf, "GET", "/v1/info", timeout=timeout)


def start(conf, kind, text, pos, icase):
    return request(conf, "POST", "/v1/jobs", {"kind": kind, "text": text, "pos": pos, "icase": bool(icase)})


def status(conf, jid):
    return request(conf, "GET", f"/v1/jobs/{jid}")


def forget(conf, jid):
    try:
        request(conf, "DELETE", f"/v1/jobs/{jid}", timeout=5)
    except RemoteError:
        pass


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "enlazar" and len(sys.argv) == 3:
            conf = parse_code(sys.argv[2])
            i = info(conf)
            save(conf)
            print(f"Enlazado con {conf['host']}:{conf['port']} · GPU: {i.get('gpu') or '¿ninguna?'}"
                  + ("" if i.get("ready") else " (aviso: el servidor aún no tiene el minero compilado)"))
        elif cmd == "probar":
            conf = load()
            i = info(conf)
            print(f"{conf['host']}:{conf['port']} · GPU: {i.get('gpu')} · listo: {'sí' if i.get('ready') else 'no'}"
                  f" · trabajos en curso: {i.get('jobs')}")
        elif cmd == "quitar":
            CONF.unlink(missing_ok=True)
            print("Enlace con la GPU remota borrado")
        else:
            print(__doc__.split("Uso:")[1].rstrip())
            sys.exit(2)
    except RemoteError as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
