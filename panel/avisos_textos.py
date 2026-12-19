"""Textos de los avisos de SimpleX: los de fábrica (aquí) y los que el usuario cambia en Configuración → Avisos →
Configuración (avisos-textos.json en la carpeta del panel: solo los cambiados; entra en los backups).

Cada aviso tiene una clave, un grupo, un nombre, el texto de fábrica con {marcadores} y la lista de marcadores que
admite (con un ejemplo para la vista previa y la prueba). Quien envía un aviso llama a render(clave, **valores): si hay
un texto propio se usa ese; si falla al formatearse (no debería: se valida al guardar), se registra y se usa el de
fábrica. Los estados de los swaps («BTC cobrado»…) también se pueden cambiar, pero solo en los avisos y en /swaps del
bot: la línea de tiempo de la página Swaps (pasos.py) sigue con los de fábrica (avisos.state_label).
"""
import json
import os
import re
import string
import threading
import unicodedata
from pathlib import Path

import i18n

FILE_NAME = "avisos-textos.json"
MAX_LEN = 1000

# Marcadores: nombre → (qué es, ejemplo). Los que empiezan por «·» o «:» en su descripción ya llevan su separador
# y salen vacíos cuando no hay nada que poner (p. ej. importes desactivados).
V = {
    "swap": ("primeros 8 caracteres del ID del swap", "3f9c1a2b"),
    "estado": ("estado del swap, en castellano (los textos de «Swaps: estados»)", "BTC cobrado"),
    "resultado": ("completado, depósito devuelto, reembolsado, fallido o retenido", "completado"),
    "importes": ("« · 0.01 BTC ↔ 0.5 XMR · precio …» (vacío si los importes están desactivados)",
                 " · 0.0125 BTC ↔ 0.5 XMR · precio 0.02500000 BTC/XMR"),
    "importe_btc": ("BTC del swap («oculto» si los importes están desactivados)", "0.0125 BTC"),
    "importe_xmr": ("XMR del swap («oculto» si los importes están desactivados)", "0.5 XMR"),
    "precio": ("precio del swap en BTC/XMR («oculto» si los importes están desactivados)", "0.02500000 BTC/XMR"),
    "detalle_estado": ("estado del servicio (activo/sub)", "inactive/dead"),
    "minutos": ("minutos", "15"),
    "motivo": ("motivo que da el atomic_xmr o la prueba", "sin conexión con el exchange"),
    "nombre": ("nombre del rendezvous", "rendezvous.eigenwallet.org"),
    "veces": ("veces seguidas", "3"),
    "segundos": ("segundos", "4.2"),
    "antes": ("Peer ID anterior (final y etiqueta)", "…7Hq2 (tienda)"),
    "despues": ("Peer ID nuevo (final y etiqueta)", "…k9Lm"),
    "minimo": ("saldo mínimo configurado", "1.0"),
    "saldo": ("«: 0.8 XMR» (vacío si los importes están desactivados)", ": 0.8 XMR"),
    "uso": ("porcentaje de disco usado", "92"),
    "libres": ("GB libres", "14"),
    "tipo": ("qué se ha minado (Bitcoin, Monero, .onion, Peer ID)", "Bitcoin"),
    "motor": ("CPU o GPU", "GPU"),
    "valor": ("lo encontrado (dirección o .onion; acortado si los importes están desactivados)", "bc1qtienda7x…"),
    "orden": ("título de la orden de compra", "Compra 0.5 XMR"),
    "error": ("mensaje de error", "sin mensaje"),
    "intentos": ("número de intentos", "5"),
    "importe": ("cantidad enviada, con su moneda", "0.01 BTC"),
    "desde": ("cartera de origen", "Wallet del atomic_xmr"),
    "hacia": ("dirección de destino, acortada", "bc1qxy2kgdyg…x0wlh"),
    "etiqueta": ("« (nombre en la libreta)» o vacío", " (Ledger)"),
    "tx": ("ID de la transacción", "9b1c…e04f"),
    "partes": ("número de partes", "4"),
    "por_parte": ("XMR de cada parte", "0.25"),
    "comision": ("comisión en XMR", "0.0002"),
    "direccion": ("dirección, acortada", "bc1qxy2kgdyg…x0wlh"),
    "solo_libreta": ("sí o no", "no"),
    "limite_btc": ("límite 24 h en BTC o «sin límite»", "sin límite"),
    "limite_xmr": ("límite 24 h en XMR o «sin límite»", "10"),
    "cambios": ("lo que ha cambiado", "retiradas BTC: sí"),
    "claves": ("«: clave1, clave2» o « (solo comentarios o formato)»", ": monero.finality_confirmations, maker.price"),
    "nombres": ("IPs y nombres del certificado", "192.168.1.20, panel.local"),
    "archivo": ("nombre del archivo descargado", "asb-backup-20261217.tar.gz"),
    "que": ("qué se ha descargado", "las carteras Monero"),
    "activada": ("activada o desactivada", "activada"),
    "mensaje": ("mensaje recibido", "Hola, ¿tienes liquidez para 2 XMR?"),
    "contacto": ("línea en blanco y «Contacto: …», o vacío si no dejó contacto", "\n\nContacto: simplex:/contact#…"),
}


