"""Base de datos propia del panel (panel/datos.sqlite, 600): lo que el panel va viendo se queda guardado.

- swaps: cada swap que ha dado el asb, con sus cantidades, precio, txid y el último estado. Se guardan
  aunque el asb deje de darlos (otra base de datos, cambio de wallet…): son el historial del maker.
- swap_events: cada cambio de estado de un swap, con la hora en que el panel lo vio.
- balances: saldo de cada cartera cuando cambia (y al menos una vez por hora), para ver su evolución.
- txs: movimientos de cada cartera (entradas y salidas, comisión, altura, hora).
- swap_prices: precio de BTC y XMR en euros cuando el panel vio cada swap nuevo (swap_detalle.py).
- swap_chain: las tx BTC de cada swap (bloqueo, cobro, cancelación, reembolso, castigo) con su bloque (swap_detalle.py).

Las carteras van por su dirección («xmr:<dirección>»), no por su sitio en el panel: si el asb cambia de
wallet, el historial de cada una sigue siendo suyo. La interna BTC del asb es «btc:asb».
Nunca se guardan claves, semillas ni tx_key.
"""
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
create table if not exists swaps (
    swap_id text primary key, start_date text, state text, completed integer,
    btc_amount integer, xmr_amount integer, exchange_rate integer, btc_redeem_fee integer,
    btc_lock_txid text, btc_redeem_txid text, btc_punish_txid text, btc_redeem_address text, peer_id text,
    xmr_lock_txid text, xmr_lock_sent integer, first_seen integer, updated integer, last_seen integer, raw text);
create table if not exists swap_events (
    id integer primary key autoincrement, swap_id text not null, at integer not null, state text);
create index if not exists swap_events_swap on swap_events(swap_id, id);
create table if not exists balances (
    id integer primary key autoincrement, at integer not null, wallet text not null, kind text not null,
    balance integer, unlocked integer);
create index if not exists balances_wallet on balances(wallet, at);
create table if not exists txs (
    wallet text not null, kind text not null, txid text not null, direction text not null,
    amount integer, fee integer, height integer, time integer, status text, address text,
    first_seen integer, updated integer, primary key (wallet, txid, direction));
create index if not exists txs_wallet on txs(wallet, time);
create table if not exists meta (k text primary key, v text);
create table if not exists rawtx (txid text primary key, hex text not null);
create table if not exists prices (
    coin text not null, at integer not null, price real not null, market_cap real, volume real, primary key (coin, at));
create table if not exists swap_prices (
    swap_id text primary key, at integer not null, btc_eur real not null, xmr_eur real not null,
    btc_at integer not null, xmr_at integer not null);
create table if not exists swap_chain (
    swap_id text primary key, data text not null, checked integer not null, settled integer not null default 0);
