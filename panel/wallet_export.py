"""Exportar las carteras del panel: Monero en sus archivos de siempre y Bitcoin en un wallet.dat de Bitcoin Core.

Bitcoin: un solo wallet.dat (cartera de descriptores de Bitcoin Core, SQLite) con todas las claves BTC:
- la wallet interna del atomic_xmr y la del atomic_btc: BDK con la plantilla Bip84 sobre la clave maestra
  BIP32 que sale de su seed.pem (swap/src/seed.rs: semilla = SHA256(seed || "BITCOIN_EXTENDED_PRIVATE_KEY")).
  Se escriben como wpkh([huella/84h/0h/0h]xprv/0/*) y /1/*: la clave de la cuenta con su origen, la misma forma
  que el descriptor público que guarda BDK (se comprueba antes de exportar que coinciden);
- las direcciones minadas: wpkh(WIF).
El archivo se escribe aquí mismo con sqlite3, registro a registro como lo hace Bitcoin Core
(src/wallet/walletdb.cpp, wallet/crypter.cpp, script/descriptor.cpp); el resultado se comprobó cargándolo con
bitcoind/bitcoin-wallet 32.1 (listdescriptors true idéntico, getaddressinfo ismine). Con contraseña, las claves van
cifradas igual que con encryptwallet: clave maestra aleatoria cifrada con AES-256-CBC y una clave derivada de la
contraseña con SHA-512 iterado (EVP_BytesToKey), y cada clave privada cifrada con la maestra.

Este módulo no lee nada del panel: recibe las claves y escribe archivos. Nunca registra ni imprime claves.
"""
import hashlib
import hmac
import os
import sqlite3
import struct

from cryptography.hazmat.primitives import padding as _pad
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

import vanity_core as VC

N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
HARD = 0x80000000
B58 = VC.B58

# Versiones de las claves extendidas (BIP32): xprv/xpub en mainnet, tprv/tpub en testnet/regtest/signet.
XVER = {"main": (0x0488ADE4, 0x0488B21E), "test": (0x04358394, 0x043587CF)}
WIFVER = {"main": 0x80, "test": 0xEF}
HRP = {"main": "bc", "test": "tb"}
# Lo que Bitcoin Core pone en cada wallet.dat (application_id = los 4 bytes mágicos de la red, en big endian).
MAGIC = {"main": bytes.fromhex("f9beb4d9"), "test": bytes.fromhex("0b110907"),
         "testnet4": bytes.fromhex("1c163f28"), "signet": bytes.fromhex("0a03cf40"), "regtest": bytes.fromhex("fabfb5da")}

WALLET_FLAG_DESCRIPTORS = 1 << 34
WALLET_FLAG_BLANK_WALLET = 1 << 33          # sin semilla HD propia de Bitcoin Core (createwallet blank=true)
WALLET_FLAG_LAST_HARDENED_XPUB_CACHED = 1 << 2
LOCATOR_VERSION = 70016          # versión que escribe Bitcoin Core delante de cada CBlockLocator
CLIENT_VERSION = 320100          # «version» que escribiría bitcoind 32.1
OUTPUT_BECH32 = 2                # OutputType::BECH32 (activeexternalspk / activeinternalspk)
KEYPOOL = 1000                   # -keypool por defecto: direcciones derivadas de cada descriptor activo
DERIVE_ITERATIONS = 1000000      # iteraciones de SHA-512 de la contraseña (Bitcoin Core calibra ~100 ms, mínimo 25000)


class ExportError(Exception):
    pass


# ----------------------------------------------------------------- base58 ---
def b58decode_check(s):
    n = 0
    for ch in s:
        i = B58.find(ch)
        if i < 0:
            raise ExportError("Carácter no válido en base58")
        n = n * 58 + i
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    raw = b"\0" * (len(s) - len(s.lstrip("1"))) + raw
    body, chk = raw[:-4], raw[-4:]
    if hashlib.sha256(hashlib.sha256(body).digest()).digest()[:4] != chk:
        raise ExportError("Checksum base58 incorrecto")
    return body


def b58encode_check(body):
    return VC.b58(body + hashlib.sha256(hashlib.sha256(body).digest()).digest()[:4])


