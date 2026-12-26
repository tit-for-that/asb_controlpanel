"""Backup completo del ASB y del panel en un .tar.bz2, y su restauración.

Lo crea el panel (Configuración → Panel → Backups) y lo restaura scripts/restaurar-backup.sh (más adelante
también la propia página). Contiene todo lo necesario para dejarlo tal como estaba:

  asb-backup/manifest.json        qué hay, de dónde salió y la suma sha256 de cada archivo
  asb-backup/asb/home/            archivos pequeños de la carpeta del ASB (config.toml, rpc-auth…)
  asb-backup/asb/data/            seed.pem, base de datos de swaps, wallet BTC, wallet Monero y claves del .onion
  asb-backup/asb/rpc-auth         el verificador de la contraseña interna del RPC (asb-controller), si está fuera de la carpeta del ASB
  asb-backup/panel/               contraseñas, ajustes, libreta, avisos, nodo, minados, certificados, historial…
  asb-backup/wallets/             la colección de carteras minadas (con sus claves)
  asb-backup/simplex/             el bot de SimpleX (así no hay que volver a vincular el móvil)
  asb-backup/servicios/           cómo estaban definidos los servicios (solo para consultar)
  asb-backup/README.md            qué hay y cómo usarlo
  asb-backup/importar-btc-macos.sh  importa en Bitcoin-Qt las direcciones BTC minadas del backup

No van: los logs (cientos de MB; ninguna carpeta «logs» ni archivo *.log, tampoco los de atomic_btc en compra-xmr),
la caché de Tor (se rehace sola), los binarios ni el código del panel. Al restaurar un backup antiguo que sí los
traiga, los logs se comprueban pero no se escriben.
Las bases de datos SQLite se copian con la API de copia de SQLite: la copia es coherente aunque el ASB esté en marcha.

El que se descarga va SIN CIFRAR: quien tenga el archivo tiene las claves de las wallets. Las copias en el NAS
(nas.py) van siempre cifradas con la contraseña de copias (create(..., password=…), archivo .tar.bz2.enc):

  cabecera (52 bytes)  «AMBKENC1», versión, scrypt (log2 N, r, p), sal (16), prefijo del nonce (7),
                       log2 del tamaño de bloque y comprobante de la contraseña (16)
  bloques              AES-256-GCM de 1 MiB (el último, marcado), cada uno con su etiqueta; la cabecera va como
                       datos asociados, así que no se puede tocar nada sin que se note (tampoco cortar el final).

scrypt saca 64 bytes de la contraseña: 32 son la clave y de los otros 32 sale el comprobante, que solo sirve para
decir «contraseña incorrecta» en vez de «archivo dañado» (probar contraseñas cuesta lo mismo: un scrypt cada vez).
decrypt_file() descifra a un .tar.bz2 normal; stage() lo hace solo si se le da la contraseña.
"""
import errno
import hashlib
import hmac
import io
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import struct
import sys
import tarfile
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

try:
    from i18n import tr   # textos para la web en el idioma del panel (panel/i18n)
except ImportError:  # scripts/restaurar-backup.sh lo ejecuta suelto con python -I (sin panel/ en sys.path)
    def tr(key, default="", **params):
        return default.format(**params)

VERSION = 1
ROOT = "asb-backup"
# nas.json y nas-secret.json: la copia en el NAS (con sus contraseñas): al restaurar sigue funcionando sola. El
# backup descargado ya lleva cosas más delicadas (seeds y claves) y el del NAS va cifrado con la propia contraseña.
PANEL_FILES = ("rpc-password", "panel-password", "ajustes.json", "retiradas.json", "avisos.json", "avisos-state.json",
               "gpu-remote.json", "node-backup.json", "node-history.jsonl", "price-history.jsonl", "exploradores.json", "cripto-nodo.json",
               "datos.sqlite", "rotacion.json", "avisos-textos.json", "avisos-panel.json", "nas.json", "nas-secret.json")
PANEL_DIRS = ("vanity", "tls", "backups", "xmr-sync/w", "compra-xmr")   # compra-xmr: monedero y swaps de «Comprar XMR»
DATA_SKIP = ("logs", "tor/cache")
IMPORT_SCRIPT = "importar-btc-macos.sh"
MAX_RESTORE_MEMBERS = 50_000
MAX_RESTORE_BYTES = 16 * 1024**3
MAX_MANIFEST_BYTES = 16 * 1024**2
MAX_TAR_HEADER_BYTES = 64 * 1024
HOME_MAX = 1024 * 1024   # de la carpeta del ASB solo los archivos sueltos pequeños (no binarios ni .tar)
# Logs de atomic_xmr y atomic_btc (tracing*.log, swap-all*.log, registros de órdenes…) y sus rotaciones.
LOG_DIR = "logs"
LOG_RE = re.compile(r"\.log(\.\d+)?(\.(gz|bz2|xz))?$")


