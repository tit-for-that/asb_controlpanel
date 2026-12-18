"""Cómo saca el panel los datos por su cuenta, sin pasar por el RPC del asb.

- Swaps: de la base de datos del propio asb (solo lectura). De cada estado guardado solo se leen el nombre,
  las cantidades (btc, xmr, comisión de cobro), el txid del bloqueo de XMR y el peer. El resto del estado
  lleva claves privadas del swap: ni se guarda ni se devuelve.
- BTC: historial y saldo de cualquier conjunto de scripts (direcciones) preguntando al servidor Electrum,
  y las transacciones se leen aquí (entradas y salidas) para saber cuánto entró, cuánto salió y la comisión.
"""
import json
import re
import sqlite3
import struct

import btc_spend as BS
import pasos

# Nombre del estado en la base de datos → el mismo texto que da get_swaps (Display de AliceState).
STATE_TEXT = {
    "Started": "started", "BtcLockTransactionSeen": "bitcoin lock transaction in mempool", "BtcLocked": "btc is locked",
    "XmrReadyToLock": "xmr is ready to lock", "XmrLockTransactionConstructed": "xmr lock transaction constructed",
    "XmrLockTransactionSent": "xmr lock transaction sent", "XmrLocked": "xmr is locked",
    "XmrLockTransferProofSent": "xmr lock transfer proof sent", "EncSigLearned": "encrypted signature is learned",
    "BtcRedeemTransactionPublished": "bitcoin redeem transaction published", "BtcRedeemed": "btc is redeemed",
    "BtcCancelled": "btc is cancelled", "BtcRefunded": "btc is refunded", "BtcPartiallyRefunded": "btc is partially refunded",
    "BtcPunished": "btc is punished", "SafelyAborted": "safely aborted", "BtcPunishable": "btc is punishable",
    "BtcEarlyRefundable": "btc is early refundable", "XmrRefundable": "xmr is refundable",
    "XmrRefundTxConstructed": "xmr refund tx is constructed", "XmrRefundTxPublished": "xmr refund tx is published",
    "XmrRefunded": "xmr is refunded", "BtcWithholdPublished": "btc withhold published", "BtcWithholdConfirmed": "btc withheld",
    "BtcMercyGranted": "btc mercy granted", "BtcMercyPublished": "btc mercy published", "BtcMercyConfirmed": "btc mercy confirmed",
    "WaitingForCancelTimelockExpiration": "waiting for cancel timelock expiration", "CancelTimelockExpired": "cancel timelock is expired",
    # estados finales («Done» en la base de datos): AliceEndState → el AliceState que da get_swaps
    "BtcEarlyRefunded": "btc is early refunded", "BtcWithheld": "btc withheld",
}
# get_swaps solo da los swaps que empiezan así (el cliente bloqueó BTC). Ojo: desde la 5.0.6 el atomic_xmr guarda antes un
# estado «Started» al acordar el swap (persist_new_swap), y get_swaps se lo salta (all_paginated: «$.Alice.Started IS NULL»).
# Aquí igual: si no, todos los swaps nuevos parecían intentos sin BTC y se perdían su tx XMR de bloqueo y sus horas.
FIRST_STATE = "BtcLockTransactionSeen"
# Estados que solo se alcanzan con el bloqueo de XMR ya publicado. Ojo: WaitingForCancelTimelockExpiration y los de
# cancelación también llevan transfer_proof, pero se llega a ellos desde XmrLockTransactionConstructed sin publicar
# nada si el timelock ya venció.
XMR_SENT_STATES = {"XmrLockTransactionSent", "XmrLocked", "XmrLockTransferProofSent", "EncSigLearned",
                   "BtcRedeemTransactionPublished", "BtcRedeemed"}


def _state_text(name):
    return STATE_TEXT.get(name) or re.sub(r"(?<!^)(?=[A-Z])", " ", name).lower()


def _variant(state):
    """{"Alice": {"Nombre": {...}}} o {"Alice": {"Done": "BtcRedeemed" | {"BtcPunished": {...}}}} → (nombre, cuerpo, final)."""
    a = state.get("Alice") if isinstance(state, dict) else None
    if isinstance(a, str):
        return a, {}, False
    if not isinstance(a, dict) or not a:
        return None, {}, False
    name, body = next(iter(a.items()))
    if name == "Done":
        if isinstance(body, str):
            return body, {}, True
        if isinstance(body, dict) and body:
            n, b = next(iter(body.items()))
            return n, b if isinstance(b, dict) else {}, True
        return None, {}, False
    return name, body if isinstance(body, dict) else {}, False