def _t(group, name, text, event=None, required=()):
    return {"group": group, "name": name, "text": text, "event": event, "required": tuple(required)}


SWAP_V = ("swap", "estado", "importes", "importe_btc", "importe_xmr", "precio")
# clave → definición. «vars»: marcadores que admite (si no se da, los que usa el texto de fábrica).
TEMPLATES = {
    # ---- Swaps
    "swap_new": dict(_t("Swaps", "Swap nuevo", "🔄 Swap nuevo {swap}: {estado}{importes}", "swap_new", ["swap"]), vars=SWAP_V),
    "swap_step": dict(_t("Swaps", "Swap: cambio de estado", "➡️ Swap {swap}: {estado}", "swap_step", ["swap"]), vars=SWAP_V),
    "swap_end": dict(_t("Swaps", "Swap completado", "✅ Swap {swap} {resultado}: {estado}{importes}", "swap_end", ["swap"]),
                     vars=SWAP_V + ("resultado",)),
    "swap_problem": dict(_t("Swaps", "Swap reembolsado, fallido o retenido",
                            "⚠️ Swap {swap} {resultado}: {estado}{importes}. Míralo en el panel.", "swap_problem", ["swap"]),
                         vars=SWAP_V + ("resultado",)),
    # ---- Comprar XMR (atomic_btc)
    "compra_fin": _t("Comprar XMR", "Compra: el swap terminó", "Compra de XMR: el swap {swap} terminó ({estado}).", None, ["swap"]),
    "compra_cortada_auto": _t("Comprar XMR", "Compra: orden cortada (se reanuda sola)",
                              "Compra de XMR: la orden «{orden}» se cortó ({error}). El panel la reanuda solo; revísalo en Swaps → BTC → XMR."),
    "compra_cortada_manual": _t("Comprar XMR", "Compra: orden cortada (reanudar a mano)",
                                "Compra de XMR: la orden «{orden}» se cortó ({error}). Reanudar solo está desactivado: pulsa «Reanudar» en Swaps → BTC → XMR."),
    "compra_no_empezo_manual": _t("Comprar XMR", "Compra: no empezó (relanzar a mano)",
                                  "Compra de XMR: la compra se cortó antes de empezar el swap ({error}). Reanudar solo está desactivado: vuelve a lanzarla en Swaps → BTC → XMR."),
    "compra_abandonada": _t("Comprar XMR", "Compra: abandonada tras varios intentos",
                            "Compra de XMR: la compra no llegó a empezar tras {intentos} intentos ({error}). El panel la deja; vuelve a lanzarla en Swaps → BTC → XMR."),
    "compra_no_empezo_auto": _t("Comprar XMR", "Compra: no empezó (se relanza sola)",
                                "Compra de XMR: la compra se cortó antes de empezar el swap ({error}). El panel la vuelve a lanzar sola con el mismo maker y precio máximo."),
    # ---- atomic_xmr
    "asb_down": _t("atomic_xmr", "atomic_xmr parado", "🔴 El atomic_xmr está parado ({detalle_estado})", "asb"),
    "asb_up": _t("atomic_xmr", "atomic_xmr recuperado", "🟢 El atomic_xmr vuelve a estar en marcha", "asb"),
    "quote_bad": _t("atomic_xmr", "Sin precio", "🔴 El atomic_xmr lleva al menos {minutos} min sin poder dar precio: los clientes no lo ven. "
                    "Motivo: {motivo}. Si es el precio y no se arregla solo, reinicia el atomic_xmr.", "quote"),
    "quote_ok": _t("atomic_xmr", "Vuelve a dar precio", "🟢 El atomic_xmr vuelve a dar precio", "quote"),
    "rpc_password": _t("atomic_xmr", "Contraseña interna del RPC regenerada",
                       "🔑 Se ha regenerado la contraseña interna del RPC del atomic_xmr desde el panel."),
    "config_toml": _t("atomic_xmr", "config.toml editado a mano",
                      "📝 config.toml editado a mano desde el panel{claves}. Se aplica al reiniciar el atomic_xmr."),
    # ---- Red y Tor
    "node_down": _t("Red y Tor", "Nodo Monero sin respuesta", "🔴 El nodo Monero no responde desde hace 3 min", "node"),
    "node_up": _t("Red y Tor", "Nodo Monero vuelve a responder", "🟢 El nodo Monero vuelve a responder", "node"),
    "node_unsync": _t("Red y Tor", "Nodo Monero desincronizado", "⚠️ El nodo Monero lleva 10 min sin estar sincronizado", "node"),
    "node_sync": _t("Red y Tor", "Nodo Monero sincronizado", "🟢 El nodo Monero está sincronizado", "node"),
    "rendezvous_back": _t("Red y Tor", "Rendezvous vuelve a responder",
                          "🟢 El rendezvous {nombre} vuelve a responder; puedes activarlo en Estado → Rendezvous", "rendezvous"),
    "onion_fail": _t("Red y Tor", ".onion: falla la prueba propia",
                     "🧅 Tu .onion no responde a una prueba propia por Tor ({veces} veces seguidas): {motivo}. Mira Red → Conexiones en el panel.",
                     "onion_selftest"),
    "onion_ok": _t("Red y Tor", ".onion: vuelve a responder", "🟢 Tu .onion vuelve a responder a la prueba propia por Tor ({segundos} s).",
                   "onion_selftest"),
    "peer_rotation": _t("Red y Tor", "Peer ID rotado", "🔄 Peer ID rotado: {antes} → {despues}", "peer_rotation", ["antes", "despues"]),
    "web_publica": _t("Red y Tor", "Web pública activada / desactivada", "🌐 Web pública de la .onion {activada}"),
    "web_mensaje": _t("Red y Tor", "Mensaje desde la web pública", "📩 Mensaje desde la web de tu .onion:\n\n{mensaje}{contacto}", None, ["mensaje"]),
    # ---- Carteras y retiradas
    "xmr_low": _t("Carteras y retiradas", "Saldo XMR bajo", "⚠️ Saldo XMR por debajo de {minimo} XMR{saldo}", "xmr_low"),
    "xmr_ok": _t("Carteras y retiradas", "Saldo XMR recuperado", "🟢 El saldo XMR vuelve a estar por encima del mínimo{saldo}", "xmr_low"),
    "retirada_btc": _t("Carteras y retiradas", "Retirada BTC (cartera del panel)",
                       "💸 Retirada BTC desde el panel: {importe} de {desde} a {hacia}{etiqueta}\ntx {tx}", None, ["importe", "hacia"]),
    "retirada_btc_asb": _t("Carteras y retiradas", "Retirada BTC (wallet interna del atomic_xmr)",
                           "💸 Retirada BTC desde el panel: {importe} a {hacia}{etiqueta}\ntx {tx}", None, ["importe", "hacia"]),
    "retirada_xmr": _t("Carteras y retiradas", "Retirada XMR", "💸 Retirada XMR desde el panel: {importe} de {desde} a {hacia}{etiqueta}\ntx {tx}",
                       None, ["importe", "hacia"]),
    "reparto_xmr": _t("Carteras y retiradas", "Saldo XMR repartido",
                      "🔀 Saldo XMR repartido desde el panel: {importe} de {desde} en {partes} partes de ≈{por_parte} XMR (comisión {comision} XMR)."
                      " Se desbloquean en unos 20 min.\ntx {tx}", None, ["importe"]),
    "libreta_nueva": _t("Carteras y retiradas", "Nueva dirección de confianza", "📒 Nueva dirección de confianza para retiradas: {direccion}",
                        None, ["direccion"]),
    "reglas_relajadas": _t("Carteras y retiradas", "Reglas de retirada relajadas",
                           "⚠️ Se han relajado las reglas de retirada del panel: solo libreta {solo_libreta}, límite 24 h {limite_btc} BTC / {limite_xmr} XMR"),
    "claves_descargadas": _t("Carteras y retiradas", "Carteras exportadas",
                             "🔐 Se han descargado {que} desde el panel ({archivo}). Dan control total sobre los fondos.", None, ["que"]),
    # ---- Sistema
    "disk_full": _t("Sistema", "Disco casi lleno", "⚠️ Disco al {uso}% ({libres} GB libres)", "disk"),
    "disk_ok": _t("Sistema", "Disco recuperado", "🟢 El disco vuelve a estar al {uso}%", "disk"),
    "gpu_down": _t("Sistema", "GPU sin respuesta", "⚠️ La GPU no responde: el minado irá por CPU. Revisa el driver, ejecuta gpu/build.sh o, si es "
                   "remota, su servicio asb-gpu-worker", "gpu"),
    "gpu_up": _t("Sistema", "GPU recuperada", "🟢 La GPU vuelve a funcionar", "gpu"),
    "found": _t("Sistema", "Minado encontrado", "⛏️ Minado encontrado ({tipo}, {motor}, {segundos} s): {valor}", "found"),
    "panel_password": _t("Sistema", "Contraseña del panel cambiada", "🔑 Se ha cambiado la contraseña para entrar al panel."),
    "ajustes": _t("Sistema", "Ajustes del panel cambiados", "Ajustes del panel cambiados: {cambios}", None, ["cambios"]),
    "ajustes_relajados": _t("Sistema", "Ajustes del panel cambiados (menos seguros)", "⚠️ Ajustes del panel cambiados: {cambios}", None, ["cambios"]),
    "tls": _t("Sistema", "Certificado HTTPS renovado", "🔐 Certificado HTTPS del panel renovado para {nombres}"),
    "tls_nueva_ca": _t("Sistema", "Certificado HTTPS con autoridad nueva",
                       "⚠️ Autoridad del panel NUEVA: hay que instalarla otra vez en tus equipos. 🔐 Certificado HTTPS del panel renovado para {nombres}"),
    "backup": _t("Sistema", "Backup descargado",
                 "🗄️ Se ha descargado un backup completo del atomic_xmr desde el panel ({archivo}). Contiene las claves de las wallets."),
    "bot_vinculado": _t("Sistema", "Móvil vinculado", "Móvil vinculado al panel atomic_xmr. Recibirás aquí los avisos.\nEscribe /ayuda para ver las órdenes."),
    "bot_desvinculado": _t("Sistema", "Móvil desvinculado", "Este móvil se ha desvinculado del panel atomic_xmr. No recibirás más avisos."),
    "prueba": _t("Sistema", "Aviso de prueba", "Aviso de prueba del panel atomic_xmr. Si lo lees, los avisos funcionan."),
}

