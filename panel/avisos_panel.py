"""Avisos del panel: los mismos avisos que van a SimpleX, en el navegador (campana del menú, sonido y, si se quiere,
notificaciones del escritorio).

El servidor guarda los últimos 50 en un búfer circular (avisos-panel-state.json, 0600) con un número creciente; nav.js
pregunta cada 15 s por los que pasan del último que conoce (GET /api/avisos/feed?after=N) y suena una vez por cada
aviso nuevo. Las casillas de «Qué avisar» son propias (avisos-panel.json), igual que el sonido, el volumen y el tono;
los umbrales (saldo XMR mínimo, disco) y los importes son los de Avisos SimpleX, porque el aviso es el mismo.

El texto es el mismo que va a SimpleX, pero aquí se enseña en el idioma del panel: cada aviso guarda de qué plantilla
salió y con qué valores (avisos_textos.Msg) y al pedirlo se traduce (avisos_textos.localized_from). Los textos propios
(Configuración → Avisos SimpleX → Configuración) y los avisos de versiones anteriores salen tal cual.
"""
import json
import os
import threading
import time
from pathlib import Path

import avisos_textos as AT
import i18n

MAX_ITEMS = 50
TONES = {"campana": "Campana", "doble": "Doble tono", "suave": "Suave"}
DEFAULTS = {"sound": True, "volume": 70, "tone": "campana"}


class PanelFeed:
    def __init__(self, folder, events):
        self.dir = Path(folder)
        self.events = events          # avisos.EVENTS: {clave: (texto, activo por defecto)}
        self.settings_file = self.dir / "avisos-panel.json"
        self.state_file = self.dir / "avisos-panel-state.json"
        self.lock = threading.Lock()
        st = self._load(self.state_file, {})
        items = st.get("items") if isinstance(st, dict) else None
        self.items = [i for i in (items or []) if isinstance(i, dict) and isinstance(i.get("id"), int)][-MAX_ITEMS:]
        last = max([i["id"] for i in self.items] or [0])
        self.next = max(int(st.get("next") or 0) if isinstance(st, dict) else 0, last + 1, 1)

    # ------------------------------------------------------------------ persistencia
    @staticmethod
    def _load(path, default):
        try:
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return default

    @staticmethod
    def _save(path, obj):
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f)
        os.replace(tmp, path)

    def _save_state(self):
        self._save(self.state_file, {"next": self.next, "items": self.items})

    def settings(self):
        s = self._load(self.settings_file, {})
        s = s if isinstance(s, dict) else {}
        out = {"events": {k: v[1] for k, v in self.events.items()}, **DEFAULTS}
        out["events"].update({k: bool(v) for k, v in (s.get("events") or {}).items() if k in self.events})
        if isinstance(s.get("sound"), bool):
            out["sound"] = s["sound"]
        if isinstance(s.get("volume"), int) and 0 <= s["volume"] <= 100:
            out["volume"] = s["volume"]
        if s.get("tone") in TONES:
            out["tone"] = s["tone"]
        return out

    def save_settings(self, new):
        s = self.settings()
        new = new if isinstance(new, dict) else {}
        s["events"].update({k: bool(v) for k, v in (new.get("events") or {}).items() if k in self.events})
        if "sound" in new:
            s["sound"] = bool(new["sound"])
        if "volume" in new:
            try:
                v = int(new["volume"])
            except (TypeError, ValueError):
                raise ValueError(i18n.tr("avisos.err.volumen")) from None
            if not 0 <= v <= 100:
                raise ValueError(i18n.tr("avisos.err.volumen_rango"))
            s["volume"] = v
        if "tone" in new:
            if new["tone"] not in TONES:
                raise ValueError(i18n.tr("avisos.err.sonido"))
            s["tone"] = new["tone"]
        self._save(self.settings_file, s)
        return s

    # ------------------------------------------------------------------ avisos
    def deliver(self, event, text):
        """Canal de avisos.Avisos.emit: se guarda si su casilla está activada (event None: siempre)."""
        if event is not None and not self.settings()["events"].get(event, True):
            return False
        self.push(text, event)
        return True

    def push(self, text, event=None, test=False, now=None):
        with self.lock:
            item = {"id": self.next, "t": int(now if now is not None else time.time()), "event": event,
                    "text": str(text)[:2000], "read": False}
            if test:
                item["test"] = True
            if getattr(text, "key", None) and not getattr(text, "custom", False):
                item["tpl"] = {"key": text.key, "values": text.values or {}}
            self.next += 1
            self.items.append(item)
            del self.items[:-MAX_ITEMS]
            self._save_state()
            return item

    def feed(self, after=0, full=False):
        """Lo que pide nav.js. after: el último id que ya conoce (solo vienen los nuevos); full: los 50 (desplegable).
        last_id es el último que existe, para que al cargar una página no suenen los viejos."""
        try:
            after = int(after or 0)
        except (TypeError, ValueError):
            after = 0
        s = self.settings()
        with self.lock:
            items = self.items if full else [i for i in self.items if i["id"] > after]
            out = [self._show(i) for i in reversed(items)]
            return {"now": int(time.time()), "last_id": self.next - 1, "unread": sum(1 for i in self.items if not i["read"]),
                    "items": out, "sound": {"on": s["sound"], "volume": s["volume"], "tone": s["tone"]}}

    def label(self, event):
        """Nombre del tipo de aviso en el idioma del panel («» si no tiene)."""
        if event not in self.events:
            return ""
        return i18n.tr("avisos.ev." + event, default=self.events[event][0])

    def _show(self, item):
        out = {k: v for k, v in item.items() if k != "tpl"}
        out["label"] = self.label(item.get("event"))
        tpl = item.get("tpl")
        if isinstance(tpl, dict):
            out["text"] = AT.localized_from(tpl.get("key"), tpl.get("values")) or item["text"]
        return out

    def mark_read(self, ids=None):
        """ids: lista de números, o None para todos."""
        want = None if ids is None else {int(i) for i in ids if isinstance(i, int) or str(i).isdigit()}
        n = 0
        with self.lock:
            for i in self.items:
                if not i["read"] and (want is None or i["id"] in want):
                    i["read"] = True
                    n += 1
            if n:
                self._save_state()
        return n

    def clear(self):
        with self.lock:
            self.items = []
            self._save_state()

    def status(self):
        s = self.settings()
        return {"settings": s, "events": {k: self.label(k) for k in self.events},
                "tones": {k: i18n.tr("avisos.tono." + k, default=v) for k, v in TONES.items()},
                "count": len(self.items), "unread": sum(1 for i in self.items if not i["read"])}
