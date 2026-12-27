"""Swaps → Contabilidad: el libro de movimientos de todas las carteras del panel, con sus swaps, y el resumen de un periodo.

Todo sale de lo que el panel ya guarda en datos.sqlite (movimientos, swaps, cadena de cada swap y precios) y, para las
compras, de las bases de datos del atomic_btc (solo lectura). No pregunta nada a internet, no escribe en ninguna cartera
y nunca lee ni guarda claves: de cada estado de un swap solo se sacan cantidades, fechas y el nombre del estado.

Tipos de fila:
- ingreso / retirada: lo que entra de fuera o sale fuera.
- interna: de una cartera propia a otra (la misma transacción sale en las dos). No cuenta como ingreso ni como salida.
- venta: swap XMR → BTC de un cliente (sale XMR, entra BTC).   - compra: swap BTC → XMR (sale BTC, entra XMR).
- reembolso: un swap cancelado (lo que salió y lo que volvió).   - castigo: el cliente no siguió, o el maker cobró sin dar XMR.
- deposito: el depósito anti-spam retenido o devuelto.   - comision: una transacción que solo mueve fondos dentro de su cartera.

Cómo se enlaza una transacción con su swap: por el txid (la cadena de swap_chain, el bloqueo de XMR) o siguiendo las
entradas de la transacción. Lo que no lo permite (el XMR que llega de una compra, el que vuelve de un reembolso y el
que salió en una venta antigua, sin su txid guardado) va por importe y fecha: esas filas llevan «guess».

Cantidades en satoshis y piconeros. Una fila «virtual» completa el swap cuando la otra parte está en una cartera que el
panel no sigue: no cuenta en los saldos. Un importe sin precio no vale 0: no se suma y se cuenta aparte («sin precio»).

Resultado neto = margen de los swaps ± depósitos y castigos − comisiones. Los ingresos y retiradas no son ganancia ni
pérdida, y tampoco se cuenta lo que sube o baja el precio de lo guardado.
"""
import csv
import io
import json
import sqlite3
import time

import i18n
import pasos as PASOS
import recogida as RC
import swap_detalle as SD
import swap_stats as SST

PRESETS = {"7d": 7 * 86400, "30d": 30 * 86400, "1y": 365 * 86400}
TIPOS = ("ingreso", "retirada", "interna", "venta", "compra", "reembolso", "castigo", "deposito", "comision")
UNIT = {"btc": 10 ** 8, "xmr": 10 ** 12}
PAGE = 50
PRICE_FRESH = 3600                       # un precio a más de 1 h del movimiento es aproximado («≈»)
XMR_SLACK = 20_000_000_000               # 0,02 XMR: lo que puede costar recoger el XMR de un swap
BTC_SLACK = 200_000                      # 0,002 BTC: comisiones de la cancelación y el reembolso
LINK_AFTER = 6 * 3600                    # el cobro de un swap se ve, como mucho, 6 h después de terminar
OTHER = "otra"                           # una cartera que el panel no sigue


# ---------------------------------------------------------------- atomic_btc ---
def bdk_txs(db):
    """Cartera BTC del atomic_btc, de su propia base de datos → (saldo, movimientos, {txid: hex}), sin preguntar a nadie."""
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
    try:
        own = {bytes(r[0]) for r in c.execute("select spk from bdk_descriptor_derived_spks")}
        anchors = {t: (h, at) for t, h, at in c.execute("select txid, block_height, confirmation_time from bdk_anchors")}
        raws = {}
        for txid, raw, seen, evicted in c.execute("select txid, raw_tx, last_seen, last_evicted from bdk_txs where raw_tx is not null"):
            if txid in anchors or (seen or 0) > (evicted or 0):
                raws[txid] = bytes(raw).hex()
        prev = {(t, n): (v, bytes(s)) for t, n, v, s in c.execute("select txid, vout, value, script from bdk_txouts")}
    finally:
        c.close()
    parsed = {t: RC.parse_tx(h) for t, h in raws.items()}
    for t, p in parsed.items():
        prev.update({(t, n): out for n, out in enumerate(p["vout"])})
    out, spent = [], set()
    for t, p in parsed.items():
        ins = [prev.get(x) for x in p["vin"]]
        spent.update(p["vin"])
        got = sum(v for v, s in p["vout"] if s in own)
        paid = sum(x[0] for x in ins if x and x[1] in own)
        fee = sum(x[0] for x in ins) - sum(v for v, _s in p["vout"]) if paid and all(ins) else None
        height, at = anchors.get(t, (None, None))
        out.append({"txid": t, "direction": "in" if got >= paid else "out", "amount": abs(got - paid) - (0 if got >= paid else fee or 0),
                    "fee": fee, "height": height, "time": at if at and at > 0 else None, "status": "ok" if height else "pool"})
    balance = sum(v for t, p in parsed.items() for n, (v, s) in enumerate(p["vout"]) if s in own and (t, n) not in spent)
    return balance, out, raws


