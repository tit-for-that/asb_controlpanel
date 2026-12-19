"""Estadísticas de los swaps XMR → BTC (clientes del atomic_xmr) en un periodo: Swaps → XMR → BTC → Estadísticas.

Todo sale de la base de datos del panel (datos.sqlite): los swaps que fue guardando la recogida, el precio en euros del
momento de cada uno (swap_prices; si no lo hay, el historial de precios: «≈ aproximado») y el historial de precios
para la línea del mercado. No pregunta nada al atomic_xmr ni a internet.

Las horas van en segundos desde 1970 (UTC). Los tramos (hora, día, semana —de lunes—, mes) y el mapa de calor van en
la hora local del navegador, que manda su diferencia con UTC en minutos (tz, la de ahora: un cambio de hora dentro
del periodo desplaza una hora los tramos de antes, como mucho).

Cantidades: BTC en satoshis, XMR en piconeros (como el atomic_xmr). Precio de un swap: BTC del cliente ÷ XMR enviado
(BTC por 1 XMR); el precio medio del periodo también va en XMR por 1 BTC (total XMR ÷ total BTC de los completados). Mercado: XMR/EUR ÷ BTC/EUR del momento. Beneficio frente al mercado: BTC recibido (ya sin la comisión
del cobro) en € menos XMR enviado en €, ambos al precio del momento (sin la comisión XMR del bloqueo).
"""
import calendar
import math
import re
import time
from datetime import datetime, timedelta, timezone

import i18n
import pasos as PASOS
import swap_detalle as SD

