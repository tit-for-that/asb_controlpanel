"""Saldo y envío desde las direcciones BTC minadas (P2WPKH de una sola clave), con el servidor Electrum del ASB.

- Saldo y monedas (UTXO) por Electrum: blockchain.scripthash.get_balance / listunspent.
- La transacción se construye aquí (segwit v0, BIP143), se firma con la clave de la dirección (librería
  cryptography, firma con S baja) y se comprueba la firma antes de emitirla con blockchain.transaction.broadcast.
- El cambio, si lo hay, vuelve a la misma dirección. RBF activado (se puede acelerar desde otro monedero).
"""
import hashlib
import json
import socket
import ssl
import struct
import time
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed, decode_dss_signature, encode_dss_signature
from cryptography.hazmat.primitives import serialization as S

import retiradas as RT

N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
DUST = 546
SEQ_RBF = 0xFFFFFFFD


class SpendError(Exception):
    pass


def sha256d(b):
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def hash160(b):
    return hashlib.new("ripemd160", hashlib.sha256(b).digest()).digest()


def varint(n):
    if n < 0xFD:
        return bytes([n])
    if n <= 0xFFFF:
        return b"\xfd" + struct.pack("<H", n)
    if n <= 0xFFFFFFFF:
        return b"\xfe" + struct.pack("<I", n)
    return b"\xff" + struct.pack("<Q", n)


def pubkey(priv_int):
    k = ec.derive_private_key(priv_int, ec.SECP256K1())
    return k.public_key().public_bytes(S.Encoding.X962, S.PublicFormat.CompressedPoint)


def p2wpkh_script(pub):
    return b"\x00\x14" + hash160(pub)


def script_for(addr, network="mainnet"):
    """scriptPubKey de una dirección ya validada con retiradas.validate_btc."""
    addr = RT.validate_btc(addr, network)
    low = addr.lower()
    if "1" in low and low.rpartition("1")[0] in ("bc", "tb", "bcrt"):
        data = [RT._B32.index(c) for c in low.rpartition("1")[2]]
        ver, prog = data[0], bytes(RT._convertbits(data[1:-6], 5, 8))
        return bytes([0x50 + ver if ver else 0, len(prog)]) + prog
    n = 0
    for c in addr:
        n = n * 58 + RT._B58.index(c)
    raw = (b"\0" * (len(addr) - len(addr.lstrip("1")))) + n.to_bytes((n.bit_length() + 7) // 8, "big")
    if raw[0] in (0x00, 0x6F):
        return b"\x76\xa9\x14" + raw[1:21] + b"\x88\xac"
    return b"\xa9\x14" + raw[1:21] + b"\x87"


def scripthash(script):
    return hashlib.sha256(script).digest()[::-1].hex()


# ----------------------------------------------------------------- Electrum ---
class Electrum:
    def __init__(self, url, timeout=20):
        u = urlsplit(url if "://" in url else "tcp://" + url)
        if u.scheme not in ("tcp", "ssl"):
            raise SpendError(f"Servidor Electrum no compatible: {url}")
        if (u.hostname or "").endswith(".onion"):
            raise SpendError("El servidor Electrum es .onion y el panel no sale por Tor: usa uno de tu red o de internet")
        self.host, self.port, self.tls, self.timeout = u.hostname, u.port or (50002 if u.scheme == "ssl" else 50001), u.scheme == "ssl", timeout
        self.sock = self.f = None
        self.n = 0

    def __enter__(self):
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if self.tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE  # los servidores Electrum suelen usar certificados propios
            s = ctx.wrap_socket(s, server_hostname=self.host)
        self.sock, self.f = s, s.makefile("rb")
        self.call("server.version", ["asb-panel", "1.4"])
        return self

    def __exit__(self, *a):
        try:
            self.sock.close()
        except Exception:  # noqa: BLE001
            pass

    def calls(self, reqs, chunk=100):
        """[(método, params)] → [resultado], enviando cada tanda de golpe y leyendo luego las respuestas."""
        out = []
        for i in range(0, len(reqs), chunk):
            part, ids, buf = reqs[i:i + chunk], {}, b""
            for method, params in part:
                self.n += 1
                ids[self.n] = len(ids)
                buf += json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or []}).encode() + b"\n"
            self.sock.sendall(buf)
            res, left = [None] * len(part), len(part)
            while left:
                line = self.f.readline()
                if not line:
                    raise SpendError("El servidor Electrum cerró la conexión")
                r = json.loads(line)
                k = ids.get(r.get("id")) if isinstance(r, dict) else None
                if k is None or res[k] is not None:
                    continue
                if r.get("error"):
                    e = r["error"]
                    raise SpendError("Electrum: " + str(e.get("message") if isinstance(e, dict) else e)[:300])
                res[k] = (r.get("result"),)
                left -= 1
            out += [x[0] for x in res]
        return out

    def call(self, method, params=None):
        self.n += 1
        self.sock.sendall(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or []}).encode() + b"\n")
        while True:
            line = self.f.readline()
            if not line:
                raise SpendError("El servidor Electrum cerró la conexión")
            r = json.loads(line)
            if r.get("id") == self.n:
                break
        if r.get("error"):
            e = r["error"]
            raise SpendError("Electrum: " + str(e.get("message") if isinstance(e, dict) else e)[:300])
        return r.get("result")


