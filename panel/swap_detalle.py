"""Detalle de un swap del atomic_xmr (página Swaps): las transacciones BTC del swap con sus confirmaciones y el
precio de BTC y XMR en euros del momento del swap.

- BTC: desde la tx de bloqueo del cliente se sigue la cadena por el Electrum del atomic_xmr (el mismo que usa el
  panel para los saldos; sin exploradores): quién gasta la salida de bloqueo (el cobro, la cancelación o el
  reembolso anticipado) y quién gasta la de la cancelación (reembolso o castigo) y, tras un reembolso parcial, la
  del depósito anti-spam. De cada una: txid, bloque y hora del bloque. Las confirmaciones salen de la altura de la
  cadena (blockchain.headers.subscribe) menos la del bloque, más uno.
- Lo encontrado se guarda en la base de datos del panel (tabla swap_chain); un swap terminado con su última
  transacción ya con BTC_NEED confirmaciones no se vuelve a mirar.
- Precios: al ver un swap nuevo se guarda el último precio de BTC y XMR en euros de Estado → Precios (tabla
  swap_prices). A los swaps de antes se les busca el punto más cercano del historial de precios del panel
  (aproximado); si no hay ninguno cerca, sin datos.

Nunca se leen ni se guardan claves: solo txid, cantidades, alturas y horas.
"""
import time

import btc_spend as BS
import pasos

BTC_NEED = 10                # confirmaciones BTC que se enseñan: «[ N / 10 ]»
PRICE_FRESH = 3600           # un precio guardado vale como «del momento» si tiene menos de 1 h al empezar el swap
PRICE_NEW_SWAP = 2 * 3600    # solo se guarda el precio de swaps que empezaron hace menos de 2 h (los demás: historial)
PRICE_APPROX = 36 * 3600     # el punto del historial más cercano, como mucho a 36 h (el historial antiguo es diario)
RECHECK_DONE = 6 * 3600      # un swap terminado al que le falta algo en la cadena se vuelve a mirar cada 6 h
RECHECK_RECENT = 3600        # … salvo en su primera hora, en cada vuelta
ROUND_MAX = 8                # swaps que se siguen por vuelta como mucho
FINAL_KINDS = {"redeem", "punish", "refund", "early_refund", "amnesty"}


def _p2wsh(script):
    return len(script) == 34 and script[0] == 0 and script[1] == 0x20


def _height(h):
    try:
        h = int(h)
    except (TypeError, ValueError):
        return None
    return h if h > 0 else None   # 0 o -1: en el mempool


class Chain:
    """Las tx BTC de un swap por Electrum. el: cliente Electrum (btc_spend.Electrum); h: recogida.BtcHistory
    (lee y guarda las transacciones en crudo en la base de datos del panel)."""

    def __init__(self, el, h):
        self.el, self.h = el, h
        self.hist = {}

    def tx(self, txid):
        try:
            return self.h.tx(txid)
        except Exception:  # noqa: BLE001  (Electrum no la conoce: no publicada o expulsada del mempool)
            return None

    def history(self, script):
        key = bytes(script)
        if key not in self.hist:
            res = self.el.call("blockchain.scripthash.get_history", [BS.scripthash(key)]) or []
            self.hist[key] = {r["tx_hash"]: _height(r.get("height")) for r in res if isinstance(r, dict) and r.get("tx_hash")}
        return self.hist[key]

    def entry(self, txid, height):
        t = None
        if height:
            try:
                t = self.h.block_time(height)
            except Exception:  # noqa: BLE001
                t = None
        return {"txid": txid, "height": height, "time": t}

    def spender(self, txid, n, script):
        """La tx que gasta la salida (txid, n), de la historia de su script. → (txid, altura) o None."""
        found = []
        for t, height in self.history(script).items():
            if t == txid:
                continue
            p = self.tx(t)
            if p and (txid, n) in p["vin"]:
                found.append((t, height))
        found.sort(key=lambda x: (x[1] is None, x[1] or 0))   # la confirmada primero (otra sería un intento sustituido)
        return found[0] if found else None

    def follow(self, lock_txid, btc_amount=None, redeem_txid=None, punish_txid=None):
        """→ [{"kind", "txid", "height", "time"}] en orden: lock y lo que vino después."""
        lock = self.tx(lock_txid)
        if lock is None:
            return [{"kind": "lock", "txid": lock_txid, "height": None, "time": None, "missing": True}]
        outs = list(enumerate(lock["vout"]))
        n, script = next(((i, s) for i, (v, s) in outs if _p2wsh(s) and v == btc_amount), None) or \
            next(((i, s) for i, (v, s) in outs if _p2wsh(s)), (None, None))
        if n is None:
            return [{"kind": "lock", "txid": lock_txid, "height": None, "time": None}]
        out = [dict(kind="lock", **self.entry(lock_txid, self.history(script).get(lock_txid)))]
        cur, cur_n, cur_script = lock_txid, n, script
        for _ in range(3):   # lock → cobro | cancelación | reembolso anticipado → reembolso | castigo → depósito
            sp = self.spender(cur, cur_n, cur_script)
            if not sp:
                break
            t, height = sp
            p = self.tx(t)
            nxt = next(((i, s) for i, (_v, s) in enumerate(p["vout"]) if _p2wsh(s)), None) if p else None
            prev = out[-1]["kind"]
            if t == redeem_txid:
                kind = "redeem"
            elif t == punish_txid:
                kind = "punish"
            elif prev == "lock":
                kind = "cancel" if nxt else "early_refund"
            elif prev == "cancel":
                kind = "refund"   # el reembolso (si deja una salida, es parcial: el depósito sigue bloqueado)
            else:
                kind = "amnesty"  # el depósito anti-spam: devuelto, recuperado o retenido
            out.append(dict(kind=kind, **self.entry(t, height)))
            if kind in ("redeem", "punish", "early_refund", "amnesty") or not nxt:
                break
            cur, (cur_n, cur_script) = t, nxt
        return out


