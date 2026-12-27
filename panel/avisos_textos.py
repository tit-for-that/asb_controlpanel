"""Textos de los avisos de SimpleX: los de fábrica (aquí) y los que el usuario cambia en Configuración → Avisos →
Configuración (avisos-textos.json en la carpeta del panel: solo los cambiados; entra en los backups).

Cada aviso tiene una clave, un grupo, un nombre, el texto de fábrica con {marcadores} y la lista de marcadores que
admite (con un ejemplo para la vista previa y la prueba). Quien envía un aviso llama a render(clave, **valores): si hay
un texto propio se usa ese; si falla al formatearse (no debería: se valida al guardar), se registra y se usa el de
fábrica. Los estados de los swaps («BTC cobrado»…) también se pueden cambiar, pero solo en los avisos y en /swaps del
bot: la línea de tiempo de la página Swaps (pasos.py) sigue con los de fábrica (avisos.state_label).

Idioma de los avisos (Avisos SimpleX → Configuración, avisos.json → «lang»: «panel», «es» o «en»; por defecto «panel», el
idioma del panel): los textos de fábrica salen en ese idioma. Los de fábrica en español son los de TEMPLATES (aquí); los
ingleses son avisos.tpl.<clave> y avisos.estado.<slug> de panel/i18n/en.json (los mismos que enseña la campana), con las
palabras fijas de los valores («oculto», «completado»…) en avisos.val.* (ver defaults() y _value()). Los textos propios
del usuario (avisos-textos.json) no se tocan nunca: salen tal cual en cualquier idioma.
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
    "hora": ("hora a la que caduca el precio", "18:40"),
    "motivo": ("motivo que da el atomic_xmr o la prueba", "sin conexión con el exchange"),
    "tope": ("precio mínimo de venta, en BTC por XMR", "0.00580000"),
    "calculado": ("precio de mercado con tu comisión, en BTC por XMR", "0.00561000"),
    "fuente": ("exchange o swap del que sale el precio", "Kraken"),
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


# Ejemplos en inglés (vista previa y «Enviar prueba» con los avisos en inglés): los que llevan palabras en castellano.
V_EN = {
    "estado": "BTC redeemed", "resultado": "completed",
    "importes": " · 0.0125 BTC ↔ 0.5 XMR · price 0.02500000 BTC/XMR",
    "motivo": "no connection to the exchange", "antes": "…7Hq2 (shop)", "orden": "Buy 0.5 XMR", "error": "no message",
    "desde": "atomic_xmr wallet", "limite_btc": "no limit", "cambios": "BTC withdrawals: yes",
    "que": "The Monero wallets were", "activada": "enabled", "mensaje": "Hi, do you have liquidity for 2 XMR?",
    "contacto": "\n\nContact: simplex:/contact#…",
}

# Idiomas con todos los textos de fábrica (español: TEMPLATES; inglés: en.json) y lo que se puede elegir.
LANGS = ("es", "en")
LANG_PREFS = ("panel", "es", "en")
_pref = None   # función → «panel», «es» o «en» (panel.py: la de Avisos SimpleX); sin ella, «panel»


def set_lang_pref(fn):
    global _pref
    _pref = fn


def effective_lang(pref=None):
    """Idioma en el que salen los avisos: el elegido o, con «panel», el del panel (si no es uno de LANGS, el español)."""
    if pref is None:
        try:
            pref = _pref() if _pref else "panel"
        except Exception as e:  # noqa: BLE001  (un ajuste ilegible no deja sin avisos)
            print("avisos: no se pudo leer el idioma de los avisos:", repr(e), flush=True)
            pref = "panel"
    if pref in LANGS:
        return pref
    try:
        cur = i18n.current()
    except Exception as e:  # noqa: BLE001  (ajustes del panel ilegibles: el aviso sale igual, en español)
        print("avisos: no se pudo leer el idioma del panel:", repr(e), flush=True)
        return i18n.BASE
    return cur if cur in LANGS else i18n.BASE


def _tr(key, lang, default="", **params):
    """Texto de i18n en un idioma concreto (no el del panel)."""
    return i18n.catalog().t(key, params, lang=lang, default=default)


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
    "compra_sin_reserva": _t("Comprar XMR", "Compra: el maker no demuestra su XMR",
                             "Compra de XMR: no se ha comprado ni bloqueado BTC. {error} Elige otro maker en Swaps → BTC → XMR."),
    "compra_sin_nodos": _t("Comprar XMR", "Compra: faltan nodos para seguir",
                           "⚠️ Compra de XMR: hay un swap o una compra pendiente que el panel no puede reanudar. {error} Revísalo en Swaps → BTC → XMR → Ajustes."),
    "compra_no_empezo_auto": _t("Comprar XMR", "Compra: no empezó (se relanza sola)",
                                "Compra de XMR: la compra se cortó antes de empezar el swap ({error}). El panel la vuelve a lanzar sola con el mismo maker y precio máximo."),
    # ---- atomic_xmr
    "asb_down": _t("atomic_xmr", "atomic_xmr parado", "🔴 El atomic_xmr está parado ({detalle_estado})", "asb"),
    "asb_up": _t("atomic_xmr", "atomic_xmr recuperado", "🟢 El atomic_xmr vuelve a estar en marcha", "asb"),
    "quote_bad": _t("atomic_xmr", "Sin precio", "🔴 El atomic_xmr lleva al menos {minutos} min sin poder dar precio: los clientes no lo ven. "
                    "Motivo: {motivo}. Si es el precio y no se arregla solo, reinicia el atomic_xmr.", "quote"),
    "quote_ok": _t("atomic_xmr", "Vuelve a dar precio", "🟢 El atomic_xmr vuelve a dar precio", "quote"),
    "precio_tope": _t("atomic_xmr", "Tope mínimo de venta activo",
                      "🛡️ Tope mínimo activo: el atomic_xmr ofrece a {tope} BTC por XMR en vez de a {calculado}. El mercado, con tu comisión, está por debajo del tope.",
                      "price_floor", ["tope"]),
    "precio_tope_fin": _t("atomic_xmr", "Tope mínimo de venta: deja de actuar",
                          "🟢 El tope mínimo ya no actúa: el atomic_xmr vuelve a ofrecer al precio de mercado con tu comisión ({calculado} BTC por XMR; tope: {tope}).",
                          "price_floor"),
    "precio_nodo_mal": dict(_t("atomic_xmr", "Nodo-cripto sin precio", "🟠 El nodo-cripto no da precio desde hace {minutos} min: {motivo}. El atomic_xmr dejará de ofertar a las {hora}.", "price_node"),
                            vars=("minutos", "motivo", "hora", "fuente")),
    "precio_nodo_fin": dict(_t("atomic_xmr", "Nodo-cripto sin precio: caducado",
                               "🔴 El nodo-cripto no da precio: {motivo}. El último caducó a las {hora} y el atomic_xmr no oferta hasta que vuelva.",
                               "price_node"), vars=("minutos", "motivo", "hora", "fuente")),
    "precio_nodo_ok": _t("atomic_xmr", "Nodo-cripto: vuelve el precio", "🟢 El nodo-cripto vuelve a dar precio", "price_node"),
    "precio_nodo_nuevo": _t("atomic_xmr", "Nodo-cripto: fuente de precio nueva",
                            "🆕 El nodo-cripto trae una fuente de precio nueva: {fuente}. Está desactivada: actívala, si quieres, en Estado → Precios → Configuración.",
                            "price_node"),
    "cripto_cambio": _t("atomic_xmr", "Nodo-cripto: datos nuevos",
                        "🔧 El nodo-cripto ha cambiado su servidor Electrum o su nodo Monero. Revísalo y aplícalo en Configuración → Nodo-cripto.",
                        "price_node"),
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
    "nas_fallo": _t("Sistema", "Copia en el NAS fallida",
                    "⚠️ La copia automática en el NAS ha fallado: {error}. Revísala en Configuración → Panel → Backups.",
                    "nas_fail"),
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


def examples(key, lang=None):
    en = lang is not None and lang != i18n.BASE
    return {k: V_EN.get(k, V[k][1]) if en else V[k][1] for k in allowed(key)}


def default_text(key, lang=None):
    """Texto de fábrica de un aviso en un idioma (por defecto, el de los avisos)."""
    lang = lang or effective_lang()
    t = TEMPLATES[key]
    if lang == i18n.BASE:
        return t["text"]
    if t["group"] == STATE_GROUP:
        return _tr(state_key(t["text"]), lang, default=t["text"])
    return _tr("avisos.tpl." + key, lang, default=t["text"])


def defaults(lang):
    """Todos los textos de fábrica de un idioma: {clave: texto} (mismas claves y marcadores en todos)."""
    return {k: default_text(k, lang) for k in TEMPLATES}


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
            st = self.path.stat()
            m = (st.st_mtime_ns, st.st_size)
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
        with self.lock:
            self._mtime = None   # dos escrituras muy seguidas pueden tener la misma fecha: se vuelve a leer siempre

    def save(self, changes, lang=None):
        """changes: {clave: texto o None (restaurar)}. Valida todo antes de escribir nada. → {clave: texto guardado}
        Un texto igual al de fábrica del idioma de los avisos no se guarda (sigue siendo «de fábrica»)."""
        lang = lang or effective_lang()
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
            clean[k] = None if v == default_text(k, lang) else v   # igual que el de fábrica: no se guarda
        for k, v in clean.items():
            if v is None:
                cur.pop(k, None)
            else:
                cur[k] = v
        self._write(cur)
        return cur

    def reset(self):
        """«Restaurar textos por defecto»: borra todos los textos propios (vuelven los de fábrica del idioma de los
        avisos). → cuántos había."""
        n = len(self.overrides())
        if self.path:
            self._write({})
        return n

    def text(self, key, lang=None):
        return self.overrides().get(key) or default_text(key, lang)

    def render(self, key, values=None, custom=True, lang=None):
        """El aviso: el texto propio tal cual (con los valores tal cual) o el de fábrica del idioma de los avisos (con
        las palabras fijas de los valores en ese idioma)."""
        vals = {k: ("" if v is None else v) for k, v in (values or {}).items()}
        own = self.overrides().get(key) if custom else None
        if own:
            try:
                return Msg.of(own.format_map(vals), key, vals, custom=True)
            except (KeyError, ValueError, IndexError, AttributeError, TypeError) as e:
                print(f"avisos: el texto propio de «{key}» no se pudo usar ({e!r}); se envía el de fábrica", flush=True)
        lang = lang or effective_lang()
        out = _fill(key, vals, lang)
        if out is None and lang != i18n.BASE:   # no debería pasar: el de fábrica en español
            lang, out = i18n.BASE, _fill(key, vals, i18n.BASE)
        if out is None:   # error de programación: que el aviso salga igual
            return TEMPLATES[key]["text"]
        return Msg.of(out, key, vals, lang=lang)

    def state(self, label, lang=None):
        """Texto de un estado de swap para los avisos: el propio si lo hay; si no, el de fábrica (en español si no se
        da idioma: render() lo pasa luego al idioma de los avisos)."""
        key = _STATE_KEYS.get(label)
        if not key:
            return label
        own = self.overrides().get(key)
        if own:
            return own
        return label if not lang or lang == i18n.BASE else _tr(state_key(label), lang, default=label)

    def catalog(self, lang=None):
        """Para Configuración → Avisos SimpleX → Configuración. «group» y «name» van en el idioma del panel (la página);
        «group_id» es el grupo de siempre. «default» es el texto de fábrica en el idioma de los avisos (lang), y los
        ejemplos de la vista previa también; los textos propios salen tal cual."""
        lang = lang or effective_lang()
        own = self.overrides()
        out = []
        for k, t in TEMPLATES.items():
            ex = examples(k, lang)
            dflt = default_text(k, lang)
            cur = own.get(k) or dflt
            try:
                preview = cur.format_map(ex)
            except (KeyError, ValueError, IndexError):
                preview = dflt.format_map(ex)
            out.append({"key": k, "group_id": t["group"], "group": group_name(t["group"]), "name": template_name(k),
                        "default": dflt, "text": cur, "custom": k in own, "event": t["event"], "required": list(t["required"]),
                        "vars": [{"name": v, "help": i18n.tr("avisos.tx.var." + v, default=V[v][0]), "example": ex[v]}
                                 for v in allowed(k)], "preview": preview})
        return out


# ---------------------------------------------------------------- en otros idiomas
# Los avisos que llegan a SimpleX salen con los textos de fábrica del idioma de los avisos (o los propios). La página de
# Configuración y la campana del panel (avisos_panel.py) los enseñan en el idioma del panel: nombres y grupos
# (avisos.tx.*), la plantilla de fábrica de ese idioma (avisos.tpl.<clave>) y, dentro de los valores, las palabras fijas
# del panel (estados, resultados, «oculto»…), que siempre llegan en español (Msg.values).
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
    para que la campana del panel lo pueda enseñar en otro idioma. custom: salió de un texto propio (no se traduce).
    lang: idioma del texto de fábrica con el que se hizo."""
    key, values, custom, lang = None, None, False, None

    @classmethod
    def of(cls, text, key, values, custom=False, lang=None):
        m = cls(text)
        m.key, m.custom, m.lang = key, custom, lang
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