PRESETS = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400, "1y": 365 * 86400}
GROUPS = {"hora": 3600, "dia": 86400, "semana": 7 * 86400, "mes": 31 * 86400}   # mes: solo para contar tramos
MAX_BUCKETS = 800        # con más tramos se agrupa por el siguiente (hora → día → semana → mes)
MAX_SWAPS = 5000         # filas de la tabla del periodo (las más recientes)
OUTCOMES = ("completado", "reembolso", "castigo", "abortado", "en_curso")
FINISHED = ("completado", "reembolso", "castigo", "abortado")
# Duración de un swap: tramos fijos del histograma (segundos).
DUR_EDGES = [0, 600, 1200, 1800, 2700, 3600, 7200, 21600, 86400]
_DATE = re.compile(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*$")


class BadRange(ValueError):
    """Periodo o fecha no válidos. El mensaje ya va en el idioma del panel (i18n: stats.srv.*); va a la web."""


# ------------------------------------------------------------- resultado ---
def outcome(state, completed):
    """El resultado de un swap para las estadísticas: completado · reembolso (cancelado y devuelto al cliente, con o
    sin depósito retenido) · castigo (el cliente no siguió y se le penalizó) · abortado (sin mover nada) · en_curso."""
    s = re.sub(r"(?<!^)(?=[A-Z])", " ", str(state or "")).lower()
    if re.search(r"punish", s):
        return "castigo" if completed or "punished" in s else "en_curso"
    if re.search(r"abort", s):
        return "abortado"
    if not completed:
        return "en_curso"
    if re.search(r"refund|cancel|withh|mercy", s):
        return "reembolso"
    if re.search(r"redeemed|done|complete", s):
        return "completado"
    return "abortado" if re.search(r"fail|error", s) else "completado"


def _num(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def swap_row(s, price=None):
    """Lo que hace falta de un swap guardado (datos.Store.swaps) para las estadísticas.
    price: SD.price_for (o None)."""
    P = s.get("_panel") or {}
    t = PASOS.epoch(s.get("start_date")) or P.get("first_seen")
    hist = s.get("state_history") if isinstance(s.get("state_history"), list) else None
    if not hist:
        hist = [{"state": e.get("state"), "at": e.get("at")} for e in P.get("events") or []]
    completed = bool(s.get("completed"))
    tl = PASOS.alice(hist, s.get("state"), completed)
    start = min(x for x in (tl.get("started"), t) if x) if (tl.get("started") or t) else None
    dur = tl["ended"] - start if completed and tl.get("ended") and start and tl["ended"] >= start else None
    btc, xmr, fee = _num(s.get("btc_amount")), _num(s.get("xmr_amount")), _num(s.get("btc_redeem_fee"))
    rate = btc / 1e8 / (xmr / 1e12) if btc and xmr else None
    out = {"swap_id": str(s.get("swap_id") or ""), "t": int(t) if t else None, "start_date": s.get("start_date"),
           "state": s.get("state"), "outcome": outcome(s.get("state"), completed), "btc": btc, "xmr": xmr, "fee": fee,
           "rate": rate, "peer": s.get("peer_id") or None, "dur": round(dur) if dur is not None else None,
           "btc_eur": None, "xmr_eur": None, "approx": None, "market": None, "spread": None, "eur": None, "profit": None}
    if price and price.get("btc_eur") and price.get("xmr_eur"):
        out.update(btc_eur=price["btc_eur"], xmr_eur=price["xmr_eur"], approx=bool(price.get("approx")))
        out["market"] = price["xmr_eur"] / price["btc_eur"]
        if rate:
            out["spread"] = (rate / out["market"] - 1) * 100
        if xmr:
            out["eur"] = xmr / 1e12 * price["xmr_eur"]
        if xmr and btc:
            out["profit"] = (btc - (fee or 0)) / 1e8 * price["btc_eur"] - xmr / 1e12 * price["xmr_eur"]
    return out


def rows_from_store(store):
    """Todos los swaps guardados → filas de swap_row, con su precio del momento."""
    saved = store.swap_prices()
    out = []
    for s in store.swaps():
        try:
            price = SD.price_for(store, s, saved.get(s.get("swap_id")))
        except Exception:  # noqa: BLE001  (sin historial de precios: sin €)
            price = None
        out.append(swap_row(s, price))
    return out


# ----------------------------------------------------------------- KPIs ---
def _median(v):
    v = sorted(v)
    if not v:
        return None
    n = len(v)
    return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) / 2


def kpis(rows):
    """Cifras de un periodo. Volumen, precio y beneficio: solo los swaps completados."""
    n = {k: 0 for k in OUTCOMES}
    for r in rows:
        n[r["outcome"]] += 1
    done = [r for r in rows if r["outcome"] == "completado"]
    xmr = sum(r["xmr"] or 0 for r in done)
    btc = sum(r["btc"] or 0 for r in done)
    fee = sum(r["fee"] or 0 for r in done)
    priced = [r for r in done if r["eur"] is not None]
    eur = sum(r["eur"] for r in priced) if priced else None
    profit_rows = [r for r in done if r["profit"] is not None]
    profit = sum(r["profit"] for r in profit_rows) if profit_rows else None
    # Diferencia media con el mercado, ponderada por el tamaño: BTC de los swaps en € ÷ XMR en € − 1.
    sp = [r for r in done if r["btc"] and r["xmr"] and r["btc_eur"]]
    spread = ((sum(r["btc"] / 1e8 * r["btc_eur"] for r in sp) / sum(r["xmr"] / 1e12 * r["xmr_eur"] for r in sp) - 1) * 100
              if sp else None)
    fin = sum(n[k] for k in FINISHED)
    durs = [r["dur"] for r in done if r["dur"] is not None]
    peers = {r["peer"] for r in rows if r["peer"]}
    return {"total": len(rows), **{"n_" + k: v for k, v in n.items()}, "finished": fin,
            "success": n["completado"] / fin * 100 if fin else None,
            "xmr": xmr, "btc": btc, "fee": fee, "btc_net": btc - fee,
            "eur": eur, "eur_swaps": len(priced), "eur_missing": len(done) - len(priced),
            "approx": any(r["approx"] for r in priced),
            "profit": profit, "spread": spread,
            "rate": btc / 1e8 / (xmr / 1e12) if xmr and btc else None,
            # XMR por 1 BTC, ponderado por volumen: todo el XMR vendido ÷ todo el BTC de los clientes (no la media de
            # los precios de cada swap, que contaría igual uno de 0,1 XMR que uno de 50).
            "xmr_per_btc": xmr / 1e12 / (btc / 1e8) if xmr and btc else None,
            "dur_mean": sum(durs) / len(durs) if durs else None, "dur_median": _median(durs), "dur_n": len(durs),
            "clients": len(peers),
            "avg_xmr": xmr / len(done) if done else None, "avg_eur": eur / len(priced) if priced else None}


# --------------------------------------------------------------- periodo ---
def _day_start(y, m, d, tz):
    try:
        return calendar.timegm((y, m, d, 0, 0, 0, 0, 0, 0)) - tz * 60
    except (ValueError, OverflowError):
        raise BadRange(i18n.tr("stats.srv.fecha", "fecha no válida")) from None


def _when(v, tz, end=False):
    """«2026-11-30» (día en hora local; con end, el final de ese día) o segundos → segundos."""
    v = str(v or "").strip()
    m = _DATE.match(v)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        if not (1 <= mo <= 12 and 1 <= d <= 31):
            raise BadRange(i18n.tr("stats.srv.fecha", "fecha no válida"))
        t = _day_start(y, mo, d, tz)
        return t + 86400 if end else t
    if re.fullmatch(r"\d{9,11}", v):
        return int(v)
    raise BadRange(i18n.tr("stats.srv.fecha_formato", "fecha no válida: usa AAAA-MM-DD"))


def parse_range(qs, rows, now=None):
    """qs: {"p": ["30d"], "desde": [...], "hasta": [...], "g": ["auto"], "tz": ["60"]} (parse_qs).
    → {"p", "desde", "hasta", "tz", "group", "step", "prev": (desde, hasta) o None}"""
    now = int(now or time.time())
    one = lambda k, d="": (qs.get(k) or [d])[0]  # noqa: E731
    try:
        tz = int(one("tz", "0"))
    except ValueError:
        tz = 0
    tz = max(-840, min(840, tz))
    p = one("p", "30d")
    if one("desde") or one("hasta"):
        p = "custom"
    if p == "custom":
        desde = _when(one("desde"), tz) if one("desde") else None
        hasta = min(_when(one("hasta"), tz, end=True), now) if one("hasta") else now
        if desde is None:
            ts = [r["t"] for r in rows if r["t"]]
            desde = min(ts) if ts else hasta - PRESETS["30d"]
        if desde >= hasta:
            raise BadRange(i18n.tr("stats.srv.orden", "«desde» tiene que ser antes que «hasta»"))
    elif p == "todo":
        ts = [r["t"] for r in rows if r["t"]]
        hasta = now
        desde = min(min(ts), now - 86400) if ts else now - PRESETS["30d"]
    elif p in PRESETS:
        hasta, desde = now, now - PRESETS[p]
    else:
        raise BadRange(i18n.tr("stats.srv.periodo", "periodo no válido"))
    span = hasta - desde
    g = one("g", "auto")
    if g not in GROUPS:
        g = "hora" if span <= 2 * 86400 else "dia" if span <= 62 * 86400 else "semana" if span <= 400 * 86400 else "mes"
    order = list(GROUPS)
    while order.index(g) < len(order) - 1 and span / GROUPS[g] > MAX_BUCKETS:
        g = order[order.index(g) + 1]
    prev = None if p == "todo" else (desde - span, desde)
    return {"p": p, "desde": int(desde), "hasta": int(hasta), "tz": tz, "group": g, "prev": prev}


def bucket_start(t, group, tz):
    """Inicio (UTC) del tramo local en el que cae t."""
    off = tz * 60
    if group == "hora":
        return (t + off) // 3600 * 3600 - off
    day = (t + off) // 86400 * 86400 - off
    if group == "dia":
        return day
    if group == "semana":
        return day - ((t + off) // 86400 + 3) % 7 * 86400   # el 1-1-1970 fue jueves: lunes = 0
    d = datetime.fromtimestamp(t, timezone(timedelta(minutes=tz)))
    return int(d.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())


def next_bucket(b, group, tz):
    if group == "hora":
        return b + 3600
    if group == "dia":
        return b + 86400
    if group == "semana":
        return b + 7 * 86400
    d = datetime.fromtimestamp(b, timezone(timedelta(minutes=tz)))
    d = d.replace(year=d.year + 1, month=1) if d.month == 12 else d.replace(month=d.month + 1)
    return int(d.timestamp())


def buckets(desde, hasta, group, tz):
    out, b = [], bucket_start(desde, group, tz)
    while b < hasta and len(out) <= MAX_BUCKETS * 2:
        out.append(b)
        b = next_bucket(b, group, tz)
    return out


# ------------------------------------------------------------- gráficos ---
def series(rows, starts, group, tz):
    """Por tramo: swaps por resultado, volumen (XMR, BTC, €) y precio medio de los completados."""
    idx = {b: i for i, b in enumerate(starts)}
    out = [{"t": b, "n": {k: 0 for k in OUTCOMES}, "xmr": 0, "btc": 0, "eur": 0.0, "eur_n": 0, "approx": False,
            "_mk": [0.0, 0.0]} for b in starts]
    for r in rows:
        i = idx.get(bucket_start(r["t"], group, tz))
        if i is None:
            continue
        o = out[i]
        o["n"][r["outcome"]] += 1
        if r["outcome"] != "completado":
            continue
        o["xmr"] += r["xmr"] or 0
        o["btc"] += r["btc"] or 0
        if r["eur"] is not None:
            o["eur"] += r["eur"]
            o["eur_n"] += 1
            o["approx"] = o["approx"] or bool(r["approx"])
        if r["btc"] and r["xmr"] and r["btc_eur"]:
            o["_mk"][0] += r["xmr"] / 1e12 * r["xmr_eur"] / r["btc_eur"]   # BTC que valía ese XMR en el mercado
            o["_mk"][1] += r["xmr"] / 1e12
    for o in out:
        o["rate"] = o["btc"] / 1e8 / (o["xmr"] / 1e12) if o["xmr"] and o["btc"] else None
        mk = o.pop("_mk")
        o["market_swaps"] = mk[0] / mk[1] if mk[1] else None
        if not o["eur_n"]:
            o["eur"] = None
    return out


def market_line(store, desde, hasta, starts, group, tz):
    """XMR en BTC del mercado por tramo (media de XMR/EUR ÷ media de BTC/EUR del historial de precios)."""
    if not starts:
        return []
    step = 3600 if group in ("hora", "dia") else 86400
    if group == "hora" and hasta - desde <= 3 * 86400:
        step = 600
    acc = {}
    for coin in ("btc", "xmr"):
        try:
            pts = store.prices(coin, desde - step, step)
        except Exception:  # noqa: BLE001
            pts = []
        for t, v in pts:
            if t > hasta or v is None:
                continue
            b = bucket_start(max(int(t), desde), group, tz)
            a = acc.setdefault(b, {"btc": [0.0, 0], "xmr": [0.0, 0]})[coin]
            a[0] += v
            a[1] += 1
    out = []
    for b in starts:
        a = acc.get(b)
        out.append([b, a["xmr"][0] / a["xmr"][1] / (a["btc"][0] / a["btc"][1]) if a and a["xmr"][1] and a["btc"][1] else None])
    return out


def _nice(x):
    if x <= 0:
        return 1
    e = math.floor(math.log10(x))
    f = x / 10 ** e
    return (1 if f <= 1 else 2 if f <= 2 else 2.5 if f <= 2.5 else 5 if f <= 5 else 10) * 10 ** e


SIZE_UNITS = {"xmr": 1e12, "btc": 1e8}   # piconeros / satoshis por moneda


def sizes(rows, nbins=8, coin="xmr"):
    """Histograma del tamaño de los swaps completados: [{"lo", "hi", "n"}] en XMR (coin="xmr", lo enviado) o en BTC
    (coin="btc", lo que pagó el cliente). Los rangos van en pasos «redondos» (1, 2, 2,5 o 5 × 10ⁿ)."""
    v = [r[coin] / SIZE_UNITS[coin] for r in rows if r["outcome"] == "completado" and r[coin]]
    if not v:
        return []
    lo, hi = min(v), max(v)
    step = _nice((hi - lo) / nbins) if hi > lo else _nice(hi / 4 or 1)
    start = math.floor(lo / step) * step
    count = max(1, min(40, math.floor((hi - start) / step) + 1))
    out = [{"lo": round(start + i * step, 12), "hi": round(start + (i + 1) * step, 12), "n": 0} for i in range(count)]
    for x in v:
        out[min(count - 1, int((x - start) // step))]["n"] += 1
    return out


def durations(rows):
    """Histograma de la duración de los swaps terminados, por resultado: [{"lo", "hi", "n": {resultado: cuántos}}]."""
    edges = DUR_EDGES + [None]
    out = [{"lo": edges[i], "hi": edges[i + 1], "n": {k: 0 for k in FINISHED}} for i in range(len(DUR_EDGES))]
    for r in rows:
        if r["dur"] is None or r["outcome"] not in FINISHED:
            continue
        i = next(i for i in range(len(out) - 1, -1, -1) if r["dur"] >= out[i]["lo"])
        out[i]["n"][r["outcome"]] += 1
    while out and not sum(out[-1]["n"].values()) and len(out) > 1:
        out.pop()   # sin la cola vacía (los de más de un día casi nunca salen)
    return out


def heatmap(rows, tz):
    """Swaps empezados por día de la semana (0 = lunes) y hora local: 7 filas de 24."""
    grid = [[0] * 24 for _ in range(7)]
    for r in rows:
        lt = r["t"] + tz * 60
        grid[(lt // 86400 + 3) % 7][lt % 86400 // 3600] += 1
    return grid


def top_clients(rows, limit=10):
    by = {}
    for r in rows:
        if not r["peer"]:
            continue
        c = by.setdefault(r["peer"], {"peer": r["peer"], "n": 0, "done": 0, "xmr": 0, "btc": 0, "eur": 0.0, "eur_n": 0,
                                      "approx": False, "last": 0})
        c["n"] += 1
        c["last"] = max(c["last"], r["t"])
        if r["outcome"] == "completado":
            c["done"] += 1
            c["xmr"] += r["xmr"] or 0
            c["btc"] += r["btc"] or 0
            if r["eur"] is not None:
                c["eur"] += r["eur"]
                c["eur_n"] += 1
                c["approx"] = c["approx"] or bool(r["approx"])
    out = sorted(by.values(), key=lambda c: (c["xmr"], c["done"], c["n"], c["last"]), reverse=True)[:limit]
    for c in out:
        if not c["eur_n"]:
            c["eur"] = None
    return out


# ------------------------------------------------------------------ todo ---
def stats(store, qs, now=None):
    """/api/swaps/estadisticas → todo lo de la página."""
    now = int(now or time.time())
    rows = [r for r in rows_from_store(store) if r["t"]]
    rg = parse_range(qs, rows, now)
    desde, hasta, group, tz = rg["desde"], rg["hasta"], rg["group"], rg["tz"]
    cur = [r for r in rows if desde <= r["t"] < hasta]
    prev = [r for r in rows if rg["prev"] and rg["prev"][0] <= r["t"] < rg["prev"][1]] if rg["prev"] else None
    starts = buckets(desde, hasta, group, tz)
    table = sorted(cur, key=lambda r: r["t"], reverse=True)
    latest = {c: store.price_latest(c) for c in ("btc", "xmr")}
    return {"range": {**rg, "prev": list(rg["prev"]) if rg["prev"] else None, "now": now},
            "kpis": kpis(cur), "prev": kpis(prev) if prev is not None else None,
            "series": series(cur, starts, group, tz), "market": market_line(store, desde, hasta, starts, group, tz),
            "sizes": sizes(cur), "sizes_btc": sizes(cur, coin="btc"), "durations": durations(cur), "heatmap": heatmap(cur, tz), "top": top_clients(cur),
            "swaps": table[:MAX_SWAPS], "swaps_total": len(table), "all_swaps": len(rows),
            "first": min((r["t"] for r in rows), default=None),
            "price_now": {"btc_eur": latest["btc"][1], "xmr_eur": latest["xmr"][1]} if all(latest.values()) else None}
