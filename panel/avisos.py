"""Avisos del panel por SimpleX.

Un hilo mantiene la conexión con simplex-chat (servicio simplex-bot, API en 127.0.0.1:5225) y otro
comprueba cada minuto el ASB, los swaps, el nodo, el saldo, el disco, la GPU y el minado.

Solo hay un destinatario: el contacto que se vinculó con el enlace de un solo uso generado en el
panel. Cualquier otro contacto se borra y sus mensajes se ignoran. Las órdenes del bot son de solo
lectura y nunca devuelven claves, seeds ni contraseñas.
"""
import json
import os
import re
import shutil
import threading
import time
from collections import deque
from datetime import date
from pathlib import Path

import avisos_textos as AT
import i18n
from simplex_client import SimplexClient, WSError

EVENTS = {  # clave: (texto en el panel, activo por defecto)
    "found": ("Minado encontrado", True),
    "swap_new": ("Swap nuevo", True),
    "swap_step": ("Swap: cada cambio de estado (BTC bloqueado, XMR bloqueado, firma, cobro…)", True),
    "swap_end": ("Swap completado", True),
    "swap_problem": ("Swap reembolsado, fallido o retenido", True),
    "asb": ("atomic_xmr parado / recuperado", True),
    "node": ("Nodo Monero caído o desincronizado", True),
    "quote": ("atomic_xmr sin precio (no puede vender)", True),
    "price_floor": ("Tope mínimo de venta activo (el mercado está por debajo)", True),
    "price_node": ("Nodo-cripto: sin precio, recuperado, con fuentes nuevas o con datos nuevos", True),
    "xmr_low": ("Saldo XMR bajo", True),
    "disk": ("Disco casi lleno", True),
    "gpu": ("GPU / minero GPU con fallos", True),
    "rendezvous": ("Rendezvous desactivado que vuelve a responder", True),
    "onion_selftest": ("El .onion no responde a la prueba propia (3 veces seguidas) / vuelve a responder", True),
    "peer_rotation": ("Peer ID rotado (rotación automática en Identidad)", True),
    "nas_fail": ("Copia automática en el NAS fallida", True),
}
# lang: idioma de los avisos y de las respuestas del bot: «panel» (el del panel), «es» o «en» (avisos_textos.LANG_PREFS).
DEFAULTS = {"events": {k: v[1] for k, v in EVENTS.items()}, "xmr_min": 1.0, "disk_pct": 90, "detail": True, "lang": "panel"}
LINK_SECS = 1800
# Nombre con el que se crea el bot (deploy/simplex-start, scripts/instalar-simplex-bot.sh) y el que se ponía hasta la v1.0.82.
BOT_NAME = "Atomic Market"
OLD_BOT_NAME = "ASB Panel"
# Menú de órdenes que el bot enseña en SimpleX, en el idioma de los avisos. El bot entiende las dos versiones siempre.
BOT_COMMANDS = "'Estado':/estado,'Saldo':/saldo,'Swaps':/swaps,'Ayuda':/ayuda"
BOT_COMMANDS_EN = "'Status':/status,'Balance':/balance,'Swaps':/swaps,'Help':/help"
COMMANDS = {"/estado": "estado", "/status": "estado", "/saldo": "saldo", "/balance": "saldo", "/swaps": "swaps"}

# Respuestas del bot (van a SimpleX: no pasan por i18n.tr, que es el idioma del panel). Mismas claves y marcadores.
BOT = {
    "es": {
        "ayuda": ("Órdenes (solo lectura):\n/estado – atomic_xmr, nodo y minado\n/saldo – saldo de cada cartera (Wallets → Carteras)\n"
                  "/swaps – últimos swaps\n\nEl bot no mueve fondos ni muestra claves."),
        "error": "No se pudo obtener: {error}",
        "asb_ok": "atomic_xmr: en marcha", "asb_parado": "atomic_xmr: PARADO ({detalle})",
        "nodo_ok": "Nodo: OK, altura {altura}", "nodo_sync": " (sincronizando)", "nodo_mal": "Nodo: sin respuesta",
        "precio": "Precio ofrecido: {precio}", "swaps_curso": "Swaps en curso: {n}",
        "minando": "Minando {tipo} «{texto}» ({motor})", "disco": "Disco: {uso}% usado",
        "importes_off": "Los importes están desactivados en el panel (Configuración → Avisos SimpleX).",
        "no_consulta": "no se pudo consultar", "no_disponible": "no disponible",
        "sin_confirmar": "{v} sin confirmar", "mas_sin_confirmar": " (+{v} sin confirmar)",
        "cobro_ext": "Bitcoin, dirección de cobro {dir}: {cobro}", "btc_interna": "Bitcoin, wallet interna del atomic_xmr: {v}",
        "reservado": "{v} reservado", "desbloqueado": "desbloqueado {v}", "entrando": "entrando {v}", "bloqueado": "bloqueado {v}",
        "sincronizando": "sincronizando", "ultimo_dato": "último dato conocido", "tag_cobro": " · cobro",
        "ninguna": "• Ninguna cartera {unidad} con saldo", "total": "Total {unidad}: {v}",
        "saldos": "💰 Saldos (Wallets → Carteras)", "sin_dato": "Sin dato ahora: {lista}",
        "no_swaps": "No hay swaps.", "ultimos": "Últimos swaps:",
        "hoy": "hoy {hora}", "ayer": "ayer {hora}", "fecha": "{dia} {mes} {anio}, {hora}",
        "prueba": "🧪 Prueba («{nombre}», con datos de ejemplo):\n",
    },
    "en": {
        "ayuda": ("Commands (read-only):\n/status – atomic_xmr, node and mining\n/balance – balance of each wallet (Wallets → Wallets)\n"
                  "/swaps – latest swaps\n\nThe bot does not move funds or show keys."),
        "error": "Could not get it: {error}",
        "asb_ok": "atomic_xmr: running", "asb_parado": "atomic_xmr: STOPPED ({detalle})",
        "nodo_ok": "Node: OK, height {altura}", "nodo_sync": " (syncing)", "nodo_mal": "Node: not responding",
        "precio": "Offered price: {precio}", "swaps_curso": "Swaps in progress: {n}",
        "minando": "Mining {tipo} “{texto}” ({motor})", "disco": "Disk: {uso}% used",
        "importes_off": "Amounts are turned off in the panel (Settings → SimpleX alerts).",
        "no_consulta": "could not be checked", "no_disponible": "not available",
        "sin_confirmar": "{v} unconfirmed", "mas_sin_confirmar": " (+{v} unconfirmed)",
        "cobro_ext": "Bitcoin, payout address {dir}: {cobro}", "btc_interna": "Bitcoin, atomic_xmr internal wallet: {v}",
        "reservado": "{v} reserved", "desbloqueado": "unlocked {v}", "entrando": "incoming {v}", "bloqueado": "locked {v}",
        "sincronizando": "syncing", "ultimo_dato": "last known value", "tag_cobro": " · payout",
        "ninguna": "• No {unidad} wallet with a balance", "total": "Total {unidad}: {v}",
        "saldos": "💰 Balances (Wallets → Wallets)", "sin_dato": "No data right now: {lista}",
        "no_swaps": "No swaps.", "ultimos": "Latest swaps:",
        "hoy": "today {hora}", "ayer": "yesterday {hora}", "fecha": "{dia} {mes} {anio}, {hora}",
        "prueba": "🧪 Test (“{nombre}”, with example data):\n",
    },
}


