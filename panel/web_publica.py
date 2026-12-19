"""Web pública del maker en su propia .onion (http://<onion>/ en Tor Browser).

El asb parcheado reenvía el puerto 80 de su .onion a 127.0.0.1:PANEL_PUBLIC_PORT (variable
ASB_ONION_HTTP_FORWARD del servicio asb). Aquí está todo lo que se enseña allí: tiempo online
acumulado, datos públicos del maker y un formulario de contacto que llega por el bot de SimpleX.

Nada de esto toca el panel de administración: el servidor público escucha solo en 127.0.0.1, no
tiene sesiones ni API, y solo sabe pintar la página y recibir mensajes.
"""
import html
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs

import avisos_textos as AT
import i18n


DEFAULTS = {
    "enabled": False,
    "name": "",
    "about": "",
    "show_price": True,
    "show_limits": True,
    "show_swaps": False,
    "show_version": True,
    "contact": True,
}
TEXT_LIMITS = {"name": 60, "about": 1200}
MSG_MAX = 1500
CONTACT_MAX = 200
# Todos los visitantes llegan desde 127.0.0.1 (vía Tor): no se puede limitar por cliente, solo en total.
RATE = ((600, 4), (86400, 30))


# ------------------------------------------------------------- visitantes ---
# Por Tor no llega la IP de nadie: el asb trae todas las conexiones desde 127.0.0.1. Para contar visitantes
# únicos, la web pone una cookie con un número al azar (sin datos de nadie). Tor Browser borra las cookies al
# cerrarse o con «Nueva identidad», así que cada sesión del navegador cuenta como un visitante.
COOKIE = "v"
COOKIE_MAX_AGE = 365 * 86400
_COOKIE_RE = re.compile(r"(?:^|;)\s*" + COOKIE + r"=([0-9a-f]{32})\s*(?:;|$)")


def visitor(cookie_header):
    """→ (id, nuevo). Si la petición no trae una cookie válida, se da un id nuevo."""
    m = _COOKIE_RE.search(cookie_header or "")
    return (m.group(1), False) if m else (os.urandom(16).hex(), True)


def visitor_cookie(vid):
    return f"{COOKIE}={vid}; Max-Age={COOKIE_MAX_AGE}; Path=/; HttpOnly; SameSite=Lax"


_BOT_RE = re.compile(r"bot|crawl|spider|slurp|archiver|ahmia|scan|curl|wget|python|go-http|httpx|java/|libwww|okhttp|"
                     r"node-fetch|axios|headless|scrapy", re.I)
# Tor Browser (y Mullvad Browser) dicen ser Firefox ESR en Windows (o en Android en el móvil), con la versión
# redondeada: todos los usuarios llevan el mismo, así que no se puede saber más.
_TOR_UA = re.compile(r"^Mozilla/5\.0 \((?:Windows NT 10\.0|Android 10; Mobile); rv:(\d+)\.0\) Gecko/(?:20100101|\1\.0) Firefox/\1\.0$")


def browser_info(ua):
    """User-Agent → (navegador, sistema), en textos cortos para la tabla."""
    ua = (ua or "").strip()
    if not ua:
        return "Desconocido", "—"
    if _BOT_RE.search(ua):
        name = re.search(r"([A-Za-z][\w.\-]*(?:bot|crawler|spider)|curl|Wget|python-requests|python-urllib|Go-http-client|"
                         r"HeadlessChrome|Scrapy|ahmia)", ua, re.I)
        return f"Bot ({name.group(1) if name else 'otro'})", "—"
    m = _TOR_UA.match(ua)
    if m:
        return f"Tor Browser (Firefox {m.group(1)})", "Android" if "Android" in ua else "oculto por Tor Browser"
    osname = ("Android" if "Android" in ua else "iOS" if re.search(r"iPhone|iPad|iPod", ua) else "Windows" if "Windows" in ua
              else "macOS" if "Mac OS X" in ua or "Macintosh" in ua else "Linux" if "Linux" in ua or "X11" in ua else "—")
    for pat, name in ((r"Edg(?:e|A|iOS)?/(\d+)", "Edge"), (r"OPR/(\d+)", "Opera"), (r"Brave/(\d+)", "Brave"),
                      (r"Firefox/(\d+)", "Firefox"), (r"FxiOS/(\d+)", "Firefox"), (r"CriOS/(\d+)", "Chrome"),
                      (r"Chrome/(\d+)", "Chrome"), (r"Version/(\d+)[.\d]* (?:Mobile/\S+ )?Safari/", "Safari")):
        m = re.search(pat, ua)
        if m:
            return f"{name} {m.group(1)}", osname
    return "Otro", osname


# ------------------------------------------------------------------ ajustes ---
class Settings:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def get(self):
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            d = {}
        return {k: d.get(k, v) if isinstance(d.get(k, v), type(v)) else v for k, v in DEFAULTS.items()}

    def set(self, changes):
        if not isinstance(changes, dict):
            raise ValueError(i18n.tr("panelcfg.srv.cambios_no_validos"))
        with self._lock:
            cur = self.get()
            for k, v in changes.items():
                if k not in DEFAULTS:
                    continue
                if isinstance(DEFAULTS[k], bool):
                    if not isinstance(v, bool):
                        raise ValueError(i18n.tr("panelcfg.srv.web_si_no", campo=k))
                else:
                    v = clean_text(v, TEXT_LIMITS[k])
                cur[k] = v
            _write(self.path, cur)
            return cur


def clean_text(v, limit):
    """Texto libre del maker: sin caracteres de control (salvo saltos de línea) y con límite."""
    v = str(v or "").replace("\r\n", "\n")
    v = "".join(c for c in v if c == "\n" or (ord(c) >= 32 and ord(c) != 127))
    return v.strip()[:limit]


def _write(path, obj):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


