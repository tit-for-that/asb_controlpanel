"""Comprar XMR para el atomic_xmr (reponer liquidez) con la herramienta «atomic_btc» (antes «swap-compra»).

«atomic_btc» es la línea de comandos `swap` de eigenwallet 5.1.0 con un parche propio (diff en
docs/swap-compra-vs-5.1.0.diff): el `swap` oficial ya no puede comprar sin la app de escritorio, porque elegir
maker lo contesta solo la app. El parche añade `deposit-address`, `list-sellers` y `buy-xmr --seller-peer-id`,
que acepta solo la oferta de ese maker y con un precio máximo. Se compila sin la parte gráfica.

Cómo se usa desde el panel:
1. La herramienta tiene su propio monedero BTC (carpeta panel/compra-xmr, va en las copias de seguridad).
   El panel envía allí BTC desde la wallet del ASB (con las reglas de siempre de las retiradas).
   Las direcciones de depósito las crea la herramienta (`new-address`, una nueva cada vez): la primera se crea sola al
   abrir la página, «Nueva dirección» crea otra y la lista permite elegir a cuál enviar; `list-addresses` da el saldo
   de cada una.
2. Se buscan makers con un proceso que sigue escuchando (`list-sellers --watch`, por Tor, ~1 GB de RAM), como la app de
   escritorio: cuanto más tiempo lleva, más makers encuentra. Corre mientras se mira la página y hasta WATCH_IDLE después;
   la lista se va juntando (cada maker con la primera y la última vez que se vio, hasta SELLERS_KEEP). Pregunta a los
   puntos de encuentro de Ajustes (por defecto los de la app oficial, DEFAULT_RENDEZVOUS) y cada línea de la búsqueda
   trae también el estado de cada uno y cuántos makers anunció en su última consulta.
3. `buy-xmr` con el maker elegido, un precio máximo y como destino SIEMPRE la dirección XMR del ASB (no se
   puede poner otra desde la página). Gasta todo el saldo del monedero de la herramienta (hasta el máximo del maker).
4. Un vigilante (supervise, cada minuto) reanuda solo (`resume`) cualquier swap de la herramienta (de la red actual)
   que no haya terminado y que nadie haya detenido a propósito: tras un reinicio del panel (el proceso muere con él) o
   si la orden acabó con error (Tor, Electrum, el maker…), con esperas crecientes entre intentos. Una compra que se
   corta antes de que exista el swap (esperando a que el precio encaje) se vuelve a lanzar con el mismo maker y el
   mismo precio máximo, hasta ORDER_MAX_FAILS fallos seguidos. «Detener» marca el swap (o la orden) para que no siga
   solo; «Reanudar» quita esa marca. «Reembolsar» (`cancel-and-refund`) cuando venza el plazo.

Solo un proceso de la herramienta a la vez: abre su base de datos, sus monederos y Tor en exclusiva. Cualquier orden
para antes la búsqueda de makers, que vuelve a arrancar sola al terminar si la página se sigue mirando. Mientras una
orden se prepara (self.launching) la búsqueda no puede volver a arrancar; hasta v1.0.89 sí podía, y las dos chocaban en
la cartera Monero de vigilancia. Un proceso suelto de antes (_strays) se cierra si solo consulta; si lleva un swap o
mueve fondos no se toca nunca: la orden espera BUSY_WAIT y, si sigue, se rechaza con un mensaje claro.
"""
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote, unquote

import avisos_textos as AT
import diag_rendezvous as DR
import i18n
import pasos

BIN_ENV = "ASB_PANEL_SWAP_BIN"
BIN_NAME = "atomic_btc"
LEGACY_BIN_NAMES = ("swap-compra",)   # nombre de antes de v1.0.24: se acepta mientras quede alguno
LOGIN_ENV = "MONERO_DAEMON_LOGIN"   # usuario:contraseña del nodo Monero, que la herramienta lee del entorno
WATCH_IDLE = 1800           # la búsqueda de makers sigue 30 min después de la última vez que se miró la página
TOR_STUCK = 180             # el Tor de la herramienta sin avanzar este tiempo al arrancar: su estado se aparta y empieza de cero
TOR_RESET_EVERY = 3600      # como mucho una vez cada hora (si lo que falla es la red, empezar de cero no arregla nada)
TOR_BROKEN_RE = re.compile(r"tor: corrupted data in", re.I)     # el de la cartera también es sqlite: ese no se toca
WATCH_RETRY = 120           # si la búsqueda se corta sola, no se vuelve a lanzar antes de 2 min
SELLERS_STALE = 300         # un maker que no sale en la búsqueda desde hace 5 min se pinta como «visto hace…»
SELLERS_KEEP = 86400        # y se olvida a las 24 h
AUTO_ADDR_RETRY = 600       # si crear la primera dirección falla, no se reintenta solo antes de 10 min
FREE_ACTIONS = ("buscar", "parar", "nueva_direccion", "elegir_direccion", "saldos", "saldo")   # no mueven fondos: sin contraseña
LOG_TAIL = 40               # líneas del registro que se enseñan
PEER_RE = re.compile(r"^12D3Koo[1-9A-HJ-NP-Za-km-z]{40,52}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
BUSY_WAIT = 10              # lo que una orden espera a que otro proceso de la herramienta suelte sus carteras
BUSY_RE = re.compile(r"opened by another wallet program")     # wallet2: la cartera Monero la tiene otro proceso
# Subcomandos que se pueden cortar sin riesgo: ni llevan un swap ni mueven fondos.
READ_ONLY_CMDS = ("list-sellers", "deposit-address", "new-address", "list-addresses", "balance")
LONG = ("compra", "reanudar")          # órdenes que llevan un swap en marcha
# El atomic_btc va con el atomic_xmr: con el atomic_xmr apagado no se compra, ni se reanuda, ni se buscan makers.
# Lo que solo toca el monedero BTC (dirección, saldo, retirar) y el reembolso de un swap (salida de emergencia, para no
# perder el BTC bloqueado si el atomic_xmr va a estar apagado mucho tiempo) siguen permitidos.
OFF_BLOCKED = ("compra", "reanudar", "makers")
# Tiempo máximo de las órdenes cortas. deposit-address imprime la dirección y luego se queda colgado al cerrar
# la cartera Monero de vigilancia (5.1.0): se corta en cuanto la ha dado.
TIMEOUTS = {"direccion": 120, "saldo": 180, "saldos": 300, "retirar": 600}
RESUME_BACKOFF = (60, 300, 900, 1800)   # esperas entre reanudaciones automáticas fallidas del mismo swap
BALANCE_FRESH = 120                      # «retirar todo» exige un saldo leído hace menos de 2 min
# Puntos de encuentro (rendezvous) donde se anuncian los makers: por defecto, los de la app oficial (src-gui
# defaults.ts de eigenwallet 5.1.0, los mismos que DEFAULT_RENDEZVOUS_POINTS de la herramienta).
DEFAULT_RENDEZVOUS = (
    "/dns4/discovery.eigenwallet.org/tcp/443/wss/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw",
    "/onion3/3xl2zfur4tpebogsrgn3l7l2illzkhwi3755jplmycmn4q77nxsrl6qd:8888/p2p/12D3KooWGRvf7qVQDrNR5nfYD6rKrbgeTi9x8RrbdxbmsPvxL4mw",
    "/dns4/rendezvous.atomicworld.fun/tcp/443/wss/p2p/12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD",
    "/onion3/m2iuwp3fvdlqtlqqaz3egrzjl5uehmdhjgmzhznvjoudljl2xzjaomyd:8890/p2p/12D3KooWMc39w7bZz4RLmJKuUiK9YkbKoEHACZWcL71XNns5dPuD",
    "/dns4/dht.stealthswap.ninja/tcp/443/wss/p2p/12D3KooWGjcxdpsEWspGGwkQJ9BRJQjtBQFsLk36zJxrXSBPQWov",
    "/onion3/m6rboz5lv4wxldgybgox4pr4s6xci3h2exi5nogxaox762xji2gokuad:8891/p2p/12D3KooWGjcxdpsEWspGGwkQJ9BRJQjtBQFsLk36zJxrXSBPQWov",
    "/dns4/discovery2.eigenwallet.org/tcp/443/wss/p2p/12D3KooWA6cnqJpVnreBVnoro8midDL9Lpzmg8oJPoAGi7YYaamE",
    "/onion3/av2jauifny7dgpvzhsnhra3cwivf6ofaefxvwhhuh5y7hsolabehhaad:8888/p2p/12D3KooWA6cnqJpVnreBVnoro8midDL9Lpzmg8oJPoAGi7YYaamE",
    "/dns4/p2p.myexchange.cash/tcp/443/wss/p2p/12D3KooWQQeUXdMkwJo8zESkKo7xek7NtVgqh1Q4RPnJCTmESX1Z",
)
RENDEZVOUS_MAX = 30
RENDEZVOUS_RE = re.compile(r"^/(dns4|dns6|dns|ip4|ip6|onion3)/[^\s/]+(/[^\s/]+)*/p2p/12D3Koo[1-9A-HJ-NP-Za-km-z]{40,52}$")
ELECTRUM_RE = re.compile(r"^(tcp|ssl)://(\[[0-9A-Fa-f:.]+\]|[^\s\"'\\/:\[\]@]+):(\d{1,5})/?$")
MONERO_RE = re.compile(r"^(https?)://(?:([^\s/@]+)@)?(\[[0-9A-Fa-f:.]+\]|[^\s\"'\\/:\[\]@]+):(\d{1,5})/?$")
ONION_RE = re.compile(r"^[a-z2-7]{56}\.onion$")
NODES_MAX = {"electrum": 20, "monero": 10}
# .onion (swap/src/cli/onion.rs): a un Electrum o nodo Monero .onion se llega por el SOCKS del Tor del panel; a los demás,
# directo salvo con «Usar Tor para todo» (entonces, solo los de la red local van directos). A los puntos de encuentro y a los
# makers se llega por el Tor propio de la herramienta. Lo que no puede ir por Tor falla: la herramienta no lo manda directo.
SOCKS_ENV, ONLY_RV_ENV, ONLY_MAKERS_ENV = "ATOMIC_BTC_TOR_SOCKS", "ATOMIC_BTC_ONLY_ONION_RENDEZVOUS", "ATOMIC_BTC_ONLY_ONION_MAKERS"
TOR_ALL_ENV = "ATOMIC_BTC_TOR_ALL"
LOCAL_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "fc00::/7", "fe80::/10", "::1/128")]
LOCAL_NAMES = (".lan", ".local", ".home.arpa", ".m4k")      # la herramienta comprueba que llevan a una IP local
RV_STATES = ("connecting", "connected", "disconnected", "failed", "discover_failed")
SETTINGS = {"auto_resume": True, "margin_pct": 0.5, "rendezvous": list(DEFAULT_RENDEZVOUS),
            "electrum": [], "monero": [],          # vacías: los nodos del atomic_xmr
            "only_onion_rendezvous": False, "only_onion_makers": False, "tor_all": False}   # Ajustes de la pestaña
