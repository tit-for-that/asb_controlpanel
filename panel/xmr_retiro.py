"""Carteras Monero del panel: saldo y retiradas de todas (la del ASB y las minadas) con monero-wallet-rpc.

Un solo monero-wallet-rpc (paquete oficial de Monero) en 127.0.0.1, con un puerto libre y una contraseña
aleatoria (en un archivo de configuración 600 que se borra al arrancar), conectado al nodo Monero del ASB.
No descarga la cadena: cada wallet pide al nodo solo los bloques nuevos. Trabaja con COPIAS de las wallets
en panel/xmr-sync/ (700), así nunca toca los archivos del ASB ni de la colección:
- la copia se rehace si cambian las claves del original (otro .keys);
- cada pocos minutos abre una a una, sincroniza, lee el saldo y la cierra;
- para retirar: se prepara la transacción SIN enviarla (comisión real) y solo se envía al confirmar;
- para repartir: lo mismo, pero el saldo desbloqueado vuelve a la propia cartera en varias salidas iguales.
Al enviar desde la copia, el original ve el gasto cuando se confirma en un bloque.
"""
import hashlib
import http.client
import json
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

INTERVAL = 600      # cada cuánto se sincronizan las carteras de la colección
INTERVAL_ASB = 120  # y la que usa el ASB (la que cambia con cada swap)
PREP_TTL = 300      # una transacción preparada se guarda 5 minutos
LOCK_WAIT = 20      # segundos que se espera a que termine la sincronización de otra cartera
UNLOCK_CONF = 10    # Monero: una salida se puede gastar 10 bloques después del que la incluye


class XmrError(Exception):
    pass


def pending_summary(transfers):
    """Lo que aún no se puede gastar, de una respuesta de get_transfers: cada entrada confirmada pero
    bloqueada (con sus confirmaciones) y lo que sigue en el mempool. Se suman TODAS: dos depósitos
    seguidos son dos filas. → {"pool": picos en el mempool, "incoming": [{txid, amount, conf, blocks_left}]}"""
    tr = transfers or {}
    pool = sum(int(t.get("amount") or 0) for t in tr.get("pool") or [] if (t.get("type") or "pool") == "pool")
    inc = []
    for t in tr.get("in") or []:
        conf = t.get("confirmations")
        conf = int(conf) if isinstance(conf, (int, float)) else None
        locked = t.get("locked") if isinstance(t.get("locked"), bool) else (conf is not None and conf < UNLOCK_CONF)
        if not locked:
            continue
        left = max(1, UNLOCK_CONF - conf) if conf is not None else None
        inc.append({"txid": t.get("txid"), "amount": int(t.get("amount") or 0), "conf": conf, "blocks_left": left})
    inc.sort(key=lambda x: (x["blocks_left"] is None, x["blocks_left"] or 0))
    return {"pool": pool, "incoming": inc}


def find_rpc(cli_path):
    """monero-wallet-rpc: variable MONERO_WALLET_RPC o junto a monero-wallet-cli."""
    if os.environ.get("MONERO_WALLET_RPC"):
        return os.environ["MONERO_WALLET_RPC"]
    p = Path(cli_path or "").with_name("monero-wallet-rpc")
    if p.exists():
        return str(p)
    return shutil.which("monero-wallet-rpc") or str(p)


def _sha(p):
    try:
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()
    except OSError:
        return None


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _digest_post(url, body, user, password, timeout):
    """POST con autenticación digest como la de monero-wallet-rpc. La de urllib no sirve: el servidor ofrece
    a la vez MD5 y MD5-sess, y ata el reto a la conexión TCP (urllib abre otra). Aquí se responde al reto MD5
    (qop=auth) por la misma conexión."""
    u = urllib.parse.urlsplit(url)
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=timeout)
    hdr = {"Content-Type": "application/json", "Connection": "keep-alive"}
    try:
        conn.request("POST", u.path, body, hdr)
        r = conn.getresponse()
        data = r.read()
        if r.status != 401:
            if r.status != 200:
                raise XmrError(f"monero-wallet-rpc respondió HTTP {r.status}")
            return data
        chals = r.headers.get_all("WWW-Authenticate") or []
        ch = next((c for c in chals if re.search(r'algorithm="?MD5"?(,|$)', c)), None)
        if not ch:
            raise XmrError("monero-wallet-rpc pide una autenticación que el panel no conoce")
        f = dict(re.findall(r'(\w+)="?([^",]*)"?', ch[len("Digest "):]))
        md5 = lambda x: hashlib.md5(x.encode()).hexdigest()  # noqa: E731
        cnonce, nc = secrets.token_hex(8), "00000001"
        ha1, ha2 = md5(f"{user}:{f['realm']}:{password}"), md5(f"POST:{u.path}")
        resp = md5(f"{ha1}:{f['nonce']}:{nc}:{cnonce}:auth:{ha2}")
        hdr["Authorization"] = (f'Digest username="{user}", realm="{f["realm"]}", nonce="{f["nonce"]}", uri="{u.path}", '
                                f'algorithm=MD5, response="{resp}", qop=auth, nc={nc}, cnonce="{cnonce}"')
        conn.request("POST", u.path, body, hdr)
        r = conn.getresponse()
        data = r.read()
        if r.status != 200:
            raise XmrError(f"monero-wallet-rpc rechazó la autenticación (HTTP {r.status})")
        return data
    finally:
        conn.close()


