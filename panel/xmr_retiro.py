"""Retirar XMR de la wallet del ASB con monero-wallet-rpc (paquete oficial de Monero), sin parar el ASB.

El ASB no tiene orden para enviar XMR y su wallet está abierta mientras funciona, así que el panel usa
SU PROPIA COPIA de esa wallet (mismas claves) en panel/xmr-retiro/:
- se copia la primera vez y cada vez que cambia la wallet del ASB (otro .keys);
- se abre con monero-wallet-rpc solo en 127.0.0.1, con un puerto libre y una contraseña aleatoria;
  las contraseñas van en un archivo de configuración (600), nunca en la línea de comandos;
- se sincroniza con el nodo del ASB, se prepara la transacción SIN enviarla (comisión real) y solo se
  envía al confirmar;
- se cierra al terminar o tras 15 minutos sin uso.
Al enviar desde la copia, la wallet del ASB ve el gasto en cuanto se confirma en un bloque.
"""
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

IDLE_SECS = 900


class XmrError(Exception):
    pass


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


class Session:
    def __init__(self, work_dir):
        self.dir = Path(work_dir)
        self.lock = threading.RLock()
        self.proc = None
        self.port = None
        self.auth = None
        self.state = "cerrada"   # cerrada | preparando | lista | error
        self.msg = ""
        self.started = None
        self.used = 0
        self.balance = None
        self.unlocked = None
        self.address = None
        self.height = None
        threading.Thread(target=self._reaper, daemon=True).start()

    # ------------------------------------------------------------------ RPC ---
    def call(self, method, params=None, timeout=60):
        if not self.port:
            raise XmrError("La wallet no está abierta")
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        base = f"http://127.0.0.1:{self.port}"
        mgr.add_password(None, base, "panel", self.auth)
        op = urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(mgr))
        body = json.dumps({"jsonrpc": "2.0", "id": "0", "method": method, "params": params or {}}).encode()
        req = urllib.request.Request(base + "/json_rpc", data=body, headers={"Content-Type": "application/json"})
        with op.open(req, timeout=timeout) as r:
            resp = json.loads(r.read().decode())
        if resp.get("error"):
            raise XmrError(str(resp["error"].get("message") or resp["error"])[:300])
        return resp.get("result") or {}

    # ------------------------------------------------------------- estado ---
    def status(self):
        with self.lock:
            return {"state": self.state, "msg": self.msg, "since": self.started,
                    "balance": self.balance, "unlocked": self.unlocked, "height": self.height,
                    "address": self.address, "idle_left": max(0, int(IDLE_SECS - (time.time() - self.used))) if self.state == "lista" else None}

    def _reaper(self):
        while True:
            time.sleep(30)
            with self.lock:
                if self.proc and time.time() - self.used > IDLE_SECS:
                    self.close("cerrada por inactividad")

    # ------------------------------------------------------------- abrir ---
    def open(self, live_dir, daemon_url, daemon_login, rpc_bin, expected_address=None):
        """Empieza a preparar la wallet en segundo plano (copiar, abrir, sincronizar)."""
        with self.lock:
            if self.state in ("preparando", "lista"):
                self.used = time.time()
                return self.status()
            if not Path(rpc_bin).exists():
                raise XmrError("No encuentro monero-wallet-rpc. Se instala con scripts/instalar-monero-cli.sh (viene en el paquete oficial de Monero).")
            if not (Path(live_dir) / "asb-wallet.keys").exists():
                raise XmrError("No encuentro la wallet Monero del ASB (asb-wallet.keys)")
            self.state, self.msg, self.started, self.used = "preparando", "copiando la wallet del ASB…", int(time.time()), time.time()
            self.balance = self.unlocked = self.height = None
        threading.Thread(target=self._prepare, args=(Path(live_dir), daemon_url, daemon_login, rpc_bin, expected_address), daemon=True).start()
        return self.status()

    def _prepare(self, live, daemon_url, daemon_login, rpc_bin, expected):
        try:
            self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.dir, 0o700)
            w = self.dir / "asb-wallet"
            if _sha(live / "asb-wallet.keys") != _sha(self.dir / "asb-wallet.keys"):
                for f in ("asb-wallet", "asb-wallet.keys"):
                    (self.dir / f).unlink(missing_ok=True)
                    if (live / f).exists():
                        shutil.copy2(live / f, self.dir / f)
                        os.chmod(self.dir / f, 0o600)
            for attempt in (1, 2):
                self._spawn(w, daemon_url, daemon_login, rpc_bin)
                if self._wait_ready():
                    (self.dir / "rpc.conf").unlink(missing_ok=True)  # ya leído: no dejar contraseñas en disco
                    break
                self._kill()
                if attempt == 1 and (self.dir / "asb-wallet").exists():
                    # caché dañada (copiada mientras el ASB la escribía): se abre solo con las claves y se rehace
                    (self.dir / "asb-wallet").unlink()
                    with self.lock:
                        self.msg = "la caché copiada no sirve; se reconstruye desde las claves (tarda más)…"
                    continue
                raise XmrError("monero-wallet-rpc no arrancó: " + self._log_tail())
            addr = self.call("get_address", {"account_index": 0}).get("address")
            if expected and addr and addr != expected:
                raise XmrError("La copia no corresponde a la wallet actual del ASB; vuelve a abrirla")
            with self.lock:
                self.address = addr
                self.msg = "sincronizando con el nodo… (la primera vez puede tardar varios minutos)"
            self.call("refresh", {}, timeout=3600)
            self._read_balance()
            self.call("store", {}, timeout=120)
            with self.lock:
                self.state, self.msg, self.used = "lista", "", time.time()
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self._kill()
                self.state, self.msg = "error", str(e)[:300]

    def _spawn(self, wallet, daemon_url, daemon_login, rpc_bin):
        self.port, self.auth = _free_port(), secrets.token_urlsafe(24)
        host = daemon_url.split("://", 1)[-1].rstrip("/")
        conf = [f"wallet-file={wallet}", "password=", f"daemon-address={host}", "rpc-bind-ip=127.0.0.1",
                f"rpc-bind-port={self.port}", f"rpc-login=panel:{self.auth}", f"log-file={self.dir / 'rpc.log'}",
                "max-log-files=2", "log-level=0", "non-interactive=1"]
        if daemon_url.startswith("https://"):
            conf.append("daemon-ssl=enabled")
        if daemon_login:
            conf.append(f"daemon-login={daemon_login}")
        cf = self.dir / "rpc.conf"
        fd = os.open(cf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(conf) + "\n")
        self.proc = subprocess.Popen([rpc_bin, "--config-file", str(cf)], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, cwd=self.dir, start_new_session=True)

    def _wait_ready(self, secs=90):
        t = time.time()
        while time.time() - t < secs:
            if self.proc.poll() is not None:
                return False
            try:
                self.call("get_version", timeout=5)
                return True
            except Exception:  # noqa: BLE001
                time.sleep(1)
        return False

    def _log_tail(self):
        try:
            return " ".join((self.dir / "rpc.log").read_text(errors="replace").splitlines()[-3:])[-300:] or "sin detalles"
        except OSError:
            return "sin detalles"

    def _read_balance(self):
        b = self.call("get_balance", {"account_index": 0})
        h = self.call("get_height").get("height")
        with self.lock:
            self.balance, self.unlocked, self.height = int(b.get("balance", 0)), int(b.get("unlocked_balance", 0)), h

    # --------------------------------------------------- preparar y enviar ---
    def prepare_tx(self, address, atomic):
        """Construye la transacción sin enviarla. atomic=None: todo el saldo desbloqueado (sweep_all)."""
        with self.lock:
            if self.state != "lista":
                raise XmrError("La wallet no está lista todavía")
            self.used = time.time()
        self.call("refresh", {}, timeout=600)
        self._read_balance()
        if atomic is None:
            r = self.call("sweep_all", {"address": address, "account_index": 0, "do_not_relay": True, "get_tx_metadata": True}, timeout=300)
            amounts, fees, metas, hashes = r.get("amount_list", []), r.get("fee_list", []), r.get("tx_metadata_list", []), r.get("tx_hash_list", [])
        else:
            r = self.call("transfer", {"destinations": [{"amount": atomic, "address": address}], "account_index": 0,
                                       "do_not_relay": True, "get_tx_metadata": True}, timeout=300)
            amounts, fees, metas, hashes = [r.get("amount", 0)], [r.get("fee", 0)], [r.get("tx_metadata")], [r.get("tx_hash")]
        if not metas or not all(metas):
            raise XmrError("monero-wallet-rpc no devolvió la transacción preparada")
        return {"amount": sum(amounts), "fee": sum(fees), "metas": metas, "hashes": hashes, "count": len(metas)}

    def relay(self, metas):
        with self.lock:
            if self.state != "lista":
                raise XmrError("La wallet se cerró: vuelve a abrirla y a revisar")
            self.used = time.time()
        out = []
        for m in metas:
            out.append(self.call("relay_tx", {"hex": m}, timeout=120).get("tx_hash"))
        try:
            self.call("store", {}, timeout=120)
        except Exception:  # noqa: BLE001
            pass
        return out

    # ------------------------------------------------------------- cerrar ---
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
        self.proc, self.port, self.auth = None, None, None
        try:
            (self.dir / "rpc.conf").unlink(missing_ok=True)
        except OSError:
            pass

    def close(self, why=""):
        with self.lock:
            self._kill()
            self.state, self.msg = "cerrada", why
            self.balance = self.unlocked = None
        return self.status()