# Prueba de reserva de un maker (list-sellers --watch, «reserve_proof»): con estas no se le compra. «unchecked» es que el nodo
# Monero no ha contestado; al comprar, la herramienta la comprueba siempre y sin prueba válida no bloquea BTC.
PROOF_BAD = ("missing", "invalid", "too_small")
PROOF_STATES = ("valid", "unchecked") + PROOF_BAD
PROOF_CODE_RE = re.compile(r"\[reserve_proof:(\w+)\]")
ORDER_MAX_FAILS = 8                      # una compra que no llega a empezar se deja tras 8 fallos seguidos (~3 h)
# Logs. La herramienta escribe en datos/<red>/logs/ (tracing*.log cada hora, swap-all*.log cada día) y el panel guarda
# en registros/ la salida de cada orden. Hasta v1.0.55 la búsqueda de makers llegaba a ~350 MB por hora en cada uno
# (atomic_btc volcaba la lista entera de cotizaciones en TRACE ~1 vez por segundo): el panel los limita igualmente.
LOG_PRUNE_EVERY = 600                    # cada 10 min
TOOL_TRACE_MAX_AGE = 86400               # tracing*.log: 24 h
TOOL_LOG_MAX_AGE = 7 * 86400             # swap-all*.log y el resto: 7 días
TOOL_LOG_MAX_BYTES = 100 * 1024**2       # un archivo de más de 100 MB se vacía (la herramienta escribe al final: sigue bien)
TOOL_LOGS_MAX_TOTAL = 300 * 1024**2      # y entre todos no más de 300 MB (se borran los más viejos)
JOB_FILES_MAX_AGE = 30 * 86400           # registros/ de órdenes: 30 días
JOB_LOG_MAX_BYTES = 20 * 1024**2         # registro de una orden: se queda con su último MB si pasa de 20 MB
JOB_LOG_KEEP = 1024**2
BALANCE_RE = re.compile(r"total:\s*([0-9]+)\s*SAT.*?spendable:\s*([0-9]+)\s*SAT", re.I | re.S)

KINDS = {   # orden → (texto para la página, ¿cambia fondos?)
    "direccion": "Nueva dirección de depósito",
    "saldo": "Leer saldo",
    "saldos": "Saldo de cada dirección",
    "makers": "Buscar makers",
    "compra": "Comprar XMR",
    "reanudar": "Reanudar swap",
    "reembolso": "Cancelar y reembolsar",
    "retirar": "Retirar BTC",
}


class CompraError(Exception):
    pass


def kind_title(kind):
    """El nombre de una orden en el idioma del panel (las guardadas llevan el español de KINDS en «title»)."""
    return i18n.tr("compra.kind." + kind, default=KINDS.get(kind, kind)) if kind in KINDS else str(kind)


def ensure_bin(here):
    """El repositorio trae la herramienta comprimida (bin/atomic_btc-*.xz + .sha256). Si falta bin/atomic_btc o no es
    esa versión, se descomprime y se comprueba su sha256. → ruta o None."""
    import hashlib
    import lzma
    d = Path(here).parent / "bin"
    for xz in sorted(d.glob(BIN_NAME + "-*.xz"), reverse=True):
        try:
            want = xz.with_suffix(".sha256").read_text().split()[0].lower()
        except (OSError, IndexError):
            continue
        dest = d / BIN_NAME
        try:
            if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == want:
                return str(dest)
            tmp = d / (BIN_NAME + ".tmp")
            h = hashlib.sha256()
            with lzma.open(xz) as src, open(tmp, "wb") as out:
                for chunk in iter(lambda: src.read(1 << 20), b""):
                    h.update(chunk)
                    out.write(chunk)
            if h.hexdigest() != want:
                tmp.unlink(missing_ok=True)
                continue
            os.chmod(tmp, 0o755)
            tmp.replace(dest)
            return str(dest)
        except (OSError, lzma.LZMAError):
            continue
    return None


def find_bin(here):
    """La herramienta: ASB_PANEL_SWAP_BIN, <repo>/bin/atomic_btc, ~/asb/atomic_btc o /usr/local/bin/atomic_btc; y si no
    hay ninguna, las mismas con el nombre antiguo (swap-compra)."""
    cands = [os.environ.get(BIN_ENV)]
    for name in (BIN_NAME,) + LEGACY_BIN_NAMES:
        cands += [str(Path(here).parent / "bin" / name), str(Path.home() / "asb" / name), "/usr/local/bin/" + name]
    for c in cands:
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    return None


def _btc_to_sats(s):
    try:
        d = Decimal(str(s).strip())
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d < 0 or d > 21_000_000:
        return None
    return int((d * 100_000_000).to_integral_value())


def _amount_from_text(v):
    """«0.0012 BTC», «120000 sat», 0.0012 o 120000 (sats) → satoshis."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return _btc_to_sats(repr(v))
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(btc|sat)?", str(v or ""), re.I)
    if not m:
        return None
    if (m.group(2) or "").lower() == "sat":
        return int(Decimal(m.group(1)))
    return _btc_to_sats(m.group(1))


def parse_rendezvous(v):
    """Texto (una dirección por línea) o lista → lista de multiaddrs sin repetir; lanza CompraError si alguna no vale."""
    lines = v.splitlines() if isinstance(v, str) else list(v or []) if isinstance(v, (list, tuple)) else None
    if lines is None:
        raise CompraError(i18n.tr("compra.err.rv_no_validos"))
    out = []
    for i, x in enumerate(lines, 1):
        x = str(x).strip()
        if not x or x.startswith("#"):
            continue
        if len(x) > 300 or not RENDEZVOUS_RE.match(x):
            raise CompraError(i18n.tr("compra.err.rv_linea", n=i, valor=x[:80]))
        if x not in out:
            out.append(x)
    if not out:
        raise CompraError(i18n.tr("compra.err.rv_ninguno"))
    if len(out) > RENDEZVOUS_MAX:
        raise CompraError(i18n.tr("compra.err.rv_max", n=RENDEZVOUS_MAX))
    return out


def is_onion(v):
    """¿Es .onion una dirección libp2p (/onion3/…) o la URL de un nodo?"""
    v = str(v or "")
    if v.startswith("/"):
        return v.startswith("/onion3/")
    m = re.match(r"^[a-z]+://(?:[^/@]*@)?([^/:]+)", v, re.I)
    return bool(m and m.group(1).lower().endswith(".onion"))


def is_local(url):
    """¿Es de la red local la URL de un nodo? Lo mismo que is_local_host de la herramienta (swap/src/cli/onion.rs)."""
    m = re.match(r"^[a-z]+://(?:[^/@]*@)?(\[[^\]]+\]|[^/:]+)", str(url or ""), re.I)
    host = m.group(1).strip("[]").rstrip(".").lower() if m else ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host == "localhost" or host.endswith(LOCAL_NAMES)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return any(ip in n for n in LOCAL_NETS)


def pick_nodes(urls):
    """Los nodos (Electrum o Monero) que se usan de una lista: los que no son .onion (también los de la red local), y los
    .onion solo cuando no hay otros."""
    return [u for u in urls if not is_onion(u)] or list(urls)


def split_node(url):
    """http://usuario:contraseña@máquina:puerto → (url sin credenciales, «usuario:contraseña» o None)."""
    m = MONERO_RE.match(str(url or ""))
    if not m:
        return None, None
    login = ":".join(unquote(x) for x in m.group(2).split(":", 1)) if m.group(2) else None
    return f"{m.group(1)}://{m.group(3)}:{m.group(4)}", login


def parse_nodes(kind, v, saved=()):
    """Lista propia de nodos («electrum» o «monero») comprobada y sin repetir; vacía = los del atomic_xmr. saved: la
    guardada; una URL de Monero que vuelve sin credenciales conserva las suyas."""
    if not isinstance(v, (list, tuple)):
        raise CompraError(i18n.tr("compra.err.nodos_no_validos"))
    keep = {split_node(u)[0]: u for u in saved} if kind == "monero" else {}
    out, seen = [], set()
    for x in v:
        x = str(x).strip().rstrip("/")
        m = (ELECTRUM_RE if kind == "electrum" else MONERO_RE).match(x) if len(x) <= 300 else None
        shown = re.sub(r"//[^/@]*@", "//", x)[:80]      # nunca la contraseña en un mensaje
        if not m or not 0 < int(m.groups()[-1]) <= 65535 or (kind == "monero" and m.group(2) and ":" not in m.group(2)):
            raise CompraError(i18n.tr(f"compra.err.{kind}_formato", valor=shown))
        host = m.group(2 if kind == "electrum" else 3).lower()
        if host.endswith(".onion") and not ONION_RE.match(host):
            raise CompraError(i18n.tr("compra.err.onion_formato", valor=shown))
        if kind == "monero" and host.endswith(".onion") and m.group(1) == "https":
            raise CompraError(i18n.tr("compra.err.onion_https", valor=shown))
        key = split_node(x)[0] if kind == "monero" else x
        if key in seen:
            continue
        seen.add(key)
        out.append(keep.get(x, x))
    if len(out) > NODES_MAX[kind]:
        raise CompraError(i18n.tr("compra.err.nodos_max", n=NODES_MAX[kind]))
    return out


def _proof(x):
    """{"status", "reason", "unspent_pico"} de la prueba de reserva de un maker, o None (la herramienta no la da)."""
    if not isinstance(x, dict) or x.get("status") not in PROOF_STATES:
        return None
    n = x.get("unspent_pico")
    return {"status": x["status"], "reason": str(x["reason"])[:200] if x.get("reason") else None,
            "unspent": n if isinstance(n, int) and not isinstance(n, bool) else None}


def _dial_error(text):
    """El motivo de un fallo de conexión sin las direcciones que lo envuelven: «Failed to negotiate transport
    protocol(s): [(/onion3/…/p2p/…: : No answer in 90 s)]» → «No answer in 90 s». La herramienta corta el texto a 300
    caracteres: puede faltar el final."""
    whys = re.findall(r"\(/\S+?:(?: :)* (.*?)(?:\)(?=\]|, ?\(/|$)|$)", text)
    return "; ".join(dict.fromkeys(w.strip() for w in whys if w.strip())) or text


def _tor_status(x):
    """"tor" de list-sellers --watch mientras arranca su Tor → {percent, ready, blocked} o None."""
    if not isinstance(x, dict):
        return None
    n = x.get("percent")
    return {"percent": max(0, min(100, n)) if isinstance(n, int) and not isinstance(n, bool) else None,
            "ready": x.get("ready") is True, "blocked": str(x["blocked"])[:300] if x.get("blocked") else None}


def _count(n):
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0


