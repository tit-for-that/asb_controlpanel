"""Retiradas de fondos desde el panel: reglas de seguridad comunes (BTC ahora, XMR después).

- Desactivadas por defecto: se activan con PANEL_WITHDRAW=1 en el servicio del panel.
- Cada retirada va en dos pasos: «revisar» (valida y devuelve un resumen con un código de un solo uso,
  válido 5 minutos) y «enviar» (exige ese código, los mismos datos y la contraseña del panel confirmada).
- Libreta de direcciones de confianza; opcionalmente, solo se puede retirar a ellas.
- Límite opcional por 24 horas.
- Todo queda en backups/retiradas.jsonl (y se avisa por SimpleX desde panel.py).
"""
import hashlib
import json
import os
import secrets
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

TOKEN_TTL = 300
MIN_SATS = 1000  # por debajo, la salida sería «polvo» y la red no la acepta


class WithdrawError(Exception):
    pass


# ------------------------------------------------------- direcciones Bitcoin ---
_B32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
NETS = {  # red del ASB -> (prefijo bech32, versiones base58 P2PKH/P2SH)
    "mainnet": ("bc", (0x00, 0x05)),
    "testnet": ("tb", (0x6F, 0xC4)),
    "signet": ("tb", (0x6F, 0xC4)),
    "regtest": ("bcrt", (0x6F, 0xC4)),
}


def _polymod(values):
    gen = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    chk = 1
    for v in values:
        b = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (b >> i) & 1 else 0
    return chk


def _convertbits(data, frm, to):
    acc = bits = 0
    out = []
    for v in data:
        acc = (acc << frm) | v
        bits += frm
        while bits >= to:
            bits -= to
            out.append((acc >> bits) & ((1 << to) - 1))
    if bits >= frm or (acc << (to - bits)) & ((1 << to) - 1):
        return None
    return out


