"""Exploradores de bloques para los enlaces del panel (txid y direcciones en Swaps), en panel/exploradores.json.

Como en Trezor: una URL raíz y la ruta de cada tipo de enlace. El enlace de una transacción BTC es
«raíz/tx/txid» y el de una dirección «raíz/address/dirección». Monero solo tiene enlace de transacción
(las direcciones Monero no se ven en la cadena).

No va en el config.toml del asb porque el asb rechaza cualquier clave que no conozca y dejaría de arrancar.
"""
import json
import os
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

DEFAULTS = {
    "btc": {"root": "https://mempool.space", "tx": "tx", "address": "address"},
    "xmr": {"root": "https://xmrchain.net", "tx": "tx"},
}
# Predeterminados de las redes de prueba (el asb de pruebas usa testnet de Bitcoin y stagenet de Monero).
NET_ROOTS = {
    "btc": {"testnet": "https://mempool.space/testnet", "testnet4": "https://mempool.space/testnet4",
            "signet": "https://mempool.space/signet"},
    "xmr": {"stagenet": "https://stagenet.xmrchain.net", "testnet": "https://testnet.xmrchain.net"},
}


def defaults(coin, network="mainnet"):
    d = dict(DEFAULTS[coin])
    d["root"] = NET_ROOTS[coin].get(str(network or "").lower(), d["root"])
    return d
_PATH = re.compile(r"^[A-Za-z0-9._~-]+(/[A-Za-z0-9._~-]+)*$")


def clean_root(v):
    v = str(v or "").strip().rstrip("/")
    if not v:
        raise ValueError("Falta la URL raíz")
    if len(v) > 200 or any(c.isspace() or c in "\"'<>\\`" for c in v):
        raise ValueError("URL raíz no válida")
    u = urlsplit(v)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError("La URL raíz tiene que ser http:// o https:// con un nombre o IP, sin usuario ni «?»")
    return v


def clean_path(v):
    v = str(v or "").strip().strip("/")
    if not v or len(v) > 60 or not _PATH.match(v) or any(p in (".", "..") for p in v.split("/")):
        raise ValueError("Ruta no válida: solo letras, números, «-», «_», «.» y «/», como «tx»")
    return v


class Explorers:
    def __init__(self, path, networks=None):
        """networks: función → {"btc": red, "xmr": red} del asb, para los predeterminados de las redes de prueba."""
        self.path = Path(path)
        self.networks = networks or (lambda: {})
        self._lock = threading.Lock()

    def _raw(self):
        try:
            d = json.loads(self.path.read_text())
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self):
        d, nets = self._raw(), self.networks() or {}
        out = {}
        for coin in DEFAULTS:
            dflt = defaults(coin, nets.get(coin))
            cur = d.get(coin) if isinstance(d.get(coin), dict) else {}
            item = {}
            for k, v in dflt.items():
                try:
                    item[k] = (clean_root if k == "root" else clean_path)(cur.get(k, v))
                except ValueError:
                    item[k] = v
            item["custom"] = item != dflt
            out[coin] = item
        return out

    def set(self, changes):
        """changes: {"btc": {"root", "tx", "address"}, "xmr": {...}}; {"btc": None} vuelve al predeterminado
        (y deja de guardarse, así sigue a la red del asb si cambia)."""
        if not isinstance(changes, dict):
            raise ValueError("Cambios no válidos")
        with self._lock:
            got = self.get()
            stored = {c: v for c, v in self._raw().items() if c in DEFAULTS and isinstance(v, dict)}
            for coin, item in changes.items():
                if coin not in DEFAULTS:
                    continue
                if item is None:
                    stored.pop(coin, None)
                    continue
                if not isinstance(item, dict):
                    raise ValueError("Cambios no válidos")
                new = {k: v for k, v in got[coin].items() if k != "custom"}
                for k in DEFAULTS[coin]:
                    if k in item:
                        new[k] = (clean_root if k == "root" else clean_path)(item[k])
                if new == defaults(coin, (self.networks() or {}).get(coin)):
                    stored.pop(coin, None)
                else:
                    stored[coin] = new
            cur = stored
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(cur, f, indent=1)
            os.replace(tmp, self.path)
        return self.get()