def bot_text(lang, key, **values):
    return BOT.get(lang, BOT["es"])[key].format(**values)


def swap_cat(state):
    s = str(state or "").lower()
    if "withheld" in s:
        return "retenido"
    if "mercy" in s:  # concedida y publicada: la devolución sigue en marcha; confirmada: devuelto
        return "depósito devuelto" if "confirmed" in s else "en curso"
    if re.search(r"redeemed|done|complete", s) and "refund" not in s:
        return "completado"
    if re.search(r"refund|cancel", s):
        return "reembolsado"
    if re.search(r"punish|abort|fail|error", s):
        return "fallido"
    return "en curso"


# Estados del ASB (texto exacto de get_swaps: Display de AliceState) → qué significa. Cada aviso que ve el usuario
# sale de un solo estado: antes «xmr is ready to lock» y «xmr lock transaction constructed» también caían en
# «XMR enviado al bloqueo» y el aviso llegaba dos veces.
STATE_TEXTS = {
    "started": "preparando el swap",
    "bitcoin lock transaction in mempool": "BTC del cliente visto en la red, sin confirmar",
    "btc is locked": "BTC del cliente confirmado",
    "xmr is ready to lock": "preparando el envío del XMR al bloqueo",
    "xmr lock transaction constructed": "preparando el envío del XMR al bloqueo",
    "xmr lock transaction sent": "XMR enviado al bloqueo",
    "xmr is locked": "XMR bloqueado y confirmado: esperando la firma del cliente",
    "xmr lock transfer proof sent": "prueba del bloqueo XMR enviada al cliente",
    "encrypted signature is learned": "firma del cliente recibida: cobrando el BTC",
    "bitcoin redeem transaction published": "cobro del BTC enviado",
    "btc is redeemed": "BTC cobrado",
    "waiting for cancel timelock expiration": "esperando el plazo de cancelación",
    "cancel timelock is expired": "plazo de cancelación vencido: se cancela el swap",
    "btc is cancelled": "swap cancelado: en reembolso",
    "btc is refunded": "BTC devuelto al cliente",
    "btc is partially refunded": "BTC devuelto al cliente, salvo el depósito anti-spam",
    "btc is early refundable": "reembolso anticipado al cliente: en marcha",
    "btc is early refunded": "BTC devuelto al cliente (reembolso anticipado)",
    "btc is punishable": "se puede penalizar al cliente",
    "btc is punished": "cliente penalizado: el BTC es tuyo",
    "safely aborted": "abortado sin riesgo (no se movió nada)",
    "xmr is refundable": "se puede recuperar el XMR",
    "xmr refund tx is constructed": "recuperando el XMR",
    "xmr refund tx is published": "recuperando el XMR: transacción enviada",
    "xmr is refunded": "XMR recuperado (swap reembolsado)",
    "btc withhold published": "reteniendo el depósito anti-spam",
    "btc withheld": "depósito anti-spam retenido",
    "btc mercy granted": "devolviendo el depósito anti-spam",
    "btc mercy published": "devolviendo el depósito anti-spam",
    "btc mercy confirmed": "depósito anti-spam devuelto",
}
# Pasos internos de unos segundos: salen en /swaps pero no dan aviso de «cambio de estado» (el siguiente sí).
QUIET_STATES = {"xmr is ready to lock", "xmr lock transaction constructed", "xmr refund tx is constructed"}

