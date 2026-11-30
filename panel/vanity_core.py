"""Derivación de Peer ID y dirección .onion del ASB, y formatos de sus archivos de claves.

- Peer ID: ed25519 con clave privada = SHA256(SHA256(seed || "NETWORK") || "LIBP2P_IDENTITY")
  (swap/src/seed.rs del ASB). El Peer ID es base58(multihash identity(protobuf(PublicKey))).
- seed.pem: PEM con etiqueta "SEED" y 32 bytes.
- .onion: clave ed25519 propia del servicio "asb" en el keystore de arti
  (ks_hs_id.ed25519_expanded_private, formato OpenSSH con tipo ed25519-expanded).
"""
import base64
import hashlib
import struct

from cryptography.hazmat.primitives import serialization as S
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
B32 = "abcdefghijklmnopqrstuvwxyz234567"
PEER_PREFIX = "12D3KooW"
_RAW = (S.Encoding.Raw, S.PublicFormat.Raw)


def b58(b):
    n = int.from_bytes(b, "big")
    s = ""
    while n:
        n, r = divmod(n, 58)
        s = B58[r] + s
    return "1" * (len(b) - len(b.lstrip(b"\0"))) + s


# ------------------------------------------------------------------ Peer ID
def libp2p_secret(seed32):
    return hashlib.sha256(hashlib.sha256(seed32 + b"NETWORK").digest() + b"LIBP2P_IDENTITY").digest()


def peer_id_from_seed(seed32):
    pub = Ed25519PrivateKey.from_private_bytes(libp2p_secret(seed32)).public_key().public_bytes(*_RAW)
    return b58(b"\x00\x24\x08\x01\x12\x20" + pub)


def seed_from_pem(text):
    body = "".join(l for l in text.strip().splitlines() if not l.startswith("-----"))
    raw = base64.b64decode(body)
    if len(raw) != 32:
        raise ValueError("seed.pem no tiene 32 bytes")
    return raw


def seed_to_pem(seed32):
    return "-----BEGIN SEED-----\r\n" + base64.b64encode(seed32).decode() + "\r\n-----END SEED-----\r\n"


# -------------------------------------------------------------------- onion
def onion_from_pub(pub):
    chk = hashlib.sha3_256(b".onion checksum" + pub + b"\x03").digest()[:2]
    return base64.b32encode(pub + chk + b"\x03").decode().lower()


def onion_from_seed(sk32):
    return onion_from_pub(Ed25519PrivateKey.from_private_bytes(sk32).public_key().public_bytes(*_RAW))


def expand(sk32):
    h = bytearray(hashlib.sha512(sk32).digest())
    h[0] &= 248
    h[31] &= 127
    h[31] |= 64
    return bytes(h)


def _str(b):
    return struct.pack(">I", len(b)) + b


def _read(buf, i):
    n = struct.unpack(">I", buf[i:i + 4])[0]
    return buf[i + 4:i + 4 + n], i + 4 + n


def parse_openssh(text):
    """Devuelve (tipo, pub32, priv_bytes, comentario) de una clave OpenSSH sin cifrar."""
    body = "".join(l for l in text.strip().splitlines() if not l.startswith("-----"))
    buf = base64.b64decode(body)
    magic = b"openssh-key-v1\0"
    if not buf.startswith(magic):
        raise ValueError("no es una clave openssh-key-v1")
    i = len(magic)
    cipher, i = _read(buf, i)
    kdf, i = _read(buf, i)
    _kdfopt, i = _read(buf, i)
    if cipher != b"none" or kdf != b"none":
        raise ValueError("clave cifrada: no soportada")
    n = struct.unpack(">I", buf[i:i + 4])[0]
    i += 4
    _pubblob, i = _read(buf, i)
    priv, i = _read(buf, i)
    j = 8  # dos checkint
    ktype, j = _read(priv, j)
    pub, j = _read(priv, j)
    sec, j = _read(priv, j)
    comment, j = _read(priv, j)
    return ktype.decode(), pub, sec, comment.decode(errors="replace"), n


