#!/usr/bin/env python3
"""Comprueba el minero GPU contra vanity_core (Python, ya verificado con herramientas oficiales).

Ejecuta vanity_gpu en modo --test para cada tipo y modo, y para cada muestra recalcula la dirección
desde el secreto con vanity_core: el cuerpo calculado por la GPU tiene que coincidir carácter a carácter."""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import vanity_core as v  # noqa: E402


def body_py(kind, s):
    if kind == "btc":
        return v.btc_address(int(s, 16))[4:]
    if kind == "xmr":
        return v.xmr_address(bytes.fromhex(s))[1:11]
    if kind == "onion":
        exp = bytes.fromhex(s)
        assert len(exp) == 64 and exp[0] & 7 == 0 and exp[31] & 0xC0 == 0x40, "clave expandida mal formada"
        return v.onion_from_pub(v.expanded_pub(exp))[:55]
    return v.peer_id_from_seed(bytes.fromhex(s))[8:]


def run(kind, pos):
    out = subprocess.run([os.path.join(HERE, "vanity_gpu"), kind, "zz", pos, "0", "--test"],
                         capture_output=True, text=True, timeout=300)
    lines = [l.split() for l in out.stdout.splitlines() if l.startswith("T ")]
    bad = 0
    for _, sec, body in lines:
        ref = body_py(kind, sec)
        if not ref.startswith(body) or (pos != "start" and kind in ("btc", "onion") and len(body) != len(ref)):
            bad += 1
            print("   DIFERENTE", kind, pos, sec[:16] + "…", body, "!=", ref)
    print(f"{kind:5} {pos:6} {len(lines):3} muestras  {'OK' if lines and not bad else 'FALLA'}")
    return bool(lines) and not bad


ok = all([run("btc", "start"), run("btc", "middle"), run("xmr", "start"), run("xmr", "middle"),
          run("onion", "start"), run("onion", "end"), run("peer", "start")])
print("TODO OK" if ok else "HAY FALLOS")
sys.exit(0 if ok else 1)
