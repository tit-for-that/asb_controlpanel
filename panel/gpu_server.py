#!/usr/bin/env python3
"""Servidor de GPU en red: mina en la GPU de esta máquina para los paneles de otras máquinas.

Uso:
  gpu_server.py                 arranca el servidor (lo hace el servicio asb-gpu-worker)
  gpu_server.py codigo          muestra el código de enlace para pegar en el panel

Seguridad:
  - HTTPS con un certificado propio. El panel fija su huella SHA-256: no hace falta autoridad.
  - Cada petición lleva una clave compartida (Authorization: Bearer). Sin ella, 401.
  - Solo acepta conexiones de las redes de GPU_ALLOW (por defecto, las privadas y localhost).
  - Las claves encontradas se entregan una vez al panel que pidió el trabajo y se borran de memoria.
    Nunca se escriben en disco ni en el registro.
  - Todo resultado se vuelve a calcular en Python aquí y también en el panel que lo recibe.

Un trabajo a la vez en la GPU; el resto espera en cola. Un trabajo que su panel deja de consultar
durante WATCHDOG segundos se cancela, para que un panel caído no deje la GPU ocupada.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import ssl
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # con python3 -I la carpeta del script no está en sys.path
import vanity_worker as VW  # noqa: E402

VERSION = 1
DIR = Path(os.environ.get("GPU_WORKER_DIR", HERE / "gpu-worker"))
PORT = int(os.environ.get("GPU_WORKER_PORT", "8445"))
BIND = os.environ.get("GPU_WORKER_BIND", "0.0.0.0")
ALLOWED = [ipaddress.ip_network(n.strip()) for n in os.environ.get(
    "GPU_ALLOW", "192.168.0.0/16,10.0.0.0/8,172.16.0.0/12,127.0.0.0/8,::1/128").split(",") if n.strip()]
GPU_EXE = os.environ.get("GPU_EXE", VW.GPU_EXE)
WATCHDOG = 30        # s sin consultas → se cancela el trabajo
KEEP_DONE = 600      # s que se guarda un trabajo terminado (y su resultado) si nadie lo recoge
MAX_JOBS = 32        # trabajos en cola, en total
PATTERN = re.compile(r"^[A-Za-z0-9]{1,12}$")


def gpu_name():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=10)
        out = r.stdout.strip().splitlines()
        # Sin driver, nvidia-smi escribe el error por stdout y termina con código distinto de 0: no es un nombre de GPU.
        return out[0] if r.returncode == 0 and out else None
    except (OSError, subprocess.SubprocessError):
        return None


GPU = {"name": None, "error": None, "checked": 0}  # error: por qué el minero CUDA no funciona (prueba al arrancar)


def _tail(stream, out):
    for line in stream:
        if line.strip():
            out.append(line.strip()[:300])


def selftest():
    """Lanza `vanity_gpu selftest`: comprueba que CUDA funciona de verdad (nvidia-smi puede ver la tarjeta
    aunque el minero no pueda usarla, p. ej. tras actualizar el driver sin recompilar)."""
    GPU["checked"] = time.time()
    if not os.access(GPU_EXE, os.X_OK):
        GPU["error"] = f"Falta el minero compilado ({GPU_EXE}): ejecuta panel/gpu/build.sh"
        return
    try:
        r = subprocess.run([GPU_EXE, "selftest"], capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.SubprocessError) as e:
        GPU["error"] = f"No se pudo lanzar el minero GPU: {e}"
        return
    err = [ln.strip() for ln in r.stderr.splitlines() if ln.strip()]
    GPU["error"] = None if r.returncode == 0 and "sha256" in r.stdout else \
        f"El minero GPU falla (código {r.returncode}): {err[-1][:300] if err else 'sin mensaje'}"
    if GPU["error"]:
        print("Aviso:", GPU["error"], file=sys.stderr, flush=True)


def recheck_later():
    """Si la prueba falló, se repite como mucho cada 2 minutos (el driver puede cargarse después del servicio)."""
    if GPU["error"] and time.time() - GPU["checked"] > 120:
        GPU["checked"] = time.time()
        threading.Thread(target=selftest, daemon=True).start()
LOCK = threading.Lock()
WAKE = threading.Condition(LOCK)
JOBS = {}      # id → dict
QUEUE = []     # ids en espera, en orden


def public(j):
    out = {k: j[k] for k in ("id", "kind", "status", "tries", "rate", "elapsed", "error") if k in j}
    out["gpu"] = j.get("gpu") or GPU["name"]
    if j["status"] == "queued":
        out["position"] = QUEUE.index(j["id"]) + 1 if j["id"] in QUEUE else 0
    if j["status"] == "found":
        out["secret"] = j["secret"]
    return out


def run_job(j):
    """Lanza el minero CUDA para el trabajo j (sin el bloqueo). Hasta 3 intentos si la GPU da un
    resultado que no se confirma en Python."""
    t0 = time.time()
    done = 0
    for _attempt in range(3):
        try:
            p = subprocess.Popen([GPU_EXE, j["kind"], j["text"], j["pos"], "1" if j["icase"] else "0"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        except OSError as e:
            with LOCK:
                j.update(status="failed", error=f"No se pudo lanzar el minero GPU: {e}", finished=time.time())
            return
        errs = deque(maxlen=5)
        threading.Thread(target=_tail, args=(p.stderr, errs), daemon=True).start()
        with LOCK:
            j["proc"] = p
        retry = False
        for line in p.stdout:
            parts = line.split()
            if not parts:
                continue
            with LOCK:
                if j["status"] != "running":   # cancelado (o abandonado) mientras minaba
                    break
                if parts[0] == "G":
                    j["gpu"] = line[2:].strip()
                elif parts[0] == "P" and len(parts) == 3:
                    el = time.time() - t0
                    j.update(tries=done + int(parts[1]), elapsed=int(el))
                    j["rate"] = int(j["tries"] / el) if el else 0
            if parts[0] == "F" and len(parts) == 2:
                if VW.verify(j["kind"], parts[1], j["text"], j["pos"], j["icase"]):
                    with LOCK:
                        if j["status"] == "running":
                            j.update(status="found", secret=parts[1], finished=time.time())
                    p.terminate()
                    p.wait()
                    return
                print("Resultado de GPU no verificado; se descarta y se relanza", file=sys.stderr, flush=True)
                retry = True
                break
        if p.poll() is None:
            p.terminate()
        p.wait()
        with LOCK:
            j.pop("proc", None)
            if j["status"] != "running":
                return
            done = j.get("tries", 0)
            if not retry:  # el minero terminó sin resultado: patrón rechazado o fallo de la GPU
                time.sleep(0.2)  # deja que _tail recoja lo último que escribió
                why = f": {errs[-1]}" if errs else ""
                j.update(status="failed", error=f"El minero GPU terminó sin resultado (código {p.returncode}){why}",
                         finished=time.time())
                if p.returncode == 2:  # fallo de CUDA: «Probar» lo enseña y no se anuncia como lista
                    GPU.update(error=f"El minero GPU falla (código 2){why}", checked=time.time())
                return
    with LOCK:
        if j["status"] == "running":
            j.update(status="failed", error="La GPU dio resultados que no se confirman", finished=time.time())


def scheduler():
    while True:
        with LOCK:
            while not QUEUE:
                WAKE.wait()
            j = JOBS.get(QUEUE.pop(0))
            if not j or j["status"] != "queued":
                continue
            j.update(status="running", started=time.time(), tries=0, rate=0, elapsed=0)
        print(f"Trabajo {j['id'][:8]}: {j['kind']} ({len(QUEUE)} en cola)", flush=True)
        run_job(j)
        print(f"Trabajo {j['id'][:8]}: {j['status']}", flush=True)


def stop_job(j, status):
    """Con el bloqueo tomado."""
    if j["status"] in ("queued", "running"):
        j.update(status=status, finished=time.time())
        if j["id"] in QUEUE:
            QUEUE.remove(j["id"])
        p = j.get("proc")
        if p and p.poll() is None:
            p.terminate()


def watchdog():
    while True:
        time.sleep(5)
        now = time.time()
        with LOCK:
            for jid, j in list(JOBS.items()):
                if j["status"] in ("queued", "running") and now - j["seen"] > WATCHDOG:
                    stop_job(j, "abandoned")
                    print(f"Trabajo {jid[:8]}: abandonado (su panel no lo consulta)", flush=True)
                elif j.get("finished") and now - j["finished"] > KEEP_DONE:
                    del JOBS[jid]   # se lleva con él la clave si nadie la recogió


# ------------------------------------------------------------------------------------------ HTTP
def load_token():
    return (DIR / "token").read_text().strip()


def allowed(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return any(a in n for n in ALLOWED)


class Handler(BaseHTTPRequestHandler):
    timeout = 30
    server_version = "asb-gpu-worker"
    sys_version = ""

    def handle(self):
        if not allowed(self.client_address[0]):
            try:
                self.connection.close()
            except OSError:
                pass
            return
        try:
            super().handle()
        except (ssl.SSLError, ConnectionError, TimeoutError):
            pass

    def log_message(self, fmt, *args):  # sin registro de cada petición (solo errores al journal)
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        h = self.headers.get("Authorization", "")
        tok = h[7:] if h.startswith("Bearer ") else ""
        if tok and hmac.compare_digest(tok.encode(), self.server.token.encode()):
            return True
        time.sleep(0.5)
        self._send(401, {"error": "Clave no válida"})
        return False

    def _job(self):
        m = re.fullmatch(r"/v1/jobs/([0-9a-f]{32})", self.path)
        if not m:
            self._send(404, {"error": "No existe"})
            return None
        j = JOBS.get(m.group(1))
        if not j:
            self._send(404, {"error": "No existe ese trabajo"})
        return j

    def do_GET(self):
        if not self._auth():
            return
        if self.path == "/v1/info":
            with LOCK:
                busy = sum(1 for j in JOBS.values() if j["status"] in ("queued", "running"))
            recheck_later()
            return self._send(200, {"version": VERSION, "gpu": GPU["name"], "jobs": busy, "error": GPU["error"],
                                    "ready": bool(GPU["name"]) and os.access(GPU_EXE, os.X_OK) and not GPU["error"]})
        with LOCK:
            j = self._job()
            if j:
                j["seen"] = time.time()
                self._send(200, public(j))

    def do_POST(self):
        if not self._auth():
            return
        if self.path != "/v1/jobs":
            return self._send(404, {"error": "No existe"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= 4096:
                raise ValueError
            d = json.loads(self.rfile.read(n))
            kind, text, pos, icase = d["kind"], d["text"], d["pos"], bool(d.get("icase"))
            if kind not in ("peer", "onion", "btc", "xmr") or pos not in ("start", "middle", "end") \
                    or not isinstance(text, str) or not PATTERN.match(text):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return self._send(400, {"error": "Petición no válida"})
        if not os.access(GPU_EXE, os.X_OK):
            return self._send(503, {"error": "El minero GPU no está compilado en el servidor"})
        with LOCK:
            if sum(1 for j in JOBS.values() if j["status"] in ("queued", "running")) >= MAX_JOBS:
                return self._send(503, {"error": "Demasiados trabajos en cola"})
            jid = secrets.token_hex(16)
            JOBS[jid] = {"id": jid, "kind": kind, "text": text, "pos": pos, "icase": icase, "status": "queued",
                         "tries": 0, "rate": 0, "elapsed": 0, "seen": time.time(), "created": time.time()}
            QUEUE.append(jid)
            WAKE.notify()
            self._send(201, public(JOBS[jid]))

    def do_DELETE(self):
        if not self._auth():
            return
        with LOCK:
            j = self._job()
            if j:
                stop_job(j, "cancelled")
                del JOBS[j["id"]]
                self._send(200, {"ok": True})


# ------------------------------------------------------------------------------------- arranque
def cert_fingerprint():
    der = ssl.PEM_cert_to_DER_cert((DIR / "server.crt").read_text())
    return hashlib.sha256(der).hexdigest()


def link_code(host):
    return f"asbgpu://{host}:{PORT}/{cert_fingerprint()}/{load_token()}"


def lan_ip():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.168.255.255", 1))  # no envía nada: solo elige la interfaz de la red local
        return s.getsockname()[0]
    except OSError:
        return "IP-DE-ESTE-EQUIPO"
    finally:
        s.close()


def main():
    if sys.argv[1:2] == ["codigo"]:
        print(link_code(sys.argv[2] if len(sys.argv) > 2 else lan_ip()))
        return
    for f in ("token", "server.crt", "server.key"):
        if not (DIR / f).exists():
            sys.exit(f"Falta {DIR / f}: ejecuta scripts/instalar-gpu-worker.sh")
    GPU["name"] = gpu_name()
    if not GPU["name"]:
        print("Aviso: nvidia-smi no ve ninguna GPU", file=sys.stderr, flush=True)
    selftest()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(DIR / "server.crt", DIR / "server.key")
    httpd = ThreadingHTTPServer((BIND, PORT), Handler)
    httpd.daemon_threads = True
    httpd.token = load_token()
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    threading.Thread(target=scheduler, daemon=True).start()
    threading.Thread(target=watchdog, daemon=True).start()
    print(f"Servidor GPU en https://{BIND}:{PORT} · {GPU['name'] or 'sin GPU'}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