class Pool:
    def __init__(self, work_dir, sources):
        """sources(): {id: {"dir": carpeta con asb-wallet(.keys), "address": esperada o None, "label": …}};
        y el nodo/binario se piden con config() → (daemon_url, daemon_login, rpc_bin, activado)."""
        self.dir = Path(work_dir)
        self.sources = sources
        self.config = None
        self.paused = False
        self.lock = threading.RLock()      # un solo uso de monero-wallet-rpc a la vez
        self.proc = self.port = self.auth = None
        self.daemon = None
        self.open_id = None
        self.state = {}                    # id -> {balance, unlocked, height, synced, error, syncing}
        self.status = {"running": False, "msg": "", "round": None}
        self.prepared = None               # {"id", "revision", "metas", "until"}
        self.wake = threading.Event()
        self.on_refresh = None             # función(wid, estado, movimientos de get_transfers) tras cada sincronización
        self._last = {}                    # wid -> hora del último intento de sincronizarla en esta ejecución
        self._force = False                # sync_now(): la próxima ronda las sincroniza todas
        self._load()

    # ---------------------------------------------------------------- estado ---
    def _load(self):
        try:
            self.state = json.loads((self.dir / "estado.json").read_text())
        except (OSError, ValueError):
            self.state = {}

    def _save(self):
        try:
            self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            (self.dir / "estado.json").write_text(json.dumps(self.state))
        except OSError:
            pass

    def snapshot(self):
        return {"wallets": {k: dict(v) for k, v in list(self.state.items())}, **self.status,
                "prepared": bool(self.prepared and self.prepared["until"] > time.time())}

    def start(self, config):
        self.config = config
        threading.Thread(target=self._loop, daemon=True).start()

    def sync_now(self):
        self._force = True
        self.wake.set()

    def sync_asb(self):
        """Que la cartera del ASB se sincronice en la próxima vuelta (un swap acaba de cambiar de estado)."""
        self._last.pop("asb", None)
        self.wake.set()

    # ------------------------------------------------------------------- RPC ---
    def call(self, method, params=None, timeout=60):
        if not self.port:
            raise XmrError("monero-wallet-rpc no está en marcha")
        body = json.dumps({"jsonrpc": "2.0", "id": "0", "method": method, "params": params or {}}).encode()
        resp = json.loads(_digest_post(f"http://127.0.0.1:{self.port}/json_rpc", body, "panel", self.auth, timeout).decode())
        if resp.get("error"):
            raise XmrError(str(resp["error"].get("message") or resp["error"])[:300])
        return resp.get("result") or {}

    def _ensure_rpc(self):
        url, login, rpc_bin, _on = self.config()
        if not url:
            raise XmrError("Hace falta un nodo Monero (daemon_url o el nodo de reserva de la página Nodo)")
        if not Path(rpc_bin).exists():
            raise XmrError("Falta monero-wallet-rpc: viene con monero-wallet-cli (Wallets → «Instalar monero-wallet-cli» en el paquete LXC, o scripts/instalar-monero-cli.sh)")
        if self.proc and self.proc.poll() is None and self.daemon == (url, login):
            return
        self._kill()
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.port, self.auth = _free_port(), secrets.token_urlsafe(24)
        host = url.split("://", 1)[-1].rstrip("/")
        conf = [f"wallet-dir={self.dir / 'w'}", f"daemon-address={host}", "rpc-bind-ip=127.0.0.1",
                f"rpc-bind-port={self.port}", f"rpc-login=panel:{self.auth}", f"log-file={self.dir / 'rpc.log'}",
                "max-log-files=2", "log-level=0", "non-interactive=1",
                # Sincronizar una cartera desde una altura antigua deja la CPU al 100 % durante mucho rato y
                # entonces el Tor del ASB no da abasto (pings de varios segundos, clientes que no llegan).
                # Se deja al menos la mitad de los núcleos libres para el ASB.
                f"max-concurrency={max(1, (os.cpu_count() or 2) // 2)}"]
        if url.startswith("https://"):
            conf.append("daemon-ssl=enabled")
        if login:
            conf.append(f"daemon-login={login}")
        (self.dir / "w").mkdir(mode=0o700, exist_ok=True)
        cf = self.dir / "rpc.conf"
        fd = os.open(cf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(conf) + "\n")
        # Con la prioridad más baja: el ASB y su Tor van primero.
        nice = shutil.which("nice")
        cmd = ([nice, "-n", "19"] if nice else []) + [rpc_bin, "--config-file", str(cf)]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     stdin=subprocess.DEVNULL, cwd=self.dir, start_new_session=True)
        try:
            t = time.time()
            while time.time() - t < 90:
                if self.proc.poll() is not None:
                    raise XmrError("monero-wallet-rpc no arrancó: " + self._log_tail())
                try:
                    self.call("get_version", timeout=5)
                    break
                except XmrError:
                    raise
                except Exception:  # noqa: BLE001
                    time.sleep(1)
            else:
                raise XmrError("monero-wallet-rpc no responde")
        finally:
            cf.unlink(missing_ok=True)  # ya leído: no dejar contraseñas en disco
        self.daemon, self.open_id = (url, login), None

    def _log_tail(self):
        try:
            return " ".join((self.dir / "rpc.log").read_text(errors="replace").splitlines()[-3:])[-300:] or "sin detalles"
        except OSError:
            return "sin detalles"

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.call("stop_wallet", timeout=20)
                self.proc.wait(20)
            except Exception:  # noqa: BLE001
                self.proc.terminate()
                try:
                    self.proc.wait(10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
        self.proc = self.port = self.auth = None
        self.open_id = None

    def restart(self):
        """Corta la sincronización en curso sin esperar al candado (un refresh puede durar una hora): mata
        monero-wallet-rpc; la ronda en marcha falla, y la siguiente lo arranca de nuevo y copia los archivos."""
        p = self.proc
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        self.wake.set()

    def forget(self, wid):
        """La cartera `wid` ha cambiado (el ASB usa otra wallet): borra sus saldos guardados y corta la
        sincronización en curso para que la siguiente ronda copie y sincronice la nueva."""
        self.state[wid] = {}
        self._last.pop(wid, None)
        if self.prepared and self.prepared.get("id") == wid:
            self.prepared = None    # una retirada revisada con la cartera anterior ya no vale
        self._save()
        self.restart()

    def stop(self):
        with self.lock:
            self._kill()
            self.status.update(running=False)

    # ------------------------------------------------------- copias y abrir ---
    def _copy(self, wid, src):
        w = self.dir / "w"
        w.mkdir(mode=0o700, parents=True, exist_ok=True)
        keys, cache = w / f"{wid}.keys", w / wid
        if not (Path(src) / "asb-wallet.keys").exists():
            raise XmrError("No tiene archivos de wallet (asb-wallet.keys)")
        if _sha(Path(src) / "asb-wallet.keys") != _sha(keys):
            # Otra cartera (p. ej. el ASB cambió de wallet): fuera la caché y los saldos de la anterior.
            # (_open ya la ha cerrado antes de llamar aquí.)
            self.state[wid] = {}
            self._save()
            cache.unlink(missing_ok=True)
            shutil.copy2(Path(src) / "asb-wallet.keys", keys)
            os.chmod(keys, 0o600)
            if (Path(src) / "asb-wallet").exists():
                shutil.copy2(Path(src) / "asb-wallet", cache)
                os.chmod(cache, 0o600)

    def _open(self, wid, src, expected=None):
        if self.open_id == wid and _sha(Path(src) / "asb-wallet.keys") == _sha(self.dir / "w" / f"{wid}.keys"):
            return
        if self.open_id:
            try:
                self.call("close_wallet", {"autosave_current": True}, timeout=120)
            except Exception:  # noqa: BLE001
                pass
            self.open_id = None
        self._copy(wid, src)
        try:
            self.call("open_wallet", {"filename": wid, "password": ""}, timeout=300)
        except XmrError:
            # caché copiada mientras se escribía: se abre solo con las claves y se rehace
            (self.dir / "w" / wid).unlink(missing_ok=True)
            self.call("open_wallet", {"filename": wid, "password": ""}, timeout=300)
        self.open_id = wid
        addr = self.call("get_address", {"account_index": 0}).get("address")
        st = self.state.setdefault(wid, {})
        if addr and st.get("address") != addr:
            # saldos de otra cartera, o guardados sin dirección por una versión anterior: no valen para esta
            self.state[wid] = st = {}
        if addr:
            st["address"] = addr
        if expected and addr and addr != expected:
            self.call("close_wallet", {}, timeout=60)
            self.open_id = None
            raise XmrError("La copia no corresponde a la dirección esperada")

    def _refresh(self, wid, timeout=3600):
        st = self.state.setdefault(wid, {})
        st["syncing"] = True
        try:
            self.call("refresh", {}, timeout=timeout)
            b = self.call("get_balance", {"account_index": 0})
            h = self.call("get_height").get("height")
            st.update(balance=int(b.get("balance", 0)), unlocked=int(b.get("unlocked_balance", 0)), height=h,
                      synced=int(time.time()), error=None)
            self._last[wid] = time.time()
            try:
                tr = self.call("get_transfers", {"in": True, "out": True, "pending": True, "pool": True, "failed": True,
                                                 "account_index": 0, "all_accounts": False}, timeout=120)
            except Exception:  # noqa: BLE001
                tr = None
            if tr is not None:
                ps = pending_summary(tr)
                st.update(pool=ps["pool"], incoming=ps["incoming"][:20])
            else:
                st.update(pool=None, incoming=None)   # sin movimientos no se sabe qué hay pendiente
            if self.on_refresh:
                try:
                    self.on_refresh(wid, dict(st), tr)
                except Exception:  # noqa: BLE001
                    pass
            try:
                self.call("store", {}, timeout=120)
            except Exception:  # noqa: BLE001
                pass
        finally:
            st["syncing"] = False
            self._save()

    # ------------------------------------------------------------ sincronizar ---
    def _loop(self):
        time.sleep(15)
        while True:
            try:
                self.round()
            except Exception as e:  # noqa: BLE001
                self.status.update(msg=str(e)[:300])
            self.wake.wait(INTERVAL_ASB)
            self.wake.clear()

    def _due(self, wid, force):
        """La del ASB cada INTERVAL_ASB; las demás cada INTERVAL (o todas si se pidió sincronizar ya)."""
        return force or time.time() - self._last.get(wid, 0) >= (INTERVAL_ASB if wid == "asb" else INTERVAL) - 5

    def round(self, force=None):
        _url, _login, _bin, on = self.config()
        srcs = self.sources()
        for k in [k for k in self.state if k not in srcs]:
            self.state.pop(k, None)
        if not on or not srcs:
            self.stop()
            self.status.update(msg="" if on else "desactivada")
            return
        with self.lock:
            if self.paused or (self.prepared and self.prepared["until"] > time.time()):
                return  # hay una retirada a medias: no se cambia de wallet
            self.prepared = None
            self._ensure_rpc()
            self.status.update(running=True, msg="", round=int(time.time()))
        if force is None:
            force, self._force = self._force, False
        for wid, s in srcs.items():
            if not self._due(wid, force):
                continue
            with self.lock:
                if self.paused or (self.prepared and self.prepared["until"] > time.time()):
                    return
                self._last[wid] = time.time()
                try:
                    self._ensure_rpc()
                    self._open(wid, s["dir"], s.get("address"))
                    self._refresh(wid)
                except Exception as e:  # noqa: BLE001
                    self.state.setdefault(wid, {}).update(error=str(e)[:200], syncing=False)
                    self._save()
        with self.lock:
            if self.open_id and not self.prepared:
                try:
                    self.call("close_wallet", {"autosave_current": True}, timeout=120)
                except Exception:  # noqa: BLE001
                    pass
                self.open_id = None

    # ------------------------------------------------------ preparar y enviar ---
    def prepare_tx(self, wid, address, atomic):
        """Construye la transacción sin enviarla. atomic=None: todo el saldo desbloqueado (sweep_all)."""
        srcs = self.sources()
        if wid not in srcs:
            raise XmrError("Cartera Monero desconocida")
        if not self.lock.acquire(timeout=LOCK_WAIT):
            raise XmrError("se está sincronizando otra cartera Monero; vuelve a pulsar Revisar en un minuto")
        try:
            return self._prepare_locked(wid, srcs, address, atomic)
        finally:
            self.lock.release()

    def prepare_split(self, wid, parts):
        """Reparte todo el saldo desbloqueado en `parts` salidas iguales a la dirección principal de la
        propia cartera (sweep_all con outputs). La dirección la da la cartera, nunca quien lo pide."""
        srcs = self.sources()
        if wid not in srcs:
            raise XmrError("Cartera Monero desconocida")
        if not self.lock.acquire(timeout=LOCK_WAIT):
            raise XmrError("se está sincronizando otra cartera Monero; vuelve a pulsar Revisar en un minuto")
        try:
            return self._prepare_locked(wid, srcs, None, None, parts)
        finally:
            self.lock.release()

    def _outputs(self):
        """(salidas desbloqueadas, salidas aún bloqueadas) sin gastar de la cartera abierta, o (None, None)."""
        try:
            ts = self.call("incoming_transfers", {"transfer_type": "available", "account_index": 0}).get("transfers") or []
        except XmrError:
            return None, None
        free = sum(1 for t in ts if t.get("unlocked"))
        return free, len(ts) - free

    def _prepare_locked(self, wid, srcs, address, atomic, parts=None):
        if self.paused:
            raise XmrError("Sincronización Monero en pausa por restauración")
        self._ensure_rpc()
        self._open(wid, srcs[wid]["dir"], srcs[wid].get("address"))
        self._refresh(wid, timeout=900)
        extra = {}
        if parts:
            address = self.call("get_address", {"account_index": 0}).get("address")
            if not address:
                raise XmrError("no se pudo leer la dirección de la cartera")
            free, locked = self._outputs()
            extra = {"address": address, "outputs_free": free, "outputs_locked": locked}
        if atomic is None:
            r = self.call("sweep_all", {"address": address, "account_index": 0, "do_not_relay": True, "get_tx_metadata": True,
                                        # repartir: todas las subdirecciones de la cuenta (sin esto, sweep_all
                                        # coge solo una al azar)
                                        **({"outputs": parts, "subaddr_indices_all": True} if parts else {})}, timeout=300)
            amounts, fees, metas = r.get("amount_list", []), r.get("fee_list", []), r.get("tx_metadata_list", [])
        else:
            r = self.call("transfer", {"destinations": [{"amount": atomic, "address": address}], "account_index": 0,
                                       "do_not_relay": True, "get_tx_metadata": True}, timeout=300)
            amounts, fees, metas = [r.get("amount", 0)], [r.get("fee", 0)], [r.get("tx_metadata")]
        if not metas or not all(metas):
            raise XmrError("monero-wallet-rpc no devolvió la transacción preparada")
        revision = secrets.token_urlsafe(16)
        self.prepared = {"id": wid, "revision": revision, "metas": metas, "until": time.time() + PREP_TTL,
                         "address": self.state.get(wid, {}).get("address")}
        st = self.state.get(wid, {})
        return {"revision": revision, "amount": sum(amounts), "amounts": list(amounts), "fee": sum(fees), "count": len(metas),
                "balance": st.get("balance"), "unlocked": st.get("unlocked"), **extra}

    def relay(self, wid, revision):
        srcs = self.sources()
        with self.lock:
            p = self.prepared
            if not p or p["id"] != wid or p["revision"] != revision or p["until"] < time.time():
                raise XmrError("La transacción preparada ha caducado: vuelve a revisar")
            self.prepared = None
            self._ensure_rpc()
            self._open(wid, srcs[wid]["dir"], srcs[wid].get("address"))
            if p.get("address") and self.state.get(wid, {}).get("address") != p["address"]:
                raise XmrError("La cartera ha cambiado desde que se revisó la transacción: vuelve a revisar")
            out = [self.call("relay_tx", {"hex": m}, timeout=120).get("tx_hash") for m in p["metas"]]
            try:
                self._refresh(wid, timeout=300)
            except Exception:  # noqa: BLE001
                pass
            return out

    def drop_prepared(self, revision):
        with self.lock:
            if self.prepared and self.prepared["revision"] == revision:
                self.prepared = None
