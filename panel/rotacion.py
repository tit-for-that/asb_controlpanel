"""Identidad → Rotación: cambio automático del Peer ID del atomic_xmr cada cierto tiempo.

Los ajustes y el estado van en panel/rotacion.json (entra en las copias de seguridad y las actualizaciones no lo
tocan). Solo guarda datos públicos: los Peer ID elegidos (12D3KooW…), cuándo se rotó y de cuál a cuál. Las claves
siguen donde estaban (vanity/keys) y el cambio se hace por el mismo camino que «Aplicar» a mano.

Este módulo solo decide; panel.py comprueba el atomic_xmr y los swaps, aplica y avisa.
"""
import json
import os
import re
import threading
import time

try:
    from i18n import tr   # textos para la web en el idioma del panel (panel/i18n)
except ImportError:  # suelto, sin panel/i18n.py al lado
    def tr(key, default="", **params):
        return default.format(**params)

MIN_MINUTES, MAX_MINUTES, DEFAULT_MINUTES = 10, 1440, 30
FAIL_RETRY = 600   # tras un fallo al aplicar, se vuelve a intentar a los 10 min (no cada minuto)
PEER_RE = re.compile(r"^12D3KooW[1-9A-HJ-NP-Za-km-z]{40,60}$")

DEFAULTS = {
    "enabled": False, "minutes": DEFAULT_MINUTES, "pool": [],
    # estado (lo escribe el panel, no el formulario)
    "seen_peer": None, "seen_at": None,      # Peer ID actual y desde cuándo (lo que cuenta para «activo ≥ N min»)
    "last": None,                            # última rotación: {"t", "from", "to"}
    "fail": None,                            # último fallo al aplicar: {"t", "error"}
}


def tail(peer, n=6):
    return "…" + str(peer or "")[-n:]


class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()

    def load(self):
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            d = {}
        out = dict(DEFAULTS)
        if isinstance(d, dict):
            out.update({k: d[k] for k in DEFAULTS if k in d})
        out["enabled"] = out["enabled"] is True
        try:
            out["minutes"] = min(MAX_MINUTES, max(MIN_MINUTES, int(out["minutes"])))
        except (TypeError, ValueError):
            out["minutes"] = DEFAULT_MINUTES
        out["pool"] = [p for p in (out["pool"] if isinstance(out["pool"], list) else []) if isinstance(p, str) and PEER_RE.match(p)]
        return out

    def _write(self, d):
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(d, indent=1))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def update(self, **kw):
        with self.lock:
            d = self.load()
            d.update(kw)
            self._write(d)
            return d

    def save_settings(self, enabled, minutes, pool):
        """Lo que se guarda desde la pestaña. Valida y devuelve los ajustes; ValueError con el motivo si algo no vale."""
        try:
            m = int(str(minutes).strip())
        except (TypeError, ValueError):
            raise ValueError(tr("identidad.srv.rot.minutos_num", "El tiempo de rotación tiene que ser un número de minutos")) from None
        if not MIN_MINUTES <= m <= MAX_MINUTES:
            raise ValueError(tr("identidad.srv.rot.minutos_rango", "El tiempo de rotación va de {min} a {max} minutos (24 h)",
                                min=MIN_MINUTES, max=MAX_MINUTES))
        if not isinstance(pool, list) or any(not isinstance(p, str) or not PEER_RE.match(p) for p in pool):
            raise ValueError(tr("identidad.srv.rot.pool_no", "Lista de Peer ID no válida"))
        seen, clean = set(), []
        for p in pool:
            if p not in seen:
                seen.add(p)
                clean.append(p)
        if enabled is True and len(clean) < 2:
            raise ValueError(tr("identidad.srv.rot.marca_dos", "Marca al menos dos Peer ID para poder rotar entre ellos"))
        return self.update(enabled=enabled is True, minutes=m, pool=clean)

    def since(self, current, applied_at=None, now=None):
        """Desde cuándo está el Peer ID actual. applied_at: cuándo se aplicó (la copia de identidad más reciente que
        lo tiene como «nuevo»), si se sabe. Si cambia y no se sabe cuándo, cuenta desde ahora."""
        now = int(now if now is not None else time.time())
        with self.lock:
            d = self.load()
            if not current:
                return d.get("seen_at")
            if d.get("seen_peer") != current:
                d["seen_peer"], d["seen_at"] = current, int(applied_at) if applied_at else now
                self._write(d)
            elif applied_at and (d.get("seen_at") or 0) < applied_at <= now:
                d["seen_at"] = int(applied_at)
                self._write(d)
            return d["seen_at"]