STATE_GROUP = "Swaps: estados"
_STATE_KEYS = {}   # texto de fábrica del estado → clave


def _slug(text):
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:60]


def register_states(labels):
    """Los estados de los swaps (avisos.STATE_TEXTS / STATE_LABELS), uno por texto distinto, sin marcadores."""
    for lbl in labels:
        if lbl in _STATE_KEYS:
            continue
        key = "estado_" + _slug(lbl)
        _STATE_KEYS[lbl] = key
        TEMPLATES[key] = dict(_t(STATE_GROUP, lbl[:1].upper() + lbl[1:], lbl), vars=())


def _fields(text):
    """[(nombre, conversión, formato)] de un texto; ValueError si las llaves no están bien."""
    return [(f, c, s) for _, f, s, c in string.Formatter().parse(text) if f is not None]


def allowed(key):
    t = TEMPLATES[key]
    v = t.get("vars")
    return tuple(v) if v is not None else tuple(dict.fromkeys(f for f, _, _ in _fields(t["text"])))


def examples(key):
    return {k: V[k][1] for k in allowed(key)}


def validate(key, text):
    """Devuelve el texto limpio o lanza ValueError con un mensaje para la página."""
    if key not in TEMPLATES:
        raise ValueError(i18n.tr("avisos.tx.err.desconocido"))
    if not isinstance(text, str):
        raise ValueError(i18n.tr("avisos.tx.err.no_texto"))
    text = text.replace("\r\n", "\n").strip()
    if not text:
        raise ValueError(i18n.tr("avisos.tx.err.vacio"))
    if len(text) > MAX_LEN:
        raise ValueError(i18n.tr("avisos.tx.err.largo", n=len(text), max=MAX_LEN))
    if re.search(r"<\s*/?\s*[a-zA-Z!][^>]*>", text) or re.search(r"&(#\d+|#x[0-9a-f]+|[a-z]+);", text, re.I):
        raise ValueError(i18n.tr("avisos.tx.err.html"))
    if any(ord(c) < 32 and c not in "\n\t" for c in text):
        raise ValueError(i18n.tr("avisos.tx.err.control"))
    try:
        fields = _fields(text)
    except ValueError:
        raise ValueError(i18n.tr("avisos.tx.err.llaves")) from None
    ok = allowed(key)
    for f, conv, spec in fields:
        if f not in ok:
            raise ValueError(i18n.tr("avisos.tx.err.marcador", campo="{" + f + "}") + (
                i18n.tr("avisos.tx.err.admite", lista=", ".join("{" + x + "}" for x in ok)) if ok else i18n.tr("avisos.tx.err.no_admite")))
        if conv or spec:
            raise ValueError(i18n.tr("avisos.tx.err.formato", campo="{" + f + "}"))
    used = {f for f, _, _ in fields}
    missing = [r for r in TEMPLATES[key]["required"] if r not in used]
    if missing:
        raise ValueError(i18n.tr("avisos.tx.err.falta", lista=", ".join("{" + m + "}" for m in missing)))
    text.format_map(examples(key))   # última comprobación con los ejemplos
    return text