def wif_decode(wif):
    """(clave privada int, comprimida, red) de una clave WIF."""
    b = b58decode_check(wif)
    net = {0x80: "main", 0xEF: "test"}.get(b[0])
    if net is None or len(b) not in (33, 34) or (len(b) == 34 and b[33] != 1):
        raise ExportError("Clave WIF no válida")
    k = int.from_bytes(b[1:33], "big")
    if not 0 < k < N:
        raise ExportError("Clave WIF fuera de rango")
    return k, len(b) == 34, net


def wif_encode(k, net="main"):
    return b58encode_check(bytes([WIFVER[net]]) + k.to_bytes(32, "big") + b"\x01")


# ------------------------------------------------------------------- BIP32 ---
def pub(k):
    return VC.btc_pub_compressed(k)


def h160(b):
    return VC.hash160(b)


class XPriv:
    __slots__ = ("k", "c", "depth", "parent_fp", "child", "fp_master", "path")

    def __init__(self, k, c, depth=0, parent_fp=b"\0\0\0\0", child=0, fp_master=None, path=()):
        self.k, self.c, self.depth, self.parent_fp, self.child = k, c, depth, parent_fp, child
        self.fp_master = fp_master if fp_master is not None else h160(pub(k))[:4]
        self.path = tuple(path)

    @classmethod
    def master(cls, seed):
        i = hmac.new(b"Bitcoin seed", seed, hashlib.sha512).digest()
        k = int.from_bytes(i[:32], "big")
        if not 0 < k < N:
            raise ExportError("Semilla BIP32 no válida")
        return cls(k, i[32:])

    def ckd(self, idx):
        if idx & HARD:
            data = b"\0" + self.k.to_bytes(32, "big") + idx.to_bytes(4, "big")
        else:
            data = pub(self.k) + idx.to_bytes(4, "big")
        i = hmac.new(self.c, data, hashlib.sha512).digest()
        il = int.from_bytes(i[:32], "big")
        k = (il + self.k) % N
        if il >= N or k == 0:
            raise ExportError("Derivación BIP32 no válida (probabilidad despreciable)")
        return XPriv(k, i[32:], self.depth + 1, h160(pub(self.k))[:4], idx, self.fp_master, self.path + (idx,))

    def derive(self, path):
        x = self
        for i in path:
            x = x.ckd(i)
        return x

    def _ser(self, ver, keydata):
        return (struct.pack(">I", ver) + bytes([self.depth]) + self.parent_fp + struct.pack(">I", self.child)
                + self.c + keydata)

    def xprv(self, net="main"):
        return b58encode_check(self._ser(XVER[net][0], b"\0" + self.k.to_bytes(32, "big")))

    def xpub(self, net="main"):
        return b58encode_check(self._ser(XVER[net][1], pub(self.k)))

    def xpub_raw(self):
        """CExtPubKey::Encode (74 bytes): profundidad, huella, hijo, código de cadena, clave pública."""
        return bytes([self.depth]) + self.parent_fp + struct.pack(">I", self.child) + self.c + pub(self.k)