def balance(url, address, network="mainnet"):
    with Electrum(url) as el:
        b = el.call("blockchain.scripthash.get_balance", [scripthash(script_for(address, network))])
    return {"confirmed": int(b.get("confirmed", 0)), "unconfirmed": int(b.get("unconfirmed", 0))}


def fee_rates(el):
    """sat/vB para unos 1, 3 y 6 bloques (estimatefee da BTC/kB; -1 si no sabe)."""
    out = {}
    for name, blocks in (("rapida", 1), ("normal", 3), ("economica", 6)):
        try:
            v = float(el.call("blockchain.estimatefee", [blocks]))
        except Exception:  # noqa: BLE001
            v = -1
        out[name] = max(1.0, round(v * 1e5, 1)) if v > 0 else None
    fallback = next((v for v in out.values() if v), 2.0)
    return {k: v or fallback for k, v in out.items()}


# --------------------------------------------------------------- transacción ---
def _sighash(version, ins, outs, locktime, i, script_code, amount):
    """BIP143, SIGHASH_ALL."""
    prevouts = b"".join(bytes.fromhex(t)[::-1] + struct.pack("<I", n) for t, n, _a, _s in ins)
    seqs = b"".join(struct.pack("<I", s) for _t, _n, _a, s in ins)
    outb = b"".join(struct.pack("<q", v) + varint(len(sp)) + sp for v, sp in outs)
    t, n, _a, seq = ins[i]
    pre = (struct.pack("<i", version) + sha256d(prevouts) + sha256d(seqs) + bytes.fromhex(t)[::-1] + struct.pack("<I", n)
           + varint(len(script_code)) + script_code + struct.pack("<q", amount) + struct.pack("<I", seq)
           + sha256d(outb) + struct.pack("<I", locktime) + struct.pack("<I", 1))
    return sha256d(pre)


def _serialize(version, ins, outs, locktime, witnesses):
    b = struct.pack("<i", version) + b"\x00\x01" + varint(len(ins))
    for t, n, _a, seq in ins:
        b += bytes.fromhex(t)[::-1] + struct.pack("<I", n) + b"\x00" + struct.pack("<I", seq)
    b += varint(len(outs)) + b"".join(struct.pack("<q", v) + varint(len(sp)) + sp for v, sp in outs)
    for w in witnesses:
        b += varint(len(w)) + b"".join(varint(len(x)) + x for x in w)
    return b + struct.pack("<I", locktime)


def _txid(version, ins, outs, locktime):
    b = struct.pack("<i", version) + varint(len(ins))
    for t, n, _a, seq in ins:
        b += bytes.fromhex(t)[::-1] + struct.pack("<I", n) + b"\x00" + struct.pack("<I", seq)
    b += varint(len(outs)) + b"".join(struct.pack("<q", v) + varint(len(sp)) + sp for v, sp in outs)
    return sha256d(b + struct.pack("<I", locktime))[::-1].hex()