class Textos:
    def __init__(self, folder=None):
        self.path = Path(folder) / FILE_NAME if folder else None
        self.lock = threading.Lock()
        self._cache, self._mtime = {}, None

    def overrides(self):
        if not self.path:
            return {}
        try:
            m = self.path.stat().st_mtime_ns
        except OSError:
            return {}
        with self.lock:
            if m != self._mtime:
                try:
                    d = json.loads(self.path.read_text())
                    self._cache = {k: v for k, v in (d.get("texts") or {}).items() if k in TEMPLATES and isinstance(v, str)}
                except (OSError, ValueError, AttributeError) as e:
                    print("avisos: avisos-textos.json no se puede leer, se usan los textos de fábrica:", e, flush=True)
                    self._cache = {}
                self._mtime = m
            return dict(self._cache)

    def _write(self, texts):
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"version": 1, "texts": texts}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def save(self, changes):
        """changes: {clave: texto o None (restaurar)}. Valida todo antes de escribir nada. → {clave: texto guardado}"""
        if not isinstance(changes, dict) or not changes:
            raise ValueError(i18n.tr("avisos.tx.err.nada"))
        cur = self.overrides()
        clean = {}
        for k, v in changes.items():
            if k not in TEMPLATES:
                raise ValueError(i18n.tr("avisos.tx.err.desconocido_k", clave=k))
            if v is None:
                clean[k] = None
                continue
            try:
                v = validate(k, v)
            except ValueError as e:
                raise ValueError(f"{template_name(k)}: {e}") from None
            clean[k] = None if v == TEMPLATES[k]["text"] else v   # igual que el de fábrica: no se guarda
        for k, v in clean.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        self._write(cur)
        return cur

    def text(self, key):
        return self.overrides().get(key) or TEMPLATES[key]["text"]

    def render(self, key, values=None, custom=True):
        t = TEMPLATES[key]
        vals = {k: ("" if v is None else v) for k, v in (values or {}).items()}
        own = self.overrides().get(key) if custom else None
        if own:
            try:
                return Msg.of(own.format_map(vals), key, vals, custom=True)
            except (KeyError, ValueError, IndexError, AttributeError, TypeError) as e:
                print(f"avisos: el texto propio de «{key}» no se pudo usar ({e!r}); se envía el de fábrica", flush=True)
        try:
            return Msg.of(t["text"].format_map(vals), key, vals)
        except (KeyError, ValueError, IndexError) as e:   # error de programación: que el aviso salga igual
            print(f"avisos: faltan datos para «{key}» ({e!r})", flush=True)
            return t["text"]

    def state(self, label):
        """Texto de un estado de swap para los avisos: el propio si lo hay."""
        key = _STATE_KEYS.get(label)
        return (self.overrides().get(key) or label) if key else label

    def catalog(self):
        """Para Configuración → Avisos SimpleX → Configuración. «group» y «name» van en el idioma del panel (la página);
        «group_id» es el grupo de siempre. Los textos (de fábrica y propios) y los ejemplos son lo que llega a SimpleX y
        no se traducen."""
        own = self.overrides()
        out = []
        for k, t in TEMPLATES.items():
            ex = examples(k)
            cur = own.get(k) or t["text"]
            try:
                preview = cur.format_map(ex)
            except (KeyError, ValueError, IndexError):
                preview = t["text"].format_map(ex)
            out.append({"key": k, "group_id": t["group"], "group": group_name(t["group"]), "name": template_name(k),
                        "default": t["text"], "text": cur, "custom": k in own, "event": t["event"], "required": list(t["required"]),
                        "vars": [{"name": v, "help": i18n.tr("avisos.tx.var." + v, default=V[v][0]), "example": V[v][1]}
                                 for v in allowed(k)], "preview": preview})
        return out


