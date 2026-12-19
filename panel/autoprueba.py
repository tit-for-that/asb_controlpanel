"""Prueba propia del .onion: el panel llama por Tor a su propia <onion>.onion:<puerto P2P> y hace la apertura
de libp2p, como la app de un cliente:

1. Conexión por el Tor del panel (SOCKS, el mismo que usan los precios y los rendezvous). Nunca por 127.0.0.1
   directo: lo que se prueba es el camino real por la red Tor hasta el servicio .onion del atomic_xmr.
2. multistream-select: se manda «/multistream/1.0.0\\n» con su longitud delante (varint) y tiene que volver lo mismo.
3. Se propone «/noise\\n» y el atomic_xmr tiene que aceptarlo (devolverlo igual; «na\\n» es que no).

Ahí se corta: no se completa el saludo cifrado. Se miden los tiempos (conexión por Tor, primer byte, total).

La usan la web pública (botón «Probar conexión»: una prueba de verdad a la vez y el resultado se reutiliza 60 s),
el panel (Estado → Tor y Red, botón «Probar ahora») y un hilo que la repite cada 30 min. Dos fallos seguidos ponen
la tarjeta de Tor en amarillo; con tres se avisa por SimpleX (una vez por racha) y luego cuando vuelve a responder.
"""
import json
import os
import re
import socket
import threading
import time
from collections import deque
from pathlib import Path

import avisos_textos as AT
import i18n
import precios as PR

MS = b"/multistream/1.0.0\n"
NOISE = b"/noise\n"
CONNECT_TIMEOUT = 35       # circuito hasta la .onion (Tor tarda a veces 10-20 s)
REPLY_TIMEOUT = 10         # cada respuesta del atomic_xmr
MAX_S = CONNECT_TIMEOUT + 3 * REPLY_TIMEOUT + 5   # lo más que puede durar una prueba
CACHE_S = 60               # la web pública reutiliza el último resultado durante 60 s
EVERY = 1800               # prueba automática cada 30 min
SKIP_RETRY = 300           # sin Tor del panel (se está instalando o arrancando): se vuelve a intentar a los 5 min
WARN_STREAK = 2            # fallos seguidos → amarillo en la tarjeta de Tor
NOTIFY_STREAK = 3          # fallos seguidos → aviso por SimpleX
VISITOR_LIMIT = (600, 3)   # por visitante de la web (cookie «v»): 3 pruebas cada 10 min
HISTORY = 20

# Motivos de fallo. Los códigos son lo único que ve la web pública (cada idioma tiene su texto); el detalle
# técnico (SOCKS, excepción) solo sale en el panel.
REASONS = {
    "unreachable": "Tor no llega a la .onion",
    "timeout": "tiempo agotado esperando al atomic_xmr",
    "closed": "el atomic_xmr cerró la conexión",
    "proto": "respuesta inesperada (no parece libp2p)",
    "noise": "el atomic_xmr no acepta /noise",
}
SKIPS = {
    "tor_down": "el Tor del panel no está disponible",
    "no_onion": "no se sabe la .onion del atomic_xmr (¿está en marcha?)",
}


class ProbeFail(Exception):
    def __init__(self, code, detail=""):
        super().__init__(detail or code)
        self.code, self.detail = code, detail


# ----------------------------------------------------------------- protocolo ---
def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def msg(payload):
    """Mensaje de multistream-select: longitud (varint) + texto."""
    return varint(len(payload)) + payload


def _recv1(sock):
    try:
        c = sock.recv(1)
    except socket.timeout:
        raise ProbeFail("timeout", "sin respuesta") from None
    except OSError as e:
        raise ProbeFail("closed", str(e) or e.__class__.__name__) from None
    if not c:
        raise ProbeFail("closed", "conexión cerrada")
    return c[0]


def read_msg(sock, limit=1024):
    n, shift = 0, 0
    for _ in range(5):
        b = _recv1(sock)
        n |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            break
    else:
        raise ProbeFail("proto", "longitud no válida")
    if n > limit:
        raise ProbeFail("proto", f"mensaje de {n} bytes")
    return bytes(_recv1(sock) for _ in range(n))


def handshake(sock, clock=time.monotonic):
    """multistream-select y /noise. Devuelve los segundos hasta el primer byte de respuesta."""
    t0 = clock()
    sock.sendall(msg(MS))
    first = _recv1(sock)
    t_first = clock() - t0
    # Ya tenemos el primer byte (inicio de la longitud): se lee el resto del mensaje.
    n, shift, b = first & 0x7F, 7, first
    while b & 0x80:
        b = _recv1(sock)
        n |= (b & 0x7F) << shift
        shift += 7
        if shift > 35:
            raise ProbeFail("proto", "longitud no válida")
    if n != len(MS):   # libp2p contesta con la misma cabecera: otra longitud ya no es multistream-select
        raise ProbeFail("proto", f"primer mensaje de {n} bytes (byte inicial {first:#04x})")
    head = bytes(_recv1(sock) for _ in range(n))
    if head != MS:
        raise ProbeFail("proto", f"cabecera {head[:40]!r}")
    sock.sendall(msg(NOISE))
    ans = read_msg(sock)
    if ans == b"na\n":
        raise ProbeFail("noise", "contestó «na»")
    if ans != NOISE:
        raise ProbeFail("proto", f"respuesta {ans[:40]!r}")
    return t_first


