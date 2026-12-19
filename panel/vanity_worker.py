#!/usr/bin/env python3
"""Mina un Peer ID, una .onion o una dirección BTC/XMR que contenga un texto.

Uso: vanity_worker.py <peer|onion|btc|xmr> <texto> <start|middle|end> <icase 0|1> <procesos> <carpeta> <job_id>

Orden: la GPU NVIDIA local (si está compilado gpu/vanity_gpu); si no, la GPU remota enlazada
(gpu-remote.json, ver gpu_server.py); si no hay ninguna o fallan, la CPU. VANITY_ENGINE=cpu|local|remote
fuerza uno. Todo resultado de una GPU se vuelve a calcular aquí con vanity_core antes de aceptarlo.

Escribe el progreso en <carpeta>/job.json cada segundo. Al encontrarlo guarda el secreto en
<carpeta>/keys/<job_id>.secret (permisos 600) y el resultado público en <carpeta>/results.json.
"""
import json
import multiprocessing as mp
import os
import re
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vanity_core as v  # noqa: E402

# Lo que enseña el panel (por qué no se usa la GPU, «remota, en cola…») en su idioma: el panel lo pasa en PANEL_LANG.
try:
    import i18n as I18N  # noqa: E402
    I18N.setup(os.path.join(HERE, "i18n"), lambda: os.environ.get("PANEL_LANG") or I18N.BASE)
    tr = I18N.tr
except ImportError:  # suelto, sin panel/i18n.py al lado
    def tr(key, default="", **params):
        return default.format(**params)

GPU_EXE = os.path.join(HERE, "gpu", "vanity_gpu")


def matcher(kind, text, pos, icase):
    t = text.lower() if icase else text

    def norm(s):
        return s.lower() if icase else s

    if kind == "peer":
        def ok(s):
            core = norm(s[len(v.PEER_PREFIX):])
            if pos == "start":
                return core.startswith(t)
            if pos == "end":
                return core.endswith(t)
            return t in core[1:-1]
    else:
        def ok(s):
            body = s[:-1]  # la última letra de una .onion v3 siempre es "d"
            if pos == "start":
                return body.startswith(t)
            if pos == "end":
                return body.endswith(t)
            return t in body[1:-1]
    return ok


def btc_xmr_matcher(kind, text, pos, icase):
    t = text.lower() if icase else text

    def norm(s):
        return s.lower() if icase else s

    if kind == "btc":  # bc1q + programa + 6 de checksum
        def ok(addr):
            body = norm(addr[4:])
            if pos == "start":
                return body.startswith(t)
            if pos == "end":
                return body.endswith(t)
            return t in body[1:-1]
    else:  # xmr: solo se mira el primer bloque (11 caracteres), tras el "4"
        def ok(block):
            body = norm(block[1:])
            return t in body[1:-1] if pos == "middle" else body.startswith(t)
    return ok


def verify(kind, secret, text, pos, icase):
    """Recalcula con vanity_core la dirección del secreto. Devuelve la dirección si cumple el patrón."""
    if kind == "peer":
        val = v.peer_id_from_seed(bytes.fromhex(secret))
        good = matcher(kind, text, pos, icase)(val)
    elif kind == "onion":
        raw = bytes.fromhex(secret)
        if len(raw) == 64:  # clave expandida (GPU): escalar múltiplo de 8 con el bit 254 a 1
            if raw[0] & 7 or raw[31] & 0xC0 != 0x40:
                return None
            val = v.onion_from_pub(v.expanded_pub(raw))
        else:
            val = v.onion_from_seed(raw)
        good = matcher(kind, text, pos, icase)(val)
    elif kind == "btc":
        k = int(secret, 16)
        if not 0 < k < v._SECP_N:
            return None
        val = v.btc_address(k)
        good = btc_xmr_matcher(kind, text, pos, icase)(val)
    else:
        sk = bytes.fromhex(secret)
        if int.from_bytes(sk, "little") >= v._L:
            return None
        val = v.xmr_address(sk)
        good = btc_xmr_matcher(kind, text, pos, icase)(val[:11])
    return val if good else None


def save_found(folder, job_id, kind, text, pos, secret, value, tries, seconds, engine):
    path = os.path.join(folder, "keys", job_id + ".secret")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(secret)
    res_file = os.path.join(folder, "results.json")
    try:
        results = json.load(open(res_file))
    except (OSError, ValueError):
        results = []
    results.insert(0, {"id": job_id, "kind": kind, "value": value, "text": text, "pos": pos,
                       "found": int(time.time()), "tries": tries, "seconds": int(seconds), "engine": engine})
    tmp = res_file + ".tmp"
    json.dump(results, open(tmp, "w"))
    os.replace(tmp, res_file)