def _rendezvous_row(x):
    """Una entrada de "rendezvous" de list-sellers --watch → {peer_id, addr, addrs, state, makers, last_discover, error,
    failed_dials, addresses}. «error» es el del último intento, también mientras se reintenta (state «connecting»).
    «addresses» (v1.0.95): lo mismo de cada dirección, que se marca por separado; vacía con una herramienta anterior."""
    if not isinstance(x, dict):
        return None
    pid = str(x.get("peer_id") or "")
    if not PEER_RE.match(pid):
        return None
    addrs = [str(a)[:300] for a in x.get("addrs") or [] if isinstance(a, str)][:10]
    n, ld, fails = x.get("makers"), x.get("last_discover"), x.get("failed_dials")
    st = str(x.get("state") or "")
    return {"peer_id": pid, "addr": str(x.get("addr") or (addrs[0] if addrs else ""))[:300], "addrs": addrs,
            "state": st if st in RV_STATES else "connecting",
            "makers": n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else None,
            "last_discover": ld if isinstance(ld, int) and not isinstance(ld, bool) else None,
            "error": _dial_error(str(x["error"]))[:300] if x.get("error") else None,
            "failed_dials": _count(fails),
            "addresses": [{"addr": str(a.get("addr") or "")[:300], "dialing": a.get("dialing") is True,
                           "failed_dials": _count(a.get("failed_dials")),
                           "error": str(a["error"])[:300] if a.get("error") else None}
                          for a in (x.get("addresses") if isinstance(x.get("addresses"), list) else [])[:10]
                          if isinstance(a, dict)]}


def _log_entry(line):
    """Una línea del registro JSON de la herramienta → {t, level, msg, fields} (o None)."""
    try:
        o = json.loads(line)
    except ValueError:
        line = line.strip()
        return {"t": None, "level": "", "msg": line[:400], "fields": {}} if line else None
    if not isinstance(o, dict):
        return None
    f = o.get("fields") if isinstance(o.get("fields"), dict) else {}
    msg = f.get("message") or o.get("message") or ""
    extra = {k: v for k, v in f.items() if k != "message" and isinstance(v, (str, int, float, bool))}
    for sp in o.get("spans") or []:
        if isinstance(sp, dict) and sp.get("swap_id"):
            extra.setdefault("swap_id", sp["swap_id"])
    sp = o.get("span")
    if isinstance(sp, dict) and sp.get("swap_id"):
        extra.setdefault("swap_id", sp["swap_id"])
    return {"t": o.get("timestamp"), "level": str(o.get("level") or "").upper(), "msg": str(msg)[:400], "fields": extra}


def _variant(state):
    """{"Bob": {"Nombre": {...}}} o {"Bob": {"Done": {...} | "Nombre"}} → (nombre, terminado)."""
    b = state.get("Bob") if isinstance(state, dict) else None
    if isinstance(b, str):
        return b, False
    if not isinstance(b, dict) or not b:
        return None, False
    name, body = next(iter(b.items()))
    if name == "Done":
        if isinstance(body, str):
            return body, True
        if isinstance(body, dict) and body:
            return next(iter(body)), True
        return "Done", True
    return name, False


