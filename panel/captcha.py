"""Captcha de imagen para el formulario de la web de la .onion, sin JavaScript ni servicios de fuera.

Cada captcha son 5 cifras deformadas, con ruido, en un PNG que se genera aquí mismo (solo biblioteca
estándar) y va dentro de la página como data: (Tor Browser en «El más seguro» enseña imágenes, pero no
ejecuta JavaScript ni SVG). No se guarda nada al pintarlo: el id lleva la hora y una firma HMAC (con
una clave que solo vive en memoria) que solo cuadra con la respuesta buena, así que pedir la página
muchas veces no gasta memoria ni hace caducar el captcha de nadie. Cada id vale un intento (se apunta al
usarlo, acierte o no), caduca a los 20 minutos y no se acepta antes de 3 segundos (nadie lee la imagen y
escribe un mensaje tan rápido).
"""
import base64
import hashlib
import hmac
import math
import secrets
import struct
import threading
import time
import unicodedata
import zlib

W, H = 220, 64
DIGITS = 5
TTL = 1200          # segundos que vale un captcha
MIN_AGE = 3         # segundos mínimos entre pedir la página y enviar
MAX_USED = 100000   # ids ya usados que se recuerdan (los más viejos caducan antes de llegar aquí)

FONT = {
    "0": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),   # sin barra: con ella parece un 8
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00010", "00100", "01000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
}

OK, BAD, AGAIN = "ok", "bad", "again"   # resultados de Captchas.check

_rng = secrets.SystemRandom()