# ------------------------------------------------------------------ cifrado ---
ENC_MAGIC = b"AMBKENC1"
ENC_SUFFIX = ".enc"
ENC_HEADER = struct.Struct(">8sBBBB16s7sB16s")   # 52 bytes
ENC_SCRYPT = (17, 8, 1)       # N = 2^17, r = 8, p = 1: 128 MiB de memoria y ~0,5 s por intento
ENC_CHUNK_LOG2 = 20           # bloques de 1 MiB
ENC_TAG = 16


def _kdf(password, salt, log_n, r, p):
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    if not (14 <= log_n <= 20 and 1 <= r <= 16 and 1 <= p <= 4):
        raise BackupError(tr("panelcfg.srv.bk_cifrado_raro", "El archivo cifrado tiene unos parámetros no admitidos"))
    out = Scrypt(salt=salt, length=64, n=1 << log_n, r=r, p=p).derive(password.encode("utf-8"))
    return out[:32], hashlib.sha256(b"atomicmarket-backup-check" + out[32:]).digest()[:16]


def is_encrypted(path):
    try:
        with open(path, "rb") as f:
            return f.read(len(ENC_MAGIC)) == ENC_MAGIC
    except OSError:
        return False


def _nonce(prefix, n, final):
    if n >= 1 << 32:
        raise BackupError(tr("panelcfg.srv.bk_cifrado_grande", "El archivo es demasiado grande para cifrarlo"))
    return prefix + struct.pack(">IB", n, 1 if final else 0)


class Encryptor:
    """Archivo de solo escritura que cifra lo que recibe (ver la cabecera del módulo) y lo escribe en raw.
    Hay que llamar a finish() al terminar (escribe el último bloque); raw no se cierra."""

    def __init__(self, raw, password, scrypt=ENC_SCRYPT):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if not password:
            raise BackupError(tr("panelcfg.srv.bk_sin_contrasena", "Falta la contraseña de las copias"))
        salt, self.prefix = os.urandom(16), os.urandom(7)
        key, check = _kdf(password, salt, *scrypt)
        self.header = ENC_HEADER.pack(ENC_MAGIC, 1, *scrypt, salt, self.prefix, ENC_CHUNK_LOG2, check)
        self.aes, self.raw, self.size = AESGCM(key), raw, 1 << ENC_CHUNK_LOG2
        self.buf, self.n, self.done, self.written = bytearray(), 0, False, 0
        self._out(self.header)

    def _out(self, b):
        self.raw.write(b)
        self.written += len(b)

    def _block(self, data, final):
        self._out(self.aes.encrypt(_nonce(self.prefix, self.n, final), bytes(data), self.header))
        self.n += 1

    def write(self, b):
        if self.done:
            raise ValueError("Encryptor cerrado")
        self.buf += b
        # Siempre se queda algo en el búfer: el último bloque (aunque sea justo de 1 MiB) lo escribe finish().
        while len(self.buf) > self.size:
            self._block(self.buf[:self.size], False)
            del self.buf[:self.size]
        return len(b)

    def flush(self):
        self.raw.flush()

    def finish(self):
        if not self.done:
            self._block(self.buf, True)
            self.buf, self.done = bytearray(), True
            self.raw.flush()