# Estados que no están arriba (otra versión del ASB): en orden, el primero que encaja.
STATE_LABELS = [
    (r"withheld", "depósito anti-spam retenido"),
    (r"mercy", "depósito anti-spam devuelto"),
    (r"punished", "cliente penalizado: el BTC es tuyo"),
    (r"punish", "se puede penalizar al cliente"),
    (r"early.?refund", "reembolso anticipado al cliente"),
    (r"xmr.*refund|refund.*xmr", "XMR recuperado (swap reembolsado)"),
    (r"btc.*refund|refund.*btc", "BTC devuelto al cliente"),
    (r"waiting.*cancel", "esperando el plazo de cancelación"),
    (r"cancel.*(expired|timelock)", "plazo de cancelación vencido: se cancela el swap"),
    (r"cancel", "swap cancelado: en reembolso"),
    (r"abort", "abortado sin riesgo (no se movió nada)"),
    (r"btc.*redeemed|redeemed", "BTC cobrado"),
    (r"redeem.*(publish|sent)", "cobro del BTC enviado"),
    (r"enc.*sig", "firma del cliente recibida: cobrando el BTC"),
    (r"transfer.?proof", "prueba del bloqueo XMR enviada al cliente"),
    (r"xmr.*locked|xmr is lock", "XMR bloqueado y confirmado: esperando la firma del cliente"),
    (r"xmr.*lock", "XMR enviado al bloqueo"),
    (r"(btc|bitcoin).*(lock.*(mempool|seen)|(mempool|seen).*lock)", "BTC del cliente visto en la red, sin confirmar"),
    (r"(btc|bitcoin).*(locked|is lock)", "BTC del cliente confirmado"),
    (r"(btc|bitcoin).*(lock|mempool|seen)", "BTC del cliente visto en la red, sin confirmar"),
    (r"start|setup|quote|negotiat", "preparando el swap"),
]


AT.register_states(list(STATE_TEXTS.values()) + [lbl for _, lbl in STATE_LABELS])


def state_label(state):
    """Explica un estado del ASB en castellano; si no se conoce, devuelve el texto tal cual. Siempre el texto de
    fábrica (la línea de tiempo de Swaps, pasos.py, y la comparación para no repetir avisos); el que ve el móvil,
    con los textos propios de Configuración → Avisos, es state_text()."""
    s = str(state or "").strip()
    low = s.lower()
    if low in STATE_TEXTS:
        return STATE_TEXTS[low]
    for rx, label in STATE_LABELS:
        if re.search(rx, low):
            return label
    return s or "estado desconocido"


def state_text(state):
    """state_label con el texto propio del usuario, si lo cambió (solo avisos y órdenes del bot)."""
    return AT.TEXTOS.state(state_label(state))


def swap_values(sw, det):
    """Marcadores de importes de un swap para los textos de los avisos."""
    btc, xmr = pick(sw, "btc_amount"), pick(sw, "xmr_amount")
    price = (f"{(btc / 1e8) / (xmr / 1e12):.8f} BTC/XMR" if isinstance(btc, (int, float)) and isinstance(xmr, (int, float)) and xmr > 0
             else "no disponible")
    if not det:
        return {"importes": "", "importe_btc": "oculto", "importe_xmr": "oculto", "precio": "oculto"}
    return {"importes": f" · {amounts(sw)}", "importe_btc": fmt(btc, 1e8, "BTC", 8), "importe_xmr": fmt(xmr, 1e12, "XMR", 4), "precio": price}


def pick(o, *keys):
    for k in keys:
        if isinstance(o, dict) and o.get(k) is not None:
            return o[k]
    return None


def amounts(sw):
    btc, xmr = pick(sw, "btc_amount"), pick(sw, "xmr_amount")
    out = f"{fmt(btc, 1e8, 'BTC', 8)} ↔ {fmt(xmr, 1e12, 'XMR', 4)}"
    if isinstance(btc, (int, float)) and isinstance(xmr, (int, float)) and xmr > 0:
        out += f" · precio {(btc / 1e8) / (xmr / 1e12):.8f} BTC/XMR"   # lo que se pagó por 1 XMR en este swap
    return out


def fmt(v, div, unit, dec, lang="es"):
    if not isinstance(v, (int, float)):
        return bot_text(lang, "no_disponible")
    return (f"{v / div:.{dec}f}".rstrip("0").rstrip(".") or "0") + " " + unit


MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
MESES_EN = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def fecha_corta(v, now=None, lang="es"):
    """Fecha de un swap en la hora local del equipo: «hoy 05:42», «ayer 23:10» o «18 dic 2026, 05:42» (como la página
    Swaps; en inglés «today 05:42», «18 Dec 2026, 05:42»). Si no se entiende, el texto tal cual (recortado)."""
    import pasos  # pasos importa este módulo
    t = pasos.epoch(v)
    if t is None:
        return str(v or "")[:16] or "—"
    d, n = time.localtime(t), time.localtime(time.time() if now is None else now)
    hm = f"{d.tm_hour:02d}:{d.tm_min:02d}"
    days = (date(n.tm_year, n.tm_mon, n.tm_mday) - date(d.tm_year, d.tm_mon, d.tm_mday)).days
    if days == 0:
        return bot_text(lang, "hoy", hora=hm)
    if days == 1:
        return bot_text(lang, "ayer", hora=hm)
    meses = MESES_EN if lang == "en" else MESES
    return bot_text(lang, "fecha", dia=d.tm_mday, mes=meses[d.tm_mon - 1], anio=d.tm_year, hora=hm)


def short_addr(a):
    a = str(a or "")
    return f"{a[:6]}…{a[-4:]}" if len(a) > 14 else a


COINS = (("btc", "Bitcoin", 1e8, "BTC", 8), ("xmr", "Monero", 1e12, "XMR", 6))


