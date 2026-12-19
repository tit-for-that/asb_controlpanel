"""Línea de tiempo de un swap: los pasos por los que ha pasado (con la hora a la que entró en cada uno) y los que
le quedan si sigue el camino normal.

Sirve para los dos sentidos: XMR → BTC (los swaps de clientes del atomic_xmr, estados de Alice con el texto de
get_swaps) y BTC → XMR (las compras con la herramienta atomic_btc, estados de Bob con el nombre de la base de datos).
Los textos de Alice son los mismos que los de los avisos de SimpleX (avisos.state_label): no se repiten aquí.

Cada paso: {"state", "label", "hint", "at", "status", "tone", "note"}
  status: done (pasado) · current (en el que está) · future (el que le falta si todo va bien)
  tone:   ok (camino normal) · warn (cancelación, reembolso, depósito anti-spam) · bad (castigo, abortado)
  at:     segundos desde 1970 (UTC) con decimales, o None si no se sabe
"""
import calendar
import re

import avisos as AV
import i18n

_TS = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{1,2}):(\d{1,2})(\.\d+)?\s*"
                 r"(Z|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?", re.I)


def epoch(v):
    """«2026-12-03 9:05:03.123 +00:00:00» (entered_at de la base de datos de un swap), ISO o un número → segundos
    desde 1970 en UTC. Sin zona horaria se toma como UTC (así lo guardan atomic_xmr y atomic_btc). → None si no se entiende."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if v > 0 else None
    m = _TS.search(str(v or ""))
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) for x in m.groups()[:6])
    try:
        t = calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0))
    except (ValueError, OverflowError):
        return None
    if m.group(7):
        t += float(m.group(7))
    z = m.group(8)
    if z and z.upper() != "Z":
        parts = [int(p) for p in re.findall(r"\d+", z)]
        if len(parts) == 1 and len(z.lstrip("+-")) == 4:   # «+0130»
            parts = [parts[0] // 100, parts[0] % 100]
        off = parts[0] * 3600 + (parts[1] if len(parts) > 1 else 0) * 60 + (parts[2] if len(parts) > 2 else 0)
        t -= off if z[0] == "+" else -off
    return round(t, 3)


class Side:
    """Un sentido de swap: el camino normal (en orden), los pasos que se ven en él, los internos de unos segundos
    y los que salen mal del todo."""

    def __init__(self, happy, quiet, bad, label, key=None):
        self.happy = list(happy)
        self.pos = {s: i for i, s in enumerate(self.happy)}
        self.quiet = set(quiet)
        self.expected = [s for s in self.happy if s not in self.quiet]
        self.bad = set(bad)
        self._label = label
        self._key = key or (lambda _s: None)

    def tone(self, state):
        if state in self.pos:
            return "ok"
        return "bad" if state in self.bad else "warn"

    def label(self, state):
        """→ (texto, explicación) en el idioma del panel (web). Las claves en español (pasos.*) son exactamente los
        textos de fábrica, así que en español sale lo mismo que antes; un estado sin clave sale tal cual."""
        text = self._label(state) or str(state or "estado desconocido")
        key = self._key(state) if text != "estado desconocido" else "pasos.estado_desconocido"
        if key:
            text = i18n.tr(key, default=text)
        main, _, hint = text.partition(": ")
        return main[:1].upper() + main[1:], hint


OUTCOMES = {"en_curso": "En curso", "castigado": "Castigado", "abortado": "Abortado", "deposito_retenido": "Depósito retenido",
            "deposito_devuelto": "Depósito devuelto", "deposito_recuperado": "Depósito recuperado",
            "reembolsado": "Reembolsado", "completado": "Completado", "terminado": "Terminado"}


def outcome_code(state, completed, happy_end):
    """Cómo acabó (o que sigue en curso) → (código, tono). Código: una clave de OUTCOMES (pasos.outcome.<código>)."""
    s = re.sub(r"(?<!^)(?=[A-Z])", " ", str(state or "")).lower()
    if not completed:
        return "en_curso", "ok"
    for rx, code, tone in ((r"punish", "castigado", "bad"), (r"abort", "abortado", "bad"),
                           (r"withh", "deposito_retenido", "warn"), (r"mercy", "deposito_devuelto", "warn"),
                           (r"reclaim", "deposito_recuperado", "warn"), (r"refund|cancel", "reembolsado", "warn")):
        if re.search(rx, s):
            return code, tone
    return ("completado", "ok") if state == happy_end else ("terminado", "ok")


def outcome(state, completed, happy_end):
    """Cómo acabó (o que sigue en curso) → (texto en el idioma del panel, tono)."""
    code, tone = outcome_code(state, completed, happy_end)
    return i18n.tr(f"pasos.outcome.{code}", default=OUTCOMES[code]), tone


def build(side, history, state, completed, notes=None):
    """history: [{"state", "at"}] en orden (de la base de datos del swap o de lo que fue viendo el panel); state: el
    estado de ahora; completed: si ya terminó. notes: {estado: texto} que se añade a ese paso (confirmaciones…).
    → {"steps": [...], "outcome", "outcome_code", "tone", "started", "ended"} (outcome: el texto en el idioma del
    panel; outcome_code: el de OUTCOMES, para el navegador)"""
    notes = notes or {}
    h = []
    for e in history or []:
        st = e.get("state") if isinstance(e, dict) else None
        if not st:
            continue
        if h and h[-1]["state"] == st:
            continue   # el mismo estado guardado otra vez (reintento): cuenta desde la primera vez
        h.append({"state": str(st), "at": epoch(e.get("at"))})
    if state and (not h or h[-1]["state"] != state):
        h.append({"state": str(state), "at": None})   # lo último aún no está en el historial
    # Los pasos internos de unos segundos no se enseñan una vez pasados (salvo si es el de ahora).
    h = [e for i, e in enumerate(h) if e["state"] not in side.quiet or i == len(h) - 1]
    steps = []
    for i, e in enumerate(h):
        label, hint = side.label(e["state"])
        last = i == len(h) - 1
        steps.append({"state": e["state"], "label": label, "hint": hint if last else "", "at": e["at"],
                      "status": "current" if last and not completed else "done", "tone": side.tone(e["state"]),
                      "note": notes.get(e["state"]) if last else None})
    off = any(s["tone"] != "ok" for s in steps)
    if not completed and not off:
        reached = max((side.pos[s["state"]] for s in steps), default=-1)
        for st in side.expected:
            if side.pos[st] > reached:
                label, _hint = side.label(st)
                steps.append({"state": st, "label": label, "hint": "", "at": None, "status": "future", "tone": "ok", "note": None})
    code, tone = outcome_code(h[-1]["state"] if h else state, completed, side.happy[-1])
    text = i18n.tr(f"pasos.outcome.{code}", default=OUTCOMES[code])
    if not completed and off:
        tone = "bad" if steps and steps[-1]["tone"] == "bad" else "warn"
    times = [s["at"] for s in steps if s["at"] is not None]
    return {"steps": steps, "outcome": text, "outcome_code": code, "tone": tone, "started": times[0] if times else None,
            "ended": times[-1] if completed and times else None}


# --------------------------------------------------------- XMR → BTC (Alice) ---
def slug(state):
    """«btc is locked» → «btc_is_locked» (la clave pasos.alice.<slug> de cada estado de avisos.STATE_TEXTS)."""
    return re.sub(r"[^a-z0-9]+", "_", str(state or "").lower()).strip("_")


# Los textos de los estados que no están en avisos.STATE_TEXTS (avisos.STATE_LABELS) que no son ya uno de ellos.
ALICE_OTROS = {"reembolso anticipado al cliente": "pasos.alice_otros.reembolso_anticipado"}


def alice_key(state):
    """Clave de pasos.* del texto de un estado de Alice para la web (mismo texto en español que avisos.state_label,
    que sigue siendo el de los avisos de SimpleX), o None si no tiene (un estado desconocido sale tal cual)."""
    low = str(state or "").strip().lower()
    if low in AV.STATE_TEXTS:
        return f"pasos.alice.{slug(low)}"
    for rx, label in AV.STATE_LABELS:
        if re.search(rx, low):
            if label in ALICE_OTROS:
                return ALICE_OTROS[label]
            same = next((st for st, txt in AV.STATE_TEXTS.items() if txt == label), None)
            return f"pasos.alice.{slug(same)}" if same else None
    return None


ALICE = Side(
    happy=["started", "bitcoin lock transaction in mempool", "btc is locked", "xmr is ready to lock",
           "xmr lock transaction constructed", "xmr lock transaction sent", "xmr is locked", "xmr lock transfer proof sent",
           "encrypted signature is learned", "bitcoin redeem transaction published", "btc is redeemed"],
    quiet=AV.QUIET_STATES | {"started"},
    bad={"btc is punishable", "btc is punished", "safely aborted"},
    label=AV.state_label, key=alice_key)


def alice(history, state, completed, notes=None):
    return build(ALICE, history, state, completed, notes)


# --------------------------------------------------------- BTC → XMR (Bob) ---
# Nombres de BobState en la base de datos de atomic_btc → qué significa (lo usa también la lista de Comprar XMR).
BOB_LABELS = {
    "Started": "empezado", "ExecutionSetupDone": "acordado con el maker", "SwapSetupCompleted": "acordado con el maker",
    "BtcLockReadyToPublish": "BTC listo para bloquear", "BtcLocked": "BTC bloqueado",
    "XmrLockProofReceived": "el maker dice que bloqueó el XMR", "XmrLockTransactionSeen": "XMR del maker visto",
    "XmrLocked": "XMR bloqueado", "EncSigReadyToBeSent": "firmando", "EncSigSent": "firma enviada",
    "BtcRedeemed": "el maker cobró el BTC: recogiendo el XMR", "XmrRedeemConstructed": "recogiendo el XMR",
    "XmrRedeemPublished": "XMR enviado a tu atomic_xmr", "XmrRedeemed": "XMR recibido: compra terminada",
    "WaitingForCancelTimelockExpiration": "esperando al plazo para cancelar", "CancelTimelockExpired": "plazo vencido: se puede reembolsar",
    "BtcCancelPublished": "cancelación publicada", "BtcCancelled": "cancelado", "BtcRefundPublished": "reembolso publicado",
    "BtcRefunded": "BTC reembolsado", "BtcEarlyRefundPublished": "reembolso anticipado publicado",
    "BtcEarlyRefunded": "BTC reembolsado (anticipado)", "BtcPartialRefundPublished": "reembolso parcial publicado",
    "BtcPartiallyRefunded": "reembolsado en parte: el maker retiene el depósito", "WaitingForReclaimTimelockExpiration": "esperando para recuperar el depósito",
    "ReclaimTimelockExpired": "se puede recuperar el depósito", "BtcReclaimPublished": "recuperando el depósito",
    "BtcReclaimConfirmed": "depósito recuperado", "BtcWithholdPublished": "el maker retiene el depósito", "BtcWithheld": "depósito retenido",
    "BtcMercyPublished": "el maker devuelve el depósito", "BtcMercyConfirmed": "depósito devuelto", "BtcPunished": "penalizado",
    "SafelyAborted": "abortado sin riesgo (no se movió nada)",
}

BOB = Side(
    happy=["Started", "ExecutionSetupDone", "SwapSetupCompleted", "BtcLockReadyToPublish", "BtcLocked", "XmrLockProofReceived",
           "XmrLockTransactionSeen", "XmrLocked", "EncSigReadyToBeSent", "EncSigSent", "BtcRedeemed", "XmrRedeemConstructed",
           "XmrRedeemPublished", "XmrRedeemed"],
    # SwapSetupCompleted es el mismo paso con otro nombre; los demás no siempre salen o duran segundos
    quiet={"SwapSetupCompleted", "BtcLockReadyToPublish", "XmrLockTransactionSeen", "EncSigReadyToBeSent",
           "XmrRedeemConstructed", "XmrRedeemPublished"},
    bad={"BtcPunished", "SafelyAborted"},
    label=lambda s: BOB_LABELS.get(s) or re.sub(r"(?<!^)(?=[A-Z])", " ", str(s or "")).lower(),
    key=lambda s: f"pasos.bob.{s}" if s in BOB_LABELS else None)


def bob(history, state, completed):
    return build(BOB, history, state, completed)
