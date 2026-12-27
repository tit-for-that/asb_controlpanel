"""Ajustes del propio panel (página Configuración → Panel), guardados en panel/ajustes.json (600).

- login: pedir la contraseña para entrar al panel.
- xmr_sync: sincronizar en segundo plano las carteras Monero (saldo en Wallets), con el nodo del ASB.
- lang: idioma del panel web (código de panel/i18n/<código>.json; por defecto «es»). Los avisos SimpleX no cambian.
- logo: logo de la cabecera, la página de entrar y la pestaña del navegador (ver logos.py).
- updates_origin: «host:puerto» del servidor local de updates; vacío, GitHub (ver origen_updates.py).
- rendezvous_only_onion: el atomic_xmr solo usa los rendezvous .onion (ver rendezvous.py).
- withdraw_btc / withdraw_xmr: retiradas desde el panel. Sin valor guardado se usa PANEL_WITHDRAW;
  con PANEL_WITHDRAW=0 en el servicio quedan bloqueadas y la página no puede activarlas.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import string
import threading
from pathlib import Path

import logos
import origen_updates

SYMBOLS = "!#%+-.:=?@^_~"
_TRUE = ("1", "true", "si", "sí", "yes")
_FALSE = ("0", "false", "no")
LANG_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$")


def env_withdraw():
    """True, False (bloqueado por el servicio) o None (sin poner)."""
    v = os.environ.get("PANEL_WITHDRAW", "").strip().lower()
    return True if v in _TRUE else False if v in _FALSE else None


class Settings:
    def __init__(self, here):
        self.file = Path(here) / "ajustes.json"
        self.lock = threading.Lock()

    def _raw(self):
        try:
            d = json.loads(self.file.read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self):
        d, env = self._raw(), env_withdraw()
        out = {"login": d.get("login") is not False,
               "xmr_sync": d.get("xmr_sync") is not False,
               "rendezvous_only_onion": d.get("rendezvous_only_onion") is True,
               "withdraw_locked": env is False,
               "lang": d.get("lang") if isinstance(d.get("lang"), str) and LANG_RE.match(d.get("lang")) else "es",
               "logo": d["logo"] if logos.valid(d.get("logo")) else logos.DEFAULT,
               "updates_origin": d["updates_origin"] if origen_updates.valid(d.get("updates_origin")) else ""}
        for k in ("withdraw_btc", "withdraw_xmr"):
            v = d.get(k)
            out[k] = False if env is False else (v if isinstance(v, bool) else env is True)
        return out

    def saved_lang(self):
        """El idioma guardado a propósito (en el asistente de instalación o en el panel), o None si no se ha elegido."""
        v = self._raw().get("lang")
        return v if isinstance(v, str) and LANG_RE.match(v) else None

    def set(self, changes):
        with self.lock:
            d = self._raw()
            for k in ("login", "xmr_sync", "withdraw_btc", "withdraw_xmr", "rendezvous_only_onion"):
                if k in changes and isinstance(changes[k], bool):
                    d[k] = changes[k]
            if isinstance(changes.get("lang"), str) and LANG_RE.match(changes["lang"]):
                d["lang"] = changes["lang"]
            if logos.valid(changes.get("logo")):
                d["logo"] = changes["logo"]
            if changes.get("updates_origin") == "" or origen_updates.valid(changes.get("updates_origin")):
                d["updates_origin"] = changes["updates_origin"]
            tmp = self.file.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(d, f, indent=1)
            os.replace(tmp, self.file)
        return self.get()


def new_rpc_password():
    """(contraseña, verificador) como scripts/instalar-asb.sh: ≥16 con mayúscula, minúscula, número y símbolo;
    verificador «sal:HMAC-SHA256(sal, contraseña)», el formato de --rpc-auth-file del ASB."""
    alphabet = string.ascii_letters + string.digits + SYMBOLS
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(28))
        if all(any(c in s for c in pw) for s in (string.ascii_lowercase, string.ascii_uppercase, string.digits, SYMBOLS)):
            break
    salt = secrets.token_hex(16)
    return pw, f"{salt}:{hmac.new(salt.encode(), pw.encode(), hashlib.sha256).hexdigest()}"


def auth_file_from_exec(line):
    """Ruta de --rpc-auth-file en la línea de arranque del ASB (systemd ExecStart o plist), o None."""
    if not line:
        return None
    try:
        parts = shlex.split(line)
    except ValueError:
        parts = line.split()
    for i, p in enumerate(parts):
        if p == "--rpc-auth-file" and i + 1 < len(parts):
            return parts[i + 1]
        m = re.match(r"--rpc-auth-file=(.+)", p)
        if m:
            return m.group(1)
    return None


def write_secret(path, text):
    path = Path(path)
    tmp = path.with_name(path.name + ".nuevo")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text + "\n")
    os.replace(tmp, path)