def _amount(body, key):
    """Una cantidad del estado de un swap, esté en él o un nivel más abajo (state3, state…). Nada más se lee de ahí."""
    for d in [body] + [v for v in (body or {}).values() if isinstance(v, dict)] if isinstance(body, dict) else []:
        v = d.get(key)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            return v
    return None


def bob_swaps(db):
    """Compras del atomic_btc → [{"id", "t", "end", "state", "done", "btc", "xmr", "deposit"}]."""
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
    try:
        rows = c.execute("select swap_id, entered_at, state from swap_states order by id").fetchall()
    finally:
        c.close()
    out = {}
    for sid, at, raw in rows:
        try:
            state = json.loads(raw or "{}").get("Bob")
        except (ValueError, AttributeError):
            continue
        name, body = next(iter(state.items())) if isinstance(state, dict) and state else (state, None)
        done = name == "Done"
        if done:
            name, body = next(iter(body.items())) if isinstance(body, dict) and body else (body, None)
        s = out.setdefault(sid, {"id": sid, "t": PASOS.epoch(at), "btc": None, "xmr": None, "deposit": None})
        s.update(state=name if isinstance(name, str) else None, done=done, end=PASOS.epoch(at))
        for field, key in (("btc", "btc_amount"), ("xmr", "xmr"), ("deposit", "btc_amnesty_amount")):
            v = _amount(body, key)
            s[field] = v if v is not None else s[field]
    return list(out.values())


# --------------------------------------------------------------------- swaps ---
def _sale(s, row, chain):
    """Un swap de cliente, con lo que hace falta. row: SST.swap_row (precio y resultado)."""
    P = s.get("_panel") or {}
    ids = {e["kind"]: e["txid"] for e in chain or [] if e.get("txid") and not e.get("missing")}
    ids.setdefault("redeem", s.get("btc_redeem_txid"))
    ids.setdefault("punish", s.get("btc_punish_txid"))
    price = {"btc": row["btc_eur"], "xmr": row["xmr_eur"], "approx": row["approx"]} if row["btc_eur"] else None
    return {"id": row["swap_id"], "side": "venta", "t": row["t"], "end": row["t"] + row["dur"] if row["dur"] is not None else P.get("updated") or row["t"],
            "outcome": row["outcome"], "btc": row["btc"], "xmr": row["xmr"], "redeem_fee": row["fee"], "price": price,
            "lock": P.get("xmr_lock_txid") if P.get("xmr_lock_sent") else None, "ids": ids}


def _buy(store, s):
    outcome = SST.outcome(s["state"], s["done"])
    if s["state"] in ("BtcReclaimConfirmed", "BtcPartiallyRefunded"):
        outcome = "reembolso" if s["done"] else "en_curso"
    p = SD.price_for(store, {"start_date": s["t"]})
    return {"id": s["id"], "side": "compra", "t": s["t"], "end": s["end"] or s["t"], "outcome": outcome, "btc": s["btc"], "xmr": s["xmr"],
            "price": {"btc": p["btc_eur"], "xmr": p["xmr_eur"], "approx": p["approx"]} if p else None,
            "deposit": s["deposit"], "lost_deposit": s["done"] and s["state"] in ("BtcWithheld", "BtcPartiallyRefunded"),
            "recovered": s["done"] and s["state"] in ("BtcReclaimConfirmed", "BtcMercyConfirmed")}


def _parents(store, txid):
    raw = store.raw_get(txid)
    return [p for p, _n in RC.parse_tx(raw)["vin"]] if raw else []