# ---------------------------------------------------------------- en el idioma del panel
# Los avisos que llegan a SimpleX salen siempre con estos textos (o los propios). La página de Configuración y la campana
# del panel (avisos_panel.py) los enseñan en el idioma elegido: nombres y grupos (avisos.tx.*), la plantilla de fábrica
# traducida (avisos.tpl.<clave>) y, dentro de los valores, las palabras fijas del panel (estados, resultados, «oculto»…).
GROUP_IDS = {"Swaps": "swaps", "Comprar XMR": "comprar_xmr", "atomic_xmr": "atomic_xmr", "Red y Tor": "red_y_tor",
             "Carteras y retiradas": "carteras", "Sistema": "sistema", STATE_GROUP: "estados"}


def group_name(group):
    return i18n.tr("avisos.tx.grupo." + GROUP_IDS[group], default=group) if group in GROUP_IDS else group


def state_key(label):
    """Clave de i18n de un estado de swap (avisos.estado.<slug>), del texto de fábrica."""
    return "avisos.estado." + _slug(label)


def template_name(key):
    t = TEMPLATES[key]
    if t["group"] == STATE_GROUP:
        lbl = i18n.tr(state_key(t["text"]), default=t["text"])
        return lbl[:1].upper() + lbl[1:]
    return i18n.tr("avisos.tx.n." + key, default=t["name"])