def _pid_alive(pid):
    """¿Sigue vivo ese proceso y es la herramienta? (tras un reinicio el número de proceso puede ser de otro)."""
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    try:
        cmd = Path(f"/proc/{int(pid)}/cmdline").read_bytes().decode(errors="replace")
    except OSError:     # sin /proc (macOS): se pregunta a ps
        try:
            cmd = subprocess.run(["ps", "-o", "command=", "-p", str(int(pid))], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return False
    return any(name in cmd for name in (BIN_NAME,) + LEGACY_BIN_NAMES)


def _tool_procs(data_dir):
    """Procesos de la herramienta que usan esa carpeta de datos (-d): [(pid, ¿solo consulta?)]. Sin /proc, ninguno."""
    out = []
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            argv = p.read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue
        # argv[0] o, si es un script, argv[1]
        if not any(Path(a).name.startswith((BIN_NAME,) + LEGACY_BIN_NAMES) for a in argv[:2]):
            continue
        if ("-d", str(data_dir)) in zip(argv, argv[1:]):
            out.append((int(p.parent.name), any(a in READ_ONLY_CMDS for a in argv)))
    return out


def _shrink(path, keep):
    """Deja en path solo sus últimos «keep» bytes (desde un salto de línea)."""
    with open(path, "rb") as f:
        f.seek(-keep, os.SEEK_END)
        tail = f.read()
    tail = tail[tail.find(b"\n") + 1:]
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(tail)
    os.utime(tmp, (path.stat().st_atime, path.stat().st_mtime))
    tmp.replace(path)


def prune_logs(base, busy=(), shrink_ok=(), now=None):
    """Limpia los logs de atomic_btc en base (la carpeta compra-xmr). busy: archivos de registros/ de procesos en
    marcha (no se tocan); shrink_ok: de esos, los que se pueden vaciar (la búsqueda de makers). → bytes liberados."""
    base, now = Path(base), now or time.time()
    busy = {str(p) for p in busy}
    shrink_ok = {str(p) for p in shrink_ok}
    freed = 0

    def gone(p, size):
        nonlocal freed
        try:
            p.unlink()
            freed += size
        except OSError:
            pass

    tool = []
    for d in sorted((base / "datos").glob("*/logs")):
        for p in sorted(d.iterdir()):
            try:
                st = p.stat()
            except OSError:
                continue
            if not p.is_file() or p.is_symlink() or ".log" not in p.name:
                continue
            age = now - st.st_mtime
            if age > (TOOL_TRACE_MAX_AGE if p.name.startswith("tracing") else TOOL_LOG_MAX_AGE):
                gone(p, st.st_size)
                continue
            if st.st_size > TOOL_LOG_MAX_BYTES:
                try:
                    os.truncate(p, 0)      # la herramienta lo abre en modo «añadir»: sigue escribiendo desde 0
                    freed += st.st_size
                except OSError:
                    pass
                continue
            tool.append((st.st_mtime, st.st_size, p))
    total = sum(x[1] for x in tool)
    for mtime, size, p in sorted(tool):             # los más viejos primero, nunca uno que se está escribiendo
        if total <= TOOL_LOGS_MAX_TOTAL:
            break
        if now - mtime < 600:
            continue
        gone(p, size)
        total -= size

    jobs = base / "registros"
    for p in sorted(jobs.iterdir()) if jobs.is_dir() else []:
        try:
            st = p.stat()
        except OSError:
            continue
        if not p.is_file() or p.is_symlink():
            continue
        if str(p) in busy:
            if str(p) in shrink_ok and st.st_size > JOB_LOG_MAX_BYTES:
                try:
                    os.truncate(p, 0)
                    freed += st.st_size
                except OSError:
                    pass
            continue
        if now - st.st_mtime > JOB_FILES_MAX_AGE:
            gone(p, st.st_size)
        elif p.suffix == ".log" and st.st_size > JOB_LOG_MAX_BYTES:
            try:
                _shrink(p, JOB_LOG_KEEP)
                freed += st.st_size - p.stat().st_size
            except OSError:
                pass
    return freed


class Compra:
    def __init__(self, data_dir, here, *, network, electrum_urls, monero_node, xmr_address, validate_btc=None,
                 check_withdraw=None, withdraw_enabled=None, record=None, reserve=None, release=None,
                 on_deposit=None, log_change=None, notify=None, asb_off=None, asb_pause=None,
                 tor_proxy=None, nym_state=None, load=None):
        """network, electrum_urls, monero_node y xmr_address son funciones: la config del ASB puede cambiar.
        validate_btc(addr) normaliza una dirección o lanza; check_withdraw(addr, sats) aplica las reglas de retirada
        del panel (libreta, límite en 24 h) a lo que sale de la herramienta hacia fuera.
        asb_off() → None si el atomic_xmr está en marcha o el texto de por qué no (entonces no se compra, ni se reanuda,
        ni se buscan makers); asb_pause() → True si lleva apagado lo bastante como para parar lo que esté en marcha
        (el vigilante lo para; un reinicio de unos segundos no corta nada). electrum_urls y monero_node dan los nodos
        del atomic_xmr, también los .onion; tor_proxy() → (máquina, puerto) del SOCKS del Tor del panel o None.
        load() → carga del equipo {load1, cpus, busy, mem_free_mb, swap_free_mb} o None.
        nym_state() → estado de Nym en este equipo («connected», «error»…) o None si no está instalado."""
        self.dir = Path(data_dir)
        self.here = here
        self.network, self.electrum_urls, self.monero_node, self.xmr_address = network, electrum_urls, monero_node, xmr_address
        self.validate_btc = validate_btc or (lambda a: a)
        self.check_withdraw = check_withdraw or (lambda a, s: None)
        self.withdraw_enabled = withdraw_enabled or (lambda: True)
        self.record = record or (lambda e: None)
        self.reserve = reserve or (lambda k, s: None)
        self.release = release or (lambda k: None)
        self.on_deposit = on_deposit or (lambda a: None)
        self.log_change = log_change or (lambda e: None)
        self.notify = notify or (lambda t: None)
        self.asb_off = asb_off or (lambda: None)
        self.asb_pause = asb_pause or (lambda: False)
        self.tor_proxy = tor_proxy or (lambda: None)
        self.nym_state = nym_state or (lambda: None)
        self.load = load or (lambda: None)
        self.cpu_at = None           # (pid, hora, segundos de CPU) de la última consulta, para el % de la búsqueda
        self.tor_broken = False      # hay que apartar el estado de Tor antes de lanzar nada
        self.tor_reset_at = 0
        self.diag = None             # último diagnóstico de los puntos de encuentro (solo en memoria)
        self.nodes_warned = False
        self.wake = threading.Event()     # despierta al vigilante (p. ej. al volver a encender el atomic_xmr)
        self.lock = threading.RLock()
        self.proc = None
        self.launching = None        # orden que se está preparando: hasta que arranque, ni otra ni la búsqueda
        self.st = {"job": None, "last": None, "deposit": None, "deposit_at": None, "balance_sat": None,
                   "balance_at": None, "sellers": None, "sellers_at": None, "sellers_error": None,
                   "stopped": [], "retries": {},   # swaps detenidos a propósito; {swap_id: [intentos, último]}
                   "order": None, "net": None,     # compra pendiente de volver a lanzar; red de deposit/saldo/makers
                   "history": [], "settings": {},  # órdenes terminadas (las últimas 100); ajustes
                   "addresses": [], "addr_at": None,   # direcciones de depósito [{index, address, created_at, used, balance_sat}]
                   "watch_stopped": None,          # hora a la que se pulsó «Parar»: la búsqueda no arranca sola hasta pulsar «Buscar»
                   "watch": None}                  # búsqueda de makers: {pid, since, updated, out_file, log_file, error}
        try:
            self.st.update(json.loads((self.dir / "estado.json").read_text()))
        except (OSError, ValueError):
            pass
        old = self.st["settings"].pop("only_onion", None)         # v1.0.90: valía para todos los nodos; ahora, solo rendezvous
        if old is not None:
            self.st["settings"].setdefault("only_onion_rendezvous", old is True)
        if self.st["deposit"] and not self.st["addresses"]:      # antes había una sola dirección
            self.st["addresses"] = [{"index": None, "address": self.st["deposit"], "created_at": self.st.get("deposit_at")}]
        for x in self.st["sellers"] or []:                        # las de una búsqueda suelta: vistas entonces
            x.setdefault("last_seen", self.st.get("sellers_at") or int(time.time()))
            x.setdefault("first_seen", x["last_seen"])
        self.wproc = None            # proceso de la búsqueda de makers
        self.wanted_until = 0        # hasta cuándo debe seguir buscando (última vez que se miró la página + WATCH_IDLE)
        self.w_started = 0
        self.auto_addr_at = 0
        self.pruned_at = 0
        w = self.st.get("watch")
        if w and w.get("pid") and _pid_alive(w["pid"]):          # de antes de reiniciar el panel: nadie lo lee ya
            self._kill(w["pid"])
        if w:
            w["pid"] = None

    # ------------------------------------------------------------ estado ---
    def _save(self):
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = self.dir / "estado.json.tmp"
        tmp.write_text(json.dumps(self.st))
        os.chmod(tmp, 0o600)
        tmp.replace(self.dir / "estado.json")

    def bin(self):
        return find_bin(self.here)

    def testnet(self):
        return self.network() not in ("mainnet", "bitcoin")

    def _base(self, b):
        out = [b] + (["--testnet"] if self.testnet() else []) + ["-d", str(self.dir / "datos"), "--json"]
        return out

    def _btc_opts(self):
        out = []
        for u in self.electrum():
            out += ["--electrum-rpc", u]
        return out

    def _rv_opts(self):
        out = []
        for a in self.rendezvous():
            out += ["--rendezvous-point", a]
        return out

    # --------------------------------------------------------------- nodos ---
    def rendezvous(self, s=None):
        s = s or self.settings()
        return [a for a in s["rendezvous"] if is_onion(a)] if s["only_onion_rendezvous"] else list(s["rendezvous"])

    def electrum(self, s=None):
        s = s or self.settings()
        return pick_nodes(s["electrum"] or list(self.electrum_urls() or []))

    def _asb_node(self):
        """(url sin credenciales, login o None) del nodo del atomic_xmr, o (None, None) si no vale.
        monero_node() devuelve None, la url o (url, login)."""
        node = self.monero_node()
        url, login = node if isinstance(node, (tuple, list)) else (node, None)
        if not url or not re.match(r"^https?://[^\s@/]+(:\d+)?/?$", url) or (is_onion(url) and url.startswith("https")):
            return None, None
        return url, (login or None)

    def _node(self, s=None):
        """(url sin credenciales, «usuario:contraseña» o None) del nodo Monero que se usa, o (None, None)."""
        s = s or self.settings()
        if s["monero"]:
            return split_node(pick_nodes(s["monero"])[0])
        return self._asb_node()

    def _needs_tor(self, kind, with_checks=False):
        """¿Llega esa orden por el Tor del panel a algún Electrum o al nodo Monero? A los .onion siempre; con «Usar Tor
        para todo», a los que no son de la red local. with_checks: también el nodo Monero con el que la búsqueda comprueba
        las pruebas de reserva; sin él se busca igual y quedan sin comprobar."""
        node = self._node()[0]
        urls = self.electrum() + ([node] if kind in LONG + (("makers",) if with_checks else ()) and node else [])
        every = self.settings()["tor_all"]
        return any(is_onion(u) or (every and not is_local(u)) for u in urls)

    def nodes_problem(self, kind="compra"):
        """Por qué no se puede lanzar una orden de ese tipo con los nodos de Ajustes, o None."""
        if kind in ("compra", "makers") and not self.rendezvous():
            return i18n.tr("compra.err.sin_rv_onion")
        if not self.electrum():
            return i18n.tr("compra.err.sin_electrum")
        if self._needs_tor(kind):
            proxy = self.tor_proxy()
            try:
                if not proxy:
                    raise OSError
                socket.create_connection(proxy, timeout=2).close()
            except OSError:
                return i18n.tr("compra.err.sin_tor")
        return None

    def _xmr_opts(self):
        url = self._node()[0]
        return ["--monero-node-address", url] if url else []

    def _env(self, kind):
        """Entorno de la herramienta. El usuario y la contraseña del nodo van en MONERO_DAEMON_LOGIN y no en
        la orden: la línea de órdenes la ve cualquier usuario con ps; el entorno, solo el dueño del proceso y root."""
        env = {k: v for k, v in os.environ.items() if k not in (LOGIN_ENV, SOCKS_ENV, ONLY_RV_ENV, ONLY_MAKERS_ENV, TOR_ALL_ENV)}
        s = self.settings()
        proxy = self.tor_proxy() if s["tor_all"] or self._needs_tor(kind, with_checks=True) else None
        if proxy:
            try:
                env[SOCKS_ENV] = f"{socket.gethostbyname(proxy[0])}:{proxy[1]}"
            except OSError:
                pass
        if s["only_onion_rendezvous"]:
            env[ONLY_RV_ENV] = "1"
        if s["tor_all"]:
            env[TOR_ALL_ENV] = "1"
        if s["only_onion_makers"] and kind in ("compra", "makers"):     # un swap ya empezado se termina con su maker
            env[ONLY_MAKERS_ENV] = "1"
        login = self._node()[1]
        if login:
            env[LOGIN_ENV] = login
        return env

    def swaps(self, limit=10):
        """Swaps de la base de datos de la herramienta (solo lectura): [{swap_id, started, state, done}]."""
        out = {}
        for db in sorted((self.dir / "datos" / ("testnet" if self.testnet() else "mainnet")).glob("**/sqlite")):
            try:
                c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
                try:
                    rows = c.execute("select swap_id, entered_at, state from swap_states order by id").fetchall()
                finally:
                    c.close()
            except sqlite3.Error:
                continue
            for sid, at, raw in rows:
                try:
                    name, done = _variant(json.loads(raw or "{}"))
                except ValueError:
                    name, done = None, False
                s = out.setdefault(sid, {"swap_id": sid, "started": str(at), "state": None, "done": False, "history": []})
                s["state"], s["done"], s["at"] = name, done, str(at)
                if name and (not s["history"] or s["history"][-1]["state"] != name):
                    s["history"].append({"state": name, "at": pasos.epoch(at)})
        # Por la fecha real: la hora puede venir sin cero delante («9:05» iría detrás de «10:00» como texto).
        rows = sorted(out.values(), key=lambda s: pasos.epoch(s["started"]) or 0, reverse=True)[:limit]
        for s in rows:   # la línea de tiempo del detalle y el texto del estado (pasos.BOB_LABELS)
            s["timeline"] = pasos.bob(s.pop("history"), s["state"], s["done"])
            s["label"] = i18n.tr(f"pasos.bob.{s['state']}", default=s["state"] or "") if s["state"] in pasos.BOB_LABELS else s["state"]
        return rows

    def ledger_dbs(self):
        """Bases de datos de la herramienta en la red actual, para Swaps → Contabilidad (solo lectura): (swaps, carteras BTC)."""
        base = self.dir / "datos" / ("testnet" if self.testnet() else "mainnet")
        return sorted(p for p in base.glob("**/sqlite") if p.is_file()), sorted(base.glob("**/wallet-post-bdk-1.0/wallet-db.sqlite"))

    def unfinished(self):
        """Compras en curso: swaps de la herramienta (de la red actual) sin terminar, también los detenidos a mano, más
        una compra lanzada que aún no tiene swap (esperando al maker o a que encaje el precio). Solo lectura."""
        ids = {s["swap_id"] for s in self.swaps(10**6) if not s["done"]}
        with self.lock:
            job = dict(self.st["job"]) if self.st.get("job") else None
        if job and job.get("kind") == "compra" and job.get("swap_id") not in ids:
            return len(ids) + 1
        return len(ids)

    def _tail(self, path, n=LOG_TAIL):
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 200_000))
                lines = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return []
        out = [e for e in (_log_entry(x) for x in lines[-n * 3:]) if e and e["msg"]]
        return out[-n:]

    def _check_net(self):
        """Dirección de depósito, saldo y makers son de una red: si el ASB cambia de red, se olvidan."""
        net = "testnet" if self.testnet() else "mainnet"
        if self.st.get("net") != net:
            if self.st.get("net") is not None:
                self.st.update(deposit=None, deposit_at=None, balance_sat=None, balance_total=None, balance_at=None,
                               sellers=None, sellers_at=None, sellers_error=None, order=None, addresses=[], addr_at=None)
                if self.wproc is not None and self.wproc.poll() is None:   # buscaba en la otra red
                    (self.st.get("watch") or {})["stopping"] = True
                    self._kill(self.wproc.pid)
                self.wproc, self.st["watch"] = None, None
            self.st["net"] = net
            self._save()

    def wallet_balance(self):
        """Último saldo leído del monedero BTC de atomic_btc (para /saldo del bot): sin pedir nada a la herramienta."""
        with self.lock:
            return {"spendable": self.st["balance_sat"], "total": self.st.get("balance_total"), "at": self.st["balance_at"],
                    "address": self.st["deposit"]}

    def state(self, view=False):
        """view=True: lo pide la página. Mantiene viva la búsqueda de makers y crea la primera dirección si no hay."""
        if view:
            self.view()
        with self.lock:
            self._reap()
            if not self.st["job"]:
                self._check_net()
            job = dict(self.st["job"]) if self.st["job"] else None
            if job:
                job["log"] = self._tail(job["log_file"])
                job["running"] = True
            last = dict(self.st["last"]) if self.st["last"] else None
            if last and last.get("log_file") and not last.get("busy"):    # ocupada: basta el mensaje
                last["log"] = self._tail(last["log_file"], 15)
            b = self.bin()
            return {"available": bool(b), "bin": b, "network": "testnet" if self.testnet() else "mainnet",
                    "deposit": self.st["deposit"], "balance": self.st["balance_sat"], "balance_total": self.st.get("balance_total"),
                    "balance_at": self.st["balance_at"],
                    "sellers": self._sellers_view(), "sellers_at": self.st["sellers_at"], "sellers_error": self.st["sellers_error"],
                    "addresses": [dict(a) for a in self.st["addresses"]], "addr_at": self.st["addr_at"],
                    "watch": self._watch_view(), "diag": dict(self.diag) if self.diag else None,
                    "load": self._load_view(),
                    "job": job, "last": last, "xmr_address": self.xmr_address(), "electrum": bool(self.electrum()), "electrum_used": self.electrum(),
                    "nodes_problem": self.nodes_problem(), "sellers_hidden": self._sellers_hidden(),
                    "withdraw": bool(self.withdraw_enabled()), "order": self.st["order"],
                    "history": self.st["history"][-100:][::-1], "settings": self.settings_view(),
                    "asb_off": self.asb_off(),
                    "data_dir": str(self.dir / "datos"), "monero_node": self._node()[0], "monero_login": bool(self._node()[1]),
                    "swaps": [dict(x, paused=x["swap_id"] in self.st["stopped"],
                                   retries=self.st["retries"].get(x["swap_id"], [0])[0]) for x in self.swaps()]}

    # ----------------------------------------------------------- órdenes ---
    def _off_check(self, kind):
        """CompraError si el atomic_xmr está apagado y la orden no se puede lanzar así (OFF_BLOCKED)."""
        if kind in OFF_BLOCKED:
            why = self.asb_off()
            if why:
                raise CompraError(why)

    def _start(self, kind, args, extra=None):
        self._off_check(kind)
        b = self.bin()
        if not b:
            raise CompraError(i18n.tr("compra.err.sin_bin"))
        why = self.nodes_problem(kind)
        if why:
            raise CompraError(why)
        with self.lock:
            self._reap()
            if self.launching or self.st["job"]:
                raise CompraError(i18n.tr("compra.err.orden_en_marcha", orden=kind_title(self.launching or self.st["job"]["kind"])))
            self.launching = kind
        try:
            self._watch_kill()      # un solo proceso de la herramienta: la búsqueda para y sigue luego
            self._wait_free()
            return self._launch(b, kind, args, extra)
        finally:
            with self.lock:
                self.launching = None

    def _strays(self):
        """Procesos de la herramienta con esta carpeta de datos que no son ni la orden ni la búsqueda en marcha."""
        with self.lock:
            known = {(self.st["job"] or {}).get("pid"), self.wproc.pid if self.wproc is not None else None}
            return [x for x in _tool_procs(self.dir / "datos") if x[0] not in known]

    def _wait_free(self):
        """Espera a que ningún otro proceso use las carteras. Cierra los sueltos que solo consultan; los que llevan un
        swap o mueven fondos no se tocan: si siguen tras BUSY_WAIT, CompraError."""
        end = time.monotonic() + BUSY_WAIT
        while True:
            strays = self._strays()
            for pid, read_only in strays:
                if read_only:
                    self._kill(pid)
            if not any(not read_only for _, read_only in strays):
                return
            if time.monotonic() >= end:
                raise CompraError(i18n.tr("compra.err.cartera_ocupada"))
            time.sleep(0.5)

    def _launch(self, b, kind, args, extra):
        self._off_check(kind)       # el atomic_xmr ha podido apagarse durante la espera
        with self.lock:
            self._check_net()
            self._repair_tor()
            jobs = self.dir / "registros"
            jobs.mkdir(mode=0o700, parents=True, exist_ok=True)
            jid = time.strftime("%Y%m%d-%H%M%S") + "-" + kind
            out_f, log_f = jobs / f"{jid}.out", jobs / f"{jid}.log"
            cmd = self._base(b) + args
            with open(out_f, "ab") as o, open(log_f, "ab") as e:    # «a»: se pueden vaciar mientras escribe
                os.chmod(out_f, 0o600)
                os.chmod(log_f, 0o600)
                self.proc = subprocess.Popen(cmd, stdout=o, stderr=e, stdin=subprocess.DEVNULL, start_new_session=True,
                                             cwd=str(self.dir), env=self._env(kind))
            self.st["job"] = {"kind": kind, "title": KINDS.get(kind, kind), "pid": self.proc.pid, "started": int(time.time()),
                              "out_file": str(out_f), "log_file": str(log_f), **(extra or {})}
            if kind == "retirar":       # cuenta ya para el límite de 24 h, mientras dura
                self.st["job"]["reserve_key"] = "compra-xmr-" + jid
                self.reserve(self.st["job"]["reserve_key"], self.st["job"].get("sats") or 0)
            self._save()
            threading.Thread(target=self._wait, args=(self.proc, kind, out_f), daemon=True).start()
            return {"ok": True, "job": kind}

    def _wait(self, proc, kind, out_f):
        limit = TIMEOUTS.get(kind)
        t0 = time.time()
        log_f = Path(out_f).with_suffix(".log")
        tick = 0
        while proc.poll() is None:
            if kind in LONG and tick % 10 == 0:     # cada 2 s hasta dar con él
                self._capture_swap_id(log_f)
            tick += 1
            if (kind == "direccion" and self._address(out_f)) or (kind == "saldos" and self._json_list(out_f) is not None):
                time.sleep(1)           # ya lo ha dado: no hace falta esperar a que cierre (se cuelga)
                self._kill(proc.pid)
            elif limit and time.time() - t0 > limit:
                self._kill(proc.pid)
            time.sleep(0.2)
        with self.lock:
            if self.proc is proc:
                self._finish(proc.returncode)
        self.watch_tick()           # la búsqueda de makers, si se paró por esta orden

    def _capture_swap_id(self, log_f):
        """El swap_id de una compra en cuanto sale en el registro («Starting buy_xmr»), leyendo desde el principio."""
        with self.lock:
            j = self.st["job"]
            if not j or j.get("swap_id"):
                return
        try:
            with open(log_f, "rb") as f:
                head = f.read(2_000_000).decode("utf-8", "replace").splitlines()
        except OSError:
            return
        sid = next((e["fields"]["swap_id"] for e in (_log_entry(x) for x in head) if e and UUID_RE.match(str(e["fields"].get("swap_id", "")))), None)
        if sid:
            with self.lock:
                if self.st["job"] and not self.st["job"].get("swap_id"):
                    self.st["job"]["swap_id"] = sid
                    self._save()

    @staticmethod
    def _address_info(out_f):
        """La línea {"index": n, "address": "..."} de new-address (o {"address"} de deposit-address)."""
        try:
            for line in Path(out_f).read_text(errors="replace").splitlines():
                o = json.loads(line) if line.strip().startswith("{") else None
                if isinstance(o, dict) and o.get("address"):
                    i = o.get("index")
                    return {"address": str(o["address"]), "index": i if isinstance(i, int) and not isinstance(i, bool) else None}
        except (OSError, ValueError):
            pass
        return None

    @classmethod
    def _address(cls, out_f):
        a = cls._address_info(out_f)
        return a["address"] if a else None

    @staticmethod
    def _json_list(out_f):
        try:
            for line in Path(out_f).read_text(errors="replace").splitlines():
                if line.strip().startswith("["):
                    v = json.loads(line)
                    if isinstance(v, list):
                        return v
        except (OSError, ValueError):
            pass
        return None

    @staticmethod
    def _kill(pid):
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            return
        for _ in range(40):
            if not _pid_alive(pid):
                return
            time.sleep(0.25)
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass

    @staticmethod
    def _wait_exit(proc, pid):
        """Tras _kill: espera a que el sistema dé la orden por terminada. Al morir, el proceso deja de verse en /proc
        un instante antes, y _reap la seguiría viendo en marcha."""
        if proc is None or proc.pid != pid:
            return
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass

    def _reap(self):
        """Una orden que figura en marcha pero cuyo proceso ya no existe (p. ej. el panel se reinició)."""
        j = self.st["job"]
        if not j:
            return
        if self.proc is not None and self.proc.pid == j.get("pid"):
            if self.proc.poll() is not None:
                self._finish(self.proc.returncode)
            return
        if not _pid_alive(j.get("pid")):
            self._finish(None)

    def _finish(self, code):
        j = self.st["job"]
        if not j:
            return
        self.proc = None
        log = self._tail(j["log_file"], 400)
        swap_id = j.get("swap_id") or next((e["fields"].get("swap_id") for e in log if e["fields"].get("swap_id")), None)
        err = next((e["msg"] for e in reversed(log) if e["level"] == "ERROR"), None)
        if code != 0:
            self._tor_damaged([e["msg"] for e in log])
        proof = next((m.group(1) for e in reversed(log) for m in [PROOF_CODE_RE.search(e["msg"])] if m), None) if code != 0 and j["kind"] == "compra" else None
        if proof:
            err = i18n.tr(f"compra.err.prueba_{proof}", default=err or proof)
            self._mark_proof(j.get("peer_id"), proof)
        busy = code != 0 and any(BUSY_RE.search(e["msg"]) for e in log)
        if busy:                    # en vez del volcado de la herramienta
            err = i18n.tr("compra.err.cartera_ocupada")
        res = {"kind": j["kind"], "title": j["title"], "started": j["started"], "ended": int(time.time()), "code": code,
               "ok": code == 0, "swap_id": swap_id, "log_file": j["log_file"], "error": err if code != 0 else None,
               "stopped": bool(j.get("stopping")), "paused": bool(j.get("paused")), "busy": busy}
        k = j["kind"]
        if k == "direccion":
            a = self._address_info(j["out_file"])
            if a:   # se corta a propósito tras darla: cuenta como bien
                self._add_address(a["address"], a["index"], select=True)
                res["ok"], res["error"], res["code"] = True, None, 0
            else:
                res["ok"], res["error"] = False, err or i18n.tr("compra.err.sin_direccion")
                if j.get("auto"):
                    self.auto_addr_at = time.time()
        if k == "saldos":
            lst = self._json_list(j["out_file"])
            if lst is None:
                res["ok"], res["error"] = False, err or i18n.tr("compra.err.sin_direcciones")
            else:
                self._merge_addresses(lst)
                res["ok"], res["error"], res["code"] = True, None, 0
        if code == 0 and k == "saldo":
            # «Checked Bitcoin balance», balance = "BalanceSplit { total: N SAT, spendable: N SAT, reserved: N SAT }"
            bal = tot = None
            for e in reversed(log):
                v = e["fields"].get("balance")
                if v is None:
                    continue
                m = BALANCE_RE.search(str(v))
                if m:
                    tot, bal = int(m.group(1)), int(m.group(2))
                else:
                    bal = tot = _amount_from_text(v)
                break
            if bal is None:
                res["ok"], res["error"] = False, i18n.tr("compra.err.sin_saldo")
            else:
                self.st["balance_sat"], self.st["balance_total"], self.st["balance_at"] = bal, tot, int(time.time())
        if swap_id:
            res["swap_id"] = swap_id
        if k == "retirar":
            self.release(j.get("reserve_key"))
            self.record({"kind": "btc", "ok": code == 0, "from": "compra-xmr", "address": j.get("address"),
                         "sats": j.get("sats") or 0, **({} if code == 0 else {"error": (err or f"código {code}")[:300]})})
        if k in ("compra", "reanudar", "reembolso", "retirar"):
            self.st["balance_sat"] = self.st["balance_total"] = self.st["balance_at"] = None   # ha cambiado: hay que leerlo otra vez
        in_db = bool(swap_id) and any(x["swap_id"] == swap_id for x in self.swaps(200))
        if k in LONG and swap_id and res["stopped"] and not res["paused"] and swap_id not in self.st["stopped"]:
            self.st["stopped"].append(swap_id)
        if k in LONG and in_db:
            if code == 0:
                self.st["retries"].pop(swap_id, None)
            elif not res["stopped"]:
                n, _ = self.st["retries"].get(swap_id, [0, 0])
                self.st["retries"][swap_id] = [n + 1, int(time.time())]
        relaunch = None   # una compra que se cortó antes de existir el swap: se vuelve a lanzar igual
        if k == "compra":
            o = self.st.get("order")
            if code == 0 or res["stopped"] or in_db or not o:
                self.st["order"] = None
            elif proof in PROOF_BAD:                   # a ese maker no se le compra: no se insiste
                self.st["order"], relaunch = None, "proof"
            elif not self.settings()["auto_resume"]:   # reanudar solo, desactivado en Ajustes: no se relanza
                self.st["order"], relaunch = None, "manual"
            else:
                o["fails"], o["last"] = o.get("fails", 0) + 1, int(time.time())
                if o["fails"] >= ORDER_MAX_FAILS:
                    self.st["order"], relaunch = None, "gave_up"
                else:
                    relaunch = o["fails"]
        self.st["stopped"] = self.st["stopped"][-200:]
        if k in ("direccion", "saldos") and j.get("auto"):
            self.st["last"], self.st["job"] = res, None     # las automáticas no llenan el historial
            self._save()
            return
        self.st["history"] = (self.st["history"] + [{**{k2: res.get(k2) for k2 in ("kind", "title", "started", "ended", "ok", "stopped", "paused", "swap_id", "error")},
                                                    **{k2: j.get(k2) for k2 in ("address", "sats", "peer_id", "max_price", "auto") if j.get(k2) is not None}}])[-100:]
        self.st["last"], self.st["job"] = res, None
        self._save()
        if k in ("compra", "reanudar", "reembolso", "retirar"):
            self.log_change({"compra_xmr": {k2: res[k2] for k2 in ("kind", "code", "swap_id", "error")}})
            if k in LONG and not res["stopped"]:
                s = next((x for x in self.swaps(50) if x["swap_id"] == swap_id), None) if swap_id else None
                if s and s["done"]:
                    self.notify(AT.render("compra_fin", swap=swap_id[:8], estado=s["state"]))
                elif code != 0 and in_db and self.st["retries"].get(swap_id, [0])[0] in (1, 4):
                    self.notify(AT.render("compra_cortada_auto" if self.settings()["auto_resume"] else "compra_cortada_manual",
                                          orden=res["title"], error=err or "sin mensaje"))
                elif relaunch == "proof":
                    self.notify(AT.render("compra_sin_reserva", error=err))
                elif relaunch == "manual":
                    self.notify(AT.render("compra_no_empezo_manual", error=err or "sin mensaje"))
                elif relaunch == "gave_up":
                    self.notify(AT.render("compra_abandonada", intentos=ORDER_MAX_FAILS, error=err or "sin mensaje"))
                elif relaunch in (1, 4):
                    self.notify(AT.render("compra_no_empezo_auto", error=err or "sin mensaje"))

    def _seller_proof(self, peer):
        """Estado de la última prueba de reserva vista de ese maker, o None."""
        x = next((x for x in self.st["sellers"] or [] if x.get("peer_id") == peer), None)
        return ((x or {}).get("proof") or {}).get("status")

    def _mark_proof(self, peer, code):
        """Lo que dijo la comprobación de antes de comprar pasa a la lista de makers, hasta que la búsqueda dé algo nuevo."""
        for x in self.st["sellers"] or []:
            if x.get("peer_id") == peer:
                x["proof"] = {"status": code if code in PROOF_BAD else "unchecked", "reason": None, "unspent": None}

    @staticmethod
    def _seller(x):
        def sats(k):
            v = x.get(k + "_sat")
            return v if isinstance(v, int) and not isinstance(v, bool) else _amount_from_text(x.get(k))
        return {"peer_id": str(x.get("peer_id") or ""), "multiaddr": str(x.get("multiaddr") or ""),
                "version": str(x.get("version") or "") or None,
                "price": sats("price"), "min": sats("min_quantity"), "max": sats("max_quantity"),
                "proof": _proof(x.get("reserve_proof"))}

    # -------------------------------------------------------- direcciones ---
    def _add_address(self, addr, index=None, select=False):
        """Una dirección de la herramienta entra en la lista (y en la libreta del panel); select: pasa a ser la de depósito."""
        lst = self.st["addresses"]
        a = next((x for x in lst if x["address"] == addr), None)
        if a is None:
            a = {"index": index, "address": addr, "created_at": int(time.time())}
            lst.append(a)
        elif index is not None:
            a["index"] = index
        if select:
            self.st["deposit"], self.st["deposit_at"] = addr, int(time.time())
            try:
                self.on_deposit(addr)   # a la libreta del panel, para poder enviarle BTC desde las carteras
            except Exception:  # noqa: BLE001
                pass
        return a

    def _merge_addresses(self, lst):
        """list-addresses: [{index, address, used, balance_sat}] → saldo y uso de cada una (y las que creó la herramienta sola)."""
        for x in lst:
            if not isinstance(x, dict) or not x.get("address"):
                continue
            i = x.get("index")
            a = self._add_address(str(x["address"]), i if isinstance(i, int) and not isinstance(i, bool) else None)
            a["used"] = bool(x.get("used"))
            b = x.get("balance_sat")
            a["balance_sat"] = b if isinstance(b, int) and not isinstance(b, bool) else None
        self.st["addresses"].sort(key=lambda a: (a.get("index") is None, a.get("index") or 0, a.get("created_at") or 0))
        self.st["addr_at"] = int(time.time())

    def choose_address(self, addr):
        addr = str(addr or "").strip()
        with self.lock:
            if not any(a["address"] == addr for a in self.st["addresses"]):
                raise CompraError(i18n.tr("compra.err.dir_ajena"))
            self._add_address(addr, select=True)
            self._save()
        return {"ok": True, "deposit": addr}

    def view(self):
        """La página está abierta: la búsqueda de makers sigue (o empieza) y, si no hay dirección, se crea una.
        Con el atomic_xmr apagado no se busca (ni se deja nada buscando)."""
        if self.asb_off():
            self._watch_kill()
            return
        with self.lock:
            self.wanted_until = time.time() + WATCH_IDLE
            self._reap()
            need_addr = (not self.launching and not self.st["job"] and not self.st["addresses"] and self.bin() and not self.nodes_problem("direccion")
                         and time.time() - self.auto_addr_at > AUTO_ADDR_RETRY)
        if need_addr:
            self.auto_addr_at = time.time()
            try:
                self._start("direccion", ["new-address"] + self._btc_opts(), {"auto": True})
            except CompraError:
                pass
            return
        self.watch_tick()

    # ------------------------------------------------ búsqueda de makers ---
    def merge_sellers(self, snapshot, now=None):
        """Una foto de list-sellers --watch se junta con la lista guardada (por peer_id, con primera y última vez vista)."""
        now = int(now or time.time())
        old = {x["peer_id"]: x for x in self.st["sellers"] or [] if isinstance(x, dict) and x.get("peer_id")}
        for raw in snapshot:
            if not isinstance(raw, dict):
                continue
            x = self._seller(raw)
            if not PEER_RE.match(x["peer_id"]):
                continue
            prev = old.get(x["peer_id"]) or {}
            old[x["peer_id"]] = {**x, "first_seen": prev.get("first_seen") or now, "last_seen": now}
        self.st["sellers"] = sorted((x for x in old.values() if now - (x.get("last_seen") or 0) <= SELLERS_KEEP),
                                    key=lambda x: (x.get("price") or 0))
        self.st["sellers_at"] = now

    def _sellers_view(self):
        if self.st["sellers"] is None:
            return None
        now, only = time.time(), self.settings()["only_onion_makers"]
        return [dict(x, stale=now - (x.get("last_seen") or 0) > SELLERS_STALE) for x in self.st["sellers"]
                if now - (x.get("last_seen") or 0) <= SELLERS_KEEP and (not only or is_onion(x.get("multiaddr")))]

    def _sellers_hidden(self):
        """Con «solo makers .onion», cuántos no se enseñan: los vistos en las últimas 24 h sin dirección .onion o los
        que la búsqueda en marcha dice que ha descartado, lo que sea más."""
        if not self.settings()["only_onion_makers"]:
            return 0
        now = time.time()
        seen = sum(1 for x in self.st["sellers"] or [] if now - (x.get("last_seen") or 0) <= SELLERS_KEEP and not is_onion(x.get("multiaddr")))
        running = self.wproc is not None and self.wproc.poll() is None
        return max(seen, ((self.st.get("watch") or {}).get("hidden") or 0) if running else 0)

    def _watch_view(self):
        w = self.st.get("watch") or {}
        running = self.wproc is not None and self.wproc.poll() is None
        only = self.settings()["only_onion_makers"]
        fresh = [x for x in self.st["sellers"] or [] if (not only or is_onion(x.get("multiaddr"))) and time.time() - (x.get("last_seen") or 0) <= SELLERS_STALE]
        return {"running": running, "since": w.get("since") if running else None, "updated": w.get("updated"),
                "count": len(fresh), "error": w.get("error"), "ended": w.get("ended"),
                "rendezvous": w.get("rendezvous") if running else None, "tor": w.get("tor") if running else None,
                "wanted": self.watch_wanted(), "paused": not running and bool(self.st["job"]) and self.watch_wanted(),
                "stopped": self.st.get("watch_stopped") if not running else None,
                "tor_reset": int(self.tor_reset_at) if time.time() - self.tor_reset_at < TOR_RESET_EVERY else None,
                "log": self._tail(w["log_file"], 8) if w.get("log_file") and (running or w.get("error")) else []}

    def watch_wanted(self):
        return time.time() < self.wanted_until and not self.st.get("watch_stopped")

    def watch_tick(self):
        """Arranca la búsqueda si hace falta (página mirada hace poco, nada más en marcha) o la para si ya no se mira
        (o si el atomic_xmr está apagado)."""
        if self.asb_off():
            self._watch_kill()
            return None
        with self.lock:
            self._reap()
            if self.wproc is not None and self.wproc.poll() is None:
                if self.watch_wanted():
                    return None
            else:
                if self.launching or self.st["job"] or not self.watch_wanted() or time.time() - self.w_started < WATCH_RETRY:
                    return None
                return self._watch_start()
        self._watch_kill()
        return None

    def _watch_start(self):
        b = self.bin()
        if not b or self.asb_off() or self.launching or self.nodes_problem("makers"):
            return None
        strays = self._strays()
        if any(not read_only for _, read_only in strays):    # un swap suelto de antes: se le deja solo
            return None
        if strays:      # una búsqueda de antes de reiniciarse el panel: usaría el mismo Tor. Se cierra y se arranca en la próxima vuelta
            for pid, _ in strays:
                try:
                    os.killpg(pid, signal.SIGTERM)
                except OSError:
                    pass
            return None
        self._repair_tor()
        self._check_net()
        jobs = self.dir / "registros"
        jobs.mkdir(mode=0o700, parents=True, exist_ok=True)
        jid = time.strftime("%Y%m%d-%H%M%S") + "-makers"
        out_f, log_f = jobs / f"{jid}.out", jobs / f"{jid}.log"
        cmd = self._base(b) + ["list-sellers", "--watch", "--enable-tor"] + self._rv_opts() + self._btc_opts() + self._xmr_opts()
        with open(out_f, "ab") as o, open(log_f, "ab") as e:    # «a»: se pueden vaciar mientras escribe
            os.chmod(out_f, 0o600)
            os.chmod(log_f, 0o600)
            proc = subprocess.Popen(cmd, stdout=o, stderr=e, stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(self.dir),
                                    env=self._env("makers"))
        self.wproc, self.w_started = proc, time.time()
        prev = self.st.get("watch") or {}
        self.st["watch"] = {"pid": proc.pid, "since": int(time.time()), "updated": prev.get("updated"),
                            "out_file": str(out_f), "log_file": str(log_f), "error": None, "rendezvous": None, "tor": None}
        self.st["sellers_error"] = None
        self._save()
        threading.Thread(target=self._watch_read, args=(proc, out_f, log_f), daemon=True).start()
        return {"ok": True}

    def _watch_read(self, proc, out_f, log_f):
        """Lee las líneas {"t", "sellers"} según salen y las junta; al acabar, guarda por qué."""
        pos, buf, tor_seen = 0, "", (None, time.monotonic())
        while True:
            alive = proc.poll() is None
            try:
                if os.path.getsize(out_f) < pos:     # prune_logs lo ha vaciado: se sigue desde el principio
                    pos, buf = 0, ""
                with open(out_f, "r", errors="replace") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
            except OSError:
                chunk = ""
            buf += chunk
            *lines, buf = buf.split("\n")
            snaps, rv, hidden, tor = [], None, None, None
            for line in lines:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if isinstance(o, dict) and "tor" in o:
                    tor = _tor_status(o["tor"]) or tor
                if isinstance(o, dict) and isinstance(o.get("sellers"), list):
                    snaps.append(o["sellers"])
                if isinstance(o, dict) and isinstance(o.get("hidden_makers"), int):
                    hidden = o["hidden_makers"]
                if isinstance(o, dict) and isinstance(o.get("rendezvous"), list):
                    rv = [r for r in (_rendezvous_row(x) for x in o["rendezvous"][:RENDEZVOUS_MAX]) if r]
            if tor:
                with self.lock:
                    if self.wproc is proc:
                        self.st["watch"]["tor"] = tor
                        self._save()
                if (tor["percent"], tor["ready"]) != tor_seen[0]:
                    tor_seen = ((tor["percent"], tor["ready"]), time.monotonic())
            if (alive and tor_seen[0] and not tor_seen[0][1] and time.monotonic() - tor_seen[1] > TOR_STUCK
                    and time.time() - self.tor_reset_at > TOR_RESET_EVERY):
                self.tor_broken = True
                threading.Thread(target=self._watch_kill, daemon=True).start()      # watch_tick la vuelve a arrancar
                tor_seen = (None, time.monotonic())
            if snaps or rv is not None:
                with self.lock:
                    if self.wproc is proc:
                        for sn in snaps:
                            self.merge_sellers(sn)
                        if rv is not None:
                            self.st["watch"]["rendezvous"] = rv
                        if hidden is not None:
                            self.st["watch"]["hidden"] = hidden
                        self.st["watch"]["updated"] = int(time.time())
                        self._save()
            if not alive:
                break
            time.sleep(1)
        with self.lock:
            if self.wproc is not proc:
                return
            self.wproc = None
            w = self.st.get("watch") or {}
            w["pid"], w["ended"] = None, int(time.time())
            if not w.pop("stopping", False):
                tail = self._tail(str(log_f), 200)
                err = next((e["msg"] for e in reversed(tail) if e["level"] == "ERROR"), None)
                if self._tor_damaged([e["msg"] for e in tail]):
                    self.w_started = 0       # se arregla al volver a arrancar: sin esperar
                w["error"] = err or i18n.tr("compra.err.busqueda_cortada", codigo=proc.returncode)
            self.st["watch"] = w
            self._save()

    def _watch_kill(self):
        """Para la búsqueda de makers (y espera a que la herramienta suelte sus ficheros)."""
        with self.lock:
            proc = self.wproc
            if proc is None or proc.poll() is not None:
                return False
            if self.st.get("watch"):
                self.st["watch"]["stopping"] = True
            self.w_started = 0       # parada a propósito: puede volver a arrancar en cuanto haga falta
        self._kill(proc.pid)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass
        for _ in range(50):          # el lector la da por terminada
            with self.lock:
                if self.wproc is not proc:
                    break
            time.sleep(0.1)
        return True

    def watch_stop(self):
        """«Parar»: se queda parada, también al recargar la página, en otras pestañas y al reiniciar el panel, hasta «Buscar»."""
        with self.lock:
            self.wanted_until = 0
            self.st["watch_stopped"] = int(time.time())
            self._save()
        self._watch_kill()
        return {"ok": True}

    def watch_restart(self):
        self._off_check("makers")
        with self.lock:
            self._reap()
            if self.launching or self.st["job"]:
                raise CompraError(i18n.tr("compra.err.orden_en_marcha", orden=kind_title(self.launching or self.st["job"]["kind"]))
                                  + i18n.tr("compra.err.busqueda_sigue"))
            if not self.bin():
                raise CompraError(i18n.tr("compra.err.sin_bin"))
            why = self.nodes_problem("makers")
            if why:
                raise CompraError(why)
            self.wanted_until = time.time() + WATCH_IDLE
            self.st["watch_stopped"] = None
        self._watch_kill()
        with self.lock:
            self.w_started = 0
            if self.st["job"]:
                return {"ok": True}
            return self._watch_start() or {"ok": True}

    def resume_pending(self, now=None):
        """Un paso del vigilante: si no hay orden en marcha, reanuda el swap sin terminar más antiguo que nadie haya
        detenido o, si no hay ninguno, vuelve a lanzar la compra que se cortó antes de empezar el swap; siempre con
        espera tras cada intento fallido. → resultado de act o None."""
        now = now or time.time()
        if self.asb_off():           # apagado: nada se reanuda hasta que vuelva a estar en marcha
            return None
        wait = lambda n, last: n and now - last < RESUME_BACKOFF[min(n, len(RESUME_BACKOFF)) - 1]  # noqa: E731
        sid = order = None
        drop = None
        with self.lock:
            self._reap()
            if self.st["job"] or not self.settings()["auto_resume"]:
                return None
            self._check_net()
            for sw in sorted(self.swaps(50), key=lambda x: x["started"]):
                x = sw["swap_id"]
                if sw["done"] or x in self.st["stopped"] or not UUID_RE.match(x) or wait(*self.st["retries"].get(x, [0, 0])):
                    continue
                sid = x
                break
            o = self.st.get("order")
            if not sid and o and o.get("fails") and not wait(o["fails"], o.get("last", 0)):
                bad = self._seller_proof(o.get("peer_id"))
                if self.settings()["only_onion_makers"] and not is_onion(o.get("multiaddr")):
                    drop = AT.render("compra_abandonada", intentos=o["fails"], error=i18n.tr("compra.err.maker_no_onion"))
                elif bad in PROOF_BAD:
                    drop = AT.render("compra_sin_reserva", error=i18n.tr(f"compra.err.prueba_{bad}"))
                if drop:                            # su maker ya no vale: se deja, no se compra a otro
                    self.st["order"] = None
                    self._save()
                else:
                    order = dict(o)
        if drop:
            self.notify(drop)
            return None
        why = self.nodes_problem("reanudar" if sid else "compra") if sid or order else None
        if why:                      # un swap a medias no puede quedar parado sin que nadie lo sepa
            if not self.nodes_warned:
                self.nodes_warned = True
                self.notify(AT.render("compra_sin_nodos", error=why))
            return None
        if sid or order:
            self.nodes_warned = False
        try:
            if sid:
                return self._start("reanudar", ["resume", "--swap-id", sid, "--enable-tor"] + self._btc_opts() + self._xmr_opts(),
                                   {"swap_id": sid, "auto": True})
            if order:
                return self._buy({**order, "max_price": f"{Decimal(order['max_price']) / 100_000_000:.8f}"}, auto=True)
        except CompraError:
            pass
        return None

    def prune_logs(self, now=None):
        """Limita los logs de la herramienta y de las órdenes (ver prune_logs). → bytes liberados."""
        now = now or time.time()
        with self.lock:
            self.pruned_at = now
            busy, shrink = set(), set()
            j, w = self.st.get("job"), self.st.get("watch") or {}
            if j:
                busy |= {j.get("out_file"), j.get("log_file")}
            if self.wproc is not None and self.wproc.poll() is None:
                busy |= {w.get("out_file"), w.get("log_file")}
                shrink |= {w.get("out_file"), w.get("log_file")}
        return prune_logs(self.dir, busy - {None}, shrink - {None}, now)

    def supervise(self, every=60, check=15):
        """Cada `every` s reanuda lo pendiente y mantiene la búsqueda; cada `check` s mira si el atomic_xmr se ha
        apagado (detenido a mano, caído o parado en Supervisor) para parar el atomic_btc con él."""
        last = 0
        while True:
            try:
                if self.asb_pause():
                    self.pause_all()
            except Exception:  # noqa: BLE001  (el vigilante no se para nunca)
                pass
            if time.monotonic() - last >= every or self.wake.is_set():
                self.wake.clear()
                last = time.monotonic()
                if time.time() - self.pruned_at >= LOG_PRUNE_EVERY:
                    try:
                        self.prune_logs()
                    except Exception:  # noqa: BLE001  (el vigilante no se para nunca)
                        pass
                try:
                    self.resume_pending()
                except Exception:  # noqa: BLE001  (el vigilante no se para nunca)
                    pass
                try:
                    self.watch_tick()
                except Exception:  # noqa: BLE001
                    pass
            self.wake.wait(check)

    # ------------------------------------------- junto con el atomic_xmr ---
    def at_risk(self):
        """Swaps de compra sin terminar que el panel sigue solo (no detenidos a mano), con el de la orden en marcha:
        [{swap_id, state, label}]. Son los que corren peligro si se apaga el atomic_btc mucho tiempo."""
        with self.lock:
            self._reap()
            stopped = set(self.st["stopped"])
            j = self.st.get("job") or {}
        out = [{"swap_id": s["swap_id"], "state": s["state"], "label": s.get("label")}
               for s in self.swaps(10**6) if not s["done"] and s["swap_id"] not in stopped]
        if j.get("kind") in LONG and j.get("swap_id") and not any(x["swap_id"] == j["swap_id"] for x in out):
            out.append({"swap_id": j["swap_id"], "state": None, "label": None})
        return out

    def pause_all(self):
        """El atomic_xmr se apaga: para la búsqueda de makers y la compra o reanudación en marcha. A diferencia de
        «Detener», los swaps NO quedan marcados como detenidos: al volver a encender el atomic_xmr el vigilante los
        reanuda solo. Una compra que aún no tenía swap (no hay BTC bloqueado) se cancela. Lo que solo toca el monedero
        (dirección, saldo, retirar) y un reembolso en marcha se dejan terminar. → {"watch": bool, "job": tipo o None}"""
        with self.lock:
            self.wanted_until = 0
        watch = self._watch_kill()
        with self.lock:
            self._reap()
            j = self.st["job"]
            if not j or j.get("kind") not in LONG:
                return {"watch": watch, "job": None}
            j["stopping"], j["paused"] = True, True
            self._save()
            pid, kind, proc = j["pid"], j["kind"], self.proc
        self._kill(pid)
        self._wait_exit(proc, pid)
        with self.lock:
            self._reap()
        return {"watch": watch, "job": kind}

    def _load_view(self):
        """Carga del equipo y % de CPU (de un núcleo) de la búsqueda, con el Tor que lleva dentro, desde la consulta anterior."""
        out = dict(self.load() or {}) or None
        pid = self.wproc.pid if self.wproc is not None and self.wproc.poll() is None else None
        if out and pid:
            try:
                f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                now, used = time.monotonic(), (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")
            except (OSError, ValueError, IndexError):
                return out
            prev = self.cpu_at
            if prev and prev[0] == pid and now - prev[1] < 2:      # dos pestañas a la vez: se repite el último dato
                out["btc_cpu"] = prev[3]
            else:
                pct = round(100 * (used - prev[2]) / (now - prev[1])) if prev and prev[0] == pid else None
                self.cpu_at, out["btc_cpu"] = (pid, now, used, pct), pct
        return out

    def _repair_tor(self):
        """Con el estado de Tor dañado o atascado, lo aparta (datos/<red>/tor → tor.apartado) para que la herramienta empiece
        con uno nuevo. Solo Tor: ni carteras ni swaps. No hace nada si otro proceso lo está usando."""
        if not self.tor_broken or _tool_procs(self.dir / "datos"):
            return
        self.tor_broken = False
        tor = self.dir / "datos" / ("testnet" if self.testnet() else "mainnet") / "tor"
        old = tor.with_name("tor.apartado")
        try:
            if tor.is_dir():
                if old.is_dir() and not old.is_symlink():      # el apartado anterior, también nuestro
                    shutil.rmtree(old)
                tor.rename(old)
                self.tor_reset_at = time.time()
        except OSError as e:
            print(f"atomic_btc: no se pudo apartar el estado de Tor: {e}", flush=True)

    def _tor_damaged(self, msgs):
        """¿Dice el registro que el estado de Tor está dañado? Se apunta para apartarlo antes de lanzar nada más."""
        if any(TOR_BROKEN_RE.search(m) for m in msgs) and time.time() - self.tor_reset_at > TOR_RESET_EVERY:
            self.tor_broken = True
        return self.tor_broken

    def diagnose(self):
        """Prueba en segundo plano a llegar a los puntos de encuentro (diag_rendezvous.py). El resultado sale en state().
        Con «Usar Tor para todo» o «Sólo rendezvous .onion» no se prueba sin Tor: nada sale directo."""
        with self.lock:
            if self.diag and self.diag["running"]:
                return {"ok": True}
            s = self.settings()
            addrs, direct = self.rendezvous(s)[:RENDEZVOUS_MAX], not (s["tor_all"] or s["only_onion_rendezvous"])
            self.diag = {"running": True, "t": int(time.time())}

        def work():
            res = {}
            try:
                res = DR.run(addrs, direct, self.tor_proxy())
                res["nym"] = self.nym_state()
            except Exception as e:  # noqa: BLE001  (que no se quede «probando» para siempre)
                res["error"] = str(e)[:200] or type(e).__name__
            with self.lock:
                self.diag = {"running": False, "t": int(time.time()), **res}

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True}

    def act(self, data):
        a = str(data.get("action") or "")
        if a in ("nueva_direccion", "direccion"):
            return self._start("direccion", ["new-address"] + self._btc_opts())
        if a == "elegir_direccion":
            return self.choose_address(data.get("address"))
        if a == "saldos":
            return self._start("saldos", ["list-addresses"] + self._btc_opts())
        if a == "saldo":
            return self._start("saldo", ["balance"] + self._btc_opts())
        if a in ("buscar", "makers"):
            return self.watch_restart()
        if a == "parar":
            return self.watch_stop()
        if a == "diagnostico":
            return self.diagnose()
        if a == "ajustes":
            return self.set_settings(data)
        if a == "compra":
            return self._buy(data)
        if a in ("reanudar", "reembolso"):
            sid = str(data.get("swap_id") or "").strip().lower()
            if not UUID_RE.match(sid):
                raise CompraError(i18n.tr("compra.err.swap_id"))
            if a == "reanudar":
                r = self._start("reanudar", ["resume", "--swap-id", sid, "--enable-tor"] + self._btc_opts() + self._xmr_opts(),
                                {"swap_id": sid, "auto": False})
                with self.lock:
                    if sid in self.st["stopped"]:
                        self.st["stopped"].remove(sid)
                    self.st["retries"].pop(sid, None)
                    self._save()
                return r
            return self._start("reembolso", ["cancel-and-refund", "--swap-id", sid] + self._btc_opts(), {"swap_id": sid})
        if a == "retirar":
            if not self.withdraw_enabled():
                raise CompraError(i18n.tr("compra.err.retiradas_off"))
            try:
                addr = self.validate_btc(str(data.get("address") or "").strip())
            except Exception as e:  # noqa: BLE001  (WithdrawError del panel)
                raise CompraError(str(e)) from None
            args = ["withdraw-btc", "--address", addr] + self._btc_opts()
            amt = str(data.get("amount") or "").strip()
            sats = None
            if amt:
                sats = _btc_to_sats(amt)
                if not sats:
                    raise CompraError(i18n.tr("compra.err.cantidad"))
                args += ["--amount", f"{Decimal(sats) / 100_000_000:.8f} BTC"]
            if sats is None:
                fresh = self.st["balance_at"] and time.time() - self.st["balance_at"] < BALANCE_FRESH
                if self.st["balance_sat"] is None or not fresh:
                    raise CompraError(i18n.tr("compra.err.todo_sin_saldo"))
                sats = self.st.get("balance_total") or self.st["balance_sat"]
            try:
                self.check_withdraw(addr, sats)
            except Exception as e:  # noqa: BLE001
                raise CompraError(str(e)) from None
            return self._start("retirar", args, {"address": addr, "sats": sats, "all": not amt})
        if a == "detener":
            return self.stop()
        raise CompraError(i18n.tr("comun.err.accion"))

    def _buy(self, data, auto=False):
        self._off_check("compra")
        peer = str(data.get("peer_id") or "").strip()
        if not PEER_RE.match(peer):
            raise CompraError(i18n.tr("compra.err.peer"))
        maddr = str(data.get("multiaddr") or "").strip()
        if maddr and (not maddr.startswith("/") or not maddr.endswith("/p2p/" + peer) or any(c.isspace() for c in maddr)):
            raise CompraError(i18n.tr("compra.err.maddr"))
        if self.settings()["only_onion_makers"] and not is_onion(maddr):
            raise CompraError(i18n.tr("compra.err.maker_no_onion"))
        bad = self._seller_proof(peer)
        if bad in PROOF_BAD:
            raise CompraError(i18n.tr(f"compra.err.prueba_{bad}"))
        price = str(data.get("max_price") or "").strip()
        ps = _btc_to_sats(price)
        if not ps or ps >= 100_000_000:
            raise CompraError(i18n.tr("compra.err.precio_max"))
        xmr = self.xmr_address()
        if not xmr:
            raise CompraError(i18n.tr("compra.err.sin_xmr"))
        args = ["buy-xmr", "--seller-peer-id", peer, "--receive-address", xmr, "--max-price", f"{Decimal(ps) / 100_000_000:.8f}",
                "--max-offer-difference", "2", "--no-apollo", "--enable-tor"]
        if maddr:
            args += ["--seller", maddr]
        args += self._rv_opts() + self._btc_opts() + self._xmr_opts()
        r = self._start("compra", args, {"peer_id": peer, "max_price": ps, "xmr_address": xmr, "auto": auto})
        with self.lock:   # se recuerda para volver a lanzarla si se corta antes de que exista el swap
            prev = self.st.get("order") if auto else None
            self.st["order"] = {"peer_id": peer, "multiaddr": maddr, "max_price": ps, "since": (prev or {}).get("since") or int(time.time()),
                                "fails": (prev or {}).get("fails", 0), "last": (prev or {}).get("last", 0)}
            self._save()
        if not auto:
            self.log_change({"compra_xmr": {"kind": "compra", "maker": peer, "precio_max_sat": ps, "destino": xmr}})
        return r

    def settings(self):
        saved = self.st.get("settings") or {}
        out = {k: saved.get(k, v) for k, v in SETTINGS.items()}
        try:
            out["rendezvous"] = parse_rendezvous(out["rendezvous"])
        except CompraError:          # guardado a mano y roto: los de la app oficial
            out["rendezvous"] = list(DEFAULT_RENDEZVOUS)
        for k in ("electrum", "monero"):
            try:
                out[k] = parse_nodes(k, out[k])
            except CompraError:
                out[k] = []
        out["rendezvous_default"] = out["rendezvous"] == list(DEFAULT_RENDEZVOUS)
        return out

    def settings_view(self):
        """Los ajustes para la página y el registro de cambios: los nodos Monero, sin credenciales."""
        s = self.settings()
        s["monero_login"] = [split_node(u)[0] for u in s["monero"] if split_node(u)[1]]
        s["monero"] = [split_node(u)[0] for u in s["monero"]]
        return s

    def set_settings(self, data):
        s = self.settings()
        s.pop("rendezvous_default", None)
        net = ("rendezvous", "electrum", "monero", "only_onion_rendezvous", "only_onion_makers", "tor_all")
        old = {k: s[k] for k in net}
        if data.get("rendezvous_restore"):
            s["rendezvous"] = list(DEFAULT_RENDEZVOUS)
        elif "rendezvous" in data:
            s["rendezvous"] = parse_rendezvous(data["rendezvous"])
        if "auto_resume" in data:
            s["auto_resume"] = bool(data["auto_resume"])
        for k in ("electrum", "monero"):
            if k in data:
                saved = list(s[k])
                url, login = self._asb_node() if k == "monero" else (None, None)
                if login:       # el del atomic_xmr copiado a la lista propia conserva su contraseña
                    saved.append(url.replace("://", "://" + ":".join(quote(x, safe="") for x in login.split(":", 1)) + "@", 1).rstrip("/"))
                s[k] = parse_nodes(k, data[k], saved)
        for k in ("only_onion_rendezvous", "only_onion_makers", "tor_all"):
            if k in data:
                s[k] = data[k] is True
        if not self.rendezvous(s):
            raise CompraError(i18n.tr("compra.err.sin_rv_onion"))
        try:
            if "margin_pct" in data:
                v = float(str(data["margin_pct"]).replace(",", "."))
                if not 0 <= v <= 20:
                    raise ValueError
                s["margin_pct"] = round(v, 2)
        except (TypeError, ValueError):
            raise CompraError(i18n.tr("compra.err.margen")) from None
        with self.lock:
            self.st["settings"] = s
            self._save()
        self.nodes_warned = False
        self.log_change({"compra_xmr_ajustes": self.settings_view()})
        if any(s[k] != old[k] for k in net) and self._watch_kill():    # la búsqueda en marcha usaba los de antes
            self.watch_tick()
        return {"ok": True, "settings": self.settings_view()}

    def stop(self):
        with self.lock:
            self._reap()
            j = self.st["job"]
            if not j:
                if self.st.get("order"):      # compra a la espera de volver a lanzarse: se cancela
                    self.st["order"] = None
                    self._save()
                    return {"ok": True}
                raise CompraError(i18n.tr("compra.err.sin_orden"))
            j["stopping"] = True
            if j.get("kind") in LONG and j.get("swap_id") and j["swap_id"] not in self.st["stopped"]:
                self.st["stopped"].append(j["swap_id"])
            self._save()
            pid, proc = j["pid"], self.proc
        self._kill(pid)
        self._wait_exit(proc, pid)
        with self.lock:
            self._reap()
        return {"ok": True}