def validate_btc(addr, network="mainnet"):
    """Devuelve la dirección normalizada o lanza WithdrawError con el motivo, en castellano."""
    net = str(network or "mainnet").lower()
    hrp_ok, vers = NETS.get(net, NETS["mainnet"])
    a = (addr or "").strip()
    if not a:
        raise WithdrawError("Falta la dirección")
    low = a.lower()
    if "1" in low and low.rpartition("1")[0] in ("bc", "tb", "bcrt"):
        if a != low and a != a.upper():
            raise WithdrawError("La dirección mezcla mayúsculas y minúsculas")
        hrp, _, data = low.rpartition("1")
        if hrp != hrp_ok:
            raise WithdrawError(f"Es una dirección de {'mainnet' if hrp == 'bc' else 'testnet/regtest'}, y tu atomic_xmr está en {net}")
        if len(data) < 7 or any(c not in _B32 for c in data) or len(low) > 90:
            raise WithdrawError("Dirección bech32 no válida")
        d = [_B32.index(c) for c in data]
        pm = _polymod([ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + d)
        ver = d[0]
        if not ((ver == 0 and pm == 1) or (0 < ver <= 16 and pm == 0x2BC830A3)):
            raise WithdrawError("La suma de verificación no cuadra: revisa que la dirección esté bien copiada")
        prog = _convertbits(d[1:-6], 5, 8)
        if prog is None or not 2 <= len(prog) <= 40 or (ver == 0 and len(prog) not in (20, 32)) or (ver == 1 and len(prog) != 32):
            raise WithdrawError("Dirección bech32 con un programa de testigo no válido")
        return low
    if all(c in _B58 for c in a) and 25 <= len(a) <= 35:
        n = 0
        for c in a:
            n = n * 58 + _B58.index(c)
        raw = (b"\0" * (len(a) - len(a.lstrip("1")))) + (n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b"")
        if len(raw) != 25 or hashlib.sha256(hashlib.sha256(raw[:21]).digest()).digest()[:4] != raw[21:]:
            raise WithdrawError("La suma de verificación no cuadra: revisa que la dirección esté bien copiada")
        if raw[0] not in vers:
            other = "mainnet" if raw[0] in (0x00, 0x05) else "testnet/regtest"
            raise WithdrawError(f"Es una dirección de {other}, y tu atomic_xmr está en {net}")
        return a
    raise WithdrawError("No parece una dirección de Bitcoin")


# ------------------------------------------------------- direcciones Monero ---
XMR_NETS = {  # red -> {byte de red: tipo}
    "mainnet": {18: "normal", 19: "integrada", 42: "subdirección"},
    "stagenet": {24: "normal", 25: "integrada", 36: "subdirección"},
    "testnet": {53: "normal", 54: "integrada", 63: "subdirección"},
}
_XMR_FULL = {0: 0, 2: 1, 3: 2, 5: 3, 6: 4, 7: 5, 9: 6, 10: 7, 11: 8}  # caracteres de un bloque -> bytes


def _xmr_b58decode(s):
    out = b""
    for i in range(0, len(s), 11):
        blk = s[i:i + 11]
        if len(blk) not in _XMR_FULL:
            raise WithdrawError("Dirección Monero con una longitud no válida")
        n = 0
        for c in blk:
            if c not in _B58:
                raise WithdrawError("La dirección Monero tiene caracteres no válidos")
            n = n * 58 + _B58.index(c)
        size = _XMR_FULL[len(blk)]
        if n >= 1 << (8 * size):
            raise WithdrawError("Dirección Monero no válida")
        out += n.to_bytes(size, "big")
    return out


def validate_xmr(addr, network="mainnet"):
    """Comprueba red, tipo y suma de verificación (Keccak) de una dirección Monero."""
    from vanity_core import keccak256  # Keccak original de Monero (no es el SHA3 de hashlib)
    net = str(network or "mainnet").lower()
    a = (addr or "").strip()
    if not a:
        raise WithdrawError("Falta la dirección")
    if len(a) not in (95, 106):
        raise WithdrawError("Una dirección Monero tiene 95 caracteres (o 106 si es integrada)")
    raw = _xmr_b58decode(a)
    if keccak256(raw[:-4])[:4] != raw[-4:]:
        raise WithdrawError("La suma de verificación no cuadra: revisa que la dirección esté bien copiada")
    tag = raw[0]
    for n, tags in XMR_NETS.items():
        if tag in tags:
            if n != net:
                raise WithdrawError(f"Es una dirección de {n}, y tu atomic_xmr está en {net}")
            if tags[tag] == "integrada" and len(raw) != 77 or tags[tag] != "integrada" and len(raw) != 69:
                raise WithdrawError("Dirección Monero con una longitud no válida para su tipo")
            return a
    raise WithdrawError("No parece una dirección de Monero")


def xmr_to_atomic(text):
    try:
        v = Decimal(str(text).replace(",", ".").strip())
    except (InvalidOperation, ValueError):
        raise WithdrawError("Cantidad no válida") from None
    if v <= 0 or v.as_tuple().exponent < -12:
        raise WithdrawError("La cantidad tiene que ser positiva y con 12 decimales como mucho")
    return int(v * 10 ** 12)


def fmt_xmr(atomic):
    return f"{Decimal(int(atomic)) / Decimal(10 ** 12):.12f}".rstrip("0").rstrip(".") or "0"


def btc_to_sats(text):
    try:
        v = Decimal(str(text).replace(",", ".").strip())
    except (InvalidOperation, ValueError):
        raise WithdrawError("Cantidad no válida") from None
    if v <= 0 or v.as_tuple().exponent < -8:
        raise WithdrawError("La cantidad tiene que ser positiva y con 8 decimales como mucho")
    return int(v * 100_000_000)


def fmt_btc(sats):
    return f"{Decimal(int(sats)) / Decimal(100_000_000):.8f}"


# ------------------------------------------------------------ ajustes y registro ---
class Rules:
    def __init__(self, here):
        self.file = Path(here) / "retiradas.json"
        self.log = Path(here) / "backups" / "retiradas.jsonl"
        self.lock = threading.Lock()
        self.pending = {}
        self.inflight = {}   # retiradas en curso fuera del panel (la herramienta de compra): cuentan ya para el límite

    def settings(self):
        try:
            s = json.loads(self.file.read_text())
        except (OSError, ValueError):
            s = {}
        s.setdefault("allowlist_only", False)
        s.setdefault("daily_limit_btc", None)
        s.setdefault("daily_limit_xmr", None)
        s.setdefault("addresses", [])
        return s

    def save(self, s):
        tmp = self.file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(s, f)
        os.replace(tmp, self.file)

    def record(self, entry):
        self.log.parent.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(dict(entry, t=int(time.time()))) + "\n")

    def history(self, n=20):
        try:
            lines = self.log.read_text().splitlines()
        except OSError:
            return []
        out = []
        for ln in lines[-200:]:
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
        return out[::-1][:n]

    def used_24h(self, kind="btc"):
        """Retirado en las últimas 24 h: satoshis (btc) o unidades atómicas (xmr)."""
        cut, field = time.time() - 86400, "sats" if kind == "btc" else "atomic"
        total = 0
        try:
            with self.log.open() as history:
                for line in history:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if entry.get("kind") == kind and entry.get("ok") and entry.get("t", 0) >= cut:
                        total += entry.get(field) or 0
        except FileNotFoundError:
            pass
        return total + sum(u for k, u in list(self.inflight.values()) if k == kind)

    def reserve(self, key, kind, units):
        self.inflight[key] = (kind, int(units or 0))

    def release(self, key):
        self.inflight.pop(key, None)

    # Libreta
    def add_address(self, kind, address, label):
        with self.lock:
            s = self.settings()
            if any(a["address"] == address for a in s["addresses"]):
                raise WithdrawError("Esa dirección ya está en la libreta")
            s["addresses"].append({"kind": kind, "address": address, "label": (label or "").strip()[:40] or "sin nombre", "added": int(time.time())})
            self.save(s)

    def remove_address(self, address):
        with self.lock:
            s = self.settings()
            n = len(s["addresses"])
            s["addresses"] = [a for a in s["addresses"] if a["address"] != address]
            if len(s["addresses"]) == n:
                raise WithdrawError("Esa dirección no está en la libreta")
            self.save(s)

    def set_rules(self, allowlist_only=None, daily_limit_btc="keep", daily_limit_xmr="keep"):
        with self.lock:
            s = self.settings()
            if allowlist_only is not None:
                s["allowlist_only"] = bool(allowlist_only)
            if daily_limit_btc != "keep":
                s["daily_limit_btc"] = None if daily_limit_btc in (None, "") else float(fmt_btc(btc_to_sats(daily_limit_btc)))
            if daily_limit_xmr != "keep":
                s["daily_limit_xmr"] = None if daily_limit_xmr in (None, "") else float(fmt_xmr(xmr_to_atomic(daily_limit_xmr)))
            self.save(s)
            return s

    # Comprobaciones comunes antes de cualquier retirada
    def check(self, kind, address, units):
        """units: satoshis (btc) o unidades atómicas (xmr) que se van a retirar."""
        s = self.settings()
        if s["allowlist_only"] and not any(a["address"] == address and a["kind"] == kind for a in s["addresses"]):
            raise WithdrawError("Solo se permite retirar a direcciones de la libreta, y esta no está")
        lim = s.get(f"daily_limit_{kind}")
        if lim is not None and units is not None:
            used = self.used_24h(kind)
            conv, fmt, sym = (btc_to_sats, fmt_btc, "BTC") if kind == "btc" else (xmr_to_atomic, fmt_xmr, "XMR")
            if used + units > conv(lim):
                raise WithdrawError(f"Supera el límite de {lim} {sym} en 24 h (ya retirado: {fmt(used)} {sym})")
        return s

    # Código de un solo uso entre «revisar» y «enviar»
    def issue(self, params):
        now = time.time()
        with self.lock:
            for k in [k for k, v in self.pending.items() if v["exp"] < now]:
                del self.pending[k]
            tok = secrets.token_urlsafe(16)
            self.pending[tok] = {"params": params, "exp": now + TOKEN_TTL}
            return tok

    def redeem(self, tok, params):
        with self.lock:
            p = self.pending.pop(str(tok or ""), None)
        if not p or p["exp"] < time.time():
            raise WithdrawError("La revisión ha caducado: vuelve a pulsar «Revisar»")
        if p["params"] != params:
            raise WithdrawError("Los datos no coinciden con los que revisaste: vuelve a pulsar «Revisar»")