def _completed(name, body, done):
    """Como is_complete del asb: los estados finales, salvo XmrRefunded si aún tiene que publicar TxWithhold."""
    if not done:
        return False
    st3 = body.get("state3") if isinstance(body.get("state3"), dict) else {}
    return not (name == "XmrRefunded" and st3.get("should_publish_tx_withhold") is True)


def _num(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def asb_db_swaps(db):
    """Swaps de la base de datos del asb: [{swap_id, start_date, state, completed, btc_amount, xmr_amount,
    exchange_rate, btc_redeem_fee, peer_id, state_history}] y {swap_id: {"txid", "sent"}} del bloqueo de XMR.
    Como get_swaps, solo los que empiezan con el BTC del cliente visto (los intentos que no llegaron ahí no son swaps).
    state_history: [{"state", "at"}] cada estado por el que pasó y cuándo entró (entered_at, en segundos UTC), para
    la línea de tiempo de la página de Swaps."""
    swaps, xtx, first, sent = {}, {}, {}, set()
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=3)
    try:
        peers = dict(c.execute("select swap_id, peer_id from peers").fetchall())
        for sid, at, raw in c.execute("select swap_id, entered_at, state from swap_states order by id"):
            try:
                name, body, done = _variant(json.loads(raw or "{}"))
            except ValueError:
                name, body, done = None, {}, False
            if name == "Started" and not done:
                continue   # lo guarda el atomic_xmr al acordar el swap, antes del BTC del cliente: get_swaps tampoco lo cuenta
            first.setdefault(sid, name)
            if not name or first[sid] != FIRST_STATE:
                continue
            s = swaps.setdefault(sid, {"swap_id": sid, "start_date": str(at), "peer_id": peers.get(sid)})
            s["state"] = _state_text(name)
            hist = s.setdefault("state_history", [])
            if not hist or hist[-1]["state"] != s["state"]:
                hist.append({"state": s["state"], "at": pasos.epoch(at)})
            s["completed"] = _completed(name, body, done)
            if name in XMR_SENT_STATES:
                sent.add(sid)
                if sid in xtx:
                    xtx[sid]["sent"] = True
            st3 = body.get("state3") if isinstance(body.get("state3"), dict) else None
            if st3:
                btc, xmr, fee = _num(st3.get("btc")), _num(st3.get("xmr")), _num(st3.get("tx_redeem_fee"))
                if btc is not None:
                    s["btc_amount"] = btc
                if xmr:
                    s["xmr_amount"] = xmr
                    if btc is not None:
                        s["exchange_rate"] = round(btc * 10 ** 12 / xmr)
                if fee is not None:
                    s["btc_redeem_fee"] = fee
            tp = body.get("transfer_proof")
            if isinstance(tp, dict) and isinstance(tp.get("tx_hash"), str) and re.fullmatch(r"[0-9a-fA-F]{64}", tp["tx_hash"]):
                xtx[sid] = {"txid": tp["tx_hash"].lower(), "sent": sid in sent}
    finally:
        c.close()
    return list(swaps.values()), xtx


# --------------------------------------------------------- transacciones BTC ---
def _varint(b, i):
    n = b[i]
    if n < 0xFD:
        return n, i + 1
    if n == 0xFD:
        return struct.unpack_from("<H", b, i + 1)[0], i + 3
    if n == 0xFE:
        return struct.unpack_from("<I", b, i + 1)[0], i + 5
    return struct.unpack_from("<Q", b, i + 1)[0], i + 9