def next_in_pool(order, pool, current):
    """El siguiente marcado después del actual en la lista (en círculo); None si no hay otro.
    order: todos los Peer ID en el orden de la pestaña; pool: los marcados."""
    marked = [p for p in order if p in set(pool)]
    others = [p for p in marked if p != current]
    if not others:
        return None
    if current in order:
        i = order.index(current)
        after = [p for p in order[i + 1:] + order[:i] if p in others]
        return after[0]
    return others[0]


def decide(cfg, now, order, current, since, swaps, held=False, busy=False):
    """¿Toca rotar ahora? → {"rotate", "to", "reasons": [{"code", "text"}], "next_at"}.

    cfg: los ajustes (enabled, minutes, pool, fail). order: Peer ID disponibles (con clave) en el orden de la lista.
    swaps: {"unfinished": n, "last_start": epoch|None, "last_end": epoch|None, "error": str|None}: los swaps sin
    terminar (cualquier estado que no sea final, también los que esperan cancelación, reembolso, castigo o el depósito
    anti-spam), cuándo empezó el último y cuándo terminó el último (entró en su estado final; los intentos que no
    pasaron del inicio, su último estado). Cuentan los N minutos desde lo más tarde de los dos. held: atomic_xmr detenido a mano. busy: otro cambio de identidad en marcha.
    Las condiciones del Peer ID (wallet BTC interna vacía…) las mira panel.py justo antes de aplicar."""
    n = cfg["minutes"] * 60
    reasons, waits = [], []

    def r(code, text):
        reasons.append({"code": code, "text": text})

    if not cfg.get("enabled"):
        return {"rotate": False, "to": None, "reasons": [{"code": "off", "text": tr("identidad.srv.rot.r.off", "Rotación desactivada")}], "next_at": None}
    pool = [p for p in cfg.get("pool") or [] if p in order or p == current]
    target = next_in_pool(order, [p for p in pool if p in order], current) if current else None
    if len(pool) < 2:
        r("pool", tr("identidad.srv.rot.r.pool", "menos de 2 Peer ID seleccionados"))
    if held:
        r("held", tr("identidad.srv.rot.r.held", "atomic_xmr detenido a mano"))
    if busy:
        r("busy", tr("identidad.srv.rot.r.busy", "hay un cambio de identidad en marcha"))
    if not current and not held:
        r("rpc", tr("identidad.srv.rot.r.rpc", "sin respuesta del atomic_xmr (no se sabe el Peer ID actual)"))
    if swaps.get("error"):
        r("swap_err", tr("identidad.srv.rot.r.swap_err", "no se pudo comprobar si hay swaps en curso: {error}", error=swaps["error"]))
    if swaps.get("unfinished"):
        k = swaps["unfinished"]
        r("swap", tr("identidad.srv.rot.r.swap", f"{k} swap en curso" if k == 1 else f"{k} swaps en curso", n=k))
    ls, le = swaps.get("last_start"), swaps.get("last_end")
    if le and now - le < n and le >= (ls or 0):
        r("recent", tr("identidad.srv.rot.r.terminado", "swap reciente (terminó hace {n} min)", n=int(max(0, now - le) // 60)))
        waits.append(le + n)
    elif ls and now - ls < n:
        r("recent", tr("identidad.srv.rot.r.empezado", "swap reciente (empezó hace {n} min)", n=int((now - ls) // 60)))
        waits.append(ls + n)
    if current and since and now - since < n:
        r("timer", tr("identidad.srv.rot.r.timer", "el Peer ID actual lleva {n} min (rota a los {min})", n=int((now - since) // 60),
                     min=cfg["minutes"]))
        waits.append(since + n)
    elif current and not since:
        r("timer", tr("identidad.srv.rot.r.timer_nose", "aún no se sabe desde cuándo está el Peer ID actual"))
    fail = cfg.get("fail") or {}
    if fail.get("t") and now - fail["t"] < FAIL_RETRY:
        r("fail", tr("identidad.srv.rot.r.fail", "falló el último intento: {error}", error=str(fail.get("error") or "")[:200]))
        waits.append(fail["t"] + FAIL_RETRY)
    if current and len(pool) >= 2 and not target:
        r("pool", tr("identidad.srv.rot.r.sin_clave", "ningún otro Peer ID seleccionado tiene su clave guardada"))
    return {"rotate": not reasons, "to": target if not reasons else None, "target": target,
            "reasons": reasons, "next_at": max(waits) if waits else None}
