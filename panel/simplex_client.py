"""Cliente mínimo de la API WebSocket de simplex-chat (solo biblioteca estándar).

simplex-chat -p <puerto> escucha en 127.0.0.1 sin autenticación; aquí solo se habla con localhost.
Mensajes: enviamos {"corrId": "...", "cmd": "..."}; recibimos {"corrId"?: "...", "resp": {...}}.
"""
import base64
import json
import os
import queue
import socket
import struct
import threading
import time

try:
    import i18n   # errores que se ven en Avisos SimpleX, en el idioma del panel (panel/i18n)
except ImportError:  # suelto, sin panel/i18n.py al lado
    i18n = None


def _t(key, default, **params):
    if i18n is None:
        return default.format(**params)
    return i18n.tr("avisos.srv.ws." + key, default, **params)


class WSError(Exception):
    pass


class WebSocket:
    def __init__(self, host="127.0.0.1", port=5225, timeout=10):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1)
            if not chunk:
                raise WSError(_t("handshake", "conexión cerrada en el handshake"))
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise WSError(_t("handshake_rechazado", "handshake rechazado: {error}", error=head.split(b"\r\n", 1)[0].decode(errors="replace")))
        self.sock.settimeout(None)
        self.wlock = threading.Lock()

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise WSError(_t("cerrada", "conexión cerrada"))
            buf += chunk
        return buf

    def send_text(self, text):
        data = text.encode()
        head = bytes([0x81])
        n = len(data)
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        with self.wlock:
            self.sock.sendall(head + mask + body)

    def _send_frame(self, opcode, payload=b""):
        mask = os.urandom(4)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self.wlock:
            self.sock.sendall(bytes([0x80 | opcode, 0x80 | len(payload)]) + mask + body)

    def recv_text(self):
        parts = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if b2 & 0x80 else None
            payload = self._recv_exact(n)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise WSError(_t("servidor_cerro", "el servidor cerró la conexión"))
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            parts.append(payload)
            if fin:
                return b"".join(parts).decode()

    def close(self):
        try:
            self._send_frame(0x8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class SimplexClient:
    """Conexión a simplex-chat con un hilo lector. Las respuestas a órdenes se emparejan por corrId;
    los eventos (sin corrId) se pasan a on_event(resp)."""

    def __init__(self, port=5225, on_event=None):
        self.ws = WebSocket(port=port)
        self.on_event = on_event or (lambda r: None)
        self.pending = {}
        self.lock = threading.Lock()
        self.n = 0
        self.alive = True
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        try:
            while True:
                msg = json.loads(self.ws.recv_text())
                cid = msg.get("corrId")
                resp = msg.get("resp") or {}
                if cid:
                    with self.lock:
                        q = self.pending.pop(cid, None)
                    if q:
                        q.put(resp)
                        continue
                try:
                    self.on_event(resp)
                except Exception as e:  # un fallo en un evento no debe tumbar la conexión
                    print("simplex: error procesando evento:", e, flush=True)
        except (OSError, WSError, ValueError):
            pass
        finally:
            self.alive = False
            with self.lock:
                for q in self.pending.values():
                    q.put({"type": "connectionLost"})
                self.pending.clear()

    def cmd(self, command, timeout=30):
        if not self.alive:
            raise WSError(_t("sin_conexion", "sin conexión con simplex-chat"))
        with self.lock:
            self.n += 1
            cid = f"p{self.n}-{int(time.time())}"
            q = self.pending[cid] = queue.Queue(1)
        self.ws.send_text(json.dumps({"corrId": cid, "cmd": command}))
        try:
            resp = q.get(timeout=timeout)
        except queue.Empty:
            with self.lock:
                self.pending.pop(cid, None)
            raise WSError(_t("no_respondio", "simplex-chat no respondió a tiempo"))
        if resp.get("type") == "connectionLost":
            raise WSError(_t("perdida", "se perdió la conexión con simplex-chat"))
        return resp

    def close(self):
        self.alive = False
        self.ws.close()

    # ---------------------------------------------------------------- órdenes que usa el panel
    def user_id(self):
        r = self.cmd("/user")
        if r.get("type") != "activeUser":
            raise WSError(_t("sin_perfil", "no hay perfil activo: {error}", error=r.get("type", "?")))
        return r["user"]["userId"]

    def invitation(self, uid):
        """Crea un enlace de invitación de un solo uso. Devuelve (enlace, pccConnId)."""
        r = self.cmd(f"/_connect {uid}", timeout=60)
        if r.get("type") != "invitation":
            raise WSError(_t("invitacion", "no se pudo crear la invitación: {error}", error=json.dumps(r.get("chatError", r))[:200]))
        link = r["connLinkInvitation"]
        return link.get("connShortLink") or link["connFullLink"], r["connection"]["pccConnId"]

    def contacts(self, uid):
        r = self.cmd(f"/_contacts {uid}")
        return r.get("contacts", []) if r.get("type") == "contactsList" else []

    def send_text(self, contact_id, text):
        msg = [{"msgContent": {"type": "text", "text": text}, "mentions": {}}]
        r = self.cmd(f"/_send @{contact_id} json " + json.dumps(msg))
        if r.get("type") != "newChatItems":
            raise WSError(_t("no_enviado", "no se pudo enviar: {error}", error=json.dumps(r.get("chatError", r))[:200]))
        return True

    def delete_contact(self, contact_id):
        return self.cmd(f"/_delete @{contact_id} full")