def parse_tx(hexstr):
    """Transacción en hex → {"vin": [(txid, vout)], "vout": [(sats, script)]}."""
    b = bytes.fromhex(hexstr)
    i = 4
    segwit = b[i] == 0 and b[i + 1] != 0
    if segwit:
        i += 2
    n, i = _varint(b, i)
    vin = []
    for _ in range(n):
        txid = b[i:i + 32][::-1].hex()
        vout = struct.unpack_from("<I", b, i + 32)[0]
        ln, i = _varint(b, i + 36)
        i += ln + 4
        vin.append((txid, vout))
    n, i = _varint(b, i)
    vout = []
    for _ in range(n):
        value = struct.unpack_from("<Q", b, i)[0]
        ln, i = _varint(b, i + 8)
        vout.append((value, b[i:i + ln]))
        i += ln
    return {"vin": vin, "vout": vout}


class BtcHistory:
    """Historial de un conjunto de scripts por Electrum. Las transacciones confirmadas no cambian: se guardan
    en `raw_cache` (dict txid → hex; puede ser la tabla de la base de datos del panel)."""

    def __init__(self, el, raw_get, raw_put):
        self.el, self.raw_get, self.raw_put = el, raw_get, raw_put
        self.headers = {}
        self.parsed = {}

    def _calls(self, reqs):
        """Varias peticiones de una vez (en tandas, sin esperar cada respuesta) si el cliente sabe hacerlo."""
        if not reqs:
            return []
        many = getattr(self.el, "calls", None)
        return many(reqs) if many else [self.el.call(m, p) for m, p in reqs]

    def _load(self, txids):
        need = [t for t in dict.fromkeys(txids) if t not in self.parsed]
        miss = []
        for t in need:
            h = self.raw_get(t)
            if h:
                self.parsed[t] = parse_tx(h)
            else:
                miss.append(t)
        for t, h in zip(miss, self._calls([("blockchain.transaction.get", [t]) for t in miss])):
            self.raw_put(t, h)
            self.parsed[t] = parse_tx(h)

    def tx(self, txid):
        self._load([txid])
        return self.parsed[txid]

    def block_time(self, height):
        if not height or height <= 0:
            return None
        if height not in self.headers:
            hdr = bytes.fromhex(self.el.call("blockchain.block.header", [height]))
            self.headers[height] = struct.unpack_from("<I", hdr, 68)[0]
        return self.headers[height]

    def scan(self, scripts):
        """scripts: iterable de bytes. → (saldo {"confirmed", "unconfirmed"}, [movimientos]).
        El saldo sale de las propias transacciones: salidas a estos scripts que ninguna otra gasta (confirmado: en
        un bloque; sin confirmar: en el mempool)."""
        own = {bytes(s) for s in scripts}
        hist = {}
        lst = list(own)
        for res in self._calls([("blockchain.scripthash.get_history", [BS.scripthash(s)]) for s in lst]):
            for h in res or []:
                hist[h["tx_hash"]] = int(h.get("height") or 0)
        self._load(hist)
        self._load([p for t in hist for p, _n in self.parsed[t]["vin"] if p != "00" * 32])
        need = sorted({h for h in hist.values() if h > 0 and h not in self.headers})
        for h, hdr in zip(need, self._calls([("blockchain.block.header", [h]) for h in need])):
            self.headers[h] = struct.unpack_from("<I", bytes.fromhex(hdr), 68)[0]
        spent = {(p, n) for t in hist for p, n in self.parsed[t]["vin"]}
        conf = unconf = 0
        for txid, height in hist.items():
            for n, (v, s) in enumerate(self.parsed[txid]["vout"]):
                if s in own and (txid, n) not in spent:
                    if height > 0:
                        conf += v
                    else:
                        unconf += v
        out = []
        for txid, height in hist.items():
            t = self.tx(txid)
            received = sum(v for v, s in t["vout"] if s in own)
            spent, ins_total, known = 0, 0, True
            for ptxid, n in t["vin"]:
                if ptxid == "00" * 32:
                    known = False
                    continue
                pv, ps = self.tx(ptxid)["vout"][n]
                ins_total += pv
                if ps in own:
                    spent += pv
            net = received - spent
            fee = ins_total - sum(v for v, _ in t["vout"]) if spent and known else None
            out.append({"txid": txid, "direction": "in" if net >= 0 else "out", "amount": abs(net) if net >= 0 else abs(net) - (fee or 0),
                        "fee": fee, "height": height if height > 0 else None, "time": self.block_time(height),
                        "status": "ok" if height > 0 else "pool"})
        return {"confirmed": conf, "unconfirmed": unconf}, out