def saldo_text(rows, lang="es"):
    """/saldo con las filas de Wallets → Carteras: cada cartera con saldo (en uso o no), con su etiqueta, dirección
    acortada y desglose (sin confirmar, desbloqueado, bloqueado). La wallet XMR del atomic_xmr sale siempre (es la
    que vende); la interna BTC solo si tiene algo. Las demás, solo con saldo > 0. Nunca claves ni seeds. lang: idioma de
    los avisos (las etiquetas de las carteras son las del panel, tal cual)."""
    b = lambda k, **kw: bot_text(lang, k, **kw)  # noqa: E731
    out, missing = [], []
    for kind, name, div, unit, dec in COINS:
        lines, total = [], 0
        for r in rows or []:
            if r.get("kind") != kind:
                continue
            bal, key = r.get("balance"), r.get("key")
            label = str(r.get("label") or key or "?")
            if not isinstance(bal, (int, float)) or isinstance(bal, bool):
                if key == "xmr:asb":
                    lines.append(f"• {label}: {b('no_disponible')}" + (f" ({str(r['error'])[:80]})" if r.get("error") else ""))
                elif r.get("error") or r.get("syncing"):
                    missing.append(label + (f" ({b('sincronizando')})" if r.get("syncing") else ""))
                continue
            if bal <= 0 and key != "xmr:asb":
                continue
            total += bal
            f = lambda v: fmt(v, div, unit, dec, lang)  # noqa: E731
            extra = []
            pend, avail, locked = r.get("pending"), r.get("available"), r.get("locked")
            num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0  # noqa: E731
            if kind == "btc":
                if num(pend):
                    extra.append(b("sin_confirmar", v=f(pend)))
                if num(locked):
                    extra.append(b("reservado", v=f(locked)))
            else:
                if isinstance(avail, (int, float)) and avail != bal:
                    extra.append(b("desbloqueado", v=f(avail)))
                if num(pend):
                    extra.append(b("entrando", v=f(pend)))
                if num(locked):
                    extra.append(b("bloqueado", v=f(locked)))
            if r.get("syncing"):
                extra.append(b("sincronizando"))
            elif r.get("error"):
                extra.append(b("ultimo_dato"))
            tag = b("tag_cobro") if "cobro" in (r.get("tags") or []) else ""
            addr = f" {short_addr(r.get('address'))}" if r.get("address") else ""
            lines.append(f"• {label}{tag}{addr}: {f(bal)}" + (f" ({', '.join(extra)})" if extra else ""))
        out.append(f"{name}\n" + ("\n".join(lines) if lines else b("ninguna", unidad=unit))
                   + "\n" + b("total", unidad=unit, v=fmt(total, div, unit, dec, lang)))
    text = b("saldos") + "\n\n" + "\n\n".join(out)
    if missing:
        text += "\n\n" + b("sin_dato", lista=", ".join(missing))
    return text