def write_state(job_file, state):
    tmp = job_file + ".tmp"
    json.dump(state, open(tmp, "w"))
    os.replace(tmp, job_file)


# ------------------------------------------------------------------------------------------- GPU
def gpu_available():
    return os.access(GPU_EXE, os.X_OK) and os.path.exists("/dev/nvidia0")


def run_gpu(kind, text, pos, icase, folder, job_id, base, job_file):
    """Mina en la GPU. Devuelve True si encontró (y guardó) un resultado verificado."""
    t0 = time.time()
    done = 0  # intentos de ejecuciones anteriores (si hubo que relanzar)
    for _attempt in range(3):
        p = subprocess.Popen([GPU_EXE, kind, text, pos, "1" if icase else "0"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        signal.signal(signal.SIGTERM, lambda *_: (p.terminate(), sys.exit(0)))
        gpu, tries, last = "GPU", done, 0
        for line in p.stdout:
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "G":
                gpu = line[2:].strip()
            elif parts[0] == "P" and len(parts) == 3:
                tries = done + int(parts[1])
                el = time.time() - t0
                if time.time() - last >= 1:
                    write_state(job_file, dict(base, tries=tries, rate=int(tries / el) if el else 0, elapsed=int(el),
                                               status="running", engine="gpu", gpu=gpu))
                    last = time.time()
            elif parts[0] == "F" and len(parts) == 2:
                secret = parts[1]
                el = time.time() - t0
                value = verify(kind, secret, text, pos, icase)
                if value:
                    save_found(folder, job_id, kind, text, pos, secret, value, tries, el, "gpu")
                    write_state(job_file, dict(base, tries=tries, rate=int(tries / el) if el else 0, elapsed=int(el),
                                               status="found", value=value, engine="gpu", gpu=gpu))
                    p.wait()
                    return True
                # La GPU dio un resultado que no se confirma: no se usa; se relanza.
                print("Resultado de GPU no verificado; se descarta", file=sys.stderr)
                p.terminate()
                break
        p.wait()
        done = tries
    return False


# ------------------------------------------------------------------------------------ GPU remota
GPU_FAIL = {"error": None}  # por qué no se pudo usar la GPU (se enseña en el panel si se mina con la CPU)


def run_remote(kind, text, pos, icase, folder, job_id, base, job_file):
    """Mina en la GPU de otra máquina (gpu_server.py). Devuelve True si encontró (y guardó) un
    resultado verificado; False si no hay enlace o el servidor falla (entonces se sigue en la CPU)."""
    import gpu_remote as R
    conf = R.load()
    if not conf:
        return False
    host = f"{conf['host']}:{conf['port']}"

    def fail(msg):  # se guarda para que el panel diga por qué se sigue con la CPU
        GPU_FAIL["error"] = tr("identidad.srv.gpu.remota_fallo", "GPU remota {host}: {msg}", host=host, msg=msg)
        print(GPU_FAIL["error"], file=sys.stderr)
        return False
    cur = {"id": None}

    def bye(*_):
        if cur["id"]:
            R.forget(conf, cur["id"])
        sys.exit(0)

    signal.signal(signal.SIGTERM, bye)
    for _attempt in range(3):
        try:
            cur["id"] = R.start(conf, kind, text, pos, icase)["id"]
        except R.RemoteError as e:
            return fail(str(e))
        errors = 0
        while True:
            time.sleep(1)
            try:
                st = R.status(conf, cur["id"])
                errors = 0
            except R.RemoteError as e:
                errors += 1
                if errors >= 20:  # ~20 s sin respuesta: se deja la GPU remota
                    cur["id"] = None
                    return fail(tr("identidad.srv.gpu.no_responde", "dejó de responder ({error})", error=e))
                continue
            gpu = tr("identidad.srv.gpu.remota_host", "{gpu} (remota, {host})", gpu=st.get("gpu") or "GPU", host=host)
            if st.get("status") == "queued":
                gpu += tr("identidad.srv.gpu.en_cola", " · en cola, puesto {pos}", pos=st.get("position", "?"))
            if st.get("status") in ("queued", "running"):
                write_state(job_file, dict(base, tries=st.get("tries", 0), rate=st.get("rate", 0),
                                           elapsed=st.get("elapsed", 0), status="running", engine="gpu", gpu=gpu))
                continue
            if st.get("status") == "found":
                secret = st.get("secret", "")
                R.forget(conf, cur["id"])
                cur["id"] = None
                value = verify(kind, secret, text, pos, icase) if re.fullmatch(r"[0-9a-f]{64,128}", secret) else None
                if value:
                    tries, el = st.get("tries", 0), st.get("elapsed", 0)
                    save_found(folder, job_id, kind, text, pos, secret, value, tries, el, "gpu")
                    write_state(job_file, dict(base, tries=tries, rate=st.get("rate", 0), elapsed=el,
                                               status="found", value=value, engine="gpu", gpu=gpu))
                    return True
                print("Resultado de la GPU remota no verificado; se descarta", file=sys.stderr)
                break  # se pide otro trabajo
            R.forget(conf, cur["id"])
            cur["id"] = None
            return fail(str(st.get("error") or st.get("status")))
    return fail(tr("identidad.srv.gpu.sin_verificar", "tres resultados sin verificar"))


# ------------------------------------------------------------------------------------------- CPU
def work_iter(kind, text, pos, icase, counter, found, stop):
    """BTC y XMR: recorre claves consecutivas sumando el punto base (mucho más rápido)."""
    os.nice(10)
    ok = btc_xmr_matcher(kind, text, pos, icase)
    if kind == "btc":
        it = v.btc_iter(v.btc_priv_from_bytes(os.urandom(32)))
    else:
        it = v.xmr_iter(int.from_bytes(os.urandom(32), "little") % v._L)
    while not stop.is_set():
        for _ in range(2000):
            key, val = next(it)
            if ok(val):
                if kind == "btc":
                    found.put(("%064x" % key, val))
                else:
                    sk = key.to_bytes(32, "little")
                    found.put((sk.hex(), v.xmr_address(sk)))
                stop.set()
                break
        with counter.get_lock():
            counter.value += 2000


def work(kind, text, pos, icase, counter, found, stop):
    if kind in ("btc", "xmr"):
        return work_iter(kind, text, pos, icase, counter, found, stop)
    os.nice(10)
    ok = matcher(kind, text, pos, icase)
    derive = v.peer_id_from_seed if kind == "peer" else v.onion_from_seed
    urandom = os.urandom
    while not stop.is_set():
        for _ in range(2000):
            s = urandom(32)
            val = derive(s)
            if ok(val):
                found.put((s.hex(), val))
                stop.set()
                break
        with counter.get_lock():
            counter.value += 2000


def run_cpu(kind, text, pos, icase, nproc, folder, job_id, base, job_file):
    counter, found, stop = mp.Value("Q", 0), mp.Queue(), mp.Event()
    procs = [mp.Process(target=work, args=(kind, text, pos, icase, counter, found, stop), daemon=True) for _ in range(nproc)]
    for p in procs:
        p.start()

    def bye(*_):
        stop.set()
        for p in procs:
            p.terminate()
        sys.exit(0)

    signal.signal(signal.SIGTERM, bye)
    t0 = time.time()
    while True:
        time.sleep(1)
        el = time.time() - t0
        n = counter.value
        state = dict(base, tries=n, rate=int(n / el) if el else 0, elapsed=int(el), status="running", engine="cpu")
        if not found.empty():
            secret, value = found.get()
            save_found(folder, job_id, kind, text, pos, secret, value, n, el, "cpu")
            state.update(status="found", value=value)
        write_state(job_file, state)
        if state["status"] == "found":
            bye()


def main():
    kind, text, pos, icase, nproc, folder, job_id = sys.argv[1:8]
    icase, nproc = icase == "1", int(nproc)
    job_file = os.path.join(folder, "job.json")
    os.makedirs(os.path.join(folder, "keys"), mode=0o700, exist_ok=True)
    base = {"id": job_id, "kind": kind, "text": text, "pos": pos, "icase": icase, "started": int(time.time()), "pid": os.getpid()}
    engine = os.environ.get("VANITY_ENGINE", "auto")
    if engine in ("auto", "local") and gpu_available():
        if run_gpu(kind, text, pos, icase, folder, job_id, base, job_file):
            return
        GPU_FAIL["error"] = tr("identidad.srv.gpu.local", "La GPU local no está disponible o falló")
        print(GPU_FAIL["error"], file=sys.stderr)
    if engine in ("auto", "remote"):
        if run_remote(kind, text, pos, icase, folder, job_id, base, job_file):
            return
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    print("Se sigue con la CPU", file=sys.stderr)
    if GPU_FAIL["error"]:
        base = dict(base, gpu_error=GPU_FAIL["error"][:300])
    run_cpu(kind, text, pos, icase, nproc, folder, job_id, base, job_file)


if __name__ == "__main__":
    main()
