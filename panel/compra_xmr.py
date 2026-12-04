"""Comprar XMR para el ASB (reponer liquidez) con la herramienta «swap-compra».

«swap-compra» es la línea de comandos `swap` de eigenwallet 5.1.0 con un parche propio (diff en
docs/swap-compra-vs-5.1.0.diff): el `swap` oficial ya no puede comprar sin la app de escritorio, porque elegir
maker lo contesta solo la app. El parche añade `deposit-address`, `list-sellers` y `buy-xmr --seller-peer-id`,
que acepta solo la oferta de ese maker y con un precio máximo. Se compila sin la parte gráfica.

Cómo se usa desde el panel:
1. La herramienta tiene su propio monedero BTC (carpeta panel/compra-xmr, va en las copias de seguridad).
   El panel envía allí BTC desde la wallet del ASB (con las reglas de siempre de las retiradas).
2. Se buscan makers (`list-sellers`, por Tor; tarda unos 3 min y usa ~1 GB de RAM).
3. `buy-xmr` con el maker elegido, un precio máximo y como destino SIEMPRE la dirección XMR del ASB (no se
   puede poner otra desde la página). Gasta todo el saldo del monedero de la herramienta (hasta el máximo del maker).
4. Un vigilante (supervise, cada minuto) reanuda solo (`resume`) cualquier swap de la herramienta (de la red actual)
   que no haya terminado y que nadie haya detenido a propósito: tras un reinicio del panel (el proceso muere con él) o
   si la orden acabó con error (Tor, Electrum, el maker…), con esperas crecientes entre intentos. Una compra que se
   corta antes de que exista el swap (esperando a que el precio encaje) se vuelve a lanzar con el mismo maker y el
   mismo precio máximo, hasta ORDER_MAX_FAILS fallos seguidos. «Detener» marca el swap (o la orden) para que no siga
   solo; «Reanudar» quita esa marca. «Reembolsar» (`cancel-and-refund`) cuando venza el plazo.

Solo una orden a la vez: la herramienta abre su base de datos y sus monederos en exclusiva.
"""
import json
import os
import re
import signal
import sqlite3
import subprocess
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path