class Msg(str):
    """El texto de un aviso (un str normal: es lo que se envía) que recuerda de qué plantilla salió y con qué valores,
    para que la campana del panel lo pueda enseñar en otro idioma. custom: salió de un texto propio (no se traduce)."""
    key, values, custom = None, None, False

    @classmethod
    def of(cls, text, key, values, custom=False):
        m = cls(text)
        m.key, m.custom = key, custom
        m.values = {k: v if isinstance(v, (int, float)) else str(v) for k, v in (values or {}).items()}
        return m


# Palabras fijas que el panel mete en los valores (en español): exactas (todo el valor) o frases (dentro del valor).
VALUE_EXACT = {"completado": "completado", "depósito devuelto": "deposito_devuelto", "reembolsado": "reembolsado",
               "fallido": "fallido", "retenido": "retenido", "en curso": "en_curso", "oculto": "oculto",
               "no disponible": "no_disponible", "sí": "si", "no": "no", "sin límite": "sin_limite", "activada": "activada",
               "desactivada": "desactivada", "sin mensaje": "sin_mensaje", "las carteras Monero": "carteras_monero",
               "el wallet.dat de Bitcoin Core": "wallet_dat",
               " (solo comentarios o formato)": "solo_comentarios"}
VALUE_PHRASES = {" · precio ": "precio", "\n\nContacto: ": "contacto", "no disponible": "no_disponible",
                 "pedir contraseña del panel": "pedir_contrasena", "sincronizar carteras Monero": "sync_xmr",
                 "retiradas BTC": "retiradas_btc", "retiradas XMR": "retiradas_xmr", ": sí": "dos_puntos_si",
                 "Tor no llega a la .onion": "r_unreachable", "tiempo agotado esperando al atomic_xmr": "r_timeout",
                 "el atomic_xmr cerró la conexión": "r_closed", "respuesta inesperada (no parece libp2p)": "r_proto",
                 "el atomic_xmr no acepta /noise": "r_noise"}
