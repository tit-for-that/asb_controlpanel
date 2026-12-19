"""Certificado HTTPS del panel (Configuración → Panel → «Certificado HTTPS»).

Lee lo que hay en tls/ (para qué IPs y nombres vale el certificado, cuándo caduca, qué permite la autoridad)
y lo renueva con tls/generar-certs.sh, el mismo script que usa install.sh. La autoridad propia solo puede firmar
para las redes privadas y los nombres que tenía al crearla (nameConstraints): si se pide algo que no permite,
hace falta una autoridad nueva y volver a instalarla en los equipos.
"""
import ipaddress
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    from i18n import tr, current as _lang   # textos para la web en el idioma del panel (panel/i18n)
except ImportError:  # suelto, sin panel/i18n.py al lado
    def tr(key, default="", **params):
        return default.format(**params)

    def _lang():
        return "es"

NAME_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
PRIVATE_NETS = [ipaddress.ip_network(n) for n in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")]
LOOPBACK = ipaddress.ip_network("127.0.0.0/8")
MAX_NAMES = 12
_lock = threading.Lock()
_cache = {"key": None, "info": None}


class CertError(Exception):
    pass


def openssl_bin():
    """OpenSSL 3: el de OPENSSL=…, el de Homebrew en macOS (el del sistema es LibreSSL) o el del PATH."""
    if os.environ.get("OPENSSL"):
        return os.environ["OPENSSL"]
    if sys.platform == "darwin":
        for p in ("/opt/homebrew/opt/openssl@3/bin/openssl", "/usr/local/opt/openssl@3/bin/openssl"):
            if os.access(p, os.X_OK):
                return p
    return shutil.which("openssl") or "openssl"


def _run(args, timeout=20):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def private_net(ip):
    """La red privada (192.168/16, 10/8 o 172.16/12) de una IP, o None."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    return next((n for n in PRIVATE_NETS if a in n), None)


def machine_ips():
    """IPs privadas IPv4 del equipo (sin la red de Docker 172.17), en el orden del sistema."""
    try:
        if sys.platform == "darwin":
            out = _run(["ifconfig"], 5).stdout
            ips = re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", out)
        else:
            out = _run(["ip", "-4", "-o", "addr", "show", "scope", "global"], 5).stdout
            ips = re.findall(r"inet (\d+\.\d+\.\d+\.\d+)/", out)
    except (OSError, subprocess.SubprocessError):
        ips = []
    seen, res = set(), []
    for ip in ips:
        if ip not in seen and private_net(ip) and not ip.startswith("172.17."):
            seen.add(ip)
            res.append(ip)
    return res


def normalize(entries):
    """Valida y separa lo que pide la página: (ips, nombres). Lanza CertError con un mensaje para el usuario."""
    if isinstance(entries, str):
        entries = re.split(r"[\s,;]+", entries)
    if not isinstance(entries, list):
        raise CertError(tr("panelcfg.srv.tls_lista", "Lista de IPs y nombres no válida"))
    ips, names = [], []
    for raw in entries:
        e = str(raw or "").strip().lower().rstrip(".")
        if not e or e == "localhost":
            continue
        if re.fullmatch(r"[0-9.]+", e):
            try:
                a = ipaddress.IPv4Address(e)
            except ValueError:
                raise CertError(tr("panelcfg.srv.tls_ip", "IP no válida: {ip}", ip=raw)) from None
            if not (private_net(e) or a in LOOPBACK):
                raise CertError(tr("panelcfg.srv.tls_no_privada", "{ip} no es una IP privada (192.168.x.x, 10.x.x.x, 172.16-31.x.x)", ip=e))
            if e not in ips:
                ips.append(e)
        elif NAME_RE.fullmatch(e):
            if e not in names:
                names.append(e)
        else:
            raise CertError(tr("panelcfg.srv.tls_nombre", "Nombre no válido: {nombre}. Usa algo como asb.casa (letras, números, guiones y al menos un punto)",
                                nombre=raw))
    if not ips and not names:
        raise CertError(tr("panelcfg.srv.tls_ninguno", "Elige al menos una IP o escribe un nombre"))
    if len(ips) + len(names) > MAX_NAMES:
        raise CertError(tr("panelcfg.srv.tls_max", "Como mucho {n} IPs y nombres", n=MAX_NAMES))
    return ips, names


def _not_after(text):
    m = re.search(r"Not After\s*:\s*(.+)", text)
    if not m:
        return None
    try:
        return int(datetime.strptime(m.group(1).strip().replace("  ", " "), "%b %d %H:%M:%S %Y %Z")
                   .replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        return None


def parse_cert_text(text):
    """IPs y nombres del subjectAltName, y fecha de caducidad, de `openssl x509 -text`."""
    san = ""
    m = re.search(r"X509v3 Subject Alternative Name:.*?\n\s*(.+)", text)
    if m:
        san = m.group(1)
    return {"ips": re.findall(r"IP Address:([0-9.]+)", san), "dns": re.findall(r"DNS:([^\s,]+)", san),
            "not_after": _not_after(text)}


def parse_ca_text(text):
    """Redes y nombres permitidos por la autoridad (nameConstraints)."""
    m = re.search(r"X509v3 Name Constraints:.*?\n(.*?)(?:\n\s*X509v3 |\n\s*Signature Algorithm|\Z)", text, re.S)
    block = m.group(1) if m else ""
    nets = []
    for addr, mask in re.findall(r"IP:([0-9.]+)/([0-9.]+)", block):
        try:
            nets.append(str(ipaddress.ip_network(f"{addr}/{mask}")))
        except ValueError:
            pass
    return {"nets": nets, "dns": re.findall(r"DNS:([^\s,]+)", block), "not_after": _not_after(text)}


def ca_allows(ca, ips, names):
    """Lo que la autoridad NO permite de lo pedido (lista vacía: todo bien)."""
    nets = [ipaddress.ip_network(n) for n in ca.get("nets", [])]
    missing = []
    for ip in ips:
        a = ipaddress.ip_address(ip)
        if not any(a in n for n in nets):
            missing.append(ip)
    for n in names:
        if not any(n == d or n.endswith("." + d) for d in ca.get("dns", [])):
            missing.append(n)
    return missing


def _fingerprint(path):
    r = _run([openssl_bin(), "x509", "-in", str(path), "-noout", "-fingerprint", "-sha256"])
    return r.stdout.strip().partition("=")[2] if r.returncode == 0 else None


def info(tls_dir, port, active=True):
    """Estado para la página. `active`: el panel está sirviendo HTTPS (si no, hace falta reiniciarlo)."""
    tls_dir = Path(tls_dir)
    crt, ca = tls_dir / "server.crt", tls_dir / "ca.crt"
    key = tuple(p.stat().st_mtime_ns if p.exists() else 0 for p in (crt, ca))
    with _lock:
        if _cache["key"] == key and _cache["info"]:
            base = dict(_cache["info"])
        else:
            base = {"cert": None, "ca": None}
            try:
                if crt.exists():
                    r = _run([openssl_bin(), "x509", "-in", str(crt), "-noout", "-text"])
                    if r.returncode == 0:
                        base["cert"] = parse_cert_text(r.stdout)
                if ca.exists():
                    r = _run([openssl_bin(), "x509", "-in", str(ca), "-noout", "-text"])
                    if r.returncode == 0:
                        base["ca"] = {**parse_ca_text(r.stdout), "fingerprint": _fingerprint(ca)}
            except (OSError, subprocess.SubprocessError) as e:
                base["error"] = tr("panelcfg.srv.tls_no_leer", "No se pudo leer el certificado: {error}", error=e)
            base["can_sign"] = (tls_dir / "ca.key").exists()
            _cache.update(key=key, info=dict(base))
    ips = machine_ips()
    cert = base.get("cert") or {}
    na = cert.get("not_after")
    base.update({
        "port": port, "active": bool(active), "machine_ips": ips,
        "uncovered": [ip for ip in ips if ip not in cert.get("ips", [])],
        "days_left": int((na - time.time()) // 86400) if na else None,
    })
    return base


def renew(tls_dir, entries, new_ca=False, port=8443):
    """Genera el certificado con generar-certs.sh. Devuelve (ips, nombres, salida del script)."""
    tls_dir = Path(tls_dir)
    ips, names = normalize(entries)
    script = tls_dir / "generar-certs.sh"
    if not script.exists():
        raise CertError(tr("panelcfg.srv.tls_falta", "Falta {archivo}", archivo=script))
    if not new_ca and (tls_dir / "ca.key").exists():
        cur = info(tls_dir, port).get("ca") or {}
        missing = ca_allows(cur, ips, names)
        if missing:
            raise CertError(tr("panelcfg.srv.tls_autoridad", "La autoridad actual no permite {lista}. Marca «Crear una autoridad nueva» "
                               "(luego hay que instalarla otra vez en tus equipos).", lista=", ".join(missing)))
    args = ["bash", str(script)] + (["--nueva-autoridad"] if new_ca else []) + ips + names
    env = {**os.environ, "PANEL_TLS_PORT": str(port), "OPENSSL": openssl_bin()}
    try:   # el error que se ve en la web (la última línea del script), en el idioma del panel
        env["ATOMIC_LANG"] = "en" if str(_lang()).startswith("en") else "es"
    except Exception:  # noqa: BLE001
        env["ATOMIC_LANG"] = "es"
    if not _lock.acquire(timeout=30):
        raise CertError(tr("panelcfg.srv.tls_ocupado", "Ya se está generando un certificado"))
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=120, env=env, cwd=str(tls_dir))
        _cache.update(key=None, info=None)
    finally:
        _lock.release()
    out = (r.stdout + r.stderr).strip()
    if r.returncode != 0:
        last = [ln for ln in out.splitlines() if ln.strip() and not ln.startswith(("Certificate request", "subject="))]
        raise CertError(last[-1] if last else tr("panelcfg.srv.tls_error", "generar-certs.sh terminó con error {code}", code=r.returncode))
    return ips, names, out


def restore_previous(tls_dir, ca=False):
    """Vuelve al certificado anterior (server.*.old y, si se cambió, la autoridad ca.*.old) si el nuevo no se pudo cargar."""
    tls_dir = Path(tls_dir)
    for n in ("server.crt", "server.key") + (("ca.crt", "ca.key") if ca else ()):
        old = tls_dir / (n + ".old")
        if old.exists():
            os.replace(old, tls_dir / n)
    _cache.update(key=None, info=None)