def _value(name, v, lang=None):
    """Un valor (en español) con sus palabras fijas en el idioma lang (por defecto, el del panel)."""
    lang = lang or i18n.current()
    if name not in VALUE_FIELDS or not isinstance(v, str) or not v or lang == i18n.BASE:
        return v
    if name == "estado" and v in _STATE_KEYS:
        return _tr(state_key(v), lang, default=v)
    if v in VALUE_EXACT:
        return _tr("avisos.val." + VALUE_EXACT[v], lang, default=v)
    for es, k in sorted(VALUE_PHRASES.items(), key=lambda x: -len(x[0])):
        if es in v:
            v = v.replace(es, _tr("avisos.val." + k, lang, default=es))
    m = re.search(r" y (\d+) más$", v) if name == "claves" else None
    return v[:m.start()] + _tr("avisos.val.y_mas", lang, n=m.group(1)) if m else v


def value(name, v, lang=None):
    """_value para otros módulos (órdenes del bot: resultados de /swaps…)."""
    return _value(name, v, lang)


def _fill(key, values, lang):
    """La plantilla de fábrica de lang con los valores (en español) pasados a ese idioma; None si no se puede."""
    vals = {k: ("" if v is None else _value(k, v, lang)) for k, v in (values or {}).items()}
    try:
        return default_text(key, lang).format_map(vals)
    except (KeyError, ValueError, IndexError, AttributeError, TypeError) as e:
        print(f"avisos: faltan datos para «{key}» en «{lang}» ({e!r})", flush=True)
        return None


def localized(text):
    """El aviso en el idioma del panel (para la campana y las notificaciones del escritorio): la plantilla de fábrica
    de ese idioma con los valores (aunque a SimpleX saliera en otro). Si es un texto propio o no se sabe de qué
    plantilla salió: el texto tal cual."""
    key = getattr(text, "key", None)
    return localized_from(key, getattr(text, "values", None), getattr(text, "custom", False)) or str(text)


def localized_from(key, values, custom=False):
    if not key or custom or key not in TEMPLATES:
        return None
    return _fill(key, values, i18n.current()) or None


# Uno para todo el panel: panel.py lo apunta a su carpeta con configure(); sin eso (pruebas, otros módulos sueltos)
# se usan los textos de fábrica.
TEXTOS = Textos()


def configure(folder):
    global TEXTOS
    TEXTOS = Textos(folder)
    return TEXTOS


def render(key, **values):
    return TEXTOS.render(key, values)