def probe(host, port, proxy, connect=PR.socks5_connect, clock=time.monotonic):
    """Una prueba. → {ok, connect_s, first_byte_s, total_s, error, detail} (ok None: no se pudo probar)."""
    if not proxy or not PR.tor_up(proxy):
        return {"ok": None, "error": "tor_down", "detail": SKIPS["tor_down"]}
    t0 = clock()
    out = {"ok": False, "connect_s": None, "first_byte_s": None, "total_s": None, "error": None, "detail": ""}
    sock = None
    try:
        try:
            sock = connect(proxy, host, port, timeout=CONNECT_TIMEOUT)
        except socket.timeout:
            raise ProbeFail("timeout", "Tor no completó la conexión a tiempo") from None
        except (OSError, PR.FetchError) as e:
            raise ProbeFail("unreachable", str(e) or e.__class__.__name__) from None
        out["connect_s"] = round(clock() - t0, 2)
        sock.settimeout(REPLY_TIMEOUT)
        out["first_byte_s"] = round(handshake(sock, clock), 2)
        out["ok"] = True
    except ProbeFail as e:
        out["error"], out["detail"] = e.code, e.detail
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        out["total_s"] = round(clock() - t0, 2)
    return out


# --------------------------------------------------------------- resultados ---
class SelfTest:
    """Una prueba de verdad a la vez; resultado y racha de fallos guardados en state_file."""

    def __init__(self, state_file, target, notify, proxy=PR.tor_proxy, probe=probe, clock=time.time,
                 on_probe=None, tor_problem=None):
        self.state_file = Path(state_file)
        self.target = target          # () -> (host.onion, puerto) o None
        self.notify = notify          # (texto) -> None: SimpleX (tipo de aviso «onion_selftest»)
        self.proxy, self.probe, self.clock = proxy, probe, clock
        self.on_probe = on_probe      # (inicio, fin): para no contar la prueba como «entrante cortada»
        self.tor_problem = tor_problem  # (proxy) -> por qué no hay Tor del panel y qué hacer (tor_panel.problem)
        self.cond = threading.Condition()
        self.running = False
        self.visits = {}              # visitante -> [instantes]
        self.state = self._load()

    def _load(self):
        try:
            v = json.loads(self.state_file.read_text())
            if isinstance(v, dict):
                return {"last": v.get("last"), "streak": int(v.get("streak") or 0), "notified": bool(v.get("notified")),
                        "history": list(v.get("history") or [])[:HISTORY]}
        except (OSError, ValueError, TypeError):
            pass
        return {"last": None, "streak": 0, "notified": False, "history": []}

    def _save(self):
        tmp = self.state_file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_file)

    # ------------------------------------------------------------------ prueba
    def _run(self, source):
        now = self.clock()
        tgt = None
        try:
            tgt = self.target()
        except Exception:  # noqa: BLE001
            tgt = None
        if not tgt:
            r = {"ok": None, "error": "no_onion", "detail": SKIPS["no_onion"]}
        else:
            proxy = self.proxy() if callable(self.proxy) else self.proxy
            if self.on_probe:   # antes de llamar: el atomic_xmr apunta el corte en cuanto se cierra la conexión
                try:
                    t_start = self.clock()
                    self.on_probe(t_start, t_start + MAX_S)
                except Exception:  # noqa: BLE001
                    pass
            try:
                r = self.probe(tgt[0], int(tgt[1]), proxy)
            except Exception as e:  # noqa: BLE001  nunca romper la página
                r = {"ok": False, "error": "closed", "detail": e.__class__.__name__}
            if r.get("error") == "tor_down" and self.tor_problem:
                try:
                    r["detail"] = self.tor_problem(proxy) or r.get("detail")
                except Exception:  # noqa: BLE001
                    pass
            r["port"] = int(tgt[1])
        r.update(t=int(now), source=source)
        return r

    def _record(self, r):
        texts = []
        with self.cond:
            st = self.state
            st["last"] = r
            st["history"] = ([r] + st["history"])[:HISTORY]
            if r["ok"] is False:
                st["streak"] += 1
                if st["streak"] >= NOTIFY_STREAK and not st["notified"]:
                    st["notified"] = True
                    texts.append(AT.render("onion_fail", veces=st["streak"], motivo=REASONS.get(r["error"], r["error"])))
            elif r["ok"] is True:
                if st["notified"]:
                    texts.append(AT.render("onion_ok", segundos=fmt_s(r.get("total_s"))))
                st["streak"], st["notified"] = 0, False
            self._save()
        for text in texts:
            try:
                self.notify(text)
            except Exception as e:  # noqa: BLE001
                print("autoprueba: no se pudo avisar:", e, flush=True)

    def run(self, source="panel", max_age=0):
        """Prueba y devuelve el resultado. Si ya hay una en marcha, espera a esa y devuelve su resultado;
        si la última tiene menos de max_age s, la devuelve sin probar otra vez (marcada cached)."""
        with self.cond:
            last = self.state.get("last")
            if max_age and last and last.get("ok") is not None and 0 <= self.clock() - last.get("t", 0) < max_age:
                return {**last, "cached": True}
            if self.running:
                while self.running:
                    if not self.cond.wait(MAX_S):
                        break
                return {**(self.state.get("last") or {}), "cached": True}
            self.running = True
        try:
            r = self._run(source)
            self._record(r)
            return r
        finally:
            with self.cond:
                self.running = False
                self.cond.notify_all()

    def start(self, source="panel"):
        """En segundo plano (botón del panel). False si ya hay una en marcha."""
        with self.cond:
            if self.running:
                return False
        threading.Thread(target=self.run, args=(source,), daemon=True).start()
        return True

    # ------------------------------------------------------------ web pública
    def allow_visitor(self, vid, now=None):
        """Límite por visitante (cookie «v»): VISITOR_LIMIT pruebas por ventana."""
        now = self.clock() if now is None else now
        window, limit = VISITOR_LIMIT
        with self.cond:
            for k in [k for k, v in self.visits.items() if not v or now - v[-1] >= window]:
                del self.visits[k]
            lst = self.visits.setdefault(vid, deque())
            while lst and now - lst[0] >= window:
                lst.popleft()
            if len(lst) >= limit:
                return False
            lst.append(now)
            return True

    def public_result(self):
        """Lo último que puede ver la web pública: sin detalles internos."""
        last = self.state.get("last")
        if not last:
            return None
        return {"t": last.get("t"), "ok": last.get("ok"), "total_s": last.get("total_s"), "port": last.get("port"),
                "error": last.get("error")}

    def loop(self, first_delay=120):
        time.sleep(first_delay)
        while True:
            last = self.state.get("last") or {}
            every = SKIP_RETRY if last.get("error") == "tor_down" else EVERY
            if self.clock() - last.get("t", 0) >= every:
                try:
                    self.run("auto")
                except Exception as e:  # noqa: BLE001
                    print("autoprueba:", e, flush=True)
            time.sleep(60)

    def summary(self):
        """Para el panel web (Estado, Red): el motivo en el idioma del panel (los avisos de SimpleX van aparte,
        con REASONS en español)."""
        with self.cond:
            st = self.state
            last = st.get("last")
            if last:
                code = last.get("error")
                last = {**last, "reason": reason_text(code)}
                if code in SKIPS and last.get("detail") == SKIPS[code]:
                    last["detail"] = reason_text(code)
                else:
                    last["detail"] = detail_text(last.get("detail"))
            return {"last": last,
                    "streak": st["streak"], "warn": st["streak"] >= WARN_STREAK, "running": self.running,
                    "every": EVERY, "history": [{k: h.get(k) for k in ("t", "ok", "total_s", "error", "source")}
                                                for h in st["history"][:10]]}