def pub_ckd(pk, c, idx):
    """Derivación pública no endurecida (para las direcciones de comprobación)."""
    from cryptography.hazmat.primitives.asymmetric import ec
    i = hmac.new(c, pk + idx.to_bytes(4, "big"), hashlib.sha512).digest()
    il = int.from_bytes(i[:32], "big")
    # punto = il·G + pk; con cryptography no hay suma de puntos: se hace a mano en coordenadas afines.
    P = 2 ** 256 - 2 ** 32 - 977
    a = ec.derive_private_key(il, ec.SECP256K1()).public_key().public_numbers()
    x2 = int.from_bytes(pk[1:], "big")
    y2 = pow((x2 ** 3 + 7) % P, (P + 1) // 4, P)
    if y2 % 2 != pk[0] % 2:
        y2 = P - y2
    x1, y1 = a.x, a.y
    if x1 == x2:
        raise ExportError("Derivación pública degenerada")
    lam = (y2 - y1) * pow(x2 - x1, P - 2, P) % P
    x3 = (lam * lam - x1 - x2) % P
    y3 = (lam * (x1 - x3) - y1) % P
    return bytes([2 + (y3 & 1)]) + x3.to_bytes(32, "big"), i[32:]


def p2wpkh_address(pubkey, net="main"):
    return VC.bech32_p2wpkh(h160(pubkey), HRP[net])


def p2wpkh_script(pubkey):
    return b"\x00\x14" + h160(pubkey)


# ------------------------------------------------------ swap/src/seed.rs ---
def swap_seed_from_pem(text):
    return VC.seed_from_pem(text)


def swap_btc_master(seed32):
    """Clave maestra BIP32 de la wallet BTC del asb / de la CLI swap: Xpriv::new_master(SHA256(seed || ámbito))."""
    return XPriv.master(hashlib.sha256(seed32 + b"BITCOIN_EXTENDED_PRIVATE_KEY").digest())


# --------------------------------------------------------- descriptores ---
_INPUT = "0123456789()[],'/*abcdefgh@:$%{}IJKLMNOPQRSTUVWXYZ&+-.;<=>?!^_|~ijklmnopqrstuvwxyzABCDEFGH`#\"\\ "
_CHARS = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_GEN = (0xf5dee51989, 0xa9fdca3312, 0x1bab10e32d, 0x3706b1677a, 0x644d626ffd)


def desc_checksum(desc):
    """Checksum de descriptores (BIP 380), el de getdescriptorinfo."""
    def polymod(c, v):
        top = c >> 35
        c = (c & 0x7ffffffff) << 5 ^ v
        for i in range(5):
            if (top >> i) & 1:
                c ^= _GEN[i]
        return c
    c, cls, ncls = 1, 0, 0
    for ch in desc:
        pos = _INPUT.find(ch)
        if pos < 0:
            raise ExportError("Carácter no válido en el descriptor")
        c = polymod(c, pos & 31)
        cls = cls * 3 + (pos >> 5)
        ncls += 1
        if ncls == 3:
            c = polymod(c, cls)
            cls = ncls = 0
    if ncls:
        c = polymod(c, cls)
    for _ in range(8):
        c = polymod(c, 0)
    c ^= 1
    return "".join(_CHARS[(c >> (5 * (7 - i))) & 31] for i in range(8))


def with_checksum(desc):
    return f"{desc}#{desc_checksum(desc)}"


def _path_str(path, mark):
    return "".join(f"/{i & ~HARD}{mark}" if i & HARD else f"/{i}" for i in path)


class Desc:
    """Un descriptor wpkh que va en el wallet.dat: de cuenta BIP84 (con rango) o de una sola clave."""

    def __init__(self, name, birth, *, account=None, chain=None, key=None, label=None, net="main"):
        self.name, self.birth, self.net, self.label = name, int(birth), net, label
        self.account, self.chain, self.key = account, chain, key   # XPriv + 0/1, o int

    @property
    def ranged(self):
        return self.account is not None

    def _keyexpr(self, private, mark):
        if self.ranged:
            a = self.account
            org = f"[{a.fp_master.hex()}{_path_str(a.path, mark)}]"
            return f"{org}{a.xprv(self.net) if private else a.xpub(self.net)}/{self.chain}/*"
        return wif_encode(self.key, self.net) if private else pub(self.key).hex()

    def string(self, private=False, mark="h"):
        return with_checksum(f"wpkh({self._keyexpr(private, mark)})")

    def desc_id(self):
        """DescriptorID: SHA256 del descriptor público en formato compatible (endurecido con ')."""
        return hashlib.sha256(self.string(False, "'").encode()).digest()

    def secret(self):
        return self.account.k if self.ranged else self.key

    def address(self, index=0):
        if not self.ranged:
            return p2wpkh_address(pub(self.key), self.net)
        a = self.account
        pk, c = pub_ckd(pub(a.k), a.c, self.chain)
        return p2wpkh_address(pub_ckd(pk, c, index)[0], self.net)

    def chain_xpub(self):
        """La clave pública extendida de la cadena (cuenta/0 o cuenta/1), para comprobar contra BDK."""
        return self.account.ckd(self.chain)


def asb_descriptors(seed32, name, birth, net="main"):
    """Recepción y cambio BIP84 de una wallet BDK del asb/swap: [externo, interno]."""
    coin = 0 if net == "main" else 1
    acct = swap_btc_master(seed32).derive((84 | HARD, coin | HARD, HARD))
    return [Desc(name, birth, account=acct, chain=0, net=net), Desc(name, birth, account=acct, chain=1, net=net)]


def bdk_public_matches(descs, bdk_desc, bdk_change):
    """True si el descriptor público que guarda BDK (wallet-db.sqlite, tabla bdk_wallet) es el mismo que el nuestro."""
    norm = lambda s: (s or "").split("#")[0].replace("'", "h")  # noqa: E731  (base58 no tiene «'»)
    return norm(descs[0].string(False)) == norm(bdk_desc) and norm(descs[1].string(False)) == norm(bdk_change)


# --------------------------------------------- serialización de Bitcoin Core ---
def compact(n):
    if n < 253:
        return bytes([n])
    if n <= 0xFFFF:
        return b"\xfd" + struct.pack("<H", n)
    if n <= 0xFFFFFFFF:
        return b"\xfe" + struct.pack("<I", n)
    return b"\xff" + struct.pack("<Q", n)


def ser_bytes(b):
    return compact(len(b)) + b


def ser_str(s):
    return ser_bytes(s.encode())


def sha256d(b):
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


# CPrivKey: el DER de secp256k1 que escribe ec_seckey_export_der (clave comprimida, 214 bytes).
_DER_BEGIN = bytes.fromhex("3081d30201010420")
_DER_MIDDLE = bytes.fromhex(
    "a08185308182020101302c06072a8648ce3d0101022100fffffffffffffffffffffffffffffffffffffffffffffffffffffffefffffc2f"
    "300604010004010704210279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798022100ffffffffffffffff"
    "fffffffffffffffebaaedce6af48a03bbfd25e8cd0364141020101a124032200")


def privkey_der(k):
    return _DER_BEGIN + k.to_bytes(32, "big") + _DER_MIDDLE + pub(k)


def _aes_cbc(key, iv, data, encrypt=True):
    c = Cipher(algorithms.AES(key), modes.CBC(iv))
    if encrypt:
        p = _pad.PKCS7(128).padder()
        e = c.encryptor()
        return e.update(p.update(data) + p.finalize()) + e.finalize()
    d = c.decryptor()
    u = _pad.PKCS7(128).unpadder()
    return u.update(d.update(data) + d.finalize()) + u.finalize()


def bytes_to_key_sha512(passphrase, salt, rounds):
    """CCrypter::BytesToKeySHA512AES: SHA-512(contraseña || sal) y luego rounds-1 veces SHA-512 del resultado."""
    buf = hashlib.sha512(passphrase + salt).digest()
    sha = hashlib.sha512
    for _ in range(rounds - 1):
        buf = sha(buf).digest()
    return buf[:32], buf[32:48]


def records(descs, passphrase=None, net="main", iterations=DERIVE_ITERATIONS):
    """{clave: valor} del wallet.dat, ya serializados como los guarda Bitcoin Core."""
    if not descs:
        raise ExportError("No hay claves Bitcoin que exportar")
    recs = {}
    put = recs.__setitem__
    put(ser_str("version"), struct.pack("<i", CLIENT_VERSION))
    put(ser_str("flags"), struct.pack("<Q", WALLET_FLAG_DESCRIPTORS | WALLET_FLAG_BLANK_WALLET | WALLET_FLAG_LAST_HARDENED_XPUB_CACHED))
    # Sin bloque conocido (localizador vacío): al cargarla, Bitcoin Core revisa la cadena desde la fecha de nacimiento
    # más antigua de los descriptores.
    put(ser_str("bestblock"), struct.pack("<i", LOCATOR_VERSION) + compact(0))
    put(ser_str("bestblock_nomerkle"), struct.pack("<i", LOCATOR_VERSION) + compact(0))
    master = None
    if passphrase:
        master = os.urandom(32)
        salt = os.urandom(8)
        key, iv = bytes_to_key_sha512(passphrase.encode(), salt, iterations)
        mk = (ser_bytes(_aes_cbc(key, iv, master)) + ser_bytes(salt) + struct.pack("<II", 0, iterations) + ser_bytes(b""))
        put(ser_str("mkey") + struct.pack("<I", 1), mk)
    seen = set()
    for d in descs:
        did = d.desc_id()
        if did in seen:
            continue
        seen.add(did)
        s = d.string(False, "h")
        rng = (0, KEYPOOL) if d.ranged else (0, 1)
        put(ser_str("walletdescriptor") + did,
            ser_str(s) + struct.pack("<Qiii", d.birth, 0, rng[0], rng[1]))
        k = d.secret()
        pk = pub(k)
        kkey = did + ser_bytes(pk)
        if master is None:
            der = privkey_der(k)
            put(ser_str("walletdescriptorkey") + kkey, ser_bytes(der) + sha256d(pk + der))
        else:
            ct = _aes_cbc(master, sha256d(pk)[:16], k.to_bytes(32, "big"))
            put(ser_str("walletdescriptorckey") + kkey, ser_bytes(ct))
        if d.ranged:
            # caché de la clave extendida de la cadena (cuenta/0 o cuenta/1) de la expresión 0, como la deja Bitcoin
            # Core: con ella deriva direcciones sin la clave privada (cartera cifrada y bloqueada).
            put(ser_str("walletdescriptorcache") + did + struct.pack("<I", 0), ser_bytes(d.chain_xpub().xpub_raw()))
        elif d.label is not None:
            addr = d.address()
            put(ser_str("name") + ser_str(addr), ser_str(d.label))
            put(ser_str("purpose") + ser_str(addr), ser_str("receive"))
    # La cartera principal (la primera con rango) es la que da direcciones nuevas en Bitcoin Core.
    main = [d for d in descs if d.ranged]
    if main:
        ext = next((d for d in main if d.chain == 0), None)
        inn = next((d for d in main if d.chain == 1 and ext and d.account.k == ext.account.k), None)
        if ext:
            put(ser_str("activeexternalspk") + bytes([OUTPUT_BECH32]), ext.desc_id())
        if inn:
            put(ser_str("activeinternalspk") + bytes([OUTPUT_BECH32]), inn.desc_id())
    return recs


def write_wallet_dat(path, descs, passphrase=None, net="main", iterations=DERIVE_ITERATIONS):
    """Escribe un wallet.dat nuevo (SQLite, 0600) con los descriptores. path no debe existir."""
    recs = records(descs, passphrase, net, iterations)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    con = sqlite3.connect(path, isolation_level=None)
    try:
        app_id = int.from_bytes(MAGIC[net if net in MAGIC else "main"], "big")
        if app_id >= 2 ** 31:
            app_id -= 2 ** 32
        con.execute(f"PRAGMA application_id = {app_id}")
        con.execute("PRAGMA user_version = 0")
        con.execute("PRAGMA journal_mode = DELETE")
        con.execute("CREATE TABLE main(key BLOB PRIMARY KEY NOT NULL, value BLOB NOT NULL)")
        con.execute("BEGIN")
        con.executemany("INSERT INTO main VALUES (?, ?)", sorted(recs.items()))
        con.execute("COMMIT")
    finally:
        con.close()
    for extra in (path + "-journal",):
        try:
            os.unlink(extra)
        except OSError:
            pass
    return recs


def read_wallet_dat(path):
    """{clave: valor} de un wallet.dat (para las pruebas y para comprobar lo escrito)."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return dict(con.execute("SELECT key, value FROM main"))
    finally:
        con.close()


def check_written(path, descs, passphrase=None):
    """Relee el wallet.dat y comprueba que cada clave privada está y corresponde (descifrándola si va cifrado)."""
    recs = read_wallet_dat(path)
    master = None
    if passphrase:
        mk = next(v for k, v in recs.items() if k.startswith(ser_str("mkey")))
        n = mk[0]
        ct, rest = mk[1:1 + n], mk[1 + n:]
        salt, rest = rest[1:1 + rest[0]], rest[1 + rest[0]:]
        _meth, rounds = struct.unpack("<II", rest[:8])
        key, iv = bytes_to_key_sha512(passphrase.encode(), salt, rounds)
        master = _aes_cbc(key, iv, ct, encrypt=False)
    for d in descs:
        pk = pub(d.secret())
        k = d.desc_id() + ser_bytes(pk)
        if master is None:
            v = recs.get(ser_str("walletdescriptorkey") + k)
            if not v or v[1:1 + v[0]] != privkey_der(d.secret()):
                raise ExportError(f"Falta o no coincide una clave de «{d.name}» en el wallet.dat")
        else:
            v = recs.get(ser_str("walletdescriptorckey") + k)
            if not v or int.from_bytes(_aes_cbc(master, sha256d(pk)[:16], v[1:1 + v[0]], encrypt=False), "big") != d.secret():
                raise ExportError(f"Falta o no coincide una clave cifrada de «{d.name}» en el wallet.dat")
    return True