"""
SWAP_FIELDS = ("start_date", "state", "completed", "btc_amount", "xmr_amount", "exchange_rate", "btc_redeem_fee",
               "btc_lock_txid", "btc_redeem_txid", "btc_punish_txid", "btc_redeem_address", "peer_id")
BALANCE_EVERY = 3600     # aunque no cambie, un punto por hora
SEEN_EVERY = 3600        # un swap que no cambia solo se reescribe (last_seen) una vez por hora
TXS_MAX = 2000           # movimientos que se devuelven por cartera
_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{1,2}):(\d{1,2})")


def date_key(v):
    """Fecha de inicio de un swap («2026-12-03 9:05:03.1 +00:00:00», ISO…) → tupla ordenable (la hora puede
    venir sin cero delante, así que el texto no se puede ordenar tal cual)."""
    m = _DATE.search(str(v or ""))
    return tuple(int(x) for x in m.groups()) if m else ()


def _int(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return None


def _txt(v, n=200):
    return None if v is None else str(v)[:n]


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self._db = None
        self.closed = False

    def db(self):
        if self.closed:
            raise sqlite3.OperationalError("la base de datos del panel está cerrada (restauración en curso)")
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            new = not self.path.exists()
            if new:
                os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600))
            c = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("pragma journal_mode=wal")
            c.executescript(SCHEMA)
            c.commit()
            self._db = c
        return self._db

    def close(self):
        with self.lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def shutdown(self):
        """Antes de restaurar una copia de seguridad: todo al archivo principal, se cierra (SQLite borra el -wal)
        y no se vuelve a abrir hasta reopen(). Así el -wal de esta base de datos no se aplica a la restaurada."""
        with self.lock:
            self.closed = True
            if self._db is not None:
                try:
                    self._db.execute("pragma wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
                self._db.close()
                self._db = None

    def reopen(self):
        self.closed = False

    def checkpoint(self):
        """Pasa el -wal al archivo principal (antes de una copia de seguridad)."""
        try:
            with self.lock:
                self.db().execute("pragma wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass

    # ------------------------------------------------------------------ meta ---
    def set_meta(self, k, v):
        with self.lock:
            c = self.db()
            c.execute("insert into meta (k, v) values (?, ?) on conflict(k) do update set v = excluded.v", (k, json.dumps(v)))
            c.commit()

    def meta(self, k, default=None):
        with self.lock:
            r = self.db().execute("select v from meta where k = ?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    # ----------------------------------------------------------------- swaps ---
    def save_swaps(self, swaps, xmr_txids=None, now=None):
        """Guarda lo que da get_swaps. → [(swap_id, estado anterior o None, estado nuevo)] de los que cambian."""
        now = int(now or time.time())
        xmr_txids = xmr_txids or {}
        changes = []
        with self.lock:
            c = self.db()
            for s in swaps or []:
                if not isinstance(s, dict):
                    continue
                sid = _txt(s.get("swap_id") or s.get("id"), 80)
                if not sid:
                    continue
                vals = {k: (_int(s.get(k)) if k in ("completed", "btc_amount", "xmr_amount", "exchange_rate", "btc_redeem_fee")
                            else _txt(s.get(k), 300)) for k in SWAP_FIELDS}
                x = xmr_txids.get(sid) or {}
                old = c.execute("select * from swaps where swap_id = ?", (sid,)).fetchone()
                xtx = _txt(x.get("txid"), 64) or (old["xmr_lock_txid"] if old else None)
                xsent = int(bool(x.get("sent"))) if x.get("txid") else (old["xmr_lock_sent"] if old else None)
                new_raw = {k: v for k, v in s.items() if v is not None and k != "_panel"}
                if old is None:
                    raw = json.dumps(new_raw, ensure_ascii=False, default=str)[:20000]
                    c.execute(f"insert into swaps (swap_id, {', '.join(SWAP_FIELDS)}, xmr_lock_txid, xmr_lock_sent, first_seen, updated, last_seen, raw) "
                              f"values (?, {', '.join('?' for _ in SWAP_FIELDS)}, ?, ?, ?, ?, ?, ?)",
                              (sid, *vals.values(), xtx, xsent, now, now, now, raw))
                else:
                    # Lo que esta fuente no da se conserva: la base de datos del asb (cuando el RPC no responde) no
                    # tiene los txid BTC ni la dirección de cobro, y no por eso se pierden. La fecha de inicio no cambia.
                    vals = {k: (v if v is not None else old[k]) for k, v in vals.items()}
                    vals["start_date"] = old["start_date"] or vals["start_date"]
                    try:
                        prev = json.loads(old["raw"] or "{}")
                    except ValueError:
                        prev = {}
                    raw = json.dumps({**(prev if isinstance(prev, dict) else {}), **new_raw, "start_date": vals["start_date"]},
                                     ensure_ascii=False, default=str)[:20000]
                    changed = old["state"] != vals["state"]
                    same = (all(old[k] == vals[k] for k in SWAP_FIELDS) and old["raw"] == raw
                            and old["xmr_lock_txid"] == xtx and old["xmr_lock_sent"] == xsent)
                    if same and now - (old["last_seen"] or 0) < SEEN_EVERY:
                        continue   # nada nuevo: no se reescribe (cada 15 s serían escrituras sin fin en el disco)
                    c.execute(f"update swaps set {', '.join(k + ' = ?' for k in SWAP_FIELDS)}, xmr_lock_txid = ?, xmr_lock_sent = ?, "
                              "last_seen = ?, raw = ?" + (", updated = ?" if changed else "") + " where swap_id = ?",
                              (*vals.values(), xtx, xsent, now, raw, *((now,) if changed else ()), sid))
                if old is None or old["state"] != vals["state"]:
                    c.execute("insert into swap_events (swap_id, at, state) values (?, ?, ?)", (sid, now, vals["state"]))
                    changes.append((sid, old["state"] if old else None, vals["state"]))
            c.commit()
        return changes

    def swaps(self):
        """Todos los swaps guardados, con lo que dio el asb la última vez (raw) más lo guardado por el panel."""
        with self.lock:
            c = self.db()
            rows = c.execute("select * from swaps").fetchall()
            ev = {}
            for r in c.execute("select swap_id, at, state from swap_events order by id"):
                ev.setdefault(r["swap_id"], []).append({"at": r["at"], "state": r["state"]})
        out = []
        for r in rows:
            try:
                s = json.loads(r["raw"] or "{}")
            except ValueError:
                s = {}
            s.update({k: r[k] for k in ("swap_id", *SWAP_FIELDS) if r[k] is not None})
            s["_panel"] = {"first_seen": r["first_seen"], "updated": r["updated"], "last_seen": r["last_seen"],
                           "xmr_lock_txid": r["xmr_lock_txid"], "xmr_lock_sent": None if r["xmr_lock_sent"] is None else bool(r["xmr_lock_sent"]),
                           "events": ev.get(r["swap_id"], [])}
            out.append(s)
        out.sort(key=lambda s: (date_key(s.get("start_date")), s["_panel"]["first_seen"] or 0), reverse=True)
        return out

    # -------------------------------------------------------------- balances ---
    def save_balance(self, wallet, kind, balance, unlocked=None, now=None):
        """Apunta el saldo si cambió o si hace más de una hora del último punto. → True si se apuntó."""
        balance, unlocked = _int(balance), _int(unlocked)
        if not wallet or balance is None:
            return False
        now = int(now or time.time())
        with self.lock:
            c = self.db()
            last = c.execute("select at, balance, unlocked from balances where wallet = ? order by id desc limit 1", (wallet,)).fetchone()
            if last and last["balance"] == balance and last["unlocked"] == unlocked and now - last["at"] < BALANCE_EVERY:
                return False
            c.execute("insert into balances (at, wallet, kind, balance, unlocked) values (?, ?, ?, ?, ?)",
                      (now, wallet, kind, balance, unlocked))
            c.commit()
        return True

    def last_balance(self, wallet):
        with self.lock:
            r = self.db().execute("select at, balance, unlocked from balances where wallet = ? order by id desc limit 1", (wallet,)).fetchone()
        return dict(r) if r else None

    def balances(self, wallet, since=0):
        with self.lock:
            rows = self.db().execute("select at, balance, unlocked from balances where wallet = ? and at >= ? order by at",
                                     (wallet, int(since))).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------- transacciones BTC en crudo ---
    def raw_get(self, txid):
        with self.lock:
            r = self.db().execute("select hex from rawtx where txid = ?", (txid,)).fetchone()
        return r[0] if r else None

    def raw_put(self, txid, hexstr):
        if not isinstance(hexstr, str) or len(hexstr) > 2_000_000:
            return
        with self.lock:
            c = self.db()
            c.execute("insert or ignore into rawtx (txid, hex) values (?, ?)", (txid, hexstr))
            c.commit()

    # ------------------------------------------------------------------- txs ---
    def save_txs(self, wallet, kind, txs, now=None):
        """txs: [{txid, direction («in»/«out»), amount, fee, height, time, status, address}]. → cuántos nuevos."""
        now = int(now or time.time())
        new = 0
        with self.lock:
            c = self.db()
            for t in txs or []:
                txid, d = _txt(t.get("txid"), 100), t.get("direction")
                if not txid or d not in ("in", "out"):
                    continue
                cur = c.execute("insert into txs (wallet, kind, txid, direction, amount, fee, height, time, status, address, first_seen, updated) "
                                "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) on conflict(wallet, txid, direction) do nothing",
                                (wallet, kind, txid, d, _int(t.get("amount")), _int(t.get("fee")), _int(t.get("height")),
                                 _int(t.get("time")), _txt(t.get("status"), 20), _txt(t.get("address"), 200), now, now))
                if cur.rowcount:
                    new += 1
                else:
                    c.execute("update txs set amount = coalesce(?, amount), fee = coalesce(?, fee), height = coalesce(?, height), "
                              "time = coalesce(?, time), status = coalesce(?, status), updated = ? "
                              "where wallet = ? and txid = ? and direction = ?",
                              (_int(t.get("amount")), _int(t.get("fee")), _int(t.get("height")), _int(t.get("time")),
                               _txt(t.get("status"), 20), now, wallet, txid, d))
            c.commit()
        return new

    def prune_unconfirmed(self, wallet, keep):
        """Quita los movimientos sin confirmar que ya no aparecen (sustituidos con RBF, expulsados del mempool o
        gastados dos veces). keep: los txid que se acaban de ver. → cuántos se quitaron."""
        keep = {str(t) for t in keep or ()}
        with self.lock:
            c = self.db()
            gone = [r[0] for r in c.execute("select txid from txs where wallet = ? and status in ('pool', 'pending')", (wallet,))
                    if r[0] not in keep]
            for t in gone:
                c.execute("delete from txs where wallet = ? and txid = ? and status in ('pool', 'pending')", (wallet, t))
            c.commit()
        return len(gone)

    # --------------------------------------------------------------- precios ---
    def save_prices(self, coin, points):
        """points: [(hora, precio, capitalización, volumen)]. Un precio por moneda y segundo (el último gana)."""
        rows = [(coin, *r) for r in _price_rows(points)]
        if not rows:
            return 0
        with self.lock:
            c = self.db()
            c.executemany("insert into prices (coin, at, price, market_cap, volume) values (?, ?, ?, ?, ?) "
                          "on conflict(coin, at) do update set price = excluded.price, "
                          "market_cap = coalesce(excluded.market_cap, market_cap), volume = coalesce(excluded.volume, volume)", rows)
            c.commit()
        return len(rows)

    def prices(self, coin, since=0, bucket=1):
        """[[inicio del tramo, precio medio]] desde `since`, en tramos de `bucket` segundos (para que una serie de
        años no mande cientos de miles de puntos). Los tramos son los mismos para todas las monedas."""
        bucket = max(1, int(bucket))
        with self.lock:
            rows = self.db().execute("select (at / ?) * ? as b, avg(price) from prices where coin = ? and at >= ? group by b order by b",
                                     (bucket, bucket, coin, int(since))).fetchall()
        return [[r[0], r[1]] for r in rows]

    def price_last(self):
        with self.lock:
            r = self.db().execute("select max(at) from prices").fetchone()
        return r[0] if r else None

    def price_first(self):
        with self.lock:
            r = self.db().execute("select min(at) from prices").fetchone()
        return r[0] if r else None

    def price_latest(self, coin):
        """(hora, precio) del último precio guardado de esa moneda, o None."""
        with self.lock:
            r = self.db().execute("select at, price from prices where coin = ? order by at desc limit 1", (coin,)).fetchone()
        return (r[0], r[1]) if r else None

    def price_near(self, coin, at, window):
        """(hora, precio) del punto del historial más cercano a `at`, como mucho a `window` segundos, o None."""
        at = int(at)
        with self.lock:
            c = self.db()
            rows = [c.execute("select at, price from prices where coin = ? and at <= ? and at >= ? order by at desc limit 1",
                              (coin, at, at - window)).fetchone(),
                    c.execute("select at, price from prices where coin = ? and at > ? and at <= ? order by at limit 1",
                              (coin, at, at + window)).fetchone()]
        rows = [r for r in rows if r]
        if not rows:
            return None
        r = min(rows, key=lambda r: abs(r[0] - at))
        return (r[0], r[1])

    # ------------------------------------------------- detalle de los swaps ---
    def save_swap_price(self, swap_id, at, btc_eur, xmr_eur, btc_at, xmr_at):
        """El precio del momento de un swap: se guarda una vez y no se cambia."""
        with self.lock:
            c = self.db()
            c.execute("insert or ignore into swap_prices (swap_id, at, btc_eur, xmr_eur, btc_at, xmr_at) values (?, ?, ?, ?, ?, ?)",
                      (str(swap_id)[:80], int(at), float(btc_eur), float(xmr_eur), int(btc_at), int(xmr_at)))
            c.commit()

    def swap_prices(self):
        with self.lock:
            rows = self.db().execute("select * from swap_prices").fetchall()
        return {r["swap_id"]: dict(r) for r in rows}

    def save_swap_chain(self, swap_id, chain, checked, settled):
        data = json.dumps(chain or [], separators=(",", ":"))[:20000]
        with self.lock:
            c = self.db()
            c.execute("insert into swap_chain (swap_id, data, checked, settled) values (?, ?, ?, ?) on conflict(swap_id) do update set "
                      "data = excluded.data, checked = excluded.checked, settled = excluded.settled",
                      (str(swap_id)[:80], data, int(checked), int(bool(settled))))
            c.commit()

    def swap_chains(self):
        """{swap_id: {"data": [...], "checked", "settled"}}"""
        with self.lock:
            rows = self.db().execute("select * from swap_chain").fetchall()
        out = {}
        for r in rows:
            try:
                data = json.loads(r["data"])
            except ValueError:
                data = []
            out[r["swap_id"]] = {"data": data if isinstance(data, list) else [], "checked": r["checked"], "settled": bool(r["settled"])}
        return out

    def tx_info(self, kind, txid):
        """{"height", "time", "fee"} de una transacción de cualquier cartera de ese tipo, o None."""
        with self.lock:
            r = self.db().execute("select max(height) as height, min(coalesce(time, first_seen)) as time, max(fee) as fee "
                                  "from txs where kind = ? and txid = ?", (kind, str(txid or ""))).fetchone()
        if not r or (r["height"] is None and r["time"] is None):
            return None
        return {"height": r["height"] if isinstance(r["height"], int) and r["height"] > 0 else None, "time": r["time"], "fee": r["fee"]}

    def tx_height(self, kind, txid):
        """Bloque de una transacción (de cualquier cartera de ese tipo) o None si aún no tiene."""
        with self.lock:
            r = self.db().execute("select max(height) from txs where kind = ? and txid = ?", (kind, str(txid or ""))).fetchone()
        return r[0] if r and isinstance(r[0], int) else None

    # ---------------------------------------------------------- contabilidad ---
    def all_txs(self):
        """Los movimientos de todas las carteras."""
        with self.lock:
            rows = self.db().execute("select wallet, kind, txid, direction, amount, fee, height, time, status, first_seen from txs").fetchall()
        return [dict(r) for r in rows]

    def balance_wallets(self):
        with self.lock:
            return [r[0] for r in self.db().execute("select distinct wallet from balances")]

    def balance_at(self, wallet, at):
        """El último saldo apuntado hasta ese momento, o None si aún no había ninguno."""
        with self.lock:
            r = self.db().execute("select balance from balances where wallet = ? and at <= ? order by at desc, id desc limit 1",
                                  (wallet, int(at))).fetchone()
        return r[0] if r else None

    def balance_first(self, wallet):
        with self.lock:
            r = self.db().execute("select at, balance from balances where wallet = ? order by at, id limit 1", (wallet,)).fetchone()
        return dict(r) if r else None

    def txs(self, wallet, limit=TXS_MAX):
        with self.lock:
            rows = self.db().execute("select txid, direction, amount, fee, height, time, status, address, first_seen from txs "
                                     "where wallet = ? order by coalesce(time, first_seen) desc limit ?", (wallet, int(limit))).fetchall()
        return [dict(r) for r in rows]


def _price_rows(points):
    for p in points or []:
        try:
            t, price = int(p[0]), float(p[1])
        except (TypeError, ValueError, IndexError):
            continue
        if price > 0:
            yield t, price, *(float(v) if isinstance(v, (int, float)) else None for v in (list(p[2:4]) + [None, None])[:2])


def xmr_transfers(result):
    """Respuesta de get_transfers (monero-wallet-rpc) → filas de txs."""
    out = []
    for key, status in (("in", "ok"), ("out", "ok"), ("pending", "pending"), ("pool", "pool"), ("failed", "failed")):
        for t in (result or {}).get(key) or []:
            kind = t.get("type") or key
            d = "out" if kind in ("out", "pending", "failed") else "in"
            out.append({"txid": t.get("txid"), "direction": d, "amount": t.get("amount"), "fee": t.get("fee") if d == "out" else None,
                        "height": t.get("height") or None, "time": t.get("timestamp") or None, "status": status,
                        "address": t.get("address") if d == "in" else None})
    return out


# ----------------------------------------------------- web de la .onion ---
# Cada petición a la web pública (Red → Onion website). Va en su propio archivo (panel/web-visitas.sqlite) y con su
# propio candado: lo escribe cualquiera desde Tor, así que si alguien inunda la web no frena ni engorda datos.sqlite
# (ni las copias de seguridad). Por Tor no llega ninguna IP: todo viene del asb por 127.0.0.1.
VISITS_SCHEMA = """
create table if not exists web_visits (
    id integer primary key autoincrement, at integer not null, visitor text, new integer, method text, path text,
    status integer, bytes integer, ms integer, lang text, browser text, os text, ua text, accept_language text, note text);