def _png(pixels):
    """pixels: lista de H filas bytearray RGB → bytes de un PNG."""
    raw = b"".join(b"\x00" + bytes(row) for row in pixels)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def draw(text):
    """Pinta el texto (cifras) deformado y con ruido. Devuelve los bytes del PNG."""
    r = _rng
    bg = [r.randint(225, 245) for _ in range(3)]
    img = [bytearray(bg * W) for _ in range(H)]

    def put(x, y, c):
        if 0 <= x < W and 0 <= y < H:
            img[y][3 * x:3 * x + 3] = c if isinstance(c, bytes) else bytes(c)

    def line(x0, y0, x1, y1, c, w=1):
        n = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(n + 1):
            x, y = round(x0 + (x1 - x0) * i / n), round(y0 + (y1 - y0) * i / n)
            for dx in range(w):
                for dy in range(w):
                    put(x + dx, y + dy, c)

    def ink(base):
        # Tonos de tinta alrededor de un color: cada punto lleva uno al azar (así una cifra no es
        # «todo lo de este color», que se separaría solo contando colores).
        shades = [bytes(min(130, max(0, v + r.randint(-28, 28))) for v in base) for _ in range(24)]
        return lambda: r.choice(shades)

    for _ in range(4):   # líneas de fondo, claras
        line(r.randint(0, W), r.randint(0, H), r.randint(0, W), r.randint(0, H), [r.randint(170, 210) for _ in range(3)], 2)
    x = r.randint(8, 18)
    for ch in text:
        cw, chh = r.randint(5, 6), r.randint(6, 7)  # tamaño de cada «píxel» de la letra (ancho, alto)
        shear = r.uniform(-0.15, 0.15)              # inclinación de la cifra
        y0 = r.randint(4, H - 7 * chh - 4)
        tone = ink([r.randint(35, 95) for _ in range(3)])
        glyph = FONT[ch]
        for py in range(7 * chh):
            off = shear * (py - 3.5 * chh)
            for px in range(-8, 5 * cw + 8):        # margen para la inclinación (hasta 0.2 * 3.5 * 7 px)
                fx, fy = int((px - off) // cw), py // chh
                if 0 <= fx < 5 and glyph[fy][fx] == "1":
                    put(x + px, y0 + py, tone())
        x += 5 * cw + r.randint(3, 7)
    for _ in range(2):   # trazos ondulados que cruzan las cifras: mismos tonos que ellas, pero finos (1 px), para
        tone = ink([r.randint(35, 95) for _ in range(3)])   # que no se confundan con una barra de una cifra
        x0, y0, x1, y1 = r.randint(0, 30), r.randint(8, H - 8), r.randint(W - 30, W), r.randint(8, H - 8)
        n = max(abs(x1 - x0), 1)
        amp, per = r.uniform(5, 9), r.uniform(7, 12)
        prev = None
        for i in range(n + 1):
            cx, cy = round(x0 + (x1 - x0) * i / n), round(y0 + (y1 - y0) * i / n + amp * math.sin(i / per))
            for yy in range(min(cy, prev if prev is not None else cy), max(cy, prev if prev is not None else cy) + 1):
                put(cx, yy, tone())
            prev = cy
    for _ in range(350):  # puntos sueltos
        put(r.randrange(W), r.randrange(H), [r.randint(40, 220) for _ in range(3)])
    # Onda: cada fila se desplaza un poco a izquierda o derecha.
    amp, period, phase = r.uniform(1, 2), r.uniform(30, 45), r.uniform(0, 2 * math.pi)
    out = []
    for y, row in enumerate(img):
        s = int(round(amp * math.sin(2 * math.pi * y / period + phase)))
        s3 = 3 * (s % W)
        out.append(row[-s3:] + row[:-s3] if s3 else row)
    return _png(out)


def normalize(answer):
    """Solo las cifras, en cualquier escritura (persa ۱۲۳, árabe ١٢٣, de ancho completo…) como 0-9."""
    out = []
    for c in str(answer or "")[:32]:
        d = unicodedata.decimal(c, None)
        if d is not None:
            out.append(str(d))
    return "".join(out)


def _random_text():
    return "".join(_rng.choice("0123456789") for _ in range(DIGITS))


class Captchas:
    def __init__(self):
        self._key = secrets.token_bytes(32)   # se pierde al reiniciar: los captchas en pantalla dejan de valer
        self._lock = threading.Lock()
        self._used = {}                      # nonce -> (hora del captcha, acertó), para que cada id valga una vez

    def _mac(self, *parts):
        return hmac.new(self._key, "|".join(parts).encode(), hashlib.sha256).hexdigest()[:32]

    def new(self, now=None):
        """→ {"id", "img"}: img es un data: URI con el PNG. No guarda nada."""
        now = int(now or time.time())
        text, nonce = _random_text(), secrets.token_urlsafe(12)
        cid = f"{now}.{nonce}.{self._mac('id', str(now), nonce)}.{self._mac('ok', str(now), nonce, text)}"
        return {"id": cid, "img": "data:image/png;base64," + base64.b64encode(draw(text)).decode()}

    def check(self, cid, answer, now=None):
        """OK si la respuesta es la de ese captcha, a tiempo; BAD si no (el id se gasta aunque falle); AGAIN si
        ese id ya se acertó antes (un doble clic en «Enviar»: el mensaje ya llegó, no hay que decir que falló)."""
        now = now or time.time()
        parts = str(cid or "")[:200].split(".")
        if len(parts) != 4 or not (parts[0].isascii() and parts[0].isdigit()):
            return BAD
        ts, nonce, id_mac, ok_mac = parts
        if not hmac.compare_digest(id_mac.encode(), self._mac("id", ts, nonce).encode()):
            return BAD                         # id inventado: ni se apunta
        age = now - int(ts)
        if not (0 <= age <= TTL):
            return BAD
        good = age >= MIN_AGE and hmac.compare_digest(   # antes de MIN_AGE: demasiado rápido para una persona
            ok_mac.encode(), self._mac("ok", ts, nonce, normalize(answer)).encode())
        with self._lock:
            for k in [k for k, (t, _) in self._used.items() if now - t > TTL]:
                del self._used[k]
            if nonce in self._used:
                return AGAIN if self._used[nonce][1] else BAD
            while len(self._used) >= MAX_USED:
                del self._used[next(iter(self._used))]
            self._used[nonce] = (int(ts), good)
        return OK if good else BAD