def tip(el):
    r = el.call("blockchain.headers.subscribe", [])
    return r.get("height") if isinstance(r, dict) and isinstance(r.get("height"), int) else None


def confs(height, tip_height):
    """Confirmaciones de una tx en el bloque `height` con la cadena en `tip_height`. 0 = en el mempool."""
    if not height:
        return 0
    if not tip_height or tip_height < height:
        return None
    return tip_height - height + 1


def settled(chain, completed, tip_height):
    """Ya no hace falta mirarlo: terminado y su última tx con BTC_NEED confirmaciones o más."""
    if not completed or not chain:
        return False
    last = chain[-1]
    c = confs(last.get("height"), tip_height)
    return last["kind"] in FINAL_KINDS and c is not None and c >= BTC_NEED and all(e.get("height") for e in chain)


def due(sw, row, now):
    """¿Toca seguir la cadena de este swap? row: lo guardado ({"data", "checked", "settled"}) o None."""
    if not sw.get("btc_lock_txid"):
        return False
    if row is None:
        return True
    if row.get("settled"):
        return False
    if not sw.get("completed"):
        return True
    if waiting_confs(row.get("data")):
        return False   # ya está todo: solo faltan confirmaciones, que salen de la altura de la cadena
    ended = pasos.epoch(((sw.get("_panel") or {}).get("updated"))) or 0
    wait = 0 if now - ended < RECHECK_RECENT else RECHECK_DONE
    return now - (row.get("checked") or 0) >= wait


def waiting_confs(chain):
    """Ya se sabe todo de la cadena salvo que a la última tx le faltan confirmaciones."""
    return bool(chain) and chain[-1].get("kind") in FINAL_KINDS and all(e.get("height") for e in chain)


def busy(swaps, rows, now=None):
    """¿Hay que hablar con Electrum en esta vuelta? Swaps sin terminar, a la espera de confirmaciones o que toca
    volver a mirar."""
    now = int(now or time.time())
    for s in swaps:
        row = rows.get(s.get("swap_id"))
        if not s.get("btc_lock_txid") or (row or {}).get("settled"):
            continue
        if not s.get("completed") or due(s, row, now) or waiting_confs((row or {}).get("data")):
            return True
    return False


def collect(store, swaps, el, h, now=None):
    """Una vuelta: altura de la cadena y la cadena de los swaps que toque. → cuántos swaps se siguieron."""
    now = int(now or time.time())
    rows = store.swap_chains()
    pending = [s for s in swaps if not (rows.get(s.get("swap_id")) or {}).get("settled") and s.get("btc_lock_txid")]
    if not pending:
        return 0
    t = tip(el)
    if t:
        store.set_meta("btc_tip", {"height": t, "at": now})
    else:
        t = (store.meta("btc_tip") or {}).get("height")
    n = 0
    for s in pending:
        sid, row = s["swap_id"], rows.get(s["swap_id"])
        if n < ROUND_MAX and due(s, row, now):
            chain = Chain(el, h).follow(s["btc_lock_txid"], s.get("btc_amount"), s.get("btc_redeem_txid"), s.get("btc_punish_txid"))
            store.save_swap_chain(sid, chain, now, settled(chain, bool(s.get("completed")), t))
            n += 1
        elif row and settled(row.get("data"), bool(s.get("completed")), t):
            store.save_swap_chain(sid, row["data"], row.get("checked") or now, True)   # ya tiene sus confirmaciones
    return n


# ---------------------------------------------------------------- precios ---
def remember_prices(store, swaps, now=None):
    """Guarda el precio de ahora a los swaps nuevos que aún no lo tienen (los que empezaron hace menos de 2 h)."""
    now = int(now or time.time())
    have = store.swap_prices()
    btc, xmr = store.price_latest("btc"), store.price_latest("xmr")
    if not btc or not xmr:
        return 0
    n = 0
    for s in swaps or []:
        sid = s.get("swap_id")
        start = pasos.epoch(s.get("start_date")) or now
        if not sid or sid in have or now - start > PRICE_NEW_SWAP:
            continue
        if abs(start - btc[0]) > PRICE_FRESH or abs(start - xmr[0]) > PRICE_FRESH:
            continue   # el último precio es demasiado viejo para llamarlo «del momento»: saldrá del historial
        store.save_swap_price(sid, int(start), btc[1], xmr[1], btc[0], xmr[0])
        n += 1
    return n


def price_for(store, sw, saved=None):
    """{"btc_eur", "xmr_eur", "at", "approx", "gap"} del momento del swap, o None si no hay datos.
    saved: lo de la tabla swap_prices (guardado al verlo); si no, del historial de precios (≈ aproximado)."""
    if saved:
        return {"btc_eur": saved["btc_eur"], "xmr_eur": saved["xmr_eur"], "at": max(saved["btc_at"], saved["xmr_at"]),
                "approx": False, "gap": max(abs(saved["at"] - saved["btc_at"]), abs(saved["at"] - saved["xmr_at"]))}
    start = pasos.epoch(sw.get("start_date"))
    if not start:
        return None
    b, x = store.price_near("btc", start, PRICE_APPROX), store.price_near("xmr", start, PRICE_APPROX)
    if not b or not x:
        return None
    return {"btc_eur": b[1], "xmr_eur": x[1], "at": b[0], "approx": True, "gap": int(max(abs(start - b[0]), abs(start - x[0])))}