VALUE_FIELDS = {"resultado", "importes", "importe_btc", "importe_xmr", "precio", "solo_libreta", "limite_btc", "limite_xmr",
                "activada", "contacto", "claves", "que", "cambios", "motivo", "error", "estado", "valor"}


def _value(name, v):
    if name not in VALUE_FIELDS or not isinstance(v, str) or not v:
        return v
    if name == "estado" and v in _STATE_KEYS:
        return i18n.tr(state_key(v), default=v)
    if v in VALUE_EXACT:
        return i18n.tr("avisos.val." + VALUE_EXACT[v], default=v)
    for es, k in sorted(VALUE_PHRASES.items(), key=lambda x: -len(x[0])):
        if es in v:
            v = v.replace(es, i18n.tr("avisos.val." + k, default=es))
    m = re.search(r" y (\d+) más$", v) if name == "claves" else None
    return v[:m.start()] + i18n.tr("avisos.val.y_mas", n=m.group(1)) if m else v


def localized(text):
    """El aviso en el idioma del panel (para la campana y las notificaciones del escritorio): la plantilla de fábrica
    traducida con los valores. Si es el español, un texto propio o no se sabe de qué plantilla salió: el texto tal cual."""
    key = getattr(text, "key", None)
    return localized_from(key, getattr(text, "values", None), getattr(text, "custom", False)) or str(text)


def localized_from(key, values, custom=False):
    if not key or custom or key not in TEMPLATES or i18n.current() == i18n.BASE:
        return None
    vals = {k: ("" if v is None else _value(k, v)) for k, v in (values or {}).items()}
    out = i18n.tr("avisos.tpl." + key, **vals)
    return out or None


# Uno para todo el panel: panel.py lo apunta a su carpeta con configure(); sin eso (pruebas, otros módulos sueltos)
# se usan los textos de fábrica.
TEXTOS = Textos()


def configure(folder):
    global TEXTOS
    TEXTOS = Textos(folder)
    return TEXTOS


def render(key, **values):
    return TEXTOS.render(key, values)
