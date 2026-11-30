#!/usr/bin/env python3
"""Genera consts.h para vanity_gpu.cu: constantes de SHA-256/512 (raíces de primos), Keccak (de
vanity_core) y puntos base / parámetros de curvas (de vanity_core). Así no se teclea ninguna a mano."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import vanity_core as v  # noqa: E402


def primes(n):
    out, k = [], 2
    while len(out) < n:
        if all(k % p for p in out if p * p <= k):
            out.append(k)
        k += 1
    return out


def iroot(x, k):
    lo, hi = 0, 1 << (x.bit_length() // k + 2)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if mid ** k <= x:
            lo = mid
        else:
            hi = mid - 1
    return lo


P = primes(80)
K256 = [iroot(p << 96, 3) & 0xFFFFFFFF for p in P[:64]]
IV256 = [iroot(p << 64, 2) & 0xFFFFFFFF for p in P[:8]]
K512 = [iroot(p << 192, 3) & (2 ** 64 - 1) for p in P[:80]]
IV512 = [iroot(p << 128, 2) & (2 ** 64 - 1) for p in P[:8]]
assert K256[0] == 0x428A2F98 and IV256[0] == 0x6A09E667 and K512[79] == 0x6C44198C4A475817


def fe(x):
    return "{" + ", ".join("0x%016xULL" % ((x >> (64 * i)) & (2 ** 64 - 1)) for i in range(4)) + "}"


gx, gy = v._G[0], v._G[1]
lines = ["// Generado por gen_consts.py — no editar a mano.", "#pragma once"]
lines.append("static const uint32_t H_K256[64] = {" + ", ".join("0x%08xu" % k for k in K256) + "};")
lines.append("static const uint32_t H_IV256[8] = {" + ", ".join("0x%08xu" % k for k in IV256) + "};")
lines.append("static const uint64_t H_K512[80] = {" + ", ".join("0x%016xULL" % k for k in K512) + "};")
lines.append("static const uint64_t H_IV512[8] = {" + ", ".join("0x%016xULL" % k for k in IV512) + "};")
lines.append("static const uint64_t H_RC[24] = {" + ", ".join("0x%016xULL" % k for k in v._RC) + "};")
lines.append("static const uint64_t ED_D[4] = " + fe(v._D) + ";")
lines.append("static const uint64_t ED_BX[4] = " + fe(gx) + ";")
lines.append("static const uint64_t ED_BY[4] = " + fe(gy) + ";")
lines.append("static const uint64_t SECP_GX[4] = " + fe(v._SGX) + ";")
lines.append("static const uint64_t SECP_GY[4] = " + fe(v._SGY) + ";")
lines.append('static const char H_B58[] = "%s";' % v.B58)
lines.append('static const char H_B32[] = "%s";' % v.B32)
lines.append('static const char H_BECH[] = "%s";' % v._BECH)
open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "consts.h"), "w").write("\n".join(lines) + "\n")
print("consts.h generado")
