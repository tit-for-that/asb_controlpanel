"""De dónde salen las actualizaciones (Updates → engranaje): GitHub o un servidor propio de la red local.

Lo usan el panel (para ofrecer la versión) y deploy/update.py, que corre como root y carga la copia de /opt, que el
usuario del panel no puede cambiar. El servidor es scripts/servidor-updates.py y sirve por HTTP:

  latest.json       {"programa": "atomic-market", "formato": 1, "version": "v1.0.84", "notas": "…",
                     "archivos": {"atomic-market-amd64.tar.gz": {"sha256": "…", "size": 123}, …}}
  latest.json.sig   firma Ed25519 de los bytes de latest.json, en base64
  y los archivos.

La red local no se da por segura: solo vale lo que firma la clave privada del equipo que prepara las versiones. Su
clave pública es PUBLIC_KEY, y el SHA-256 y el tamaño del paquete van dentro de lo firmado. Así, otro equipo que
conteste en esa dirección (o un panel comprometido que la cambie) no puede instalar nada.
"""
import base64
import binascii
import http.client
import ipaddress
import json
import re
import socket
import time
import urllib.error
import urllib.request

PUBLIC_KEY = "VP+IEHOUlEYO8KE4H16qfSszYxauKVgLbCbSGckJYik="  # la escribe «scripts/servidor-updates.py clave»
PORT = 8000
PROGRAM, FORMAT = "atomic-market", 1
ASSET = "atomic-market-amd64.tar.gz"
MAX_JSON, MAX_SIG, MAX_PACKAGE = 256 * 1024, 1024, 500 * 1024 * 1024
TIMEOUT, DEADLINE = 6, 15
NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")]
_NAME = re.compile(r"(?=.{1,100}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+(lan|local)\Z")

# En español, como los demás textos de update.py; la página los traduce (updates.local.<código> de panel/i18n).
TEXTS = {
    "direccion": "Dirección no válida. Escribe la IP del servidor o su nombre .lan o .local, por ejemplo 192.168.1.152:8000.",
    "privada": "Solo vale una dirección de la red local: una IP privada o un nombre .lan o .local.",
    "sin_nombre": "No se encuentra ese nombre en la red local.",
    "no_responde": "El servidor local no responde. Comprueba que está encendido y que el servidor de updates está en marcha.",
    "no_atomic": "Ahí responde algo, pero no es un servidor de updates de Atomic Market.",
    "firma": "La firma del servidor local no es la de tu clave. No se instala nada de él.",
    "sin_paquete": "El servidor local no tiene el paquete de Atomic Market.",
}


class OriginError(ValueError):
    def __init__(self, code):
        super().__init__(TEXTS[code])
        self.code = code


def parse(value):
    """Lo escrito → «host:puerto», o OriginError. Vale con http:// delante."""
    v = str(value or "").strip().lower()
    v = v.removeprefix("http://").removesuffix("/")
    m = re.fullmatch(r"([a-z0-9.-]{1,100})(?::([0-9]{1,5}))?", v)
    if not m or not 1 <= int(m[2] or PORT) <= 65535:
        raise OriginError("direccion")
    host = m[1]
    if re.fullmatch(r"[0-9.]+", host):
        try:
            ip = ipaddress.IPv4Address(host)
        except ValueError:
            raise OriginError("direccion") from None
        if not any(ip in n for n in NETS):
            raise OriginError("privada")
    elif not _NAME.match(host):
        raise OriginError("privada")
    return f"{host}:{int(m[2] or PORT)}"


def valid(value):
    """¿Es un origen guardado, tal como lo deja parse()?"""
    try:
        return isinstance(value, str) and parse(value) == value
    except OriginError:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def base(origin):
    """«http://<ip>:<puerto>/»: el nombre se resuelve una vez y tiene que ser de la red local."""
    host, port = parse(origin).rsplit(":", 1)
    try:
        found = {a[4][0] for a in socket.getaddrinfo(host, int(port), socket.AF_INET, socket.SOCK_STREAM)}
    except OSError:
        raise OriginError("sin_nombre") from None
    if not found or not all(any(ipaddress.ip_address(ip) in n for n in NETS) for ip in found):
        raise OriginError("privada")
    return f"http://{sorted(found)[0]}:{port}/"


def _get(url, limit):
    end, body = time.monotonic() + DEADLINE, b""
    try:
        with opener().open(urllib.request.Request(url, headers={"User-Agent": "Atomic-Market"}), timeout=TIMEOUT) as r:
            while chunk := r.read1(16384):
                body += chunk
                if len(body) > limit:
                    raise OriginError("no_atomic")
                if time.monotonic() > end:
                    raise OriginError("no_responde")
    except urllib.error.HTTPError as exc:
        exc.close()
        raise OriginError("no_atomic") from None
    except http.client.HTTPException:
        raise OriginError("no_atomic") from None
    except OSError:
        raise OriginError("no_responde") from None
    return body


def verify(body, signature, key=None):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key or PUBLIC_KEY)).verify(
            base64.b64decode(signature.strip(), validate=True), body)
    except (InvalidSignature, binascii.Error, ValueError):
        raise OriginError("firma") from None


def fetch(origin):
    """La publicación del servidor local, con la forma de una de GitHub (solo lo que se usa), ya comprobada la firma."""
    url = base(origin)
    body = _get(url + "latest.json", MAX_JSON)
    try:
        doc = json.loads(body)
        known = doc["programa"] == PROGRAM and doc["formato"] == FORMAT
    except (ValueError, KeyError, TypeError, RecursionError):
        known = False
    if not known:
        raise OriginError("no_atomic")
    try:
        signature = _get(url + "latest.json.sig", MAX_SIG)
    except OriginError as exc:
        raise OriginError("firma" if exc.code == "no_atomic" else exc.code) from None
    verify(body, signature)
    files = doc.get("archivos") if isinstance(doc.get("archivos"), dict) else {}
    f = files.get(ASSET) if isinstance(files.get(ASSET), dict) else {}
    if (not re.fullmatch(r"[0-9a-f]{64}", str(f.get("sha256"))) or type(f.get("size")) is not int
            or not 0 < f["size"] <= MAX_PACKAGE):
        raise OriginError("sin_paquete")
    tag = str(doc.get("version"))
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise OriginError("no_atomic")
    return {"tag_name": tag, "draft": False, "prerelease": False, "body": str(doc.get("notas") or "")[:20000],
            "assets": [{"name": ASSET, "digest": "sha256:" + f["sha256"], "size": f["size"]}], "url": url + ASSET}


# La solicitud al actualizador: «v1.0.84» o «check», y detrás « local=<host:puerto>» con el servidor local.
def request_text(what, origin=""):
    return what + (f" local={origin}" if origin else "") + "\n"


def parse_request(text):
    """→ (qué, origen). Lo escribe el usuario del panel: el origen se vuelve a comprobar aquí."""
    what, _, rest = str(text).strip().partition(" ")
    if not rest:
        return what, ""
    if not rest.startswith("local="):
        raise OriginError("direccion")
    return what, parse(rest[6:])