def build_openssh(ktype, pub, sec, comment, checkint=b"\x00\x00\x00\x00"):
    kt = ktype.encode()
    pubblob = _str(kt) + _str(pub)
    priv = checkint * 2 + _str(kt) + _str(pub) + _str(sec) + _str(comment.encode())
    pad = 1
    while len(priv) % 8:
        priv += bytes([pad])
        pad += 1
    buf = b"openssh-key-v1\0" + _str(b"none") + _str(b"none") + _str(b"") + struct.pack(">I", 1) + _str(pubblob) + _str(priv)
    b64 = base64.b64encode(buf).decode()
    lines = [b64[k:k + 70] for k in range(0, len(b64), 70)]
    return "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "\n".join(lines) + "\n-----END OPENSSH PRIVATE KEY-----\n"


def expanded_pub(exp64):
    """Clave pública a partir de la privada expandida (escalar * base), vía PyNaCl-free aritmética."""
    return _scalar_base_mult(int.from_bytes(exp64[:32], "little"))


# Aritmética mínima de ed25519 (solo para verificar claves expandidas; no se usa al minar).
_P = 2 ** 255 - 19
_D = -121665 * pow(121666, _P - 2, _P) % _P
_GY = 4 * pow(5, _P - 2, _P) % _P


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P:
        x = x * pow(2, (_P - 1) // 4, _P) % _P
    return _P - x if x % 2 else x


_G = (_xrecover(_GY), _GY, 1, _xrecover(_GY) * _GY % _P)


def _add(p, q):
    a = (p[1] - p[0]) * (q[1] - q[0]) % _P
    b = (p[1] + p[0]) * (q[1] + q[0]) % _P
    c = 2 * p[3] * q[3] * _D % _P
    d = 2 * p[2] * q[2] % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _scalar_base_mult(s):
    q, p = (0, 1, 1, 0), _G
    while s:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    zi = pow(q[2], _P - 2, _P)
    x, y = q[0] * zi % _P, q[1] * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


# ================================================================ Bitcoin
# Dirección nativa SegWit (P2WPKH, bc1q…) desde una clave privada secp256k1.
from cryptography.hazmat.primitives.asymmetric import ec as _ec

_SECP_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_BECH = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _bech32_polymod(values):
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
    if bits:
        out.append((acc << (to - bits)) & ((1 << to) - 1))
    return out


def bech32_p2wpkh(h160, hrp="bc"):
    data = [0] + _convertbits(h160, 8, 5)
    pm = _bech32_polymod([ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + data + [0] * 6) ^ 1
    chk = [(pm >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(_BECH[d] for d in data + chk)


def btc_pub_compressed(priv_int):
    k = _ec.derive_private_key(priv_int, _ec.SECP256K1())
    return k.public_key().public_bytes(S.Encoding.X962, S.PublicFormat.CompressedPoint)


def hash160(b):
    return hashlib.new("ripemd160", hashlib.sha256(b).digest()).digest()


def btc_priv_from_bytes(b32):
    """Clave privada válida (1..n-1) a partir de 32 bytes aleatorios."""
    return int.from_bytes(b32, "big") % (_SECP_N - 1) + 1


def btc_address(priv_int):
    return bech32_p2wpkh(hash160(btc_pub_compressed(priv_int)))


def btc_legacy_address(priv_int):
    h = b"\x00" + hash160(btc_pub_compressed(priv_int))
    return b58(h + hashlib.sha256(hashlib.sha256(h).digest()).digest()[:4])


def btc_wif(priv_int):
    raw = b"\x80" + priv_int.to_bytes(32, "big") + b"\x01"  # mainnet, clave comprimida
    return b58(raw + hashlib.sha256(hashlib.sha256(raw).digest()).digest()[:4])


# ================================================================= Monero
# Keccak-256 original (Monero no usa SHA3-256: cambia el relleno 0x01 por 0x06).
_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000, 0x000000000000808B,
       0x0000000080000001, 0x8000000080008081, 0x8000000000008009, 0x000000000000008A, 0x0000000000000088,
       0x0000000080008009, 0x000000008000000A, 0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
       0x8000000000008003, 0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
       0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_M64 = (1 << 64) - 1


def _keccak_f(A):
    for rc in _RC:
        C = [A[x][0] ^ A[x][1] ^ A[x][2] ^ A[x][3] ^ A[x][4] for x in range(5)]
        D = [C[(x - 1) % 5] ^ (((C[(x + 1) % 5] << 1) | (C[(x + 1) % 5] >> 63)) & _M64) for x in range(5)]
        A = [[A[x][y] ^ D[x] for y in range(5)] for x in range(5)]
        B = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                r = _ROT[x][y]
                B[y][(2 * x + 3 * y) % 5] = ((A[x][y] << r) | (A[x][y] >> (64 - r))) & _M64 if r else A[x][y]
        A = [[B[x][y] ^ ((~B[(x + 1) % 5][y]) & B[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
        A[0][0] ^= rc
    return A


def keccak256(data, pad=0x01):
    rate = 136
    msg = bytearray(data) + bytes([pad])
    while len(msg) % rate:
        msg.append(0)
    msg[-1] |= 0x80
    A = [[0] * 5 for _ in range(5)]
    for off in range(0, len(msg), rate):
        block = msg[off:off + rate]
        for i in range(rate // 8):
            A[i % 5][i // 5] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        A = _keccak_f(A)
    out = b"".join(A[i % 5][i // 5].to_bytes(8, "little") for i in range(4))
    return out


_L = 2 ** 252 + 27742317777372353535851937790883648493
_XMR_B58_FULL = [0, 2, 3, 5, 6, 7, 9, 10, 11]


def sc_reduce(b32):
    return (int.from_bytes(b32, "little") % _L).to_bytes(32, "little")


def xmr_b58(data):
    out = ""
    for i in range(0, len(data), 8):
        blk = data[i:i + 8]
        n = int.from_bytes(blk, "big")
        s = ""
        while n:
            n, r = divmod(n, 58)
            s = B58[r] + s
        out += s.rjust(_XMR_B58_FULL[len(blk)], "1")
    return out


def xmr_keys(spend32):
    """(clave privada de gasto, clave privada de vista, clave pública de gasto, clave pública de vista)."""
    a = int.from_bytes(spend32, "little") % _L
    sk = a.to_bytes(32, "little")
    vk = sc_reduce(keccak256(sk))
    return sk, vk, _scalar_base_mult(a), _scalar_base_mult(int.from_bytes(vk, "little"))


def xmr_address(spend32):
    sk, vk, ps, pv = xmr_keys(spend32)
    data = b"\x12" + ps + pv
    return xmr_b58(data + keccak256(data)[:4])


# ============================================== iteradores rápidos para minar
# En vez de calcular cada clave desde cero, se recorre k, k+1, k+2… sumando el punto base.

_SP = 2 ** 256 - 2 ** 32 - 977  # primo de secp256k1
_SGX = 0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798
_SGY = 0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8


def btc_iter(k):
    """Genera (clave privada, dirección bc1q…) para k, k+1, k+2…"""
    pub = _ec.derive_private_key(k, _ec.SECP256K1()).public_key().public_numbers()
    x, y = pub.x, pub.y
    while True:
        cpub = (b"\x03" if y & 1 else b"\x02") + x.to_bytes(32, "big")
        yield k, bech32_p2wpkh(hash160(cpub))
        lam = (_SGY - y) * pow(_SGX - x, _SP - 2, _SP) % _SP
        nx = (lam * lam - x - _SGX) % _SP
        y = (lam * (x - nx) - y) % _SP
        x = nx
        k += 1
        if k >= _SECP_N:  # prácticamente imposible; por si acaso
            return


def xmr_iter(a):
    """Genera (escalar de gasto, primer bloque base58 de la dirección Monero) para a, a+1, a+2…"""
    q, p, s = (0, 1, 1, 0), _G, a
    while s:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    while True:
        zi = pow(q[2], _P - 2, _P)
        x, y = q[0] * zi % _P, q[1] * zi % _P
        enc = (y | ((x & 1) << 255)).to_bytes(32, "little")
        yield a, xmr_b58(b"\x12" + enc[:7])
        q = _add(q, _G)
        a = (a + 1) % _L