BIN_ENV = "ASB_PANEL_SWAP_BIN"
BIN_NAME = "swap-compra"
SELLERS_WAIT = 120          # segundos que list-sellers espera respuestas
LOG_TAIL = 40               # líneas del registro que se enseñan
PEER_RE = re.compile(r"^12D3Koo[1-9A-HJ-NP-Za-km-z]{40,52}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
LONG = ("compra", "reanudar")          # órdenes que llevan un swap en marcha
# Tiempo máximo de las órdenes cortas. deposit-address imprime la dirección y luego se queda colgado al cerrar
# la cartera Monero de vigilancia (5.1.0): se corta en cuanto la ha dado.
TIMEOUTS = {"direccion": 120, "saldo": 180, "makers": SELLERS_WAIT + 300, "retirar": 600}
RESUME_BACKOFF = (60, 300, 900, 1800)   # esperas entre reanudaciones automáticas fallidas del mismo swap
BALANCE_FRESH = 120                      # «retirar todo» exige un saldo leído hace menos de 2 min
SETTINGS = {"auto_resume": True, "margin_pct": 0.5, "sellers_wait": SELLERS_WAIT}   # Ajustes de la pestaña
ORDER_MAX_FAILS = 8                      # una compra que no llega a empezar se deja tras 8 fallos seguidos (~3 h)
BALANCE_RE = re.compile(r"total:\s*([0-9]+)\s*SAT.*?spendable:\s*([0-9]+)\s*SAT", re.I | re.S)

KINDS = {   # orden → (texto para la página, ¿cambia fondos?)
    "direccion": "Pedir dirección de depósito",
    "saldo": "Leer saldo",
    "makers": "Buscar makers",
    "compra": "Comprar XMR",
    "reanudar": "Reanudar swap",
    "reembolso": "Cancelar y reembolsar",
    "retirar": "Retirar BTC",
}


class CompraError(Exception):
    pass


def ensure_bin(here):
    """El repositorio trae la herramienta comprimida (bin/swap-compra-*.xz + .sha256). Si falta bin/swap-compra o no es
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
    """La herramienta: ASB_PANEL_SWAP_BIN, <repo>/bin/swap-compra, o swap-compra en el PATH."""
    cands = [os.environ.get(BIN_ENV), str(Path(here).parent / "bin" / BIN_NAME), str(Path.home() / "asb" / BIN_NAME),
             "/usr/local/bin/" + BIN_NAME]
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
    return BIN_NAME in cmd


class Compra:
    def __init__(self, data_dir, here, *, network, electrum_urls, monero_node, xmr_address, validate_btc=None,
                 check_withdraw=None, withdraw_enabled=None, record=None, reserve=None, release=None,
                 on_deposit=None, log_change=None, notify=None):
        """network, electrum_urls, monero_node y xmr_address son funciones: la config del ASB puede cambiar.
        validate_btc(addr) normaliza una dirección o lanza; check_withdraw(addr, sats) aplica las reglas de retirada
        del panel (libreta, límite en 24 h) a lo que sale de la herramienta hacia fuera."""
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
        self.lock = threading.RLock()
        self.proc = None
        self.st = {"job": None, "last": None, "deposit": None, "deposit_at": None, "balance_sat": None,
                   "balance_at": None, "sellers": None, "sellers_at": None, "sellers_error": None,
                   "stopped": [], "retries": {},   # swaps detenidos a propósito; {swap_id: [intentos, último]}
                   "order": None, "net": None,     # compra pendiente de volver a lanzar; red de deposit/saldo/makers
                   "history": [], "settings": {}}  # órdenes terminadas (las últimas 100); ajustes
        try:
            self.st.update(json.loads((self.dir / "estado.json").read_text()))
        except (OSError, ValueError):
            pass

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
        for u in self.electrum_urls() or []:
            out += ["--electrum-rpc", u]
        return out

    def _xmr_opts(self):
        node = self.monero_node()
        return ["--monero-node-address", node] if node and re.match(r"^https?://[^\s@/]+(:\d+)?/?$", node) else []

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
                s = out.setdefault(sid, {"swap_id": sid, "started": str(at), "state": None, "done": False})
                s["state"], s["done"], s["at"] = name, done, str(at)
        return sorted(out.values(), key=lambda s: s["started"], reverse=True)[:limit]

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
                               sellers=None, sellers_at=None, sellers_error=None, order=None)
            self.st["net"] = net
            self._save()

    def state(self):
        with self.lock:
            self._reap()
            if not self.st["job"]:
                self._check_net()
            job = dict(self.st["job"]) if self.st["job"] else None
            if job:
                job["log"] = self._tail(job["log_file"])
                job["running"] = True
            last = dict(self.st["last"]) if self.st["last"] else None
            if last and last.get("log_file"):
                last["log"] = self._tail(last["log_file"], 15)
            b = self.bin()
            return {"available": bool(b), "bin": b, "network": "testnet" if self.testnet() else "mainnet",
                    "deposit": self.st["deposit"], "balance": self.st["balance_sat"], "balance_total": self.st.get("balance_total"),
                    "balance_at": self.st["balance_at"],
                    "sellers": self.st["sellers"], "sellers_at": self.st["sellers_at"], "sellers_error": self.st["sellers_error"],
                    "job": job, "last": last, "xmr_address": self.xmr_address(), "electrum": bool(self.electrum_urls()),
                    "withdraw": bool(self.withdraw_enabled()), "order": self.st["order"],
                    "history": self.st["history"][-100:][::-1], "settings": self.settings(),
                    "data_dir": str(self.dir / "datos"), "monero_node": (self._xmr_opts() or [None, None])[1],
                    "swaps": [dict(x, paused=x["swap_id"] in self.st["stopped"],
                                   retries=self.st["retries"].get(x["swap_id"], [0])[0]) for x in self.swaps()]}

    # ----------------------------------------------------------- órdenes ---
    def _start(self, kind, args, extra=None):
        b = self.bin()
        if not b:
            raise CompraError("Falta la herramienta swap-compra en este nodo (ver Swaps → BTC → XMR)")
        if kind in ("saldo", "compra", "reanudar", "reembolso", "retirar", "makers", "direccion") and not self.electrum_urls():
            raise CompraError("El ASB no tiene servidor Electrum (sin .onion) en config.toml")
        with self.lock:
            self._reap()
            if self.st["job"]:
                raise CompraError(f"Ya hay una orden en marcha: {KINDS.get(self.st['job']['kind'], self.st['job']['kind'])}")
            self._check_net()
            jobs = self.dir / "registros"
            jobs.mkdir(mode=0o700, parents=True, exist_ok=True)
            jid = time.strftime("%Y%m%d-%H%M%S") + "-" + kind
            out_f, log_f = jobs / f"{jid}.out", jobs / f"{jid}.log"
            cmd = self._base(b) + args
            with open(out_f, "wb") as o, open(log_f, "wb") as e:
                os.chmod(out_f, 0o600)
                os.chmod(log_f, 0o600)
                self.proc = subprocess.Popen(cmd, stdout=o, stderr=e, stdin=subprocess.DEVNULL, start_new_session=True,
                                             cwd=str(self.dir))
            self.st["job"] = {"kind": kind, "title": KINDS.get(kind, kind), "pid": self.proc.pid, "started": int(time.time()),
                              "out_file": str(out_f), "log_file": str(log_f), **(extra or {})}
            if kind == "retirar":       # cuenta ya para el límite de 24 h, mientras dura
                self.st["job"]["reserve_key"] = "compra-xmr-" + jid
                self.reserve(self.st["job"]["reserve_key"], self.st["job"].get("sats") or 0)
            self._save()
            threading.Thread(target=self._wait, args=(self.proc, kind, out_f), daemon=True).start()
            return {"ok": True, "job": kind}

    def _wait(self, proc, kind, out_f):
        limit = self.settings()["sellers_wait"] + 300 if kind == "makers" else TIMEOUTS.get(kind)
        t0 = time.time()
        log_f = Path(out_f).with_suffix(".log")
        tick = 0
        while proc.poll() is None:
            if kind in LONG and tick % 10 == 0:     # cada 2 s hasta dar con él
                self._capture_swap_id(log_f)
            tick += 1
            if kind == "direccion" and self._address(out_f):
                time.sleep(1)           # ya la ha dado: no hace falta esperar a que cierre (se cuelga)
                self._kill(proc.pid)
            elif limit and time.time() - t0 > limit:
                self._kill(proc.pid)
            time.sleep(0.2)
        with self.lock:
            if self.proc is proc:
                self._finish(proc.returncode)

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
    def _address(out_f):
        try:
            for line in Path(out_f).read_text(errors="replace").splitlines():
                a = json.loads(line).get("address") if line.strip().startswith("{") else None
                if a:
                    return str(a)
        except (OSError, ValueError, AttributeError):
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
        out = ""
        try:
            out = Path(j["out_file"]).read_text(errors="replace")
        except OSError:
            pass
        log = self._tail(j["log_file"], 400)
        swap_id = j.get("swap_id") or next((e["fields"].get("swap_id") for e in log if e["fields"].get("swap_id")), None)
        err = next((e["msg"] for e in reversed(log) if e["level"] == "ERROR"), None)
        res = {"kind": j["kind"], "title": j["title"], "started": j["started"], "ended": int(time.time()), "code": code,
               "ok": code == 0, "swap_id": swap_id, "log_file": j["log_file"], "error": err if code != 0 else None,
               "stopped": bool(j.get("stopping"))}
        k = j["kind"]
        if k == "direccion":
            a = self._address(j["out_file"])
            if a:   # se corta a propósito tras darla: cuenta como bien
                self.st["deposit"], self.st["deposit_at"] = a, int(time.time())
                try:
                    self.on_deposit(a)   # a la libreta del panel, para poder enviarle BTC desde las carteras
                except Exception:  # noqa: BLE001
                    pass
                res["ok"], res["error"], res["code"] = True, None, 0
            else:
                res["ok"], res["error"] = False, err or "La herramienta no devolvió la dirección"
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
                res["ok"], res["error"] = False, "La herramienta no dio el saldo"
            else:
                self.st["balance_sat"], self.st["balance_total"], self.st["balance_at"] = bal, tot, int(time.time())
        if k == "makers":
            try:
                lst = json.loads(out.strip() or "null")
                if not isinstance(lst, list):
                    raise ValueError
                self.st["sellers"] = [self._seller(x) for x in lst if isinstance(x, dict)]
                self.st["sellers_at"], self.st["sellers_error"] = int(time.time()), None
            except ValueError:
                self.st["sellers_error"] = err or "La búsqueda no devolvió la lista de makers"
        if swap_id:
            res["swap_id"] = swap_id
        if k == "retirar":
            self.release(j.get("reserve_key"))
            self.record({"kind": "btc", "ok": code == 0, "from": "compra-xmr", "address": j.get("address"),
                         "sats": j.get("sats") or 0, **({} if code == 0 else {"error": (err or f"código {code}")[:300]})})
        if k in ("compra", "reanudar", "reembolso", "retirar"):
            self.st["balance_sat"] = self.st["balance_total"] = self.st["balance_at"] = None   # ha cambiado: hay que leerlo otra vez
        in_db = bool(swap_id) and any(x["swap_id"] == swap_id for x in self.swaps(200))
        if k in LONG and swap_id and res["stopped"] and swap_id not in self.st["stopped"]:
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
            elif not self.settings()["auto_resume"]:   # reanudar solo, desactivado en Ajustes: no se relanza
                self.st["order"], relaunch = None, "manual"
            else:
                o["fails"], o["last"] = o.get("fails", 0) + 1, int(time.time())
                if o["fails"] >= ORDER_MAX_FAILS:
                    self.st["order"], relaunch = None, "gave_up"
                else:
                    relaunch = o["fails"]
        self.st["stopped"] = self.st["stopped"][-200:]
        self.st["history"] = (self.st["history"] + [{**{k2: res.get(k2) for k2 in ("kind", "title", "started", "ended", "ok", "stopped", "swap_id", "error")},
                                                    **{k2: j.get(k2) for k2 in ("address", "sats", "peer_id", "max_price", "auto") if j.get(k2) is not None}}])[-100:]
        self.st["last"], self.st["job"] = res, None
        self._save()
        if k in ("compra", "reanudar", "reembolso", "retirar"):
            self.log_change({"compra_xmr": {k2: res[k2] for k2 in ("kind", "code", "swap_id", "error")}})
            if k in LONG and not res["stopped"]:
                s = next((x for x in self.swaps(50) if x["swap_id"] == swap_id), None) if swap_id else None
                if s and s["done"]:
                    self.notify(f"Compra de XMR: el swap {swap_id[:8]} terminó ({s['state']}).")
                elif code != 0 and in_db and self.st["retries"].get(swap_id, [0])[0] in (1, 4):
                    self.notify(f"Compra de XMR: la orden «{res['title']}» se cortó ({err or 'sin mensaje'}). "
                                + ("El panel la reanuda solo; revísalo en Swaps → BTC → XMR." if self.settings()["auto_resume"]
                                   else "Reanudar solo está desactivado: pulsa «Reanudar» en Swaps → BTC → XMR."))
                elif relaunch == "manual":
                    self.notify(f"Compra de XMR: la compra se cortó antes de empezar el swap ({err or 'sin mensaje'}). "
                                "Reanudar solo está desactivado: vuelve a lanzarla en Swaps → BTC → XMR.")
                elif relaunch == "gave_up":
                    self.notify(f"Compra de XMR: la compra no llegó a empezar tras {ORDER_MAX_FAILS} intentos ({err or 'sin mensaje'}). "
                                "El panel la deja; vuelve a lanzarla en Swaps → BTC → XMR.")
                elif relaunch in (1, 4):
                    self.notify(f"Compra de XMR: la compra se cortó antes de empezar el swap ({err or 'sin mensaje'}). "
                                "El panel la vuelve a lanzar sola con el mismo maker y precio máximo.")

    @staticmethod
    def _seller(x):
        def sats(k):
            v = x.get(k + "_sat")
            return v if isinstance(v, int) and not isinstance(v, bool) else _amount_from_text(x.get(k))
        return {"peer_id": str(x.get("peer_id") or ""), "multiaddr": str(x.get("multiaddr") or ""),
                "version": str(x.get("version") or "") or None,
                "price": sats("price"), "min": sats("min_quantity"), "max": sats("max_quantity")}

    def resume_pending(self, now=None):
        """Un paso del vigilante: si no hay orden en marcha, reanuda el swap sin terminar más antiguo que nadie haya
        detenido o, si no hay ninguno, vuelve a lanzar la compra que se cortó antes de empezar el swap; siempre con
        espera tras cada intento fallido. → resultado de act o None."""
        now = now or time.time()
        wait = lambda n, last: n and now - last < RESUME_BACKOFF[min(n, len(RESUME_BACKOFF)) - 1]  # noqa: E731
        sid = order = None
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
                order = dict(o)
        try:
            if sid:
                return self._start("reanudar", ["resume", "--swap-id", sid, "--enable-tor"] + self._btc_opts() + self._xmr_opts(),
                                   {"swap_id": sid, "auto": True})
            if order:
                return self._buy({**order, "max_price": f"{Decimal(order['max_price']) / 100_000_000:.8f}"}, auto=True)
        except CompraError:
            pass
        return None

    def supervise(self, every=60):
        while True:
            try:
                self.resume_pending()
            except Exception:  # noqa: BLE001  (el vigilante no se para nunca)
                pass
            time.sleep(every)

    def act(self, data):
        a = str(data.get("action") or "")
        if a == "direccion":
            return self._start("direccion", ["deposit-address"] + self._btc_opts())
        if a == "saldo":
            return self._start("saldo", ["balance"] + self._btc_opts())
        if a == "makers":
            return self._start("makers", ["list-sellers", "--enable-tor", "--wait-secs", str(self.settings()["sellers_wait"])] + self._btc_opts())
        if a == "ajustes":
            return self.set_settings(data)
        if a == "compra":
            return self._buy(data)
        if a in ("reanudar", "reembolso"):
            sid = str(data.get("swap_id") or "").strip().lower()
            if not UUID_RE.match(sid):
                raise CompraError("Identificador de swap no válido")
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
                raise CompraError("Las retiradas de BTC están desactivadas. Se activan en Configuración → Panel.")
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
                    raise CompraError("Cantidad no válida")
                args += ["--amount", f"{Decimal(sats) / 100_000_000:.8f} BTC"]
            if sats is None:
                fresh = self.st["balance_at"] and time.time() - self.st["balance_at"] < BALANCE_FRESH
                if self.st["balance_sat"] is None or not fresh:
                    raise CompraError("Para retirarlo todo, lee antes el saldo (botón «Leer saldo») o pon la cantidad")
                sats = self.st.get("balance_total") or self.st["balance_sat"]
            try:
                self.check_withdraw(addr, sats)
            except Exception as e:  # noqa: BLE001
                raise CompraError(str(e)) from None
            return self._start("retirar", args, {"address": addr, "sats": sats, "all": not amt})
        if a == "detener":
            return self.stop()
        raise CompraError("Acción no válida")

    def _buy(self, data, auto=False):
        peer = str(data.get("peer_id") or "").strip()
        if not PEER_RE.match(peer):
            raise CompraError("Peer ID del maker no válido")
        maddr = str(data.get("multiaddr") or "").strip()
        if maddr and (not maddr.startswith("/") or not maddr.endswith("/p2p/" + peer) or any(c.isspace() for c in maddr)):
            raise CompraError("La dirección del maker tiene que acabar en /p2p/<su peer id>")
        price = str(data.get("max_price") or "").strip()
        ps = _btc_to_sats(price)
        if not ps or ps >= 100_000_000:
            raise CompraError("Precio máximo no válido (BTC por 1 XMR, p. ej. 0.0069)")
        xmr = self.xmr_address()
        if not xmr:
            raise CompraError("No se sabe la dirección XMR del ASB (¿RPC sin configurar?)")
        args = ["buy-xmr", "--seller-peer-id", peer, "--receive-address", xmr, "--max-price", f"{Decimal(ps) / 100_000_000:.8f}",
                "--max-offer-difference", "2", "--no-apollo", "--enable-tor"]
        if maddr:
            args += ["--seller", maddr]
        args += self._btc_opts() + self._xmr_opts()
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
        return {**SETTINGS, **(self.st.get("settings") or {})}

    def set_settings(self, data):
        s = self.settings()
        if "auto_resume" in data:
            s["auto_resume"] = bool(data["auto_resume"])
        try:
            if "margin_pct" in data:
                v = float(str(data["margin_pct"]).replace(",", "."))
                if not 0 <= v <= 20:
                    raise ValueError
                s["margin_pct"] = round(v, 2)
            if "sellers_wait" in data:
                v = int(data["sellers_wait"])
                if not 30 <= v <= 600:
                    raise ValueError
                s["sellers_wait"] = v
        except (TypeError, ValueError):
            raise CompraError("Ajuste no válido (margen de 0 a 20 %, búsqueda de 30 a 600 s)") from None
        with self.lock:
            self.st["settings"] = s
            self._save()
        self.log_change({"compra_xmr_ajustes": s})
        return {"ok": True, "settings": s}

    def stop(self):
        with self.lock:
            self._reap()
            j = self.st["job"]
            if not j:
                if self.st.get("order"):      # compra a la espera de volver a lanzarse: se cancela
                    self.st["order"] = None
                    self._save()
                    return {"ok": True}
                raise CompraError("No hay ninguna orden en marcha")
            j["stopping"] = True
            if j.get("kind") in LONG and j.get("swap_id") and j["swap_id"] not in self.st["stopped"]:
                self.st["stopped"].append(j["swap_id"])
            self._save()
            pid = j["pid"]
        self._kill(pid)
        with self.lock:
            self._reap()
        return {"ok": True}