# --------------------------------------------------------------------- libro ---
class Ledger:
    """Todas las filas, de siempre. compras: bob_swaps(); labels: {cartera: nombre}; skip: carteras repetidas en otra."""

    def __init__(self, store, compras=(), labels=None, skip=()):
        self.store, self.labels = store, labels or {}
        self._prices = {}
        chains = store.swap_chains()
        saved = store.swap_prices()
        self.swaps = []
        for s in store.swaps():
            row = SST.swap_row(s, SD.price_for(store, s, saved.get(s.get("swap_id"))))
            if row["t"]:
                self.swaps.append(_sale(s, row, (chains.get(s["swap_id"]) or {}).get("data")))
        self.swaps += [_buy(store, s) for s in compras if s["t"]]
        self.rows = []
        self.txs = [t for t in store.all_txs() if t["wallet"] not in skip and t["status"] != "failed" and t["amount"] is not None]
        self.wallets = sorted({t["wallet"] for t in self.txs} | {w for w in store.balance_wallets() if w not in skip})
        self._build()

    def label(self, wallet):
        if wallet in self.labels:
            return self.labels[wallet]
        if wallet == OTHER:
            return i18n.tr("conta.cartera.otra")
        kind, _, rest = wallet.partition(":")
        if rest.startswith("asb"):
            return i18n.tr("conta.cartera.asb_anterior")
        if rest.startswith("compra"):
            return i18n.tr("conta.cartera.compra_anterior")
        return f"{kind.upper()} {rest[:8]}…{rest[-6:]}" if len(rest) > 16 else rest

    def price(self, coin, t):
        """(precio en €, ¿aproximado?) de esa moneda en ese momento, o (None, False)."""
        k = (coin, int(t) // 60)
        if k not in self._prices:
            p = self.store.price_near(coin, t, SD.PRICE_APPROX)
            self._prices[k] = (p[1], abs(p[0] - t) > PRICE_FRESH) if p else (None, False)
        return self._prices[k]

    def add(self, tipo, coin, d, amount, t, wallet, *, fee=None, tx=None, swap=None, **extra):
        price, approx = self.price(coin, t)
        if swap and swap["price"]:
            price, approx = swap["price"][coin], bool(swap["price"]["approx"])
        val = lambda v: v / UNIT[coin] * price if v is not None and price is not None else None  # noqa: E731
        self.rows.append({"t": int(t), "tipo": tipo, "coin": coin, "dir": d, "amount": amount, "fee": fee, "wallet": wallet,
                          "price": price, "approx": approx, "eur": val(amount), "fee_eur": val(fee),
                          "txid": tx["txid"] if tx else extra.pop("txid", None), "pending": bool(tx) and tx["status"] in ("pool", "pending"),
                          "swap": swap["id"] if swap else None, "side": swap["side"] if swap else None,
                          "virtual": False, "guess": False, "extra": None, **extra})
        return self.rows[-1]

    def _build(self):
        group = {}
        for t in self.txs:
            t["t"] = t["time"] or t["first_seen"]
            group.setdefault((t["kind"], t["txid"]), []).append(t)
        roles = self._roles(group)
        legs = {}
        for key, txs in group.items():
            if key in roles:
                swap, role, guess = roles[key]
                for tx in txs:
                    legs.setdefault((swap["side"], swap["id"]), set()).add((role, tx["direction"]))
                    self._swap_row(tx, swap, role, guess)
            else:
                self._plain(txs)
        for s in self.swaps:
            self._complete(s, legs.get((s["side"], s["id"]), set()))
        self.rows.sort(key=lambda r: (r["t"], r["txid"] or "", r["dir"]), reverse=True)

    def _roles(self, group):
        """{(moneda, txid): (swap, papel, ¿por importe y fecha?)}"""
        roles = {}
        for s in (s for s in self.swaps if s["side"] == "venta"):
            if s["lock"]:
                roles[("xmr", s["lock"])] = (s, "lock", False)
            for kind in ("redeem", "punish", "amnesty"):
                if s["ids"].get(kind):
                    roles[("btc", s["ids"][kind])] = (s, kind, False)
        buys = [s for s in self.swaps if s["side"] == "compra"]
        tool = [(k, t) for k, ts in group.items() for t in ts if t["wallet"].startswith("btc:compra")]
        locks = {}
        for s in buys:
            best = self._nearest([(k, t) for k, t in tool if t["direction"] == "out" and k not in roles and self._locks(t, s["btc"])],
                                 s["t"], s["t"] - 3600, s["t"] + 86400)
            if best:
                roles[best] = (s, "lock", False)
                locks[best[1]] = s
        for k, t in tool:
            if t["direction"] == "in" and k not in roles:
                s, depth = self._refund_of(t["txid"], locks)
                if s:
                    roles[k] = (s, "deposit" if depth > 2 else "refund", False)
        # Lo que no se puede seguir por el txid: importe y fecha, solo entre lo que no es una transferencia interna
        single = [(k, ts[0]) for k, ts in group.items() if k not in roles and len(ts) == 1]
        free, sent = ([x for x in single if x[1]["direction"] == d] for d in ("in", "out"))
        for s in self.swaps:       # ventas de antes de que el panel guardara el txid del bloqueo de XMR
            if s["side"] == "venta" and not s["lock"] and s["xmr"] and s["outcome"] in ("completado", "reembolso", "castigo"):
                k = self._nearest([(k, t) for k, t in sent if k not in roles and k[0] == "xmr" and s["xmr"] <= t["amount"] <= s["xmr"] + XMR_SLACK],
                                  s["t"], s["t"], s["end"])
                if k:
                    roles[k] = (s, "lock", True)
        for s in sorted(self.swaps, key=lambda s: s["t"]):
            if s["side"] == "compra" and s["outcome"] == "reembolso" and s["btc"] and not any(r[0] is s and r[1] == "refund" for r in roles.values()):
                back = s["btc"] - (s["deposit"] or 0)
                self._guess(roles, free, s, "refund", lambda k, t: t["wallet"].startswith("btc:compra") and back - BTC_SLACK <= t["amount"] <= s["btc"])
            if s["side"] == "compra" and s["deposit"] and s["recovered"] and not any(r[0] is s and r[1] == "deposit" for r in roles.values()):
                self._guess(roles, free, s, "deposit", lambda k, t: t["wallet"].startswith("btc:compra") and s["deposit"] - BTC_SLACK <= t["amount"] <= s["deposit"])
            wants = s["outcome"] == ("completado" if s["side"] == "compra" else "reembolso")
            if wants and s["xmr"] and (s["side"] == "compra" or any(r[0] is s and r[1] == "lock" for r in roles.values())):
                self._guess(roles, free, s, "redeem" if s["side"] == "compra" else "refund",
                            lambda k, t: k[0] == "xmr" and s["xmr"] - XMR_SLACK <= t["amount"] <= s["xmr"])
        return roles

    @staticmethod
    def _nearest(found, at, since, until):
        found = [(abs(t["t"] - at), k) for k, t in found if since <= t["t"] <= until]
        return min(found)[1] if found else None

    def _guess(self, roles, free, s, role, fits):
        k = self._nearest([(k, t) for k, t in free if k not in roles and fits(k, t)], s["end"], s["t"], s["end"] + LINK_AFTER)
        if k:
            roles[k] = (s, role, True)

    def _locks(self, tx, btc):
        """¿Bloquea esa transacción el BTC de una compra? Una salida P2WSH de esa cantidad exacta."""
        raw = self.store.raw_get(tx["txid"])
        return bool(raw and btc) and any(v == btc and SD._p2wsh(s) for v, s in RC.parse_tx(raw)["vout"])

    def _refund_of(self, txid, locks):
        """Sube por las entradas hasta un bloqueo: 1 reembolso anticipado, 2 (cancelación) reembolso, 3 depósito."""
        level = [txid]
        for depth in range(1, 4):
            level = [p for t in level for p in _parents(self.store, t)]
            hit = next((locks[p] for p in level if p in locks), None)
            if hit:
                return hit, depth
        return None, 0

    def _swap_row(self, tx, s, role, guess):
        coin, d, amount, fee, extra = tx["kind"], tx["direction"], tx["amount"], tx["fee"], None
        if role in ("amnesty", "deposit"):
            tipo = "deposito"
        elif role == "punish" or s["outcome"] == "castigo":
            tipo = "castigo"
        elif role == "refund" or s["outcome"] == "reembolso":
            tipo = "reembolso"
        else:
            tipo = s["side"]
        # Lo que se cobra ya llega sin la comisión de la transacción que lo trae: es la diferencia con lo acordado.
        whole = s["btc"] if coin == "btc" else s["xmr"]
        if d == "in" and role in ("redeem", "punish", "refund") and whole:
            if role == "refund" and coin == "btc" and whole - amount > (s.get("deposit") or whole):
                whole -= s["deposit"]
            fee = whole - amount if 0 <= whole - amount <= (BTC_SLACK if coin == "btc" else XMR_SLACK) else None
        if d == "out" and role == "lock" and whole and amount > whole:
            extra = amount - whole       # propina al desarrollo o envío aparte, en la misma transacción
        self.add(tipo, coin, d, amount, tx["t"], tx["wallet"], fee=fee, tx=tx, swap=s, guess=guess, extra=extra)

    def _plain(self, txs):
        outs, ins = [t for t in txs if t["direction"] == "out"], [t for t in txs if t["direction"] == "in"]
        rest = sum(t["amount"] for t in outs) - sum(t["amount"] for t in ins)
        if outs and ins:
            big = max(outs, key=lambda t: t["amount"])
            for t in txs:
                away = rest if t is big and rest > 0 else 0      # la misma transacción paga también a alguien de fuera
                self.add("interna", t["kind"], t["direction"], t["amount"] - away, t["t"], t["wallet"], fee=t["fee"], tx=t)
                if away:
                    self.add("retirada", t["kind"], "out", away, t["t"], t["wallet"], tx=t)
            return
        for t in txs:
            tipo = "ingreso" if t["direction"] == "in" else "retirada" if t["amount"] else "comision"
            self.add(tipo, t["kind"], t["direction"], t["amount"], t["t"], t["wallet"], fee=t["fee"] if t["direction"] == "out" else None, tx=t)

    def _complete(self, s, legs):
        """La parte de un swap terminado que no está en ninguna cartera seguida, y el depósito perdido."""
        virtual = {"virtual": True, "swap": s}
        if s["outcome"] == "completado":
            sold = s["side"] == "venta"
            if s["btc"] and (("redeem", "in") if sold else ("lock", "out")) not in legs:
                fee = s["redeem_fee"] if sold else None
                self.add(s["side"], "btc", "in" if sold else "out", s["btc"] - (fee or 0), s["end"] if sold else s["t"], OTHER, fee=fee,
                         txid=s["ids"].get("redeem") if sold else None, **virtual)
            if s["xmr"] and (("lock", "out") if sold else ("redeem", "in")) not in legs:
                self.add(s["side"], "xmr", "out" if sold else "in", s["xmr"], s["t"] if sold else s["end"], OTHER,
                         txid=s["lock"] if sold else None, **virtual)
        if s.get("lost_deposit") and s["deposit"]:
            self.add("deposito", "btc", "out", s["deposit"], s["end"], OTHER, **virtual)

    # ------------------------------------------------------------------ saldos ---
    def balance(self, coin, at):
        """Saldo de todas las carteras de esa moneda en ese momento → (cantidad o None, carteras sin saldo conocido)."""
        total, known, unknown = 0, 0, 0
        for w in (w for w in self.wallets if w.startswith(coin + ":")):
            b = self.store.balance_at(w, at)
            if b is None:      # aún no se apuntaba: desde el primer saldo, deshaciendo los movimientos
                first = self.store.balance_first(w)
                if first:
                    b = first["balance"] - sum(t["amount"] if t["direction"] == "in" else -t["amount"] - (t["fee"] or 0)
                                               for t in self.txs if t["wallet"] == w and at < t["t"] <= first["at"])
            if b is None or b < 0:
                unknown += 1
            else:
                total, known = total + b, known + 1
        return (total if known else None), unknown


# ------------------------------------------------------------------- resumen ---
def _sum(rows, amount="amount", eur="eur"):
    out = {"n": len(rows), "btc": 0, "xmr": 0, "eur": None, "sin_precio": 0, "approx": False}
    for r in rows:
        out[r["coin"]] += r[amount] or 0
        if r[eur] is None:
            out["sin_precio"] += 1
        else:
            out["eur"] = (out["eur"] or 0) + r[eur]
            out["approx"] |= r["approx"]
    if not rows:
        out["eur"] = 0
    return out


def _swaps(swaps):
    """Volumen y margen frente al mercado de los swaps terminados bien de un sentido."""
    out = {"n": len(swaps), "btc": 0, "xmr": 0, "eur": None if swaps else 0, "margin_btc": None if swaps else 0,
           "margin_eur": None if swaps else 0, "margin_pct": None, "sin_precio": 0, "approx": False}
    market = 0
    for s in swaps:
        btc, xmr, p = s["btc"] or 0, s["xmr"] or 0, s["price"]
        out["btc"] += btc
        out["xmr"] += xmr
        if not p or not btc or not xmr:
            out["sin_precio"] += 1
            continue
        got, gave = btc / 1e8 * p["btc"], xmr / 1e12 * p["xmr"]
        diff = got - gave if s["side"] == "venta" else gave - got
        market += gave
        out["eur"] = (out["eur"] or 0) + gave
        out["margin_eur"] = (out["margin_eur"] or 0) + diff
        out["margin_btc"] = (out["margin_btc"] or 0) + diff / p["btc"]
        out["approx"] |= bool(p["approx"])
    if market:
        out["margin_pct"] = out["margin_eur"] / market * 100
    return out


def summary(led, desde, hasta):
    rows = [r for r in led.rows if desde <= r["t"] < hasta]
    real = [r for r in rows if not r["virtual"]]
    done = [s for s in led.swaps if desde <= s["end"] < hasta]
    by = lambda tipo: [r for r in real if r["tipo"] == tipo]  # noqa: E731
    cost = []
    for r in rows:
        for v in (r["fee"], r["extra"]):
            if v:
                cost.append(dict(r, amount=v, eur=v / UNIT[r["coin"]] * r["price"] if r["price"] is not None else None))
    fees = _sum(cost)
    sold = _swaps([s for s in done if s["side"] == "venta" and s["outcome"] == "completado"])
    bought = _swaps([s for s in done if s["side"] == "compra" and s["outcome"] == "completado"])
    # Depósitos: el que se queda el maker es suyo; el que vuelve de una compra ya era nuestro.
    dep = _sum([r for r in rows if r["tipo"] == "deposito" and (r["side"] == "venta" or r["dir"] == "out")])
    dep_eur = _signed(r for r in rows if r["tipo"] == "deposito" and (r["side"] == "venta" or r["dir"] == "out"))
    pun = _signed(r for r in rows if r["tipo"] == "castigo")
    missing = sold["sin_precio"] + bought["sin_precio"] + fees["sin_precio"] + dep_eur[1] + pun[1]
    parts = [sold["margin_eur"], bought["margin_eur"], None if fees["eur"] is None else -fees["eur"], dep_eur[0], pun[0]]
    known = [p for p in parts if p is not None]
    saldo = {}
    for coin in ("btc", "xmr"):
        ini, fin = led.balance(coin, desde - 1), led.balance(coin, hasta - 1)
        saldo[coin] = {"ini": ini[0], "fin": fin[0], "ini_sin": ini[1], "fin_sin": fin[1]}
    return {"saldo": saldo, "ingresos": _sum(by("ingreso")), "salidas": _sum(by("retirada")), "comisiones": fees, "ventas": sold, "compras": bought,
            "depositos": {**dep, "eur": dep_eur[0]}, "castigos": {"n": len({r["swap"] for r in rows if r["tipo"] == "castigo"}), "eur": pun[0]},
            "internas": _sum([r for r in by("interna") if r["dir"] == "out"]),
            "neto": {"eur": sum(known) if known and (any(known) or not missing) else None, "sin_precio": missing,
                     "approx": sold["approx"] or bought["approx"] or fees["approx"]}}


def _signed(rows):
    """(entradas − salidas en € o None si nada tiene precio, filas sin precio). Los importes brutos: su comisión va aparte."""
    total, missing, n = 0, 0, 0
    for r in rows:
        n += 1
        if r["eur"] is None:
            missing += 1
        else:
            total += (r["eur"] + (r["fee_eur"] or 0)) if r["dir"] == "in" else -(r["eur"] - ((r["extra"] or 0) / UNIT[r["coin"]] * r["price"]))
    return (None if n and missing == n else total), missing


# ------------------------------------------------------------------- periodo ---
def parse_range(qs, led, now):
    one = lambda k, d="": (qs.get(k) or [d])[0]  # noqa: E731
    try:
        tz = max(-840, min(840, int(one("tz", "0"))))
    except ValueError:
        tz = 0
    p = "custom" if one("desde") or one("hasta") else one("p", "30d")
    first = min((r["t"] for r in led.rows), default=now - PRESETS["30d"])
    desde, hasta = None, now + 1
    if p == "custom":
        desde = SST._when(one("desde"), tz) if one("desde") else first
        hasta = min(SST._when(one("hasta"), tz, end=True), now + 1) if one("hasta") else now + 1
    elif p == "hoy":
        desde = (now + tz * 60) // 86400 * 86400 - tz * 60
    elif p == "todo":
        desde = first
    elif p in PRESETS:
        desde = now - PRESETS[p]
    else:
        raise SST.BadRange(i18n.tr("stats.srv.periodo", "periodo no válido"))
    if desde >= hasta:
        raise SST.BadRange(i18n.tr("stats.srv.orden", "«desde» tiene que ser antes que «hasta»"))
    return {"p": p, "desde": desde, "hasta": hasta, "tz": tz}


def select(led, rg, qs):
    """Filas del periodo con los filtros cartera, tipo y moneda."""
    want = {k: (qs.get(q) or [""])[0] for k, q in (("wallet", "cartera"), ("tipo", "tipo"), ("coin", "moneda"))}
    return [r for r in led.rows if rg["desde"] <= r["t"] < rg["hasta"] and all(not v or r[k] == v for k, v in want.items())]


def report(led, qs, now=None):
    """/api/contabilidad → resumen del periodo (sin filtros) y una página de filas (con ellos)."""
    now = int(now or time.time())
    rg = parse_range(qs, led, now)
    rows = select(led, rg, qs)
    pages = max(1, -(-len(rows) // PAGE))
    try:
        page = min(max(0, int((qs.get("pag") or ["0"])[0])), pages - 1)
    except ValueError:
        page = 0
    used = {r["wallet"] for r in led.rows}
    wallets = [{"key": w, "label": led.label(w), "coin": w.split(":")[0]} for w in led.wallets if w in used]
    if OTHER in used:
        wallets.append({"key": OTHER, "label": led.label(OTHER), "coin": None})
    return {"range": {**rg, "now": now}, "summary": summary(led, rg["desde"], rg["hasta"]), "page": page, "pages": pages, "total": len(rows),
            "all": len(led.rows), "wallets": wallets, "tipos": list(TIPOS),
            "rows": [dict(r, cartera=led.label(r["wallet"])) for r in rows[page * PAGE:(page + 1) * PAGE]]}


def to_csv(led, qs, now=None):
    """Las filas del periodo con sus filtros, para una hoja de cálculo en el idioma del panel (es: «;» y coma decimal)."""
    rg = parse_range(qs, led, int(now or time.time()))
    es = i18n.current() == "es"
    tz = rg["tz"]
    zone = f"UTC{'-' if tz < 0 else '+'}{abs(tz) // 60:02d}:{abs(tz) % 60:02d}"
    num = lambda v, dec: "" if v is None else (f"{v:.{dec}f}".replace(".", ",") if es else f"{v:.{dec}f}")  # noqa: E731
    # Un nombre de cartera lo escribe el usuario: que la hoja de cálculo no lo tome por una fórmula.
    text = lambda v: "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v  # noqa: E731
    out = io.StringIO()
    w = csv.writer(out, delimiter=";" if es else ",", lineterminator="\r\n")
    cols = ("fecha", "tipo", "cartera", "moneda", "importe", "comision", "precio", "valor", "valor_comision", "txid", "swap", "notas")
    w.writerow([i18n.tr("conta.csv." + c, zona=zone) if c == "fecha" else i18n.tr("conta.csv." + c) for c in cols])
    for r in select(led, rg, qs):
        dec = 8 if r["coin"] == "btc" else 12
        notes = [i18n.tr("conta.nota." + k) for k in ("pending", "virtual", "guess", "approx") if r[k] and (k != "approx" or r["price"] is not None)]
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r["t"] + tz * 60)), i18n.tr("conta.tipo." + r["tipo"]), text(led.label(r["wallet"])),
                    r["coin"].upper(), num((r["amount"] if r["dir"] == "in" else -r["amount"]) / UNIT[r["coin"]], dec),
                    num(None if r["fee"] is None else r["fee"] / UNIT[r["coin"]], dec),
                    i18n.tr("conta.sin_precio") if r["price"] is None else num(r["price"], 2),
                    i18n.tr("conta.sin_precio") if r["eur"] is None else num(r["eur"] if r["dir"] == "in" else -r["eur"], 2),
                    num(r["fee_eur"], 2), r["txid"] or "", r["swap"] or "", ", ".join(notes)])
    return "\ufeff" + out.getvalue()