# ------------------------------------------------------------ tiempo online ---
class Uptime:
    """Segundos con el asb en marcha por día (UTC), muestreados cada minuto por el panel.

    `backfill` estima los días anteriores a partir de los logs del asb (minutos con alguna línea):
    así el total no empieza de cero al activar la web."""

    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._last = None

    def load(self):
        try:
            d = json.loads(self.path.read_text())
            if isinstance(d.get("days"), dict):
                return d
        except (OSError, ValueError):
            pass
        return {"days": {}, "since": None, "backfilled": False}

    def sample(self, online, now=None, step=60):
        now = now or time.time()
        with self._lock:
            d = self.load()
            if online:
                # Un hueco largo (panel parado) no cuenta como online: como mucho un paso por muestra.
                gap = step if self._last is None else min(step, max(0, now - self._last))
                day = _day(now)
                d["days"][day] = min(86400, d["days"].get(day, 0) + int(round(gap)))
                if not d.get("since") or now < d["since"]:
                    d["since"] = int(now)
            self._last = now
            _write(self.path, d)

    def backfill(self, minutes_by_day, first_ts):
        """minutes_by_day: {"YYYY-MM-DD": minutos con actividad}. Solo rellena días que no estén ya."""
        with self._lock:
            d = self.load()
            if d.get("backfilled"):
                return False
            for day, mins in minutes_by_day.items():
                if day not in d["days"]:
                    d["days"][day] = min(86400, int(mins) * 60)
            if first_ts and (not d.get("since") or first_ts < d["since"]):
                d["since"] = int(first_ts)
            d["backfilled"] = True
            _write(self.path, d)
            return True

    def summary(self, now=None):
        now = now or time.time()
        d = self.load()
        days = d["days"]
        total = sum(days.values())
        since = d.get("since")
        pct = None
        if since:
            # Ventana: hoy (lo que va de día) y los 29 días enteros anteriores, o desde que hay datos.
            first_day = datetime.strptime(_day(now - 29 * 86400), "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
            start = max(since, first_day)
            span = max(60, now - start)
            got = sum(days.get(_day(now - i * 86400), 0) for i in range(30) if _day(now - i * 86400) >= _day(start))
            pct = round(min(100.0, 100.0 * got / span), 1)
        return {"total_s": total, "since": since, "pct_30d": pct, "days_with_data": len(days)}


def _day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


TS_RE = re.compile(rb'"timestamp":"(\d{4}-\d\d-\d\d)T(\d\d):(\d\d)')


def minutes_from_logs(files, max_bytes=2_000_000_000):
    """Minutos con alguna línea en los logs del asb, por día. Lee como mucho max_bytes en total, empezando por
    lo más reciente (archivos del más nuevo al más viejo y, si uno no cabe entero, su final): si hay que
    recortar, se pierde lo más antiguo."""
    seen, first, budget = {}, None, max_bytes
    for f in sorted(files, key=lambda p: _mtime(p), reverse=True):
        if budget <= 0:
            break
        try:
            with open(f, "rb") as fh:
                size = os.fstat(fh.fileno()).st_size
                if size > budget:
                    fh.seek(size - budget)
                    fh.readline()  # línea cortada
                budget -= min(size, budget)
                for line in fh:
                    m = TS_RE.search(line, 0, 64)
                    if not m:
                        continue
                    day = m.group(1).decode()
                    seen.setdefault(day, set()).add(m.group(2) + m.group(3))
                    if first is None or day < first:
                        first = day
        except OSError:
            continue
    first_ts = datetime.strptime(first, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() if first else None
    return {d: len(v) for d, v in seen.items()}, first_ts


def _mtime(p):
    try:
        return os.stat(p).st_mtime
    except OSError:
        return 0


# --------------------------------------------------------------- contacto ---
class Inbox:
    """Mensajes de la web: se guardan (600) y se avisan por SimpleX. Límite global anti-spam."""

    def __init__(self, path, notify):
        self.path = Path(path)
        self.notify = notify
        self._lock = threading.Lock()
        self._times = []

    def submit(self, form, now=None):
        now = now or time.time()
        if (form.get("website") or "").strip():   # campo trampa: invisible para personas
            return True, "sent"
        msg = clean_text(form.get("message"), MSG_MAX + 1)
        contact = clean_text(form.get("contact"), CONTACT_MAX + 1).replace("\n", " ")
        if len(msg) < 5:
            return False, "short"
        if len(msg) > MSG_MAX or len(contact) > CONTACT_MAX:
            return False, "long"
        with self._lock:
            self._times = [t for t in self._times if now - t < max(w for w, _ in RATE)]
            for window, limit in RATE:
                if sum(1 for t in self._times if now - t < window) >= limit:
                    return False, "busy"
            self._times.append(now)
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as f:
                f.write(json.dumps({"t": int(now), "message": msg, "contact": contact}) + "\n")
        self.notify(AT.render("web_mensaje", mensaje=msg, contacto=f"\n\nContacto: {contact}" if contact else ""))
        return True, "sent"

    def recent(self, n=10):
        try:
            lines = self.path.read_text().splitlines()[-n:]
        except OSError:
            return []
        out = []
        for ln in reversed(lines):
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
        return out


def parse_form(body):
    q = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True, max_num_fields=10)
    return {k: v[0] for k, v in q.items() if v}


# ------------------------------------------------------------------ página ---
T = {
    "es": {
        "title": "Maker de atomic swaps XMR ⇄ BTC", "online": "Tiempo online", "since": "en marcha desde",
        "avail": "disponibilidad, últimos 30 días", "now_on": "En línea ahora", "now_off": "Ahora mismo no está en línea",
        "id": "Cómo reconocer este maker en eigenwallet", "onion": "Dirección onion", "peer": "Peer ID",
        "offer": "Oferta actual", "price": "Precio", "per": "BTC por XMR", "min": "Mínimo", "max": "Máximo",
        "swaps": "Swaps completados", "version": "Software", "contact": "Contacto",
        "contact_sub": "El mensaje me llega en privado. Deja una forma de responderte si quieres respuesta.",
        "message": "Mensaje", "reply": "Cómo responderte (opcional): enlace SimpleX, email, Nostr…", "send": "Enviar",
        "sent": "Gracias, el mensaje ha llegado.", "short": "El mensaje es demasiado corto.",
        "long": "El mensaje es demasiado largo.", "busy": "Demasiados mensajes ahora mismo. Prueba más tarde.",
        "how": "Los swaps se hacen con eigenwallet (github.com/eigenwallet/core): atómicos, sin custodia y sin cuenta.",
        "updated": "Actualizado", "days": "d", "hours": "h", "mins": "min", "lang": "Español", "choose": "Idioma",
        "captcha": "Escribe las 5 cifras de la imagen", "captcha_bad": "El código no era correcto o ha caducado. Prueba con este nuevo.",
    },
    "en": {
        "title": "XMR ⇄ BTC atomic swap maker", "online": "Online time", "since": "running since",
        "avail": "availability, last 30 days", "now_on": "Online now", "now_off": "Offline right now",
        "id": "How to recognise this maker in eigenwallet", "onion": "Onion address", "peer": "Peer ID",
        "offer": "Current offer", "price": "Price", "per": "BTC per XMR", "min": "Minimum", "max": "Maximum",
        "swaps": "Completed swaps", "version": "Software", "contact": "Contact",
        "contact_sub": "Your message reaches me privately. Leave a way to reply if you want an answer.",
        "message": "Message", "reply": "How to reply (optional): SimpleX link, email, Nostr…", "send": "Send",
        "sent": "Thanks, your message was delivered.", "short": "The message is too short.",
        "long": "The message is too long.", "busy": "Too many messages right now. Please try again later.",
        "how": "Swaps run with eigenwallet (github.com/eigenwallet/core): atomic, non-custodial, no account.",
        "updated": "Updated", "days": "d", "hours": "h", "mins": "min", "lang": "English", "choose": "Language",
        "captcha": "Type the 5 digits in the image", "captcha_bad": "The code was wrong or has expired. Try this new one.",
    },
    "de": {
        "title": "Atomic-Swap-Maker XMR ⇄ BTC", "online": "Online-Zeit", "since": "in Betrieb seit",
        "avail": "Verfügbarkeit, letzte 30 Tage", "now_on": "Gerade online", "now_off": "Gerade nicht online",
        "id": "So erkennst du diesen Maker in eigenwallet", "onion": "Onion-Adresse", "peer": "Peer-ID",
        "offer": "Aktuelles Angebot", "price": "Preis", "per": "BTC pro XMR", "min": "Minimum", "max": "Maximum",
        "swaps": "Abgeschlossene Swaps", "version": "Software", "contact": "Kontakt",
        "contact_sub": "Die Nachricht erreicht mich privat. Hinterlasse eine Kontaktmöglichkeit, wenn du eine Antwort möchtest.",
        "message": "Nachricht", "reply": "Wie ich dir antworten kann (optional): SimpleX-Link, E-Mail, Nostr…", "send": "Senden",
        "sent": "Danke, die Nachricht ist angekommen.", "short": "Die Nachricht ist zu kurz.",
        "long": "Die Nachricht ist zu lang.", "busy": "Gerade zu viele Nachrichten. Bitte versuche es später noch einmal.",
        "how": "Die Swaps laufen über eigenwallet (github.com/eigenwallet/core): atomar, ohne Verwahrung und ohne Konto.",
        "updated": "Aktualisiert", "days": "T", "hours": "Std.", "mins": "Min.", "lang": "Deutsch", "choose": "Sprache",
        "captcha": "Gib die 5 Ziffern aus dem Bild ein", "captcha_bad": "Der Code war falsch oder ist abgelaufen. Versuch es mit diesem neuen.",
    },
    "fr": {
        "title": "Maker d’atomic swaps XMR ⇄ BTC", "online": "Temps en ligne", "since": "en service depuis le",
        "avail": "de disponibilité sur les 30 derniers jours", "now_on": "En ligne", "now_off": "Hors ligne pour le moment",
        "id": "Comment reconnaître ce maker dans eigenwallet", "onion": "Adresse onion", "peer": "Peer ID",
        "offer": "Offre actuelle", "price": "Prix", "per": "BTC par XMR", "min": "Minimum", "max": "Maximum",
        "swaps": "Swaps terminés", "version": "Logiciel", "contact": "Contact",
        "contact_sub": "Votre message me parvient en privé. Laissez un moyen de vous répondre si vous souhaitez une réponse.",
        "message": "Message", "reply": "Comment vous répondre (facultatif) : lien SimpleX, e-mail, Nostr…", "send": "Envoyer",
        "sent": "Merci, votre message a bien été reçu.", "short": "Le message est trop court.",
        "long": "Le message est trop long.", "busy": "Trop de messages en ce moment. Réessayez plus tard.",
        "how": "Les swaps passent par eigenwallet (github.com/eigenwallet/core) : atomiques, sans dépositaire et sans compte.",
        "updated": "Mis à jour", "days": "j", "hours": "h", "mins": "min", "lang": "Français", "choose": "Langue",
        "captcha": "Saisissez les 5 chiffres de l’image", "captcha_bad": "Le code était faux ou a expiré. Essayez avec ce nouveau code.",
    },
    "it": {
        "title": "Maker di atomic swap XMR ⇄ BTC", "online": "Tempo online", "since": "attivo dal",
        "avail": "disponibilità, ultimi 30 giorni", "now_on": "Online ora", "now_off": "Al momento non è online",
        "id": "Come riconoscere questo maker in eigenwallet", "onion": "Indirizzo onion", "peer": "Peer ID",
        "offer": "Offerta attuale", "price": "Prezzo", "per": "BTC per XMR", "min": "Minimo", "max": "Massimo",
        "swaps": "Swap completati", "version": "Software", "contact": "Contatto",
        "contact_sub": "Il messaggio mi arriva in privato. Lascia un modo per risponderti se vuoi una risposta.",
        "message": "Messaggio", "reply": "Come risponderti (facoltativo): link SimpleX, email, Nostr…", "send": "Invia",
        "sent": "Grazie, il messaggio è arrivato.", "short": "Il messaggio è troppo corto.",
        "long": "Il messaggio è troppo lungo.", "busy": "Troppi messaggi in questo momento. Riprova più tardi.",
        "how": "Gli swap si fanno con eigenwallet (github.com/eigenwallet/core): atomici, senza custodia e senza account.",
        "updated": "Aggiornato", "days": "g", "hours": "h", "mins": "min", "lang": "Italiano", "choose": "Lingua",
        "captcha": "Scrivi le 5 cifre dell’immagine", "captcha_bad": "Il codice era sbagliato o è scaduto. Prova con questo nuovo.",
    },
    "ru": {
        "title": "Мейкер атомарных свопов XMR ⇄ BTC", "online": "Время онлайн", "since": "работает с",
        "avail": "доступность за последние 30 дней", "now_on": "Сейчас онлайн", "now_off": "Сейчас не в сети",
        "id": "Как узнать этого мейкера в eigenwallet", "onion": "Onion-адрес", "peer": "Peer ID",
        "offer": "Текущее предложение", "price": "Цена", "per": "BTC за XMR", "min": "Минимум", "max": "Максимум",
        "swaps": "Завершённые свопы", "version": "Программа", "contact": "Связаться",
        "contact_sub": "Сообщение придёт мне лично. Если хотите получить ответ, оставьте способ связи.",
        "message": "Сообщение", "reply": "Как вам ответить (необязательно): ссылка SimpleX, e-mail, Nostr…", "send": "Отправить",
        "sent": "Спасибо, сообщение доставлено.", "short": "Сообщение слишком короткое.",
        "long": "Сообщение слишком длинное.", "busy": "Сейчас слишком много сообщений. Попробуйте позже.",
        "how": "Свопы проходят через eigenwallet (github.com/eigenwallet/core): атомарно, без посредника и без регистрации.",
        "updated": "Обновлено", "days": "д", "hours": "ч", "mins": "мин", "lang": "Русский", "choose": "Язык",
        "captcha": "Введите 5 цифр с картинки", "captcha_bad": "Код неверный или устарел. Попробуйте новый.",
    },
    "zh": {
        "title": "XMR ⇄ BTC 原子交换做市商", "online": "在线时长", "since": "运行始于",
        "avail": "近 30 天可用率", "now_on": "当前在线", "now_off": "当前离线",
        "id": "如何在 eigenwallet 中识别此做市商", "onion": "Onion 地址", "peer": "Peer ID",
        "offer": "当前报价", "price": "价格", "per": "BTC / XMR", "min": "最小", "max": "最大",
        "swaps": "已完成的交换", "version": "软件", "contact": "联系",
        "contact_sub": "消息会私下发送给我。如需回复，请留下联系方式。",
        "message": "消息", "reply": "回复方式（可选）：SimpleX 链接、电子邮件、Nostr…", "send": "发送",
        "sent": "谢谢，消息已送达。", "short": "消息太短。",
        "long": "消息太长。", "busy": "当前消息过多，请稍后再试。",
        "how": "交换通过 eigenwallet（github.com/eigenwallet/core）进行：原子化、非托管、无需账户。",
        "updated": "更新于", "days": "天", "hours": "小时", "mins": "分钟", "lang": "中文", "choose": "语言",
        "captcha": "请输入图片中的 5 位数字", "captcha_bad": "验证码错误或已过期，请输入新的验证码。",
    },
    "ja": {
        "title": "XMR ⇄ BTC アトミックスワップのメイカー", "online": "オンライン時間", "since": "稼働開始",
        "avail": "可用性（過去 30 日間）", "now_on": "現在オンライン", "now_off": "現在オフライン",
        "id": "eigenwallet でこのメイカーを見分ける方法", "onion": "Onion アドレス", "peer": "Peer ID",
        "offer": "現在のオファー", "price": "価格", "per": "BTC / XMR", "min": "最小", "max": "最大",
        "swaps": "完了したスワップ", "version": "ソフトウェア", "contact": "お問い合わせ",
        "contact_sub": "メッセージは私だけに届きます。返信をご希望の場合は連絡方法を書いてください。",
        "message": "メッセージ", "reply": "返信先（任意）：SimpleX リンク、メール、Nostr など", "send": "送信",
        "sent": "ありがとうございます。メッセージが届きました。", "short": "メッセージが短すぎます。",
        "long": "メッセージが長すぎます。", "busy": "現在メッセージが多すぎます。しばらくしてからもう一度お試しください。",
        "how": "スワップは eigenwallet（github.com/eigenwallet/core）で行われます。アトミックで、資産を預ける必要がなく、アカウントも不要です。",
        "updated": "更新", "days": "日", "hours": "時間", "mins": "分", "lang": "日本語", "choose": "言語",
        "captcha": "画像の 5 桁の数字を入力してください", "captcha_bad": "コードが間違っているか、有効期限が切れています。新しいコードでもう一度お試しください。",
    },
    "pt": {
        "title": "Maker de atomic swaps XMR ⇄ BTC", "online": "Tempo online", "since": "no ar desde",
        "avail": "disponibilidade, últimos 30 dias", "now_on": "Online agora", "now_off": "Offline no momento",
        "id": "Como reconhecer este maker no eigenwallet", "onion": "Endereço onion", "peer": "Peer ID",
        "offer": "Oferta atual", "price": "Preço", "per": "BTC por XMR", "min": "Mínimo", "max": "Máximo",
        "swaps": "Swaps concluídos", "version": "Software", "contact": "Contato",
        "contact_sub": "A mensagem chega só para mim. Deixe uma forma de contato se quiser resposta.",
        "message": "Mensagem", "reply": "Como te responder (opcional): link SimpleX, e-mail, Nostr…", "send": "Enviar",
        "sent": "Obrigado, a mensagem foi entregue.", "short": "A mensagem é curta demais.",
        "long": "A mensagem é longa demais.", "busy": "Muitas mensagens agora. Tente novamente mais tarde.",
        "how": "Os swaps são feitos com o eigenwallet (github.com/eigenwallet/core): atômicos, sem custódia e sem conta.",
        "updated": "Atualizado", "days": "d", "hours": "h", "mins": "min", "lang": "Português", "choose": "Idioma",
        "captcha": "Digite os 5 números da imagem", "captcha_bad": "O código estava errado ou expirou. Tente com este novo.",
    },
    "tr": {
        "title": "XMR ⇄ BTC atomik takas piyasa yapıcısı", "online": "Çevrimiçi süre", "since": "başlangıç:",
        "avail": "kullanılabilirlik, son 30 gün", "now_on": "Şu an çevrimiçi", "now_off": "Şu an çevrimdışı",
        "id": "Bu piyasa yapıcıyı eigenwallet'ta nasıl tanırsınız", "onion": "Onion adresi", "peer": "Peer ID",
        "offer": "Güncel teklif", "price": "Fiyat", "per": "BTC / XMR", "min": "En az", "max": "En fazla",
        "swaps": "Tamamlanan takaslar", "version": "Yazılım", "contact": "İletişim",
        "contact_sub": "Mesajınız yalnızca bana ulaşır. Yanıt isterseniz bir iletişim yolu bırakın.",
        "message": "Mesaj", "reply": "Size nasıl yanıt vereyim (isteğe bağlı): SimpleX bağlantısı, e-posta, Nostr…", "send": "Gönder",
        "sent": "Teşekkürler, mesajınız ulaştı.", "short": "Mesaj çok kısa.",
        "long": "Mesaj çok uzun.", "busy": "Şu anda çok fazla mesaj var. Lütfen daha sonra tekrar deneyin.",
        "how": "Takaslar eigenwallet ile yapılır (github.com/eigenwallet/core): atomik, emanetsiz ve hesap gerektirmez.",
        "updated": "Güncellendi", "days": "g", "hours": "sa", "mins": "dk", "lang": "Türkçe", "choose": "Dil",
        "captcha": "Resimdeki 5 rakamı yazın", "captcha_bad": "Kod yanlış ya da süresi doldu. Bu yenisiyle deneyin.",
    },
    "ko": {
        "title": "XMR ⇄ BTC 아토믹 스왑 메이커", "online": "온라인 시간", "since": "운영 시작",
        "avail": "가용성 (최근 30일)", "now_on": "현재 온라인", "now_off": "현재 오프라인",
        "id": "eigenwallet에서 이 메이커를 알아보는 방법", "onion": "Onion 주소", "peer": "Peer ID",
        "offer": "현재 제안", "price": "가격", "per": "BTC / XMR", "min": "최소", "max": "최대",
        "swaps": "완료된 스왑", "version": "소프트웨어", "contact": "문의",
        "contact_sub": "메시지는 저에게만 전달됩니다. 답장을 원하시면 연락 방법을 남겨 주세요.",
        "message": "메시지", "reply": "답장 받을 방법 (선택): SimpleX 링크, 이메일, Nostr…", "send": "보내기",
        "sent": "감사합니다. 메시지가 전달되었습니다.", "short": "메시지가 너무 짧습니다.",
        "long": "메시지가 너무 깁니다.", "busy": "지금은 메시지가 너무 많습니다. 잠시 후 다시 시도해 주세요.",
        "how": "스왑은 eigenwallet(github.com/eigenwallet/core)으로 이루어집니다. 아토믹 방식이며, 자산을 맡길 필요도, 계정을 만들 필요도 없습니다.",
        "updated": "업데이트", "days": "일", "hours": "시간", "mins": "분", "lang": "한국어", "choose": "언어",
        "captcha": "이미지에 있는 숫자 5개를 입력하세요", "captcha_bad": "코드가 틀렸거나 만료되었습니다. 새 코드로 다시 시도해 주세요.",
    },
    "fa": {
        "title": "بازارساز سوآپ اتمی XMR ⇄ BTC", "online": "زمان آنلاین", "since": "فعال از",
        "avail": "دسترس‌پذیری در 30 روز گذشته", "now_on": "اکنون آنلاین", "now_off": "اکنون آفلاین",
        "id": "چگونه این بازارساز را در eigenwallet بشناسید", "onion": "آدرس Onion", "peer": "Peer ID",
        "offer": "پیشنهاد فعلی", "price": "قیمت", "per": "BTC برای هر XMR", "min": "حداقل", "max": "حداکثر",
        "swaps": "سوآپ‌های انجام‌شده", "version": "نرم‌افزار", "contact": "تماس",
        "contact_sub": "پیام شما فقط به دست من می‌رسد. اگر پاسخ می‌خواهید، راهی برای تماس بگذارید.",
        "message": "پیام", "reply": "راه پاسخ‌گویی (اختیاری): لینک SimpleX، ایمیل، Nostr…", "send": "ارسال",
        "sent": "سپاس، پیام شما رسید.", "short": "پیام خیلی کوتاه است.",
        "long": "پیام خیلی طولانی است.", "busy": "در حال حاضر پیام‌ها زیاد است. لطفاً بعداً دوباره تلاش کنید.",
        "how": "سوآپ‌ها با eigenwallet (github.com/eigenwallet/core) انجام می‌شوند: اتمی، بدون امانت‌دار و بدون نیاز به حساب کاربری.",
        "updated": "به‌روزرسانی", "days": "روز", "hours": "ساعت", "mins": "دقیقه", "lang": "فارسی", "choose": "زبان",
        "captcha": "5 رقم داخل تصویر را وارد کنید", "captcha_bad": "کد اشتباه بود یا منقضی شده است. با این کد جدید دوباره امتحان کنید.",
    },
    "ar": {
        "title": "صانع سوق للمبادلات الذرية XMR ⇄ BTC", "online": "مدة الاتصال", "since": "يعمل منذ",
        "avail": "نسبة التوفر خلال آخر 30 يومًا", "now_on": "متصل الآن", "now_off": "غير متصل حاليًا",
        "id": "كيف تتعرّف على صانع السوق هذا في eigenwallet", "onion": "عنوان Onion", "peer": "Peer ID",
        "offer": "العرض الحالي", "price": "السعر", "per": "BTC لكل XMR", "min": "الحد الأدنى", "max": "الحد الأقصى",
        "swaps": "المبادلات المكتملة", "version": "البرنامج", "contact": "تواصل",
        "contact_sub": "تصلني رسالتك بشكل خاص. اترك وسيلة للتواصل إذا أردت ردًّا.",
        "message": "الرسالة", "reply": "كيف أردّ عليك (اختياري): رابط SimpleX، بريد إلكتروني، Nostr…", "send": "إرسال",
        "sent": "شكرًا، وصلت رسالتك.", "short": "الرسالة قصيرة جدًا.",
        "long": "الرسالة طويلة جدًا.", "busy": "هناك رسائل كثيرة الآن. يرجى المحاولة لاحقًا.",
        "how": "تتم المبادلات عبر eigenwallet (github.com/eigenwallet/core): ذرّية، دون وسيط يحتفظ بالأموال ودون حساب.",
        "updated": "آخر تحديث", "days": "يوم", "hours": "ساعة", "mins": "دقيقة", "lang": "العربية", "choose": "اللغة",
        "captcha": "اكتب الأرقام الخمسة الظاهرة في الصورة", "captcha_bad": "الرمز غير صحيح أو انتهت صلاحيته. جرّب هذا الرمز الجديد.",
    },
    "eo": {
        "title": "Ofertanto de atomaj interŝanĝoj XMR ⇄ BTC", "online": "Tempo enreta", "since": "funkcias ekde",
        "avail": "disponebleco, lastaj 30 tagoj", "now_on": "Nun enreta", "now_off": "Nun ne enreta",
        "id": "Kiel rekoni ĉi tiun ofertanton en eigenwallet", "onion": "Onion-adreso", "peer": "Peer ID",
        "offer": "Nuna oferto", "price": "Prezo", "per": "BTC por unu XMR", "min": "Minimumo", "max": "Maksimumo",
        "swaps": "Finitaj interŝanĝoj", "version": "Programo", "contact": "Kontakto",
        "contact_sub": "Via mesaĝo venas private al mi. Lasu manieron respondi al vi, se vi deziras respondon.",
        "message": "Mesaĝo", "reply": "Kiel respondi al vi (nedevige): SimpleX-ligilo, retpoŝto, Nostr…", "send": "Sendi",
        "sent": "Dankon, la mesaĝo alvenis.", "short": "La mesaĝo estas tro mallonga.",
        "long": "La mesaĝo estas tro longa.", "busy": "Tro da mesaĝoj nun. Bonvolu reprovi poste.",
        "how": "La interŝanĝoj okazas per eigenwallet (github.com/eigenwallet/core): atomaj, sen gardanto kaj sen konto.",
        "updated": "Ĝisdatigita", "days": "t", "hours": "h", "mins": "min", "lang": "Esperanto", "choose": "Lingvo",
        "captcha": "Tajpu la 5 ciferojn el la bildo", "captcha_bad": "La kodo estis malĝusta aŭ eksvalidiĝis. Provu per ĉi tiu nova.",
    },
}
# «Probar conexión»: el servidor llama por Tor a su propia .onion (puerto P2P) y hace la apertura libp2p.
# {s}: segundos, {port}: puerto, {why}: motivo (r_*), {time}: hora UTC de la prueba.
TEST_T = {
    "es": {"test_h": "Probar conexión con el maker", "test_btn": "Probar conexión",
           "test_sub": "El servidor llama por Tor a esta .onion, al puerto de los swaps, como haría tu cartera.",
           "test_ok": "✓ El maker responde por Tor en {s} s (puerto {port})", "test_bad": "✗ No responde: {why}",
           "test_at": "Prueba de las {time}", "test_busy": "Demasiadas pruebas seguidas. Espera unos minutos.",
           "test_na": "Ahora mismo no se puede hacer la prueba.", "r_unreachable": "Tor no llega a la .onion",
           "r_timeout": "tiempo agotado", "r_closed": "conexión cortada", "r_proto": "respuesta inesperada"},
    "en": {"test_h": "Test the connection to the maker", "test_btn": "Test connection",
           "test_sub": "The server dials this .onion over Tor, on the swap port, just like your wallet would.",
           "test_ok": "✓ The maker answers over Tor in {s} s (port {port})", "test_bad": "✗ No answer: {why}",
           "test_at": "Test at {time}", "test_busy": "Too many tests in a row. Please wait a few minutes.",
           "test_na": "The test can't run right now.", "r_unreachable": "Tor can't reach the .onion",
           "r_timeout": "timed out", "r_closed": "connection dropped", "r_proto": "unexpected reply"},
    "de": {"test_h": "Verbindung zum Maker testen", "test_btn": "Verbindung testen",
           "test_sub": "Der Server ruft diese .onion über Tor am Swap-Port an, so wie es deine Wallet tun würde.",
           "test_ok": "✓ Der Maker antwortet über Tor in {s} s (Port {port})", "test_bad": "✗ Keine Antwort: {why}",
           "test_at": "Test um {time}", "test_busy": "Zu viele Tests hintereinander. Warte ein paar Minuten.",
           "test_na": "Der Test ist gerade nicht möglich.", "r_unreachable": "Tor erreicht die .onion nicht",
           "r_timeout": "Zeitüberschreitung", "r_closed": "Verbindung abgebrochen", "r_proto": "unerwartete Antwort"},
    "fr": {"test_h": "Tester la connexion au maker", "test_btn": "Tester la connexion",
           "test_sub": "Le serveur appelle cette .onion via Tor, sur le port des swaps, comme le ferait votre portefeuille.",
           "test_ok": "✓ Le maker répond via Tor en {s} s (port {port})", "test_bad": "✗ Pas de réponse : {why}",
           "test_at": "Test de {time}", "test_busy": "Trop de tests d’affilée. Attendez quelques minutes.",
           "test_na": "Le test est impossible pour le moment.", "r_unreachable": "Tor n’atteint pas la .onion",
           "r_timeout": "délai dépassé", "r_closed": "connexion coupée", "r_proto": "réponse inattendue"},
    "it": {"test_h": "Prova la connessione con il maker", "test_btn": "Prova connessione",
           "test_sub": "Il server chiama questa .onion via Tor, sulla porta degli swap, come farebbe il tuo wallet.",
           "test_ok": "✓ Il maker risponde via Tor in {s} s (porta {port})", "test_bad": "✗ Nessuna risposta: {why}",
           "test_at": "Prova delle {time}", "test_busy": "Troppe prove di seguito. Aspetta qualche minuto.",
           "test_na": "In questo momento la prova non è possibile.", "r_unreachable": "Tor non raggiunge la .onion",
           "r_timeout": "tempo scaduto", "r_closed": "connessione interrotta", "r_proto": "risposta inattesa"},
    "pt": {"test_h": "Testar a conexão com o maker", "test_btn": "Testar conexão",
           "test_sub": "O servidor liga para esta .onion via Tor, na porta dos swaps, como faria a sua carteira.",
           "test_ok": "✓ O maker responde via Tor em {s} s (porta {port})", "test_bad": "✗ Sem resposta: {why}",
           "test_at": "Teste das {time}", "test_busy": "Testes demais seguidos. Espere alguns minutos.",
           "test_na": "O teste não pode ser feito agora.", "r_unreachable": "o Tor não chega à .onion",
           "r_timeout": "tempo esgotado", "r_closed": "conexão cortada", "r_proto": "resposta inesperada"},
    "ru": {"test_h": "Проверить связь с мейкером", "test_btn": "Проверить связь",
           "test_sub": "Сервер подключается к этому .onion через Tor на порт свопов — так же, как ваш кошелёк.",
           "test_ok": "✓ Мейкер отвечает через Tor за {s} с (порт {port})", "test_bad": "✗ Нет ответа: {why}",
           "test_at": "Проверка в {time}", "test_busy": "Слишком много проверок подряд. Подождите несколько минут.",
           "test_na": "Сейчас проверка недоступна.", "r_unreachable": "Tor не может достучаться до .onion",
           "r_timeout": "время ожидания истекло", "r_closed": "соединение оборвалось", "r_proto": "неожиданный ответ"},
    "tr": {"test_h": "Piyasa yapıcıyla bağlantıyı dene", "test_btn": "Bağlantıyı dene",
           "test_sub": "Sunucu, cüzdanınızın yapacağı gibi Tor üzerinden bu .onion'un takas portuna bağlanır.",
           "test_ok": "✓ Piyasa yapıcı Tor üzerinden {s} sn içinde yanıt veriyor (port {port})", "test_bad": "✗ Yanıt yok: {why}",
           "test_at": "Deneme saati: {time}", "test_busy": "Arka arkaya çok fazla deneme. Birkaç dakika bekleyin.",
           "test_na": "Deneme şu anda yapılamıyor.", "r_unreachable": "Tor .onion'a ulaşamıyor",
           "r_timeout": "zaman aşımı", "r_closed": "bağlantı kesildi", "r_proto": "beklenmeyen yanıt"},
    "zh": {"test_h": "测试与做市商的连接", "test_btn": "测试连接",
           "test_sub": "服务器会像你的钱包一样，通过 Tor 连接此 .onion 的交换端口。",
           "test_ok": "✓ 做市商通过 Tor 在 {s} 秒内响应（端口 {port}）", "test_bad": "✗ 无响应：{why}",
           "test_at": "测试时间 {time}", "test_busy": "测试过于频繁，请等几分钟。",
           "test_na": "目前无法进行测试。", "r_unreachable": "Tor 无法连到该 .onion",
           "r_timeout": "超时", "r_closed": "连接中断", "r_proto": "响应异常"},
    "ja": {"test_h": "メイカーへの接続をテスト", "test_btn": "接続をテスト",
           "test_sub": "サーバーがウォレットと同じように、Tor 経由でこの .onion のスワップ用ポートに接続します。",
           "test_ok": "✓ メイカーは Tor 経由で {s} 秒で応答しました（ポート {port}）", "test_bad": "✗ 応答なし：{why}",
           "test_at": "テスト時刻 {time}", "test_busy": "テストが続きすぎています。数分お待ちください。",
           "test_na": "現在テストできません。", "r_unreachable": "Tor が .onion に到達できません",
           "r_timeout": "タイムアウト", "r_closed": "接続が切れました", "r_proto": "予期しない応答"},
    "ko": {"test_h": "메이커 연결 테스트", "test_btn": "연결 테스트",
           "test_sub": "서버가 지갑처럼 Tor를 통해 이 .onion의 스왑 포트에 접속합니다.",
           "test_ok": "✓ 메이커가 Tor로 {s}초 만에 응답했습니다 (포트 {port})", "test_bad": "✗ 응답 없음: {why}",
           "test_at": "{time} 테스트", "test_busy": "테스트가 너무 잦습니다. 몇 분 후에 다시 시도하세요.",
           "test_na": "지금은 테스트할 수 없습니다.", "r_unreachable": "Tor가 .onion에 닿지 못함",
           "r_timeout": "시간 초과", "r_closed": "연결 끊김", "r_proto": "예상치 못한 응답"},
    "fa": {"test_h": "آزمایش اتصال به بازارساز", "test_btn": "آزمایش اتصال",
           "test_sub": "سرور مانند کیف پول شما، از راه Tor به درگاه سوآپ همین ‎.onion وصل می‌شود.",
           "test_ok": "✓ بازارساز از راه Tor در {s} ثانیه پاسخ می‌دهد (درگاه {port})", "test_bad": "✗ پاسخی نیامد: {why}",
           "test_at": "آزمایش ساعت {time}", "test_busy": "آزمایش‌های پشت سر هم زیاد است. چند دقیقه صبر کنید.",
           "test_na": "اکنون امکان آزمایش نیست.", "r_unreachable": "Tor به ‎.onion نمی‌رسد",
           "r_timeout": "زمان تمام شد", "r_closed": "اتصال قطع شد", "r_proto": "پاسخ غیرمنتظره"},
    "ar": {"test_h": "اختبار الاتصال بصانع السوق", "test_btn": "اختبار الاتصال",
           "test_sub": "يتصل الخادم بعنوان ‎.onion هذا عبر Tor على منفذ المبادلات، كما تفعل محفظتك.",
           "test_ok": "✓ يستجيب صانع السوق عبر Tor خلال {s} ث (المنفذ {port})", "test_bad": "✗ لا استجابة: {why}",
           "test_at": "اختبار الساعة {time}", "test_busy": "اختبارات كثيرة متتالية. انتظر بضع دقائق.",
           "test_na": "لا يمكن إجراء الاختبار الآن.", "r_unreachable": "لا يصل Tor إلى ‎.onion",
           "r_timeout": "انتهت المهلة", "r_closed": "انقطع الاتصال", "r_proto": "استجابة غير متوقعة"},
    "eo": {"test_h": "Provi la konekton al la ofertanto", "test_btn": "Provi konekton",
           "test_sub": "La servilo vokas ĉi tiun .onion per Tor, ĉe la pordo de la interŝanĝoj, same kiel via monujo.",
           "test_ok": "✓ La ofertanto respondas per Tor en {s} s (pordo {port})", "test_bad": "✗ Neniu respondo: {why}",
           "test_at": "Provo je {time}", "test_busy": "Tro da provoj sinsekve. Atendu kelkajn minutojn.",
           "test_na": "Nun ne eblas fari la provon.", "r_unreachable": "Tor ne atingas la .onion",
           "r_timeout": "tempo elĉerpiĝis", "r_closed": "konekto rompiĝis", "r_proto": "neatendita respondo"},
}
for _k, _v in TEST_T.items():
    T[_k].update(_v)
TEST_REASON = {"unreachable": "r_unreachable", "timeout": "r_timeout", "closed": "r_closed", "proto": "r_proto",
               "noise": "r_proto"}
DECIMAL_COMMA = {"es", "de", "fr", "it", "pt", "ru", "tr", "eo"}


def test_html(lang, result, notice=None):
    """Tarjeta «Probar conexión» (formulario sin JavaScript). result: autoprueba.SelfTest.public_result()."""
    t = T[lang]
    e = html.escape
    line = ""
    if notice == "test_busy":
        line = f"<div class='notice bad'>{e(t['test_busy'])}</div>"
    elif result and result.get("ok") is True:
        s = f"{float(result.get('total_s') or 0):.1f}"
        s = s.replace(".", ",") if lang in DECIMAL_COMMA else s
        line = f"<div class='notice ok'>{e(t['test_ok'].format(s=s, port=int(result.get('port') or 0)))}</div>"
    elif result and result.get("ok") is False:
        why = t[TEST_REASON.get(result.get("error"), "r_closed")]
        line = f"<div class='notice bad'>{e(t['test_bad'].format(why=why))}</div>"
    elif result:
        line = f"<div class='notice bad'>{e(t['test_na'])}</div>"
    when = ""
    if result and result.get("t") and notice != "test_busy":
        hm = datetime.fromtimestamp(result["t"], timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        when = f"<div class=sub style='margin:-4px 0 10px'>{e(t['test_at'].format(time=hm))}</div>"
    return (f"<div class=card id=probar><h2>{e(t['test_h'])}</h2>{line}{when}"
            f"<div class=sub style='margin-bottom:10px'>{e(t['test_sub'])}</div>"
            f"<form method=post action=\"/probar?lang={lang}#probar\"><button type=submit>{e(t['test_btn'])}</button></form></div>")


HTML_LANG = {"zh": "zh-Hans"}
RTL = {"fa", "ar"}                      # se leen de derecha a izquierda
ORDER = ["es", "en", "de", "fr", "it", "pt", "ru", "tr", "zh", "ja", "ko", "fa", "ar", "eo"]   # orden del menú


# Banderas dibujadas con CSS (degradados y una estrella de texto): los emojis de bandera no se ven en
# Windows, la página no carga nada de fuera y Tor Browser en «El más seguro» desactiva el SVG.
# El esperanto tiene su propia bandera (verde, estrella verde sobre blanco).
_W = "linear-gradient(#fff,#fff)"
_R = "linear-gradient(#C8102E,#C8102E)"
FLAGS = {
    "es": "linear-gradient(#AA151B 25%,#F1BF00 25% 75%,#AA151B 75%)",
    "en": (f"{_R} center/100% 20% no-repeat,{_R} center/16% 100% no-repeat,"
           f"{_W} center/100% 36% no-repeat,{_W} center/28% 100% no-repeat,"
           "linear-gradient(to top right,transparent 46%,#C8102E 46% 54%,transparent 54%),"
           "linear-gradient(to bottom right,transparent 46%,#C8102E 46% 54%,transparent 54%),"
           "linear-gradient(to top right,transparent 40%,#fff 40% 60%,transparent 60%),"
           "linear-gradient(to bottom right,transparent 40%,#fff 40% 60%,transparent 60%),#012169"),
    "de": "linear-gradient(#000 33.4%,#DD0000 33.4% 66.7%,#FFCE00 66.7%)",
    "fr": "linear-gradient(90deg,#0055A4 33.4%,#fff 33.4% 66.7%,#EF4135 66.7%)",
    "it": "linear-gradient(90deg,#009246 33.4%,#fff 33.4% 66.7%,#CE2B37 66.7%)",
    "ru": "linear-gradient(#fff 33.4%,#0039A6 33.4% 66.7%,#D52B1E 66.7%)",
    "zh": "#DE2910",
    "ja": "radial-gradient(circle,#BC002D 4.2px,#fff 4.6px)",
    "pt": ("radial-gradient(circle,#002776 3.1px,transparent 3.5px),"
           "linear-gradient(to top left,#FEDF00 50%,transparent 50%) 2px 1.5px/8.5px 5.5px no-repeat,"
           "linear-gradient(to top right,#FEDF00 50%,transparent 50%) 10.5px 1.5px/8.5px 5.5px no-repeat,"
           "linear-gradient(to bottom left,#FEDF00 50%,transparent 50%) 2px 7px/8.5px 5.5px no-repeat,"
           "linear-gradient(to bottom right,#FEDF00 50%,transparent 50%) 10.5px 7px/8.5px 5.5px no-repeat,#009C3B"),
    "tr": ("radial-gradient(circle at 9.2px 7px,#E30A17 2.8px,transparent 3.1px),"
           "radial-gradient(circle at 7.8px 7px,#fff 3.5px,transparent 3.8px),#E30A17"),
    "ko": ("linear-gradient(#000,#000) 2px 2px/3px 1.4px no-repeat,linear-gradient(#000,#000) 16px 2px/3px 1.4px no-repeat,"
           "linear-gradient(#000,#000) 2px 10.6px/3px 1.4px no-repeat,linear-gradient(#000,#000) 16px 10.6px/3px 1.4px no-repeat,"
           "radial-gradient(circle,transparent 3.6px,#fff 3.9px),linear-gradient(#CD2E3A 50%,#0047A0 50%)"),
    # Persa y árabe: sin escudos ni emblemas de un Estado concreto (los hablantes son de muchos países y bandos):
    # la tricolor iraní lisa y un distintivo con la letra «ع».
    "fa": "linear-gradient(#239F40 33.4%,#fff 33.4% 66.7%,#DA0000 66.7%)",
    "ar": "#1f6f43",
    "eo": f"{_W} 0 0/7px 7px no-repeat,#009900",
}
STARS = {"zh": "color:#FFDE00;left:2px;top:1px;font-size:7px", "eo": "color:#009900;left:1px;top:1px;font-size:5.5px",
         "tr": "color:#fff;left:11.2px;top:4.6px;font-size:4.6px"}
GLYPHS = {"ar": "ع"}                    # distintivo de texto en vez de bandera
GLYPH_CSS = "color:#fff;left:0;right:0;top:1px;text-align:center;font-size:10px;font-weight:700"
FLAG_CSS = ("".join(f".f-{k}{{background:{v}}}" for k, v in FLAGS.items()) + "".join(f".f-{k} i{{{v}}}" for k, v in STARS.items())
            + "".join(f".f-{k} i{{{GLYPH_CSS}}}" for k in GLYPHS))


def flag(lang):
    mark = "<i>★</i>" if lang in STARS else f"<i>{GLYPHS[lang]}</i>" if lang in GLYPHS else ""
    return f'<span class="flag f-{lang}" aria-hidden="true">{mark}</span>'


def pick_lang(query_lang, accept):
    """El idioma de ?lang= y, si no, el primero de Accept-Language que haya; inglés por defecto."""
    if query_lang in T:
        return query_lang
    for part in (accept or "").split(","):
        code = part.split(";")[0].strip().lower().split("-")[0]
        if code in T:
            return code
    return "en"


# El árabe concuerda el sustantivo con el número: 1 singular, 2 dual, 3-10 plural, 11 o más singular acusativo.
AR_UNITS = {"days": ("يوم", "يومان", "أيام", "يومًا"), "hours": ("ساعة", "ساعتان", "ساعات", "ساعةً"),
            "mins": ("دقيقة", "دقيقتان", "دقائق", "دقيقةً")}


def _unit(n, key, t):
    if t is T.get("ar"):
        one, two, few, many = AR_UNITS[key]
        if n == 2:
            return two
        return few if 3 <= n % 100 <= 10 else many if n >= 11 else one
    return t[key]


def fmt_duration(s, t):
    s = int(s or 0)
    d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
    return f"{d} {_unit(d, 'days', t)} {h} {_unit(h, 'hours', t)}" if d else f"{h} {_unit(h, 'hours', t)} {m} {_unit(m, 'mins', t)}"


# Cómo se escribe el porcentaje de disponibilidad (en turco el signo va delante y con coma decimal).
PCT = {"tr": lambda p, a: f"%{str(p).replace('.', ',')} {a}"}


def lang_menu(lang, base="/"):
    """Menú de idiomas con banderas, sin JavaScript (<details>): funciona con Tor Browser en «El más seguro»."""
    e = html.escape
    items = "".join(f'<li><a href="{e(base)}?lang={k}" hreflang="{HTML_LANG.get(k, k)}" lang="{HTML_LANG.get(k, k)}"'
                    f'{" aria-current=true" if k == lang else ""}>{flag(k)}{e(T[k]["lang"])}</a></li>'
                    for k in ORDER)
    return (f'<details class=lang><summary title="{e(T[lang]["choose"])}"><span class=vh>{e(T[lang]["choose"])}: </span>{flag(lang)}<span>{e(T[lang]["lang"])}</span>'
            f'<span class=caret>▾</span></summary><ul>{items}</ul></details>')


def render(data, settings, lang="en", notice=None, base="/", captcha=None, form=None, test=None):
    """HTML completo, sin JavaScript ni recursos externos (Tor Browser en modo «Más seguro» lo ve igual).
    base: la ruta de la página, para los enlaces de idioma (la vista previa del panel no está en «/»).
    captcha: {"id", "img"} de captcha.Captchas.new(); form: lo que se había escrito, si hay que repetir.
    test: None (sin tarjeta «Probar conexión») o {"result": …, "notice": …} (result None: aún sin probar)."""
    lang = lang if lang in T else "en"
    t = T[lang]
    e = html.escape
    up = data.get("uptime") or {}
    rows = []
    since = up.get("since")
    online_line = f"<div class=big>{e(fmt_duration(up.get('total_s'), t))}</div><div class=sub>{e(t['online'])}"
    if since:
        online_line += f" · {e(t['since'])} {e(datetime.fromtimestamp(since, timezone.utc).strftime('%Y-%m-%d'))}"
    online_line += "</div>"
    if up.get("pct_30d") is not None:
        pct = PCT.get(lang, lambda p, a: f"{p} % {a}")(up["pct_30d"], t["avail"])
        online_line += f"<div class=sub>{e(pct)}</div>"
    status = f"<span class='dot {'on' if data.get('online') else 'off'}'></span>{e(t['now_on'] if data.get('online') else t['now_off'])}"
    ident = ""
    if data.get("onion"):
        ident += f"<tr><td>{e(t['onion'])}</td><td><code dir=ltr>{e(data['onion'])}.onion</code></td></tr>"
    if data.get("peer_id"):
        ident += f"<tr><td>{e(t['peer'])}</td><td><code dir=ltr>{e(data['peer_id'])}</code></td></tr>"
    if settings.get("show_version") and data.get("version"):
        ident += f"<tr><td>{e(t['version'])}</td><td>asb {e(data['version'])}</td></tr>"
    if settings.get("show_price") and data.get("price"):
        rows.append(f"<tr><td>{e(t['price'])}</td><td>{e(data['price'])} {e(t['per'])}</td></tr>")
    if settings.get("show_limits"):
        if data.get("min_btc"):
            rows.append(f"<tr><td>{e(t['min'])}</td><td>{e(data['min_btc'])} BTC</td></tr>")
        if data.get("max_btc"):
            rows.append(f"<tr><td>{e(t['max'])}</td><td>{e(data['max_btc'])} BTC</td></tr>")
    if settings.get("show_swaps") and data.get("swaps_done") is not None:
        rows.append(f"<tr><td>{e(t['swaps'])}</td><td>{e(str(data['swaps_done']))}</td></tr>")
    name = settings.get("name") or ""
    about = settings.get("about") or ""
    out = [f"""<!doctype html><html lang="{HTML_LANG.get(lang, lang)}" dir="{'rtl' if lang in RTL else 'ltr'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<title>{e(name or t['title'])}</title><style>
body{{margin:0;background:#0f1115;color:#e7e9ee;font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}}
main{{max-width:720px;margin:0 auto;padding:24px 16px 48px}}h1{{font-size:24px;margin:0 0 4px}}
.card{{background:#171a21;border:1px solid #262b36;border-radius:12px;padding:16px 18px;margin:14px 0}}
h2{{font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:#9aa3b2;margin:0 0 10px}}
.big{{font-size:30px;font-weight:700}}.sub{{color:#9aa3b2;font-size:14px}}code{{font-size:13px;overflow-wrap:anywhere}}
table{{width:100%;border-collapse:collapse}}td{{padding:6px 0;vertical-align:top}}td:first-child{{color:#9aa3b2;width:38%;padding-inline-end:10px}}
.dot{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-inline-end:8px}}.on{{background:#3ccf7a}}.off{{background:#d9534f}}
textarea,input{{width:100%;box-sizing:border-box;background:#0f1115;color:#e7e9ee;border:1px solid #333a48;border-radius:8px;padding:10px;font:inherit}}
textarea{{min-height:120px}}button{{background:#f26822;color:#fff;border:0;border-radius:8px;padding:10px 18px;font:inherit;font-weight:600;cursor:pointer}}
.hp{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}}.notice{{padding:10px 12px;border-radius:8px;margin-bottom:10px}}
.ok{{background:#16351f;color:#8fe3a8}}.bad{{background:#3a1717;color:#f3a5a5}}a{{color:#f8a26d}}p{{white-space:pre-line}}
.top{{display:flex;justify-content:flex-end;margin-bottom:6px}}.lang{{position:relative}}
.lang summary{{list-style:none;cursor:pointer;display:flex;align-items:center;gap:8px;padding:6px 10px;border:1px solid #333a48;border-radius:8px;font-size:14px;user-select:none}}
.lang summary::-webkit-details-marker{{display:none}}.lang summary:hover,.lang[open] summary{{border-color:#f26822}}
.caret{{color:#9aa3b2;font-size:12px}}.lang[open] .caret{{transform:rotate(180deg)}}
.lang ul{{position:absolute;inset-inline-end:0;top:calc(100% + 6px);margin:0;padding:6px;list-style:none;background:#171a21;border:1px solid #333a48;border-radius:10px;min-width:180px;z-index:5;box-shadow:0 8px 24px rgba(0,0,0,.45)}}
.lang li a{{display:flex;align-items:center;gap:10px;padding:8px 10px;border-radius:6px;color:#e7e9ee;text-decoration:none;font-size:15px}}
.lang li a:hover,.lang li a:focus{{background:#232834}}.lang li a[aria-current]{{background:#232834;font-weight:600}}
.flag{{display:inline-block;position:relative;overflow:hidden;width:21px;height:14px;border-radius:2px;flex:none;box-shadow:0 0 0 1px rgba(255,255,255,.18)}}
.flag i{{position:absolute;font-style:normal;line-height:1}}{FLAG_CSS}
.cap{{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:0 0 12px}}.cap img{{border-radius:8px;flex:none}}
.cap input{{flex:1 1 200px;width:auto}}
.vh{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}}
</style></head><body><main>
<div class=top>{lang_menu(lang, base)}</div>
<h1 dir=auto>{e(name or t['title'])}</h1><div class=sub>{status}</div>"""]
    if about:
        out.append(f"<div class=card><p dir=auto style='margin:0'>{e(about)}</p></div>")
    out.append(f"<div class=card>{online_line}</div>")
    if ident:
        out.append(f"<div class=card><h2>{e(t['id'])}</h2><table>{ident}</table></div>")
    if rows:
        out.append(f"<div class=card><h2>{e(t['offer'])}</h2><table>{''.join(rows)}</table></div>")
    if test is not None:
        out.append(test_html(lang, test.get("result"), test.get("notice")))
    if settings.get("contact"):
        form = form or {}
        captcha_html = ""
        if captcha:
            captcha_html = (f'<div class=cap><img src="{e(captcha["img"])}" width=220 height=64 alt="{e(t["captcha"])}">'
                            f'<input type=hidden name=c value="{e(captcha["id"])}"><input name=answer dir=ltr inputmode=numeric '
                            f'autocomplete=off maxlength=10 required placeholder="{e(t["captcha"])}" aria-label="{e(t["captcha"])}"></div>')
        note = ""
        if notice:
            note = f"<div class='notice {'ok' if notice == 'sent' else 'bad'}'>{e(t.get(notice, notice))}</div>"
        out.append(f"""<div class=card id=contact><h2>{e(t['contact'])}</h2>{note}<div class=sub style="margin-bottom:10px">{e(t['contact_sub'])}</div>
<form method=post action="/contact?lang={lang}#contact"><textarea name=message dir=auto maxlength={MSG_MAX} required placeholder="{e(t['message'])}">{e(form.get('message', ''))}</textarea>
<div class=hp><label>Website <input name=website tabindex=-1 autocomplete=off></label></div>
<input name=contact dir=auto maxlength={CONTACT_MAX} placeholder="{e(t['reply'])}" value="{e(form.get('contact', ''))}" style="margin:10px 0">
{captcha_html}<button type=submit>{e(t['send'])}</button></form></div>""")
    upd = datetime.fromtimestamp(data.get("generated", time.time()), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out.append(f"<div class=sub style='margin-top:18px'>{e(t['how'])}<br>{e(t['updated'])}: {e(upd)}</div></main></body></html>")
    return "".join(out)


NOT_FOUND = b"<!doctype html><meta charset=utf-8><title>404</title><p>Not found</p>"
