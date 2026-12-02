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
            raise ValueError("Cambios no válidos")
        with self._lock:
            cur = self.get()
            for k, v in changes.items():
                if k not in DEFAULTS:
                    continue
                if isinstance(DEFAULTS[k], bool):
                    if not isinstance(v, bool):
                        raise ValueError(f"{k}: tiene que ser sí o no")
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
        self.notify("📩 Mensaje desde la web de tu .onion:\n\n" + msg + (f"\n\nContacto: {contact}" if contact else ""))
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
        "updated": "Updated", "days": "d", "hours": "h", "lang": "Español",
    },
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
        "updated": "Actualizado", "days": "d", "hours": "h", "lang": "English",
    },
}


def pick_lang(query_lang, accept):
    if query_lang in T:
        return query_lang
    return "es" if (accept or "").lower().lstrip().startswith("es") else "en"


def fmt_duration(s, t):
    s = int(s or 0)
    d, h = s // 86400, (s % 86400) // 3600
    return f"{d} {t['days']} {h} {t['hours']}" if d else f"{h} {t['hours']} {(s % 3600) // 60} min"


def render(data, settings, lang="en", notice=None):
    """HTML completo, sin JavaScript ni recursos externos (Tor Browser en modo «Más seguro» lo ve igual)."""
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
        online_line += f"<div class=sub>{e(str(up['pct_30d']))} % {e(t['avail'])}</div>"
    status = f"<span class='dot {'on' if data.get('online') else 'off'}'></span>{e(t['now_on'] if data.get('online') else t['now_off'])}"
    ident = ""
    if data.get("onion"):
        ident += f"<tr><td>{e(t['onion'])}</td><td><code>{e(data['onion'])}.onion</code></td></tr>"
    if data.get("peer_id"):
        ident += f"<tr><td>{e(t['peer'])}</td><td><code>{e(data['peer_id'])}</code></td></tr>"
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
    other = "es" if lang == "en" else "en"
    out = [f"""<!doctype html><html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">
<title>{e(name or t['title'])}</title><style>
body{{margin:0;background:#0f1115;color:#e7e9ee;font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}}
main{{max-width:720px;margin:0 auto;padding:24px 16px 48px}}h1{{font-size:24px;margin:0 0 4px}}
.card{{background:#171a21;border:1px solid #262b36;border-radius:12px;padding:16px 18px;margin:14px 0}}
h2{{font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:#9aa3b2;margin:0 0 10px}}
.big{{font-size:30px;font-weight:700}}.sub{{color:#9aa3b2;font-size:14px}}code{{font-size:13px;overflow-wrap:anywhere}}
table{{width:100%;border-collapse:collapse}}td{{padding:6px 0;vertical-align:top}}td:first-child{{color:#9aa3b2;width:38%;padding-right:10px}}
.dot{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:8px}}.on{{background:#3ccf7a}}.off{{background:#d9534f}}
textarea,input{{width:100%;box-sizing:border-box;background:#0f1115;color:#e7e9ee;border:1px solid #333a48;border-radius:8px;padding:10px;font:inherit}}
textarea{{min-height:120px}}button{{background:#f26822;color:#fff;border:0;border-radius:8px;padding:10px 18px;font:inherit;font-weight:600;cursor:pointer}}
.hp{{position:absolute;left:-9999px}}.notice{{padding:10px 12px;border-radius:8px;margin-bottom:10px}}
.ok{{background:#16351f;color:#8fe3a8}}.bad{{background:#3a1717;color:#f3a5a5}}a{{color:#f8a26d}}p{{white-space:pre-line}}
</style></head><body><main>
<div class=sub style="text-align:right"><a href="/?lang={other}">{e(t['lang'])}</a></div>
<h1>{e(name or t['title'])}</h1><div class=sub>{status}</div>"""]
    if about:
        out.append(f"<div class=card><p style='margin:0'>{e(about)}</p></div>")
    out.append(f"<div class=card>{online_line}</div>")
    if ident:
        out.append(f"<div class=card><h2>{e(t['id'])}</h2><table>{ident}</table></div>")
    if rows:
        out.append(f"<div class=card><h2>{e(t['offer'])}</h2><table>{''.join(rows)}</table></div>")
    if settings.get("contact"):
        note = ""
        if notice:
            note = f"<div class='notice {'ok' if notice == 'sent' else 'bad'}'>{e(t.get(notice, notice))}</div>"
        out.append(f"""<div class=card id=contact><h2>{e(t['contact'])}</h2>{note}<div class=sub style="margin-bottom:10px">{e(t['contact_sub'])}</div>
<form method=post action="/contact?lang={lang}#contact"><textarea name=message maxlength={MSG_MAX} required placeholder="{e(t['message'])}"></textarea>
<div class=hp><label>Website <input name=website tabindex=-1 autocomplete=off></label></div>
<input name=contact maxlength={CONTACT_MAX} placeholder="{e(t['reply'])}" style="margin:10px 0">
<button type=submit>{e(t['send'])}</button></form></div>""")
    upd = datetime.fromtimestamp(data.get("generated", time.time()), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out.append(f"<div class=sub style='margin-top:18px'>{e(t['how'])}<br>{e(t['updated'])}: {e(upd)}</div></main></body></html>")
    return "".join(out)


NOT_FOUND = b"<!doctype html><meta charset=utf-8><title>404</title><p>Not found</p>"