class Avisos:
    def __init__(self, folder, sources, port=5225, service="simplex-bot"):
        self.dir = Path(folder)
        self.settings_file = self.dir / "avisos.json"
        self.state_file = self.dir / "avisos-state.json"
        self.src = sources  # dict de funciones que da el panel
        self.port, self.service = port, service
        self.client, self.uid = None, None
        self.bot_name = None
        self.lock = threading.RLock()
        self.flush_lock = threading.Lock()
        self.pending_link = None  # {"link", "pcc", "until"}
        self.outbox = deque(maxlen=30)
        self.counters = {}
        self.swaps_active = False  # hay algún swap en curso: sus estados se miran cada 15 s
        self.last_error = None
        self.state = self._load(self.state_file, {})
        self.state.setdefault("history", [])
        self.state.setdefault("flags", {})
        # Otros canales de los mismos avisos (hoy, Avisos del panel): cada uno con su «Qué avisar».
        self.channels = []
        self.commands_lang = None   # idioma del menú de órdenes que tiene puesto simplex-chat

    # ------------------------------------------------------------------ persistencia
    @staticmethod
    def _load(path, default):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return default

    def _save(self, path, obj):
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f)
        os.replace(tmp, path)

    def settings(self):
        s = self._load(self.settings_file, {})
        out = json.loads(json.dumps(DEFAULTS))
        out["events"].update({k: bool(v) for k, v in (s.get("events") or {}).items() if k in EVENTS})
        for k in ("xmr_min", "disk_pct", "detail"):
            if k in s:
                out[k] = s[k]
        if s.get("lang") in AT.LANG_PREFS:
            out["lang"] = s["lang"]
        return out

    def lang(self):
        """Idioma de los avisos y de las respuestas del bot («es» o «en»)."""
        return AT.effective_lang(self.settings().get("lang", "panel"))

    def _render(self, key, **values):
        return AT.TEXTOS.render(key, values, lang=self.lang())

    def save_settings(self, new):
        s = self.settings()
        ev = new.get("events") or {}
        s["events"].update({k: bool(v) for k, v in ev.items() if k in EVENTS})
        if "xmr_min" in new:
            v = float(new["xmr_min"])
            if not 0 <= v <= 100000:
                raise ValueError(i18n.tr("avisos.err.saldo_min"))
            s["xmr_min"] = v
        if "disk_pct" in new:
            v = int(new["disk_pct"])
            if not 50 <= v <= 99:
                raise ValueError(i18n.tr("avisos.err.disco"))
            s["disk_pct"] = v
        if "detail" in new:
            s["detail"] = bool(new["detail"])
        if "lang" in new:
            if new["lang"] not in AT.LANG_PREFS:
                raise ValueError(i18n.tr("avisos.err.idioma"))
            s["lang"] = new["lang"]
        self._save(self.settings_file, s)
        self.sync_commands()
        return s

    def _save_state(self):
        with self.lock:
            self._save(self.state_file, self.state)

    # ------------------------------------------------------------------ conexión con simplex-chat
    def start(self):
        threading.Thread(target=self._conn_loop, daemon=True).start()
        threading.Thread(target=self._check_loop, daemon=True).start()

    def connected(self):
        return bool(self.client and self.client.alive)

    def _conn_loop(self):
        while True:
            if not self.connected():
                try:
                    c = SimplexClient(self.port, on_event=self._on_event)
                    uid = c.user_id()
                    try:
                        self.bot_name = ((c.cmd("/user").get("user") or {}).get("profile") or {}).get("displayName")
                    except WSError:
                        pass
                    with self.lock:
                        self.client, self.uid, self.last_error = c, uid, None
                        self.commands_lang = None
                    self.migrate_name()
                    self.sync_commands()
                    self._flush()
                except (OSError, WSError) as e:
                    self.last_error = str(e)[:200]
            time.sleep(5)

    def sync_commands(self):
        """Pone el menú de órdenes del bot en el idioma de los avisos (al conectar y si cambia el idioma)."""
        lang = self.lang()
        if lang == self.commands_lang or not self.connected():
            return
        try:
            self.client.cmd("/set bot commands " + (BOT_COMMANDS_EN if lang == "en" else BOT_COMMANDS))
            self.commands_lang = lang
        except (OSError, WSError):
            pass

    def owner(self):
        return self.state.get("owner")

    def rename(self, name):
        """Cambia el nombre con el que aparece el bot en SimpleX (su perfil). Les llega a los contactos."""
        name = " ".join(str(name or "").split())
        if not 1 <= len(name) <= 50 or name[0] in "/@#'\"":
            raise ValueError(i18n.tr("avisos.err.nombre"))
        if not self.connected():
            raise RuntimeError(i18n.tr("avisos.err.no_conectado"))
        u = self.client.cmd("/user").get("user") or {}
        prof = u.get("profile") or {}
        new = {k: v for k, v in prof.items() if k not in ("profileId", "localAlias")}
        new["displayName"] = name
        r = self.client.cmd(f"/_profile {u.get('userId', self.uid)} " + json.dumps(new))
        if r.get("type") not in ("userProfileUpdated", "userProfileNoChange"):
            raise RuntimeError(i18n.tr("avisos.err.nombre_rechazado", tipo=str(r.get("type"))))
        self.bot_name = name
        if not self.state.get("bot_name_set"):   # desde aquí el nombre es el elegido: migrate_name no lo toca
            self.state["bot_name_set"] = True
            self._save_state()
        return {"ok": True, "name": name}

    def migrate_name(self):
        """Al conectar: un bot que conserva el nombre por defecto antiguo pasa a BOT_NAME, una sola vez. Solo cambia el
        perfil (contactos y enlaces siguen igual). Si falla, se reintenta en la siguiente conexión."""
        if self.bot_name != OLD_BOT_NAME or self.state.get("bot_name_set"):
            return
        try:
            self.rename(BOT_NAME)
        except (OSError, RuntimeError, WSError) as e:
            print("simplex: no se pudo cambiar el nombre del bot:", e, flush=True)

    def _flush(self):
        # Un solo hilo envía a la vez: si dos (la comprobación, una orden del móvil, la reconexión) cogían el
        # mismo outbox[0], el mensaje salía dos veces y el siguiente se perdía.
        with self.flush_lock:
            while self.outbox and self.connected() and self.owner():
                text = self.outbox[0]
                try:
                    self.client.send_text(self.owner()["id"], text)
                    self.outbox.popleft()
                except (OSError, WSError):
                    return

    def send(self, text, record=True):
        if record:
            with self.lock:
                self.state["history"].insert(0, {"t": int(time.time()), "text": text})
                del self.state["history"][30:]
            self._save_state()
        if not self.owner():
            return False
        self.outbox.append(text)
        self._flush()
        return not self.outbox

    def notify(self, event, text):
        """Aviso suelto de otra parte del panel, si ese tipo de aviso está activado (en cada canal, el suyo)."""
        return self.emit(event, text)

    def emit(self, event, text, simplex=True):
        """Un aviso a todos los canales: SimpleX (si su «Qué avisar» lo tiene activado) y los demás (channels), cada
        uno con sus propias casillas. event None: aviso que no se puede desactivar (cambios de seguridad, backups…).
        simplex False: solo a los demás. Devuelve si salió por SimpleX (lo de antes)."""
        for ch in list(self.channels):
            try:
                ch.deliver(event, text)
            except Exception as e:  # noqa: BLE001  (un canal roto no deja sin avisos a los demás)
                print("avisos: error en un canal:", repr(e), flush=True)
        if simplex and (event is None or self.settings()["events"].get(event, True)):
            return self.send(text)
        return False

    def _on_event(self, r):
        t = r.get("type")
        if t == "contactConnected":
            c = r.get("contact") or {}
            cid = c.get("contactId")
            with self.lock:
                p = self.pending_link
                if p and time.time() < p["until"]:
                    old = self.owner()
                    self.state["owner"] = {"id": cid, "name": c.get("localDisplayName", "?"), "since": int(time.time())}
                    self.pending_link = None
                    self._save_state()
                    if old and old["id"] != cid:
                        self._delete_contact(old["id"])
                    threading.Thread(target=self.send, daemon=True, args=(self._render("bot_vinculado"), False)).start()
                else:
                    # Nadie más puede conectarse: el enlace es de un solo uso, pero por si acaso.
                    threading.Thread(target=self._delete_contact, args=(cid,), daemon=True).start()
        elif t == "contactDeletedByContact":
            cid = (r.get("contact") or {}).get("contactId")
            if self.owner() and self.owner()["id"] == cid:
                with self.lock:
                    self.state.pop("owner", None)
                    self.state["unlinked_by_phone"] = int(time.time())
                self._save_state()
        elif t == "newChatItems":
            for it in r.get("chatItems") or []:
                info, ci = it.get("chatInfo") or {}, it.get("chatItem") or {}
                if info.get("type") != "direct" or (ci.get("chatDir") or {}).get("type") != "directRcv":
                    continue
                if not self.owner() or (info.get("contact") or {}).get("contactId") != self.owner()["id"]:
                    continue
                content = ci.get("content") or {}
                if content.get("type") != "rcvMsgContent":
                    continue
                text = ((content.get("msgContent") or {}).get("text") or "").strip()
                if text.startswith("/"):
                    threading.Thread(target=self._command, args=(text,), daemon=True).start()

    def _delete_contact(self, cid):
        try:
            if self.connected():
                self.client.delete_contact(cid)
        except (OSError, WSError):
            pass

    # ------------------------------------------------------------------ vincular / desvincular
    def link(self):
        if not self.connected():
            raise RuntimeError(i18n.tr("avisos.err.no_en_marcha"))
        link, pcc = self.client.invitation(self.uid)
        with self.lock:
            self.pending_link = {"link": link, "pcc": pcc, "until": time.time() + LINK_SECS}
        return {"link": link, "expires": int(self.pending_link["until"])}

    def unlink(self):
        o = self.owner()
        with self.lock:
            self.state.pop("owner", None)
            self.pending_link = None
        self._save_state()
        if o:
            try:
                self.client.send_text(o["id"], self._render("bot_desvinculado"))
            except (OSError, WSError, AttributeError):
                pass
            self._delete_contact(o["id"])
        return {"ok": True}

    def test(self, text=None):
        """«Enviar prueba»: el aviso de prueba o, desde Configuración, un aviso concreto con valores de ejemplo."""
        if not self.owner():
            raise RuntimeError(i18n.tr("avisos.err.vincula"))
        if not self.connected():
            raise RuntimeError(i18n.tr("avisos.err.no_conectado"))
        ok = self.send(text or self._render("prueba"), record=False)
        return {"ok": ok, "message": i18n.tr("avisos.enviado") if ok else i18n.tr("avisos.en_cola")}

    def test_text(self, key, text=None):
        """Configuración → «Enviar prueba» de una fila: el texto escrito (aunque no esté guardado) o el actual, con los
        valores de ejemplo. Marcado como prueba para que no se confunda con un aviso de verdad."""
        if key not in AT.TEMPLATES:
            raise ValueError(i18n.tr("avisos.tx.err.desconocido"))
        lang = self.lang()
        tpl = AT.validate(key, text) if text is not None else AT.TEXTOS.text(key, lang)
        body = tpl.format_map(AT.examples(key, lang))
        t = AT.TEMPLATES[key]
        if lang == i18n.BASE:
            name = t["name"]
        elif t["group"] == AT.STATE_GROUP:
            name = AT.default_text(key, lang)
        else:
            name = AT._tr("avisos.tx.n." + key, lang, default=t["name"])
        return self.test(bot_text(lang, "prueba", nombre=name) + body)

    def status(self):
        p = self.pending_link
        if p and time.time() > p["until"]:
            p = self.pending_link = None
        o = self.owner()
        return {
            "connected": self.connected(),
            "bot_name": self.bot_name,
            "error": None if self.connected() else self.last_error,
            "owner": {"name": o["name"], "since": o["since"]} if o else None,
            "unlinked_by_phone": self.state.get("unlinked_by_phone") if not o else None,
            "pending": {"link": p["link"], "expires": int(p["until"])} if p else None,
            "queued": len(self.outbox),
            "settings": self.settings(),
            "events": {k: i18n.tr("avisos.ev." + k, default=v[0]) for k, v in EVENTS.items()},
            "history": self.state["history"][:20],
        }

    # ------------------------------------------------------------------ órdenes del móvil
    def _command(self, text):
        """Órdenes del móvil, en español o en inglés (/estado o /status, /saldo o /balance, /swaps, /ayuda o /help);
        la respuesta, en el idioma de los avisos."""
        cmd = COMMANDS.get(text.split()[0].lower())
        lang = self.lang()
        try:
            if cmd == "estado":
                reply = self._estado(lang)
            elif cmd == "saldo":
                reply = self._saldo(lang)
            elif cmd == "swaps":
                reply = self._swaps(lang)
            else:
                reply = bot_text(lang, "ayuda")
        except Exception as e:  # noqa: BLE001
            reply = bot_text(lang, "error", error=str(e)[:150])
        self.send(reply, record=False)

    def _estado(self, lang="es"):
        b = lambda k, **kw: bot_text(lang, k, **kw)  # noqa: E731
        sv = self.src["service"]()
        lines = [b("asb_ok") if sv.get("active") == "active" else b("asb_parado", detalle=f"{sv.get('active')}/{sv.get('sub')}")]
        n = self.src["node"]()
        if n:
            lines.append(b("nodo_ok", altura=n.get("height")) + ("" if n.get("synced", True) else b("nodo_sync"))
                         if n.get("ok") else b("nodo_mal"))
        q = self.src["quote"]()
        if q and q.get("ask_price"):
            lines.append(b("precio", precio=q.get("ask_price")))
        act = [s for s in self._swap_list() if swap_cat(self._state_of(s)) == "en curso"]
        lines.append(b("swaps_curso", n=len(act)))
        j = self.src["job"]()
        if j and j.get("status") == "running":
            lines.append(b("minando", tipo=j.get("kind"), texto=j.get("text"), motor=(j.get("engine") or "cpu").upper()))
        du = shutil.disk_usage(self.src["disk_path"])
        lines.append(b("disco", uso=100 * du.used // du.total))
        return "\n".join(lines)

    def _saldo(self, lang="es"):
        b = lambda k, **kw: bot_text(lang, k, **kw)  # noqa: E731
        if not self.settings()["detail"]:
            return b("importes_off")
        if "wallets" in self.src:
            return saldo_text(self.src["wallets"](), lang)
        bal = self.src["balances"]()
        try:
            ext = self.src["btc_redeem"]() if "btc_redeem" in self.src else None
        except Exception:  # noqa: BLE001
            ext = {"address": "", "error": b("no_consulta")}
        if not ext:
            return f"Bitcoin: {fmt(bal.get('btc'), 1e8, 'BTC', 8, lang)}\nMonero: {fmt(bal.get('xmr'), 1e12, 'XMR', 6, lang)}"
        # El BTC de los swaps va a una dirección externa: la wallet interna del ASB no lo ve.
        a = str(ext.get("address") or "")
        short = f"{a[:6]}…{a[-4:]}" if len(a) > 12 else a
        conf, unc = ext.get("confirmed"), ext.get("unconfirmed")
        if isinstance(conf, int):
            cobro = fmt(conf, 1e8, "BTC", 8) + (b("mas_sin_confirmar", v=fmt(unc, 1e8, "BTC", 8)) if isinstance(unc, int) and unc else "")
        else:
            cobro = b("no_disponible") + (f" ({str(ext.get('error'))[:80]})" if ext.get("error") else "")
        return (b("cobro_ext", dir=short, cobro=cobro) + "\n"
                + b("btc_interna", v=fmt(bal.get("btc"), 1e8, "BTC", 8, lang)) + "\n"
                + f"Monero: {fmt(bal.get('xmr'), 1e12, 'XMR', 6, lang)}")

    def _swaps(self, lang="es"):
        import pasos  # pasos importa este módulo
        lst = sorted(self._swap_list(), key=lambda s: pasos.epoch(pick(s, "start_date")) or 0, reverse=True)[:5]
        if not lst:
            return bot_text(lang, "no_swaps")
        det = self.settings()["detail"]
        out = []
        for s in lst:
            st = self._state_of(s)
            line = (f"{fecha_corta(pick(s, 'start_date'), lang=lang)} · {str(pick(s, 'swap_id', 'id') or '')[:8]} · "
                    f"{AT.value('resultado', swap_cat(st), lang)}\n  {AT.TEXTOS.state(state_label(st), lang)}")
            if det:
                line += f"\n  {AT.value('importes', amounts(s), lang)}"
            out.append(line)
        return bot_text(lang, "ultimos") + "\n\n" + "\n\n".join(out)

    # ------------------------------------------------------------------ comprobaciones periódicas
    @staticmethod
    def _state_of(s):
        v = pick(s, "state", "status", "swap_state")
        return json.dumps(v) if isinstance(v, (dict, list)) else v

    def _swap_list(self):
        d = self.src["swaps"]()
        return d.get("swaps") or [] if isinstance(d, dict) else []

    def _flag(self, key, bad, need, msg_bad, msg_good, event):
        """Avisa cuando una condición mala dura `need` comprobaciones seguidas, y cuando se arregla."""
        n = self.counters.get(key, 0) + 1 if bad else 0
        self.counters[key] = n
        flags = self.state["flags"]
        if bad and n >= need and not flags.get(key):
            flags[key] = True
            self._save_state()
            self.emit(event, msg_bad)
        elif not bad and flags.get(key):
            flags[key] = False
            self._save_state()
            self.emit(event, msg_good)

    def _check_loop(self):
        time.sleep(20)
        while True:
            try:
                self.check()
            except Exception as e:  # noqa: BLE001
                print("avisos: error en la comprobación:", repr(e), flush=True)
                # Un fallo en otra comprobación no debe dejar sin avisos de los swaps
                try:
                    self.check_swaps()
                    self._save_state()
                except Exception as e2:  # noqa: BLE001
                    print("avisos: error al mirar los swaps:", repr(e2), flush=True)
            # Con un swap en curso, sus estados se miran cada 15 s (algunos pasos duran menos de un minuto)
            for _ in range(3):
                time.sleep(15)
                if self.swaps_active:
                    try:
                        self.check_swaps()
                        self._save_state()
                    except Exception as e:  # noqa: BLE001
                        print("avisos: error al mirar los swaps:", e, flush=True)
            time.sleep(15)

    def check_swaps(self):
        """Avisa de cada cambio de estado de un swap. Guarda el último estado visto de cada uno y el último aviso
        dado (swap_notified: {swap: texto}), y no repite un aviso con el mismo texto para el mismo swap.

        Lo llaman el bucle de cada minuto, el de 15 s con swaps en curso y el de reserva si check() falla: todo bajo
        self.lock, y el estado se guarda en disco antes de enviar, para que ninguna vuelta (ni un reinicio del panel
        a medias) mande otra vez el mismo aviso."""
        s = self.settings()
        det = s["detail"]
        d = self.src["swaps"]()
        if not (isinstance(d, dict) and "swaps" in d):
            return
        out = []
        with self.lock:
            legacy = self.state.get("seen_swaps")  # versión anterior del panel: solo guardaba la categoría
            first = "swap_states" not in self.state and legacy is None  # primera vez: se apunta sin avisar
            upgrade = "swap_states" not in self.state and legacy is not None
            seen = self.state.setdefault("swap_states", {})
            notified = self.state.setdefault("swap_notified", {})
            active = False
            for sw in d["swaps"]:
                sid = str(pick(sw, "swap_id", "id") or "")
                if not sid:
                    continue
                st = str(self._state_of(sw) or "")
                cat = swap_cat(st)
                active = active or cat == "en curso"
                old = seen.get(sid)
                seen[sid] = st
                if first or old == st:
                    continue
                if upgrade:  # se compara con la categoría que guardaba la versión anterior
                    old_cat = legacy.get(sid)
                    if old_cat == cat:
                        continue
                else:
                    old_cat = swap_cat(old) if old is not None else None
                label = state_label(st)   # el de fábrica: para no repetir el mismo aviso
                if cat != old_cat and cat in ("completado", "depósito devuelto"):
                    kind = "swap_end"
                elif cat != old_cat and cat in ("reembolsado", "fallido", "retenido"):
                    kind = "swap_problem"
                elif old is None and old_cat is None:
                    kind = "swap_new"
                elif st.strip().lower() in QUIET_STATES:
                    continue
                else:  # otro paso dentro de la misma categoría (p. ej. del reembolso: cancelado → BTC devuelto → XMR recuperado)
                    kind = "swap_step"
                if notified.get(sid) == label:  # ese mismo aviso ya se dio (dos estados con el mismo texto)
                    continue
                notified[sid] = label
                out.append((kind, self._render(kind, swap=sid[:8], estado=AT.TEXTOS.state(label), resultado=cat, **swap_values(sw, det))))
            if upgrade:
                self.state.pop("seen_swaps", None)
            if len(seen) > 500:  # no crecer sin fin: se quedan los que siguen en la lista del ASB
                ids = {str(pick(sw, "swap_id", "id") or "") for sw in d["swaps"]}
                for k in [k for k in seen if k not in ids]:
                    del seen[k]
                for k in [k for k in notified if k not in ids]:
                    del notified[k]
            self.swaps_active = active
            self._save_state()  # antes de enviar
        for kind, text in out:  # fuera del lock: enviar espera a simplex-chat
            self.emit(kind, text)

    def check(self):
        s = self.settings()
        det = s["detail"]
        self.sync_commands()   # por si cambió el idioma del panel (con los avisos «igual que el panel»)

        # ASB
        sv = self.src["service"]()
        # Detenido a mano (held): no es un fallo
        self._flag("asb", sv.get("active") != "active" and not sv.get("held"), 2,
                   self._render("asb_down", detalle_estado=f"{sv.get('active')}/{sv.get('sub')}"), self._render("asb_up"), "asb")

        # Nodo
        n = self.src["node"]()
        if n:
            self._flag("node_down", not n.get("ok"), 3, self._render("node_down"), self._render("node_up"), "node")
            self._flag("node_sync", n.get("ok") and n.get("synced") is False, 10,
                       self._render("node_unsync"), self._render("node_sync"), "node")

        # Precio: el ASB no puede calcularlo (y los clientes no le ven). Solo si el ASB está en marcha.
        qh = self.src.get("quote_health")
        if qh and sv.get("active") == "active":
            q = qh()
            mins = int((time.time() - q["since"]) / 60) if q.get("since") else 15
            self._flag("no_quote", q.get("bad"), 15,
                       self._render("quote_bad", minutos=mins, motivo=q.get("reason")), self._render("quote_ok"), "quote")

        # Tope mínimo de venta: un aviso por episodio; el final, solo en la campana.
        fl = self.src["price_floor"]() if self.src.get("price_floor") and sv.get("active") == "active" else None
        flags = self.state["flags"]
        if fl and fl["active"] and not flags.get("price_floor"):
            flags["price_floor"] = True
            self._save_state()
            self.emit("price_floor", self._render("precio_tope", tope=fl["floor"], calculado=fl["base"]))
        elif fl and not fl["active"] and flags.get("price_floor"):
            flags["price_floor"] = False
            self._save_state()
            if fl.get("base"):   # sin tope (lo han quitado) no hay nada que contar
                self.emit("price_floor", self._render("precio_tope_fin", tope=fl["floor"], calculado=fl["base"]), simplex=False)

        # Saldo XMR
        xmr = self.src["balances"]().get("xmr")
        if isinstance(xmr, (int, float)):
            low_was = self.state["flags"].get("xmr_low")
            limit = s["xmr_min"] * (1.1 if low_was else 1.0) * 1e12  # margen para no avisar en bucle
            amount = f": {fmt(xmr, 1e12, 'XMR', 4)}" if det else ""
            self._flag("xmr_low", xmr < limit, 1, self._render("xmr_low", minimo=s["xmr_min"], saldo=amount),
                       self._render("xmr_ok", saldo=amount), "xmr_low")

        # Disco
        du = shutil.disk_usage(self.src["disk_path"])
        pct = 100 * du.used / du.total
        self._flag("disk", pct >= s["disk_pct"], 1, self._render("disk_full", uso=f"{pct:.0f}", libres=du.free // 2**30),
                   self._render("disk_ok", uso=f"{pct:.0f}"), "disk")

        # GPU (solo si el minero GPU está compilado)
        if self.src["gpu_expected"]():
            self._flag("gpu", not self.src["gpu_ok"](), 3, self._render("gpu_down"), self._render("gpu_up"), "gpu")

        # Swaps: nuevos, cada cambio de estado y final
        self.check_swaps()
        self._save_state()

        # Minado
        res = self.src["vanity"]()
        seen_v = self.state.get("seen_vanity")
        ids = [r["id"] for r in res]
        if seen_v is None:
            self.state["seen_vanity"] = ids
        else:
            for r in res:
                if r["id"] not in seen_v:
                    names = {"btc": "Bitcoin", "xmr": "Monero", "onion": ".onion", "peer": "Peer ID"}
                    val = r.get("value", "")
                    shown = val if det or r.get("kind") in ("onion", "peer") else val[:12] + "…"
                    eng = (r.get("engine") or "cpu").upper()
                    self.emit("found", self._render("found", tipo=names.get(r.get("kind"), r.get("kind")), motor=eng,
                                        segundos=r.get("seconds", 0), valor=shown))
            self.state["seen_vanity"] = ids[:200]
        self._save_state()