create index if not exists web_visits_at on web_visits(at);
create index if not exists web_visits_visitor on web_visits(visitor, at);
"""
VISIT_FIELDS = ("at", "visitor", "new", "method", "path", "status", "bytes", "ms", "lang", "browser", "os", "ua",
                "accept_language", "note")
VISIT_LIMITS = {"ua": 300, "path": 200, "accept_language": 100}   # el resto lo pone el panel y es corto
VISITS_MAX = 200_000     # tope de filas (unos 100 MB como mucho): si se pasa, se borran las más antiguas
# una visita = la página servida (sin errores, envíos ni HEAD), o pedida con la web desactivada (web_off)
VISIT_VIEW = "method = 'GET' and (status = 200 or note = 'web_off')"


class Visits:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self._db = None

    def db(self):
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT, 0o600))
            c = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("pragma journal_mode=wal")
            c.executescript(VISITS_SCHEMA)
            c.commit()
            self._db = c
        return self._db

    def _read(self):
        """Conexión de solo lectura para cada consulta: con WAL lee mientras se escribe, sin coger el candado
        (así un resumen lento de muchas filas no hace esperar a la web)."""
        with self.lock:
            self.db()   # que exista el archivo con su tabla
        c = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    def close(self):
        with self.lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def save(self, v):
        """Apunta una petición. v: dict con los campos de VISIT_FIELDS (los textos se recortan)."""
        row = [int(v.get("at") or time.time())]
        for k in VISIT_FIELDS[1:]:
            x = v.get(k)
            row.append(_int(x) if k in ("new", "status", "bytes", "ms") else _txt(x, VISIT_LIMITS.get(k, 60)))
        with self.lock:
            c = self.db()
            cur = c.execute(f"insert into web_visits ({', '.join(VISIT_FIELDS)}) values ({', '.join('?' * len(VISIT_FIELDS))})", row)
            if cur.lastrowid % 1000 == 0:
                c.execute("delete from web_visits where id <= ?", (cur.lastrowid - VISITS_MAX,))
            c.commit()

    def stats(self, since=0, top=8):
        """Resumen desde `since`: visitas, visitantes únicos, nuevos, mensajes, por día, navegadores, sistemas e idiomas."""
        since = int(since)
        c = self._read()
        try:
            q = lambda sql, *a: c.execute(sql, (since, *a))  # noqa: E731
            t = q("select count(*), sum(" + VISIT_VIEW + "), count(distinct case when " + VISIT_VIEW + " then visitor end), "
                  "count(distinct case when " + VISIT_VIEW + " and new = 1 then visitor end), "
                  "sum(note = 'contact_sent'), sum(status >= 400 and coalesce(note, '') != 'web_off'), sum(" + VISIT_VIEW + " and browser like 'Bot%') "
                  "from web_visits where at >= ?").fetchone()
            daily = q("select date(at, 'unixepoch', 'localtime') as d, count(*), count(distinct visitor) from web_visits "
                      "where at >= ? and " + VISIT_VIEW + " group by d order by d").fetchall()
            tops = {}
            for col in ("browser", "os", "lang"):
                tops[col] = [[r[0] or "—", r[1], r[2]] for r in q(
                    f"select {col}, count(*), count(distinct visitor) from web_visits where at >= ? and " + VISIT_VIEW +
                    f" group by {col} order by 2 desc limit ?", top)]
            first = c.execute("select at from web_visits order by id limit 1").fetchone()
        finally:
            c.close()
        return {"requests": t[0] or 0, "views": t[1] or 0, "uniques": t[2] or 0, "new": t[3] or 0, "messages": t[4] or 0,
                "errors": t[5] or 0, "bots": t[6] or 0, "first_ever": first[0] if first else None,
                "daily": [[r[0], r[1], r[2]] for r in daily], **tops}

    def rows(self, since=0, visitor=None, limit=50, offset=0):
        """Registro de peticiones (más recientes primero) → (filas, total)."""
        where, args = "at >= ?", [int(since)]
        if visitor:
            where += " and visitor = ?"
            args.append(visitor)
        c = self._read()
        try:
            total = c.execute(f"select count(*) from web_visits where {where}", args).fetchone()[0]
            rows = c.execute(f"select id, {', '.join(VISIT_FIELDS)} from web_visits where {where} "
                             "order by id desc limit ? offset ?", (*args, int(limit), int(offset))).fetchall()
        finally:
            c.close()
        return [dict(r) for r in rows], total