def _sign(priv_int, digest):
    k = ec.derive_private_key(priv_int, ec.SECP256K1())
    r, s = decode_dss_signature(k.sign(digest, ec.ECDSA(Prehashed(hashes.SHA256()))))
    if s > N // 2:
        s = N - s  # S baja (BIP62): si no, los nodos no la retransmiten
    der = encode_dss_signature(r, s)
    try:
        k.public_key().verify(der, digest, ec.ECDSA(Prehashed(hashes.SHA256())))
    except InvalidSignature:
        raise SpendError("La firma no se pudo comprobar; no se envía nada") from None
    return der + b"\x01"


def _vsize(n_in, outs):
    # versión 4 + marca/flag (0,5 vB) + nº entradas/salidas + 41 por entrada + salidas + locktime 4 + testigo (~27 vB por entrada)
    base = 4 + len(varint(n_in)) + 41 * n_in + len(varint(len(outs))) + sum(9 + len(sp) for _v, sp in outs) + 4
    wit = 2 + n_in * (1 + 1 + 72 + 1 + 33)
    return (base * 4 + wit + 3) // 4


def build(priv_int, utxos, dest_script, amount, fee_rate, change_script):
    """amount=None: todo (sin cambio). Devuelve dict con hex, txid, fee, amount, vsize."""
    pub = pubkey(priv_int)
    script_code = b"\x76\xa9\x14" + hash160(pub) + b"\x88\xac"
    utxos = sorted(utxos, key=lambda u: -u["value"])
    total = sum(u["value"] for u in utxos)
    if not utxos:
        raise SpendError("No hay monedas confirmadas en esta dirección")
    if amount is None:
        ins = utxos
        fee = int(_vsize(len(ins), [(0, dest_script)]) * fee_rate + 0.999)
        send = total - fee
        if send < DUST:
            raise SpendError("El saldo no llega para pagar la comisión")
        outs = [(send, dest_script)]
    else:
        if amount < DUST:
            raise SpendError(f"El mínimo es {DUST} sats")
        ins, acc = [], 0
        for u in utxos:
            ins.append(u)
            acc += u["value"]
            fee = int(_vsize(len(ins), [(amount, dest_script), (0, change_script)]) * fee_rate + 0.999)
            if acc >= amount + fee:
                break
        else:
            raise SpendError(f"No hay tanto: el saldo confirmado es {RT.fmt_btc(total)} BTC y hace falta también la comisión")
        change = acc - amount - fee
        outs = [(amount, dest_script)]
        if change >= DUST:
            outs.append((change, change_script))
        else:
            fee += change  # cambio demasiado pequeño: se suma a la comisión
        send = amount
    tins = [(u["tx_hash"], int(u["tx_pos"]), int(u["value"]), SEQ_RBF) for u in ins]
    wits = [[_sign(priv_int, _sighash(2, tins, outs, 0, i, script_code, a)), pub] for i, (_t, _n, a, _s) in enumerate(tins)]
    raw = _serialize(2, tins, outs, 0, wits)
    fee_real = sum(t[2] for t in tins) - sum(v for v, _ in outs)
    if fee_real != fee or fee_real > max(100_000, send // 10):
        raise SpendError("La comisión calculada no cuadra o es demasiado alta; no se envía nada")
    return {"hex": raw.hex(), "txid": _txid(2, tins, outs, 0), "fee": fee_real, "amount": send,
            "vsize": _vsize(len(tins), outs), "inputs": len(tins), "change": sum(v for v, sp in outs[1:])}


def prepare(url, priv_hex, address, dest, amount, network="mainnet", speed="normal"):
    priv = int(priv_hex, 16)
    if not 0 < priv < N:
        raise SpendError("Clave no válida")
    pub = pubkey(priv)
    own = p2wpkh_script(pub)
    if own != script_for(address, network):
        raise SpendError("La clave guardada no corresponde a la dirección; no se envía nada")
    with Electrum(url) as el:
        utxos = [u for u in el.call("blockchain.scripthash.listunspent", [scripthash(own)]) if int(u.get("height") or 0) > 0]
        rates = fee_rates(el)
    rate = rates.get(speed) or rates["normal"]
    tx = build(priv, utxos, script_for(dest, network), amount, rate, own)
    return {**tx, "fee_rate": rate, "rates": rates, "balance": sum(u["value"] for u in utxos)}


def broadcast(url, raw_hex):
    with Electrum(url) as el:
        return el.call("blockchain.transaction.broadcast", [raw_hex])