# Detalles técnicos fijos de probe()/handshake() (se guardan en español) → red.srv.st.*; el resto (SOCKS, excepciones,
# el problema del Tor del panel, ya traducido) sale tal cual.
_DETAILS = [(re.compile(rx), key) for rx, key in (
    (r"sin respuesta$", "sin_respuesta"), (r"conexión cerrada$", "cerrada"), (r"longitud no válida$", "longitud"),
    (r"mensaje de (?P<n>\d+) bytes$", "mensaje"), (r"primer mensaje de (?P<n>\d+) bytes \(byte inicial (?P<b>\S+)\)$", "primer"),
    (r"cabecera (?P<x>.*)$", "cabecera"), (r"contestó «na»$", "na"), (r"respuesta (?P<x>b['\"].*)$", "respuesta"),
    (r"Tor no completó la conexión a tiempo$", "tor_tiempo"))]


def detail_text(detail):
    """Un detalle técnico de la prueba en el idioma del panel web (lo que no se conoce, tal cual)."""
    if not detail or i18n.current() == "es":
        return detail
    for rx, key in _DETAILS:
        m = rx.match(str(detail))
        if m:
            return i18n.tr("red.srv.st." + key, **m.groupdict())
    return detail


def reason_text(code):
    """Motivo de un fallo o de una prueba no hecha, en el idioma del panel web (None si no es un código conocido)."""
    if code not in REASONS and code not in SKIPS:
        return None
    return i18n.tr("estado.srv.selftest." + code, default=REASONS.get(code) or SKIPS.get(code))


def fmt_s(v, comma=True):
    if v is None:
        return "?"
    s = f"{float(v):.1f}"
    return s.replace(".", ",") if comma else s