def decrypt_stream(src, dst, password):
    """Descifra de src (archivo binario) a dst. BackupError si la contraseña no es o el archivo está tocado o cortado."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    header = src.read(ENC_HEADER.size)
    if len(header) != ENC_HEADER.size or header[:8] != ENC_MAGIC:
        raise BackupError(tr("panelcfg.srv.bk_no_cifrado", "No es un backup cifrado del panel"))
    _m, ver, log_n, r, p, salt, prefix, chunk_log2, check = ENC_HEADER.unpack(header)
    if ver != 1 or not 12 <= chunk_log2 <= 24:
        raise BackupError(tr("panelcfg.srv.bk_cifrado_raro", "El archivo cifrado tiene unos parámetros no admitidos"))
    key, mine = _kdf(password or "", salt, log_n, r, p)
    if not hmac.compare_digest(mine, check):
        raise BackupError(tr("panelcfg.srv.bk_contrasena_mal", "La contraseña de las copias no es correcta"))
    aes, size, n = AESGCM(key), (1 << chunk_log2) + ENC_TAG, 0
    cur = src.read(size)
    while True:
        nxt = src.read(size) if len(cur) == size else b""
        final = not nxt
        if len(cur) < ENC_TAG:
            raise BackupError(tr("panelcfg.srv.bk_cifrado_danado", "El archivo cifrado está dañado o incompleto"))
        try:
            dst.write(aes.decrypt(_nonce(prefix, n, final), cur, header))
        except InvalidTag:
            raise BackupError(tr("panelcfg.srv.bk_cifrado_danado", "El archivo cifrado está dañado o incompleto")) from None
        if final:
            return
        cur, n = nxt, n + 1


def decrypt_file(src, dst, password):
    """Descifra el archivo src en dst (permisos 600). Si falla, no deja dst."""
    dst = Path(dst)
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with open(src, "rb") as fi, os.fdopen(fd, "wb") as fo:
            decrypt_stream(fi, fo, password)
    except BaseException:
        dst.unlink(missing_ok=True)
        raise


def is_log(rel):
    """¿Es un log (no hace falta para restaurar)? rel: ruta relativa con «/»: algo dentro de una carpeta «logs»
    o un archivo *.log (con su rotación .1, .gz…)."""
    parts = rel.split("/")
    return LOG_DIR in parts[:-1] or bool(LOG_RE.search(parts[-1]))


class BackupError(Exception):
    pass


class RollbackError(BackupError):
    """La reversión falló y los servicios deben seguir detenidos."""


def _is_sqlite(p):
    try:
        with open(p, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _walk(base, skip=()):
    base = Path(base)
    if base.is_file():
        yield base, ""
        return
    for dirpath, dirnames, filenames in os.walk(base):
        rel = Path(dirpath).relative_to(base).as_posix()
        dirnames[:] = sorted(d for d in dirnames if not any((f"{rel}/{d}" if rel != "." else d).startswith(s) for s in skip)
                             and d not in ("__pycache__", ".tmp", LOG_DIR))
        for fn in sorted(filenames):
            if LOG_RE.search(fn):
                continue
            p = Path(dirpath) / fn
            if p.is_symlink() or not p.is_file():
                continue
            yield p, (Path(rel) / fn).as_posix() if rel != "." else fn


class _Writer:
    def __init__(self, tar, tmp):
        self.tar, self.tmp, self.files, self.total = tar, Path(tmp), {}, 0

    def add(self, src, arc):
        src = Path(src)
        if src.name.endswith(("-wal", "-shm", "-journal")) and _is_sqlite(Path(str(src).rsplit("-", 1)[0])):
            return  # la copia de SQLite ya incluye lo que había en el WAL
        real = src
        if _is_sqlite(src):
            snap = self.tmp / ("db-" + hashlib.sha1(arc.encode()).hexdigest())
            try:
                with sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30) as a, sqlite3.connect(snap) as b:
                    a.backup(b)
                real = snap
            except sqlite3.Error:
                real = src  # cifrada o bloqueada: copia tal cual
        st = src.stat()
        info = tarfile.TarInfo(f"{ROOT}/{arc}")
        info.size, info.mtime, info.mode = real.stat().st_size, int(st.st_mtime), st.st_mode & 0o777
        with open(real, "rb") as f:
            self.tar.addfile(info, f)
        self.files[arc] = {"sha256": _sha(real), "size": info.size}
        self.total += info.size
        if real != src:
            real.unlink(missing_ok=True)

    def add_bytes(self, arc, data, mode=0o600):
        info = tarfile.TarInfo(f"{ROOT}/{arc}")
        info.size, info.mtime, info.mode = len(data), int(time.time()), mode
        self.tar.addfile(info, io.BytesIO(data))
        self.files[arc] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}


def sources(asb_home, data_dir, auth_file, panel_dir, wallets_dir, simplex_dir, config_file=None):
    """Lista (origen, ruta en el archivo, saltar) de todo lo que entra en el backup."""
    asb_home, data_dir, panel_dir = Path(asb_home), Path(data_dir), Path(panel_dir)
    out = []
    if asb_home.is_dir():
        for p in sorted(asb_home.iterdir()):
            if p.is_file() and not p.is_symlink() and p.stat().st_size <= HOME_MAX and not p.name.endswith((".tar", ".gz", ".zip")):
                out.append((p, f"asb/home/{p.name}", ()))
    if config_file and Path(config_file).is_file() and Path(config_file).resolve().parent != asb_home.resolve():
        out.append((Path(config_file), "asb/config.toml", ()))  # config.toml fuera de la carpeta del ASB
    if auth_file and Path(auth_file).is_file() and Path(auth_file).parent.resolve() != asb_home.resolve():
        out.append((Path(auth_file), "asb/rpc-auth", ()))
    if data_dir.is_dir():
        out.append((data_dir, "asb/data", DATA_SKIP))
    for f in PANEL_FILES:
        if (panel_dir / f).is_file():
            out.append((panel_dir / f, f"panel/{f}", ()))
    for d in PANEL_DIRS:
        if (panel_dir / d).is_dir():
            out.append((panel_dir / d, f"panel/{d}", ()))
    if wallets_dir and Path(wallets_dir).is_dir():
        out.append((Path(wallets_dir), "wallets", (".papelera",)))
    if simplex_dir and (Path(simplex_dir) / "data").is_dir():
        out.append((Path(simplex_dir) / "data", "simplex/data", ()))
    return out


def estimate(**kw):
    """Tamaño (sin comprimir) por apartado, para enseñarlo en la página."""
    parts = {}
    for src, arc, skip in sources(**kw):
        key = arc.split("/")[0]
        parts[key] = parts.get(key, 0) + sum(p.stat().st_size for p, _ in _walk(src, skip))
    return parts


def create(out_path, meta, services=None, password=None, **kw):
    """Escribe el .tar.bz2 en out_path (permisos 600). meta: datos para el manifiesto (versión, red, peer id…).
    Con password, cifrado (.tar.bz2.enc, ver la cabecera del módulo): el .tar.bz2 sin cifrar no llega a escribirse
    (solo las copias momentáneas de las bases de datos SQLite en la carpeta temporal, como siempre)."""
    out_path = Path(out_path)
    with tempfile.TemporaryDirectory(dir=out_path.parent) as tmp:
        fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as raw:
            enc = Encryptor(raw, password) if password else None
            man = _create_tar(enc or raw, tmp, dict(meta, cifrado=True) if enc else meta, services, kw)
            if enc:
                enc.finish()
    return man


def _create_tar(raw, tmp, meta, services, kw):
    with tarfile.open(fileobj=raw, mode="w:bz2", compresslevel=6) as tar:
        w = _Writer(tar, tmp)
        for src, arc, skip in sources(**kw):
            for p, rel in _walk(src, skip):
                w.add(p, f"{arc}/{rel}" if rel else arc)
        for name, text in (services or {}).items():
            w.add_bytes(f"servicios/{name}.txt", text.encode(), 0o644)
        imp = next((c for c in (Path(__file__).resolve().parent.parent / "scripts" / IMPORT_SCRIPT,
                                Path(__file__).resolve().parent / IMPORT_SCRIPT) if c.is_file()), None)
        if imp:
            w.add_bytes(IMPORT_SCRIPT, imp.read_bytes(), 0o755)
        w.add_bytes("README.md", _readme(meta, kw, bool(imp)).encode(), 0o644)
        man = {"version": VERSION, "created": int(time.time()), "host": socket.gethostname(), "platform": platform.system(),
               "paths": {k: str(v) if v else None for k, v in kw.items()}, **meta,
               "files": dict(w.files), "total_bytes": w.total}
        w.add_bytes("manifest.json", json.dumps(man, indent=1, ensure_ascii=False).encode())
    return man


def _wallet_list(wallets_dir, kind):
    out = []
    base = Path(wallets_dir or "") / kind
    for d in sorted(base.glob("*")) if base.is_dir() else []:
        try:
            i = json.loads((d / "info.json").read_text())
        except (OSError, ValueError):
            continue
        out.append((i.get("label") or d.name, i.get("address") or "?", d.name))
    return out


def _readme(meta, kw, has_import):
    when = time.strftime("%Y-%m-%d %H:%M")
    btc = _wallet_list(kw.get("wallets_dir"), "btc")
    xmr = _wallet_list(kw.get("wallets_dir"), "xmr")
    warn = ("> ⚠️ **Esta copia venía cifrada** (copia en el NAS) y ya está descifrada: lleva la semilla del atomic_xmr y las "
            "claves de todas las carteras. Borra lo descifrado cuando acabes; para guardarla, guarda el archivo .enc."
            if meta.get("cifrado") else
            "> ⚠️ **Este backup no está cifrado.** Lleva la semilla del atomic_xmr y las claves de todas las carteras: "
            "quien lo tenga puede vaciarlas. Guárdalo en un sitio seguro (un USB cifrado, por ejemplo) y no lo subas a la nube.")
    lines = [f"# Backup del atomic_xmr · {socket.gethostname()} · {when}", "", warn, "",
             "## Qué hay", "",
             "| Carpeta | Contenido |", "|---|---|",
             "| `asb/home/` | `config.toml`, `rpc-auth` y los archivos pequeños de la carpeta del atomic_xmr |",
             "| `asb/data/` | `seed.pem` (de ahí salen las claves del atomic_xmr), base de datos de swaps (`sqlite`), wallet BTC (`wallet/`), wallet Monero (`monero/wallets/`) y claves del .onion (`tor/state/`) |",
             "| `panel/` | contraseñas, ajustes, libreta de retiradas, avisos, nodo, minados, certificados HTTPS e historial |",
             "| `wallets/` | las carteras minadas: `btc/<id>/key.json` (clave WIF) y `xmr/<id>/` (archivos de wallet y `keys.json`) |",
             "| `simplex/` | el bot de avisos de SimpleX |",
             "| `servicios/` | cómo estaban definidos los servicios (solo para consultar) |",
             "| `manifest.json` | de dónde salió cada cosa y la suma sha256 de cada archivo |", "",
             f"Red: Bitcoin {meta.get('btc_network') or '?'}, Monero {meta.get('xmr_network') or '?'}"
             + (f" · Peer ID `{meta['peer_id']}`" if meta.get("peer_id") else ""), ""]
    if has_import:
        lines += ["## Importar las direcciones BTC minadas en Bitcoin-Qt", "",
                  "Desde la carpeta descomprimida:", "", "```bash", "cd asb-backup", f"./{IMPORT_SCRIPT}", "```", "",
                  "- Encuentra solo todas las direcciones de `wallets/btc/` y las importa en la cartera **vanity** de Bitcoin Core "
                  f"(otro nombre: `./{IMPORT_SCRIPT} . minombre`). Si no existe, la crea y te ofrece cifrarla.",
                  "- Cada dirección lleva su nombre y se revisa la cadena desde el día en que se minó, así aparecen los fondos que ya tuviera.",
                  "- Si Bitcoin-Qt no tiene el servidor activado, te da el comando exacto para pegarlo en **Ventana → Consola**. "
                  "Para que lo haga solo: añade `server=1` a `~/Library/Application Support/Bitcoin/bitcoin.conf` y reinicia Bitcoin-Qt.",
                  "- Las claves no aparecen en la lista de procesos. Si las muestra en pantalla (modo consola), cierra la terminal al terminar.", ""]
        if btc:
            lines += ["Direcciones BTC minadas en este backup:", ""] + [f"- **{l}** · `{a}`" for l, a, _ in btc] + [""]
    lines += ["## La wallet BTC interna del atomic_xmr", "",
              "No es una dirección suelta: sale de `asb/data/seed.pem`. Se recupera restaurando el backup en un atomic_xmr, "
              "o exportándola con `asb export-bitcoin-wallet` (con el atomic_xmr parado) para importarla en otro monedero.", "",
              "## Carteras Monero", "",
              "- La wallet del atomic_xmr: `asb/data/monero/wallets/asb-wallet.keys` (contraseña vacía).",
              "- Las minadas: `wallets/xmr/<id>/asb-wallet.keys` (contraseña vacía); en `keys.json` están la clave de gasto, "
              "la de vista y la altura de inicio, por si prefieres restaurarlas en Monero GUI o Feather con **Restaurar desde claves**.", ""]
    if xmr:
        lines += ["Carteras Monero en este backup:", ""] + [f"- **{l}** · `{a[:12]}…{a[-8:]}` (`wallets/xmr/{i}/`)" for l, a, i in xmr] + [""]
    lines += ["## Restaurarlo todo en un atomic_xmr", "",
              "En un equipo con el panel y el atomic_xmr instalados (`install.sh` del repositorio asb_controlpanel):", "",
              "```bash", "scripts/restaurar-backup.sh atomicmarket-backup-….tar.bz2", "```", "",
              "Comprueba el archivo, para los servicios, guarda lo que hubiera en `~/restaurar-anterior-FECHA/` y lo pone todo "
              "en su sitio. Si restauras en otro equipo, para el atomic_xmr del original: dos atomic_xmr con las mismas claves se pisan.", ""]
    return "\n".join(lines)


# ------------------------------------------------------------------ restaurar ---
class _RestoreTarInfo(tarfile.TarInfo):
    __slots__ = ()

    def _proc_member(self, tar):
        # tarfile consumes extension records internally before yielding a member.
        if self.type == tarfile.GNUTYPE_SPARSE:
            raise BackupError(tr("panelcfg.srv.bk_disperso", "El backup contiene un archivo disperso"))
        if self.type in (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.SOLARIS_XHDTYPE,
                         tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK):
            if not 0 <= self.size <= MAX_TAR_HEADER_BYTES:
                raise BackupError(tr("panelcfg.srv.bk_cabecera", "Una cabecera del backup supera el límite"))
        return super()._proc_member(tar)


def _restore_members(tar):
    members = {}
    total = 0
    manifest_name = f"{ROOT}/manifest.json"
    manifest = None
    for member in tar:
        name = member.name
        path = Path(name)
        if len(name) > 4096 or path.parts[:1] != (ROOT,) or ".." in path.parts or path.as_posix() != name:
            raise BackupError(tr("panelcfg.srv.bk_ruta", "El archivo tiene una ruta no permitida: {nombre}", nombre=name))
        if (not (member.isfile() or member.isdir()) or member.issparse()
                or member.size < 0 or (member.isdir() and member.size != 0)):
            raise BackupError(tr("panelcfg.srv.bk_elemento", "El archivo tiene un elemento no permitido: {nombre}", nombre=name))
        if name in members:
            raise BackupError(tr("panelcfg.srv.bk_duplicada", "El archivo tiene una entrada duplicada: {nombre}", nombre=name))
        if len(members) >= MAX_RESTORE_MEMBERS:
            raise BackupError(tr("panelcfg.srv.bk_demasiadas", "El backup contiene demasiadas entradas"))
        total += member.size
        if total > MAX_RESTORE_BYTES:
            raise BackupError(tr("panelcfg.srv.bk_tamano", "El tamaño descomprimido del backup supera el límite"))
        if name == manifest_name:
            if not member.isfile() or member.size > MAX_MANIFEST_BYTES:
                raise BackupError(tr("panelcfg.srv.bk_manifiesto_grande", "El manifiesto del backup no es válido o es demasiado grande"))
            with tar.extractfile(member) as f:
                manifest = json.load(f)
        member.pax_headers = {}  # Los atributos necesarios ya están en el miembro.
        members[name] = member

    if not isinstance(manifest, dict) or manifest.get("version") != VERSION:
        raise BackupError(tr("panelcfg.srv.bk_manifiesto_falta", "Falta el manifiesto o la versión del backup es desconocida"))
    declared = manifest.get("files")
    files = {name[len(ROOT) + 1:]: member for name, member in members.items()
             if member.isfile() and name != manifest_name}
    if not isinstance(declared, dict) or declared.keys() != files.keys():
        raise BackupError(tr("panelcfg.srv.bk_no_coinciden", "Los archivos del backup no coinciden con el manifiesto"))
    for arc, member in files.items():
        info = declared[arc]
        if (not isinstance(info, dict) or type(info.get("size")) is not int
                or info["size"] != member.size or not isinstance(info.get("sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", info["sha256"])):
            raise BackupError(tr("panelcfg.srv.bk_metadatos", "Metadatos no válidos en el manifiesto: {archivo}", archivo=arc))
    for name in members:
        for parent in Path(name).parents:
            if parent.as_posix() in members and not members[parent.as_posix()].isdir():
                raise BackupError(tr("panelcfg.srv.bk_carpeta", "Un archivo del backup ocupa el lugar de una carpeta: {ruta}", ruta=parent))
    return manifest, members


def read_manifest(archive):
    with tarfile.open(archive, "r:bz2", tarinfo=_RestoreTarInfo) as tar:
        manifest, _ = _restore_members(tar)
    return manifest


def extract(archive, dest):
    """Valida las entradas antes de escribir en disco y comprueba su contenido al extraer."""
    dest = Path(dest)
    with tarfile.open(archive, "r:bz2", tarinfo=_RestoreTarInfo) as tar:
        manifest, members = _restore_members(tar)
        # Los backups de antes de v1.0.56 pueden traer logs (cientos de MB): se dejan fuera.
        logs = {n for n, m in members.items() if n != f"{ROOT}/manifest.json" and is_log(n[len(ROOT) + 1:])}
        restore_bytes = sum(member.size for n, member in members.items() if n not in logs)
        if restore_bytes >= shutil.disk_usage(dest).free:
            raise BackupError(tr("panelcfg.srv.bk_espacio", "No hay espacio suficiente para extraer el backup"))
        for name, member in members.items():
            if name in logs:
                continue
            path = dest / name
            if member.isdir():
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
                continue
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            arc = name[len(ROOT) + 1:]
            digest = hashlib.sha256()
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600 | (member.mode & 0o100))
            with os.fdopen(fd, "wb") as target, tar.extractfile(member) as source:
                for chunk in iter(lambda: source.read(1 << 20), b""):
                    target.write(chunk)
                    digest.update(chunk)
            if arc != "manifest.json" and digest.hexdigest() != manifest["files"][arc]["sha256"]:
                raise BackupError(tr("panelcfg.srv.bk_danado", "El archivo está dañado o incompleto: {archivo}", archivo=arc))
            os.utime(path, (member.mtime, member.mtime))
    root = dest / ROOT
    for directory, _, _ in os.walk(root):
        os.chmod(directory, 0o700)
    return manifest, root


def _retarget_data_dir(config, new_data):
    """Cambia data.dir en config.toml (sección [data]) si el destino es otra carpeta."""
    txt = config.read_text()
    out, sect, done = [], None, False
    for line in txt.splitlines(keepends=True):
        m = re.match(r"\s*\[([^\]]+)\]", line)
        if m:
            sect = m.group(1).strip()
        if sect == "data" and re.match(r"\s*dir\s*=", line) and not done:
            line = f'dir = "{new_data}/"\n'
            done = True
        out.append(line)
    config.write_text("".join(out))


def stage(archive, near, password=None):
    """Extrae y comprueba el backup en una carpeta temporal junto a «near» (mismo disco: luego todo son
    renombrados rápidos). Devuelve (carpeta temporal, manifiesto, raíz). Quien llama borra la carpeta.
    Un backup cifrado (copia del NAS) se descifra antes dentro de esa carpeta con password (si falta, BackupError)."""
    work = Path(tempfile.mkdtemp(prefix=".restaurar-", dir=near))
    os.chmod(work, 0o700)
    try:
        if is_encrypted(archive):
            if not password:
                raise BackupError(tr("panelcfg.srv.bk_sin_contrasena", "Falta la contraseña de las copias"))
            plain = work / "descifrado.tar.bz2"
            decrypt_file(archive, plain, password)
            try:
                man, root = extract(plain, work)
            finally:
                plain.unlink(missing_ok=True)
            return work, man, root
        man, root = extract(archive, work)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return work, man, root


def restore(archive, asb_home, auth_file, panel_dir, wallets_dir, simplex_dir, previous_dir, log=print, config_file=None):
    """Restaura con los servicios PARADOS. Lo que hubiera se mueve a previous_dir (no se borra nada).
    Devuelve el manifiesto."""
    work, man, root = stage(archive, Path(asb_home).parent)
    try:
        log(f"Backup de {man.get('host')} del {time.strftime('%Y-%m-%d %H:%M', time.localtime(man['created']))}, "
            f"{len(man['files'])} archivos, comprobados")
        return apply(man, root, asb_home, auth_file, panel_dir, wallets_dir, simplex_dir, previous_dir, log, config_file)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _previous_path(previous_dir, dst):
    """Dónde se guarda la versión anterior de dst al restaurar."""
    dst = Path(dst)
    return (Path(previous_dir) / dst.relative_to(Path.home()) if dst.is_relative_to(Path.home())
            else Path(previous_dir) / "fuera-de-home" / dst.relative_to(dst.anchor))


def apply(man, root, asb_home, auth_file, panel_dir, wallets_dir, simplex_dir, previous_dir, log=print, config_file=None):
    """Pone en su sitio un backup ya extraído y comprobado (stage). Con los servicios parados: solo mueve carpetas."""
    asb_home, panel_dir, previous_dir, root = Path(asb_home), Path(panel_dir), Path(previous_dir), Path(root)
    previous_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with ExitStack() as cleanup, ExitStack() as rollback:
        errors = []

        def undo(action, *args):
            try:
                action(*args)
            except OSError as exc:
                errors.append(str(exc))

        def put(src, dst, *, copy=False):
            src, dst = Path(src), Path(dst)
            if not src.exists() or src == dst:
                return
            dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            work = Path(tempfile.mkdtemp(prefix=".asb-restore-", dir=dst.parent))
            # Conservar el temporal si contiene la única copia tras un fallo de reversión.
            cleanup.callback(lambda: shutil.rmtree(work, ignore_errors=True) if not errors else None)
            incoming = work / "incoming"
            if copy:
                shutil.copy2(src, incoming)
            else:
                shutil.move(str(src), str(incoming))
            if dst.exists() or dst.is_symlink():
                keep = _previous_path(previous_dir, dst)
                keep.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if keep.exists() or keep.is_symlink():
                    raise BackupError(tr("panelcfg.srv.bk_copia_existe", "Ya existe la copia anterior: {ruta}", ruta=keep))
                try:
                    os.replace(dst, keep)
                except OSError as exc:
                    if exc.errno != errno.EXDEV:
                        raise
                    local = work / "previous"
                    os.replace(dst, local)
                    rollback.callback(undo, os.replace, local, dst)
                    if local.is_dir() and not local.is_symlink():
                        shutil.copytree(local, keep, symlinks=True)
                    else:
                        shutil.copy2(local, keep, follow_symlinks=False)
                else:
                    rollback.callback(undo, os.replace, keep, dst)
            os.replace(incoming, dst)
            rollback.callback(undo, os.replace, dst, incoming)
            log(f"  {dst}")

        def check_rollback():
            if errors:
                raise RollbackError(tr("panelcfg.srv.bk_revertir", "No se pudo revertir la restauración. Copias en {dir} "
                                       "y en los temporales junto a los archivos: {errores}",
                                       dir=previous_dir, errores="; ".join(errors)))

        rollback.callback(check_rollback)

        # Carpeta de datos: la de config.toml si estaba dentro de la carpeta del ASB, o la misma ruta si se puede usar.
        old_home, old_data = Path(man["paths"]["asb_home"]), Path(man["paths"]["data_dir"])
        new_data = asb_home / old_data.relative_to(old_home) if old_data.is_relative_to(old_home) else old_data
        if not new_data.is_relative_to(asb_home) and not os.access(new_data.parent if new_data.parent.exists() else new_data.parent.parent, os.W_OK):
            new_data = asb_home / "data"
        asb_home.mkdir(mode=0o700, parents=True, exist_ok=True)
        home = root / "asb" / "home"
        cfg = Path(config_file) if config_file else asb_home / "config.toml"
        staged_cfg = root / "asb" / "config.toml"
        if not staged_cfg.exists():
            staged_cfg = home / "config.toml"
        if str(new_data) != str(old_data):
            if not staged_cfg.exists() and cfg.exists():
                staged_cfg = root / "asb" / "config.toml"
                staged_cfg.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(cfg, staged_cfg)
            if staged_cfg.exists():
                _retarget_data_dir(staged_cfg, new_data)
        put(staged_cfg, cfg)

        staged_auth = root / "asb" / "rpc-auth"
        home_auth = home / "rpc-auth"
        if auth_file:
            if staged_auth.exists():
                put(staged_auth, auth_file)
            elif home_auth.exists():
                put(home_auth, auth_file, copy=Path(auth_file) != asb_home / "rpc-auth")
        for p in sorted(home.glob("*")):
            if p.name != "config.toml" and asb_home / p.name not in (cfg, Path(auth_file) if auth_file else None):
                put(p, asb_home / p.name)
        put(root / "asb" / "data", new_data)
        for p in sorted((root / "panel").iterdir()) if (root / "panel").exists() else []:
            if p.name == "xmr-sync":
                put(p / "w", panel_dir / "xmr-sync" / "w")
            else:
                if p.is_file() and _is_sqlite(p):
                    # El -wal/-shm de la base de datos que se sustituye no vale para la restaurada: se guardan junto a
                    # la copia anterior de su archivo principal (puede tener las últimas filas), nunca se borran.
                    for suf in ("-wal", "-shm"):
                        side = panel_dir / (p.name + suf)
                        if side.exists():
                            keep = _previous_path(previous_dir, side)
                            keep.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                            try:
                                os.replace(side, keep)
                            except OSError as exc:
                                if exc.errno != errno.EXDEV:
                                    raise
                                shutil.copy2(side, keep)
                                side.unlink()
                                rollback.callback(undo, shutil.copy2, keep, side)
                            else:
                                rollback.callback(undo, os.replace, keep, side)
                put(p, panel_dir / p.name)
        if wallets_dir:
            put(root / "wallets", wallets_dir)
        if simplex_dir and (root / "simplex" / "data").exists():
            put(root / "simplex" / "data", Path(simplex_dir) / "data")
        rollback.pop_all()
        return man


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Restaura un backup del panel atomic_xmr (con los servicios parados).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("ver")
    s.add_argument("archivo")
    c = sub.add_parser("cifrado")   # código 0 si el archivo es una copia cifrada (del NAS)
    c.add_argument("archivo")
    d = sub.add_parser("descifrar")  # pide la contraseña de las copias (o ATOMIC_BACKUP_PASSWORD) y descifra
    d.add_argument("archivo")
    d.add_argument("salida")
    r = sub.add_parser("restaurar")
    r.add_argument("archivo")
    for a in ("asb-home", "auth-file", "config", "panel", "wallets", "simplex", "anterior"):
        r.add_argument("--" + a, required=a in ("asb-home", "panel", "anterior"))
    a = ap.parse_args(argv)
    try:
        if a.cmd == "cifrado":
            return 0 if is_encrypted(a.archivo) else 1
        if a.cmd == "descifrar":
            import getpass
            pw = os.environ.get("ATOMIC_BACKUP_PASSWORD") or getpass.getpass(
                "  Backup password: " if os.environ.get("ATOMIC_LANG") == "en" else "  Contraseña de las copias: ")
            decrypt_file(a.archivo, a.salida, pw)
            return 0
        if a.cmd == "ver":
            m = read_manifest(a.archivo)
            print(json.dumps({k: v for k, v in m.items() if k != "files"} | {"archivos": len(m["files"])}, indent=1, ensure_ascii=False))
            return 0
        restore(a.archivo, a.asb_home, a.auth_file or str(Path(a.asb_home) / "rpc-auth"), a.panel, a.wallets, a.simplex, a.anterior,
                config_file=a.config)
        return 0
    except RollbackError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except (BackupError, tarfile.TarError, OSError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
