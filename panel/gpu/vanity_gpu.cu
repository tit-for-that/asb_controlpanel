// vanity_gpu.cu — minero de direcciones personalizadas en GPU (CUDA) para el panel ASB.
//
//   vanity_gpu <btc|xmr|onion|peer> <texto> <start|middle|end> <icase 0|1> [--test]
//   vanity_gpu selftest
//
// Salida (una línea por evento, en stdout):
//   G <nombre GPU>                 al arrancar
//   P <intentos> <milisegundos>    progreso, ~1 vez por segundo
//   F <secreto hex>                encontrado (y termina)
//   T <secreto hex> <cuerpo>       solo con --test: muestras para comprobar con Python
//
// Secretos: btc = clave privada (64 hex, big-endian) · xmr = clave de gasto (64 hex, little-endian)
//           onion = clave expandida ed25519 (128 hex: escalar LE + prefijo) · peer = seed del ASB (64 hex)
// El worker de Python vuelve a calcular la dirección desde el secreto con vanity_core antes de aceptarla.
//
// Técnica: btc/xmr/onion recorren claves consecutivas sumando un punto fijo, con inversión por lotes
// (truco de Montgomery). peer necesita derivar cada candidato desde una seed (SHA-256 ×2, SHA-512 y
// multiplicación escalar con tabla fija), porque el ASB deriva su identidad de la seed.

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cstdint>
#include <ctime>
#include <sys/random.h>
#include <cuda_runtime.h>
#include "consts.h"

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
typedef unsigned __int128 u128;
#define HD __host__ __device__ __forceinline__
#define DV __device__ __forceinline__

#define NB 256          // claves por lote (inversión por lotes)
#define PB 8            // candidatos peer por lote
#define STRIDE_BITS 40  // cada hilo dispone de 2^40 claves seguidas

#define CK(x) do { cudaError_t e_ = (x); if (e_ != cudaSuccess) { fprintf(stderr, "CUDA: %s (%s:%d)\n", cudaGetErrorString(e_), __FILE__, __LINE__); exit(2); } } while (0)

struct fe { u64 v[4]; };            // entero de 256 bits, limbs little-endian
struct niels { fe ypx, ymx, xy2d; }; // punto ed25519 precalculado (y+x, y-x, 2dxy)

static const u64 CS = 0x1000003D1ULL; // secp256k1: p = 2^256 - CS
static const u64 CE = 38;             // ed25519: se trabaja módulo 2^256 - 38 = 2p

// ================================================================ aritmética de campo
HD void f_one(fe &r) { r.v[0] = 1; r.v[1] = r.v[2] = r.v[3] = 0; }
HD void f_zero(fe &r) { r.v[0] = r.v[1] = r.v[2] = r.v[3] = 0; }

template <u64 C> HD void f_add(fe &r, const fe &a, const fe &b) {
  u128 t = (u128)a.v[0] + b.v[0]; u64 r0 = (u64)t;
  t = (t >> 64) + a.v[1] + b.v[1]; u64 r1 = (u64)t;
  t = (t >> 64) + a.v[2] + b.v[2]; u64 r2 = (u64)t;
  t = (t >> 64) + a.v[3] + b.v[3]; u64 r3 = (u64)t;
  u64 c = (u64)(t >> 64);
  t = (u128)r0 + c * C; r0 = (u64)t;
  t = (t >> 64) + r1; r1 = (u64)t;
  t = (t >> 64) + r2; r2 = (u64)t;
  t = (t >> 64) + r3; r3 = (u64)t;
  c = (u64)(t >> 64);
  r0 += c * C;  // si hubo segundo acarreo, el valor es < C: no desborda
  r.v[0] = r0; r.v[1] = r1; r.v[2] = r2; r.v[3] = r3;
}

template <u64 C> HD void f_sub(fe &r, const fe &a, const fe &b) {
  u128 t = (u128)a.v[0] - b.v[0]; u64 r0 = (u64)t; u64 bo = (u64)(t >> 64) & 1;
  t = (u128)a.v[1] - b.v[1] - bo; u64 r1 = (u64)t; bo = (u64)(t >> 64) & 1;
  t = (u128)a.v[2] - b.v[2] - bo; u64 r2 = (u64)t; bo = (u64)(t >> 64) & 1;
  t = (u128)a.v[3] - b.v[3] - bo; u64 r3 = (u64)t; bo = (u64)(t >> 64) & 1;
  t = (u128)r0 - bo * C; r0 = (u64)t; bo = (u64)(t >> 64) & 1;
  t = (u128)r1 - bo; r1 = (u64)t; bo = (u64)(t >> 64) & 1;
  t = (u128)r2 - bo; r2 = (u64)t; bo = (u64)(t >> 64) & 1;
  t = (u128)r3 - bo; r3 = (u64)t; bo = (u64)(t >> 64) & 1;
  r0 -= bo * C;  // segundo préstamo: el valor es >= 2^256 - C, no vuelve a pedir
  r.v[0] = r0; r.v[1] = r1; r.v[2] = r2; r.v[3] = r3;
}

template <u64 C> HD void f_mul(fe &r, const fe &a, const fe &b) {
  u64 t[8];
  u128 acc;
  acc = (u128)a.v[0] * b.v[0]; t[0] = (u64)acc; acc >>= 64;
  acc += (u128)a.v[0] * b.v[1]; t[1] = (u64)acc; acc >>= 64;
  acc += (u128)a.v[0] * b.v[2]; t[2] = (u64)acc; acc >>= 64;
  acc += (u128)a.v[0] * b.v[3]; t[3] = (u64)acc; t[4] = (u64)(acc >> 64);
#pragma unroll
  for (int i = 1; i < 4; i++) {
    acc = (u128)a.v[i] * b.v[0] + t[i]; t[i] = (u64)acc; acc >>= 64;
    acc += (u128)a.v[i] * b.v[1] + t[i + 1]; t[i + 1] = (u64)acc; acc >>= 64;
    acc += (u128)a.v[i] * b.v[2] + t[i + 2]; t[i + 2] = (u64)acc; acc >>= 64;
    acc += (u128)a.v[i] * b.v[3] + t[i + 3]; t[i + 3] = (u64)acc; t[i + 4] = (u64)(acc >> 64);
  }
  acc = (u128)t[4] * C + t[0]; u64 r0 = (u64)acc; acc >>= 64;
  acc += (u128)t[5] * C + t[1]; u64 r1 = (u64)acc; acc >>= 64;
  acc += (u128)t[6] * C + t[2]; u64 r2 = (u64)acc; acc >>= 64;
  acc += (u128)t[7] * C + t[3]; u64 r3 = (u64)acc; u64 hi = (u64)(acc >> 64);
  u128 m = (u128)hi * C;
  acc = (u128)r0 + (u64)m; r0 = (u64)acc; acc >>= 64;
  acc += (u128)r1 + (u64)(m >> 64); r1 = (u64)acc; acc >>= 64;
  acc += r2; r2 = (u64)acc; acc >>= 64;
  acc += r3; r3 = (u64)acc; u64 c = (u64)(acc >> 64);
  acc = (u128)r0 + c * C; r0 = (u64)acc; r1 += (u64)(acc >> 64);
  r.v[0] = r0; r.v[1] = r1; r.v[2] = r2; r.v[3] = r3;
}

// Reducción canónica
HD void secp_canon(fe &r) {
  u128 t = (u128)r.v[0] + CS; u64 a0 = (u64)t;
  t = (t >> 64) + r.v[1]; u64 a1 = (u64)t;
  t = (t >> 64) + r.v[2]; u64 a2 = (u64)t;
  t = (t >> 64) + r.v[3]; u64 a3 = (u64)t;
  if (t >> 64) { r.v[0] = a0; r.v[1] = a1; r.v[2] = a2; r.v[3] = a3; }
}
HD void ed_canon(fe &r) {
  u64 top = r.v[3] >> 63; r.v[3] &= 0x7FFFFFFFFFFFFFFFULL;
  u128 t = (u128)r.v[0] + top * 19; r.v[0] = (u64)t;
  t = (t >> 64) + r.v[1]; r.v[1] = (u64)t;
  t = (t >> 64) + r.v[2]; r.v[2] = (u64)t;
  t = (t >> 64) + r.v[3]; r.v[3] = (u64)t;
  t = (u128)r.v[0] + 19; u64 a0 = (u64)t;
  t = (t >> 64) + r.v[1]; u64 a1 = (u64)t;
  t = (t >> 64) + r.v[2]; u64 a2 = (u64)t;
  t = (t >> 64) + r.v[3]; u64 a3 = (u64)t;
  if (a3 >> 63) { r.v[0] = a0; r.v[1] = a1; r.v[2] = a2; r.v[3] = a3 & 0x7FFFFFFFFFFFFFFFULL; }
}

HD void secp_inv(fe &r, const fe &a) {  // a^(p-2)
  const u64 e[4] = {0xFFFFFFFEFFFFFC2DULL, ~0ULL, ~0ULL, ~0ULL};
  fe x; f_one(x);
  for (int i = 3; i >= 0; i--)
    for (int b = 63; b >= 0; b--) {
      f_mul<CS>(x, x, x);
      if ((e[i] >> b) & 1) f_mul<CS>(x, x, a);
    }
  r = x;
}

HD void ed_sqn(fe &r, const fe &a, int n) { r = a; for (int i = 0; i < n; i++) f_mul<CE>(r, r, r); }
HD void ed_inv(fe &out, const fe &z) {  // z^(p-2), cadena de ref10
  fe t0, t1, t2, t3;
  f_mul<CE>(t0, z, z);
  ed_sqn(t1, t0, 2);
  f_mul<CE>(t1, z, t1);
  f_mul<CE>(t0, t0, t1);
  f_mul<CE>(t2, t0, t0);
  f_mul<CE>(t1, t1, t2);
  ed_sqn(t2, t1, 5); f_mul<CE>(t1, t2, t1);
  ed_sqn(t2, t1, 10); f_mul<CE>(t2, t2, t1);
  ed_sqn(t3, t2, 20); f_mul<CE>(t2, t3, t2);
  ed_sqn(t2, t2, 10); f_mul<CE>(t1, t2, t1);
  ed_sqn(t2, t1, 50); f_mul<CE>(t2, t2, t1);
  ed_sqn(t3, t2, 100); f_mul<CE>(t2, t3, t2);
  ed_sqn(t2, t2, 50); f_mul<CE>(t1, t2, t1);
  ed_sqn(t1, t1, 5); f_mul<CE>(out, t1, t0);
}

// ================================================================ constantes en la GPU
__constant__ u32 cK256[64];
__constant__ u32 cIV256[8];
__constant__ u64 cK512[80];
__constant__ u64 cIV512[8];
__constant__ u64 cRC[24];
__constant__ fe c_stx[NB], c_sty[NB];                // secp: (j+1)·G
__constant__ fe c_etx[NB], c_ety[NB], c_etd[NB];     // ed: (j+1)·S y d·x·y
__constant__ fe c_ed2d;
__constant__ char c_pat[16];
__constant__ int c_plen, c_pos, c_icase, c_full;
__constant__ u8 c_seed[32];
__constant__ char c_b58[59], c_b32[33], c_bech[33];

// ================================================================ hashes (un solo bloque)
DV u32 ror32(u32 x, int n) { return (x >> n) | (x << (32 - n)); }
DV u32 rol32(u32 x, int n) { return (x << n) | (x >> (32 - n)); }
DV u64 ror64(u64 x, int n) { return (x >> n) | (x << (64 - n)); }
DV u64 rol64(u64 x, int n) { return (x << n) | (x >> (64 - n)); }

DV void sha256_1(const u8 *m, int len, u8 out[32]) {  // len <= 55
  u32 w[64];
#pragma unroll
  for (int i = 0; i < 16; i++) {
    u32 x = 0;
#pragma unroll
    for (int k = 0; k < 4; k++) {
      int p = 4 * i + k;
      u32 b = p < len ? m[p] : (p == len ? 0x80 : 0);
      if (p == 62) b = (u32)((len * 8) >> 8);
      if (p == 63) b = (u32)((len * 8) & 0xFF);
      x = (x << 8) | b;
    }
    w[i] = x;
  }
#pragma unroll
  for (int i = 16; i < 64; i++) {
    u32 s0 = ror32(w[i - 15], 7) ^ ror32(w[i - 15], 18) ^ (w[i - 15] >> 3);
    u32 s1 = ror32(w[i - 2], 17) ^ ror32(w[i - 2], 19) ^ (w[i - 2] >> 10);
    w[i] = w[i - 16] + s0 + w[i - 7] + s1;
  }
  u32 a = cIV256[0], b = cIV256[1], c = cIV256[2], d = cIV256[3], e = cIV256[4], f = cIV256[5], g = cIV256[6], h = cIV256[7];
#pragma unroll
  for (int i = 0; i < 64; i++) {
    u32 t1 = h + (ror32(e, 6) ^ ror32(e, 11) ^ ror32(e, 25)) + ((e & f) ^ (~e & g)) + cK256[i] + w[i];
    u32 t2 = (ror32(a, 2) ^ ror32(a, 13) ^ ror32(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
    h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
  }
  u32 st[8] = {a + cIV256[0], b + cIV256[1], c + cIV256[2], d + cIV256[3], e + cIV256[4], f + cIV256[5], g + cIV256[6], h + cIV256[7]};
#pragma unroll
  for (int i = 0; i < 8; i++) { out[4 * i] = st[i] >> 24; out[4 * i + 1] = st[i] >> 16; out[4 * i + 2] = st[i] >> 8; out[4 * i + 3] = st[i]; }
}

DV void sha512_1(const u8 *m, int len, u8 out[64]) {  // len <= 111
  u64 w[80];
#pragma unroll
  for (int i = 0; i < 16; i++) {
    u64 x = 0;
#pragma unroll
    for (int k = 0; k < 8; k++) {
      int p = 8 * i + k;
      u64 b = p < len ? m[p] : (p == len ? 0x80 : 0);
      if (p == 126) b = (u64)((len * 8) >> 8);
      if (p == 127) b = (u64)((len * 8) & 0xFF);
      x = (x << 8) | b;
    }
    w[i] = x;
  }
#pragma unroll
  for (int i = 16; i < 80; i++) {
    u64 s0 = ror64(w[i - 15], 1) ^ ror64(w[i - 15], 8) ^ (w[i - 15] >> 7);
    u64 s1 = ror64(w[i - 2], 19) ^ ror64(w[i - 2], 61) ^ (w[i - 2] >> 6);
    w[i] = w[i - 16] + s0 + w[i - 7] + s1;
  }
  u64 a = cIV512[0], b = cIV512[1], c = cIV512[2], d = cIV512[3], e = cIV512[4], f = cIV512[5], g = cIV512[6], h = cIV512[7];
#pragma unroll
  for (int i = 0; i < 80; i++) {
    u64 t1 = h + (ror64(e, 14) ^ ror64(e, 18) ^ ror64(e, 41)) + ((e & f) ^ (~e & g)) + cK512[i] + w[i];
    u64 t2 = (ror64(a, 28) ^ ror64(a, 34) ^ ror64(a, 39)) + ((a & b) ^ (a & c) ^ (b & c));
    h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
  }
  u64 st[8] = {a + cIV512[0], b + cIV512[1], c + cIV512[2], d + cIV512[3], e + cIV512[4], f + cIV512[5], g + cIV512[6], h + cIV512[7]};
#pragma unroll
  for (int i = 0; i < 8; i++)
#pragma unroll
    for (int k = 0; k < 8; k++) out[8 * i + k] = (u8)(st[i] >> (56 - 8 * k));
}


DV u32 rmd_f(int j, u32 x, u32 y, u32 z) {
  if (j < 16) return x ^ y ^ z;
  if (j < 32) return (x & y) | (~x & z);
  if (j < 48) return (x | ~y) ^ z;
  if (j < 64) return (x & z) | (y & ~z);
  return x ^ (y | ~z);
}

DV void ripemd160_1(const u8 *m, int len, u8 out[20]) {  // len <= 55
  u32 X[16];
#pragma unroll
  for (int i = 0; i < 16; i++) {
    u32 x = 0;
#pragma unroll
    for (int k = 3; k >= 0; k--) {
      int p = 4 * i + k;
      u32 b = p < len ? m[p] : (p == len ? 0x80 : 0);
      if (p == 56) b = (u32)((len * 8) & 0xFF);
      if (p == 57) b = (u32)((len * 8) >> 8);
      x = (x << 8) | b;
    }
    X[i] = x;
  }
  const u8 R1[80] = {0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15, 7,4,13,1,10,6,15,3,12,0,9,5,2,14,11,8,
  3,10,14,4,9,15,8,1,2,7,0,6,13,11,5,12, 1,9,11,10,0,8,12,4,13,3,7,15,14,5,6,2, 4,0,5,9,7,12,2,10,14,1,3,8,11,6,15,13};
  const u8 R2[80] = {5,14,7,0,9,2,11,4,13,6,15,8,1,10,3,12, 6,11,3,7,0,13,5,10,14,15,8,12,4,9,1,2,
  15,5,1,3,7,14,6,9,11,8,12,2,10,0,4,13, 8,6,4,1,3,11,15,0,5,12,2,13,9,7,10,14, 12,15,10,4,1,5,8,7,6,2,13,14,0,3,9,11};
  const u8 S1[80] = {11,14,15,12,5,8,7,9,11,13,14,15,6,7,9,8, 7,6,8,13,11,9,7,15,7,12,15,9,11,7,13,12,
  11,13,6,7,14,9,13,15,14,8,13,6,5,12,7,5, 11,12,14,15,14,15,9,8,9,14,5,6,8,6,5,12, 9,15,5,11,6,8,13,12,5,12,13,14,11,8,5,6};
  const u8 S2[80] = {8,9,9,11,13,15,15,5,7,7,8,11,14,14,12,6, 9,13,15,7,12,8,9,11,7,7,12,7,6,15,13,11,
  9,7,15,11,8,6,6,14,12,13,5,14,13,13,7,5, 15,5,8,11,14,14,6,14,6,9,12,9,12,5,15,8, 8,5,12,9,12,5,14,6,8,13,6,5,15,13,11,11};
  const u32 K1[5] = {0x00000000u, 0x5A827999u, 0x6ED9EBA1u, 0x8F1BBCDCu, 0xA953FD4Eu};
  const u32 K2[5] = {0x50A28BE6u, 0x5C4DD124u, 0x6D703EF3u, 0x7A6D76E9u, 0x00000000u};
  u32 h0 = 0x67452301u, h1 = 0xEFCDAB89u, h2 = 0x98BADCFEu, h3 = 0x10325476u, h4 = 0xC3D2E1F0u;
  u32 a1 = h0, b1 = h1, c1 = h2, d1 = h3, e1 = h4, a2 = h0, b2 = h1, c2 = h2, d2 = h3, e2 = h4;
#pragma unroll
  for (int j = 0; j < 80; j++) {
    u32 t = rol32(a1 + rmd_f(j, b1, c1, d1) + X[R1[j]] + K1[j / 16], S1[j]) + e1;
    a1 = e1; e1 = d1; d1 = rol32(c1, 10); c1 = b1; b1 = t;
    t = rol32(a2 + rmd_f(79 - j, b2, c2, d2) + X[R2[j]] + K2[j / 16], S2[j]) + e2;
    a2 = e2; e2 = d2; d2 = rol32(c2, 10); c2 = b2; b2 = t;
  }
  u32 t = h1 + c1 + d2;
  h1 = h2 + d1 + e2; h2 = h3 + e1 + a2; h3 = h4 + a1 + b2; h4 = h0 + b1 + c2; h0 = t;
  u32 hs[5] = {h0, h1, h2, h3, h4};
#pragma unroll
  for (int i = 0; i < 5; i++) { out[4 * i] = hs[i]; out[4 * i + 1] = hs[i] >> 8; out[4 * i + 2] = hs[i] >> 16; out[4 * i + 3] = hs[i] >> 24; }
}


DV void keccakf(u64 st[25]) {
  const int rotc[24] = {1, 3, 6, 10, 15, 21, 28, 36, 45, 55, 2, 14, 27, 41, 56, 8, 25, 43, 62, 18, 39, 61, 20, 44};
  const int piln[24] = {10, 7, 11, 17, 18, 3, 5, 16, 8, 21, 24, 4, 15, 23, 19, 13, 12, 2, 20, 14, 22, 9, 6, 1};
  for (int r = 0; r < 24; r++) {
    u64 bc[5];
#pragma unroll
    for (int i = 0; i < 5; i++) bc[i] = st[i] ^ st[i + 5] ^ st[i + 10] ^ st[i + 15] ^ st[i + 20];
#pragma unroll
    for (int i = 0; i < 5; i++) {
      u64 t = bc[(i + 4) % 5] ^ rol64(bc[(i + 1) % 5], 1);
#pragma unroll
      for (int j = 0; j < 25; j += 5) st[j + i] ^= t;
    }
    u64 t = st[1];
#pragma unroll
    for (int i = 0; i < 24; i++) { int j = piln[i]; u64 b0 = st[j]; st[j] = rol64(t, rotc[i]); t = b0; }
#pragma unroll
    for (int j = 0; j < 25; j += 5) {
#pragma unroll
      for (int i = 0; i < 5; i++) bc[i] = st[j + i];
#pragma unroll
      for (int i = 0; i < 5; i++) st[j + i] ^= (~bc[(i + 1) % 5]) & bc[(i + 2) % 5];
    }
    st[0] ^= cRC[r];
  }
}

DV void sha3_256_1(const u8 *m, int len, u8 out[32]) {  // len <= 135
  u64 st[25];
#pragma unroll
  for (int i = 0; i < 25; i++) st[i] = 0;
#pragma unroll
  for (int i = 0; i < len; i++) st[i / 8] ^= (u64)m[i] << (8 * (i % 8));
  st[len / 8] ^= (u64)0x06 << (8 * (len % 8));
  st[135 / 8] ^= (u64)0x80 << (8 * (135 % 8));
  keccakf(st);
#pragma unroll
  for (int i = 0; i < 32; i++) out[i] = (u8)(st[i / 8] >> (8 * (i % 8)));
}

// ================================================================ comparación con el patrón
DV bool match_body(const char *body, int blen) {
  int plen = c_plen;
  if (c_pos == 0) {
    for (int i = 0; i < plen; i++) {
      char ch = body[i];
      if (c_icase && ch >= 'A' && ch <= 'Z') ch += 32;
      if (ch != c_pat[i]) return false;
    }
    return true;
  }
  if (c_pos == 2) {
    int off = blen - plen;
    for (int i = 0; i < plen; i++) {
      char ch = body[off + i];
      if (c_icase && ch >= 'A' && ch <= 'Z') ch += 32;
      if (ch != c_pat[i]) return false;
    }
    return true;
  }
  for (int s = 1; s + plen <= blen - 1; s++) {  // como Python: texto in cuerpo[1:-1]
    int i = 0;
    for (; i < plen; i++) {
      char ch = body[s + i];
      if (c_icase && ch >= 'A' && ch <= 'Z') ch += 32;
      if (ch != c_pat[i]) break;
    }
    if (i == plen) return true;
  }
  return false;
}

struct Found { u32 flag; u32 tid; u64 rel; };
struct Dbg { u32 tid; u32 len; u64 rel; char body[64]; };
#define NDBG 256

DV void report(bool hit, const char *body, int blen, u32 tid, u64 rel, Found *fd, Dbg *dbg, u32 *ndbg, bool rec) {
  if (hit && atomicCAS(&fd->flag, 0u, 1u) == 0u) { fd->tid = tid; fd->rel = rel; }
  if (rec) {
    u32 k = atomicAdd(ndbg, 1u);
    if (k < NDBG) {
      dbg[k].tid = tid; dbg[k].rel = rel; dbg[k].len = blen;
      for (int i = 0; i < blen && i < 63; i++) dbg[k].body[i] = body[i];
      dbg[k].body[blen < 63 ? blen : 63] = 0;
    }
  }
}

DV void base32_chars(const u8 *bytes, int nchars, char *out) {
  u32 acc = 0; int bits = 0, bi = 0;
  for (int i = 0; i < nchars; i++) {
    while (bits < 5) { acc = (acc << 8) | bytes[bi++]; bits += 8; }
    bits -= 5;
    out[i] = c_b32[(acc >> bits) & 31];
  }
}

// ================================================================ Bitcoin (secp256k1)
DV void btc_check(const fe &x, const fe &y, u32 tid, u64 rel, Found *fd, Dbg *dbg, u32 *ndbg, bool rec) {
  u8 pub[33];
  pub[0] = 2 | (u8)(y.v[0] & 1);
#pragma unroll
  for (int i = 0; i < 32; i++) pub[1 + i] = (u8)(x.v[3 - i / 8] >> (56 - 8 * (i % 8)));
  u8 h[32], h160[20];
  sha256_1(pub, 33, h);
  ripemd160_1(h, 32, h160);
  char body[38];
  u8 data[32];
  u32 acc = 0; int bits = 0, bi = 0;
#pragma unroll
  for (int i = 0; i < 32; i++) {
    while (bits < 5) { acc = (acc << 8) | h160[bi++]; bits += 8; }
    bits -= 5;
    data[i] = (acc >> bits) & 31;
    body[i] = c_bech[data[i]];
  }
  int blen = 32;
  if (c_full) {
    const u32 G[5] = {0x3b6a57b2u, 0x26508e6du, 0x1ea119fau, 0x3d4233ddu, 0x2a1462b3u};
    const u8 pre[6] = {3, 3, 0, 2, 3, 0};  // hrp "bc" expandido + versión 0
    u32 chk = 1;
    for (int i = 0; i < 6 + 32 + 6; i++) {
      u32 v = i < 6 ? pre[i] : (i < 38 ? data[i - 6] : 0);
      u32 b = chk >> 25;
      chk = ((chk & 0x1ffffff) << 5) ^ v;
#pragma unroll
      for (int k = 0; k < 5; k++) if ((b >> k) & 1) chk ^= G[k];
    }
    chk ^= 1;
    for (int i = 0; i < 6; i++) body[32 + i] = c_bech[(chk >> (5 * (5 - i))) & 31];
    blen = 38;
  }
  report(match_body(body, blen), body, blen, tid, rel, fd, dbg, ndbg, rec);
}

struct jac { fe X, Y, Z; int inf; };

DV void secp_jadd_aff(jac &R, const fe &x2, const fe &y2) {
  if (R.inf) { R.X = x2; R.Y = y2; f_one(R.Z); R.inf = 0; return; }
  fe Z1Z1, U2, S2, H, HH, I, J, r, V, t;
  f_mul<CS>(Z1Z1, R.Z, R.Z);
  f_mul<CS>(U2, x2, Z1Z1);
  f_mul<CS>(S2, y2, R.Z); f_mul<CS>(S2, S2, Z1Z1);
  f_sub<CS>(H, U2, R.X);
  f_mul<CS>(HH, H, H);
  f_add<CS>(I, HH, HH); f_add<CS>(I, I, I);
  f_mul<CS>(J, H, I);
  f_sub<CS>(r, S2, R.Y); f_add<CS>(r, r, r);
  f_mul<CS>(V, R.X, I);
  fe X3, Y3, Z3;
  f_mul<CS>(X3, r, r); f_sub<CS>(X3, X3, J); f_sub<CS>(X3, X3, V); f_sub<CS>(X3, X3, V);
  f_sub<CS>(t, V, X3); f_mul<CS>(Y3, r, t); f_mul<CS>(t, R.Y, J); f_add<CS>(t, t, t); f_sub<CS>(Y3, Y3, t);
  f_add<CS>(Z3, R.Z, H); f_mul<CS>(Z3, Z3, Z3); f_sub<CS>(Z3, Z3, Z1Z1); f_sub<CS>(Z3, Z3, HH);
  R.X = X3; R.Y = Y3; R.Z = Z3;
}

__global__ void k_secp_start(const fe *scal, const fe *tab, fe *QX, fe *QY, int n) {
  int t = blockIdx.x * blockDim.x + threadIdx.x;
  if (t >= n) return;
  fe s = scal[t];
  jac R; R.inf = 1;
  for (int i = 0; i < 64; i++) {
    int d = (s.v[i / 16] >> (4 * (i % 16))) & 15;
    if (d) secp_jadd_aff(R, tab[2 * (i * 15 + d - 1)], tab[2 * (i * 15 + d - 1) + 1]);
  }
  fe zi, z2, z3;
  secp_inv(zi, R.Z);
  f_mul<CS>(z2, zi, zi); f_mul<CS>(z3, z2, zi);
  f_mul<CS>(QX[t], R.X, z2); f_mul<CS>(QY[t], R.Y, z3);
}

__global__ void __launch_bounds__(256) k_btc(fe *QX, fe *QY, int n, int iters, u64 relbase, Found *fd, Dbg *dbg, u32 *ndbg, int dbgOn) {
  int t = blockIdx.x * blockDim.x + threadIdx.x;
  if (t >= n) return;
  fe qx = QX[t], qy = QY[t];
  fe pre[NB];
  for (int it = 0; it < iters; it++) {
    fe acc; f_one(acc);
    for (int j = 0; j < NB; j++) {
      fe dx; f_sub<CS>(dx, c_stx[j], qx);
      pre[j] = acc; f_mul<CS>(acc, acc, dx);
    }
    fe inv; secp_inv(inv, acc);
    fe nx, ny;
    for (int j = NB - 1; j >= 0; j--) {
      fe dx, ij, lam, x3, y3, t1;
      f_sub<CS>(dx, c_stx[j], qx);
      f_mul<CS>(ij, inv, pre[j]); f_mul<CS>(inv, inv, dx);
      f_sub<CS>(t1, c_sty[j], qy); f_mul<CS>(lam, t1, ij);
      f_mul<CS>(x3, lam, lam); f_sub<CS>(x3, x3, qx); f_sub<CS>(x3, x3, c_stx[j]);
      f_sub<CS>(t1, qx, x3); f_mul<CS>(y3, lam, t1); f_sub<CS>(y3, y3, qy);
      if (j == NB - 1) { nx = x3; ny = y3; }
      secp_canon(x3); secp_canon(y3);
      u64 rel = relbase + (u64)it * NB + j + 1;
      bool rec = dbgOn && t < 16 && (j == 0 || j == NB - 1);
      btc_check(x3, y3, t, rel, fd, dbg, ndbg, rec);
    }
    qx = nx; qy = ny;
  }
  QX[t] = qx; QY[t] = qy;
}

// ================================================================ ed25519 (Monero, .onion, Peer ID)
struct ext { fe X, Y, Z, T; };

DV void ed_madd(ext &R, const niels &q) {
  fe A, B, C, D, E, F, G, H, t;
  f_sub<CE>(t, R.Y, R.X); f_mul<CE>(A, t, q.ymx);
  f_add<CE>(t, R.Y, R.X); f_mul<CE>(B, t, q.ypx);
  f_mul<CE>(C, R.T, q.xy2d);
  f_add<CE>(D, R.Z, R.Z);
  f_sub<CE>(E, B, A); f_sub<CE>(F, D, C); f_add<CE>(G, D, C); f_add<CE>(H, B, A);
  f_mul<CE>(R.X, E, F); f_mul<CE>(R.Y, G, H); f_mul<CE>(R.T, E, H); f_mul<CE>(R.Z, F, G);
}

DV void ed_fixed(ext &R, const u8 *s, const niels *tab) {  // s: escalar 32 bytes LE (< 2^255)
  f_zero(R.X); f_one(R.Y); f_one(R.Z); f_zero(R.T);
  for (int i = 0; i < 64; i++) {
    int d = (s[i / 2] >> (4 * (i & 1))) & 15;
    if (d) ed_madd(R, tab[i * 15 + d - 1]);
  }
}

__global__ void k_ed_start(const fe *scal, const niels *tab, fe *QX, fe *QY, int n) {
  int t = blockIdx.x * blockDim.x + threadIdx.x;
  if (t >= n) return;
  u8 s[32];
  for (int i = 0; i < 32; i++) s[i] = (u8)(scal[t].v[i / 8] >> (8 * (i % 8)));
  ext R; ed_fixed(R, s, tab);
  fe zi; ed_inv(zi, R.Z);
  f_mul<CE>(QX[t], R.X, zi); f_mul<CE>(QY[t], R.Y, zi);
}

DV void le_bytes(const fe &a, u8 *out, int n) { for (int i = 0; i < n; i++) out[i] = (u8)(a.v[i / 8] >> (8 * (i % 8))); }

DV void xmr_check(const fe &y, u32 tid, u64 rel, Found *fd, Dbg *dbg, u32 *ndbg, bool rec) {
  u64 v = 0x12ULL << 56;
#pragma unroll
  for (int i = 0; i < 7; i++) v |= ((y.v[0] >> (8 * i)) & 0xFF) << (48 - 8 * i);
  char blk[11];
#pragma unroll
  for (int i = 10; i >= 0; i--) { blk[i] = c_b58[v % 58]; v /= 58; }
  report(match_body(blk + 1, 10), blk + 1, 10, tid, rel, fd, dbg, ndbg, rec);
}

DV void onion_check(const fe &x, const fe &y, bool full, u32 tid, u64 rel, Found *fd, Dbg *dbg, u32 *ndbg, bool rec) {
  u8 buf[48];
  char body[56];
  if (!full) {
    le_bytes(y, buf, 8);
    base32_chars(buf, 12, body);
    report(match_body(body, 12), body, 12, tid, rel, fd, dbg, ndbg, rec);
    return;
  }
  const char pfx[15] = {'.', 'o', 'n', 'i', 'o', 'n', ' ', 'c', 'h', 'e', 'c', 'k', 's', 'u', 'm'};
  for (int i = 0; i < 15; i++) buf[i] = pfx[i];
  le_bytes(y, buf + 15, 32);
  buf[15 + 31] |= (u8)((x.v[0] & 1) << 7);
  buf[47] = 3;
  u8 chk[32];
  sha3_256_1(buf, 48, chk);
  u8 raw[35];
  for (int i = 0; i < 32; i++) raw[i] = buf[15 + i];
  raw[32] = chk[0]; raw[33] = chk[1]; raw[34] = 3;
  base32_chars(raw, 56, body);
  report(match_body(body, 55), body, 55, tid, rel, fd, dbg, ndbg, rec);
}

__global__ void __launch_bounds__(256) k_edinc(fe *QX, fe *QY, int n, int iters, u64 relbase, int kind, Found *fd, Dbg *dbg, u32 *ndbg, int dbgOn) {
  int t = blockIdx.x * blockDim.x + threadIdx.x;
  if (t >= n) return;
  fe qx = QX[t], qy = QY[t];
  fe pre[NB];
  fe one; f_one(one);
  bool full = kind == 1 && c_full;
  for (int it = 0; it < iters; it++) {
    fe k1; f_mul<CE>(k1, qx, qy);
    fe acc; f_one(acc);
    for (int j = 0; j < NB; j++) {
      fe e, dy, dx, den;
      f_mul<CE>(e, k1, c_etd[j]);
      f_sub<CE>(dy, one, e); f_add<CE>(dx, one, e);
      f_mul<CE>(den, dy, dx);
      pre[j] = acc; f_mul<CE>(acc, acc, den);
    }
    fe inv; ed_inv(inv, acc);
    fe nx, ny;
    for (int j = NB - 1; j >= 0; j--) {
      fe e, dy, dx, den, ij, num, t1, y3, x3;
      f_mul<CE>(e, k1, c_etd[j]);
      f_sub<CE>(dy, one, e); f_add<CE>(dx, one, e);
      f_mul<CE>(den, dy, dx);
      f_mul<CE>(ij, inv, pre[j]); f_mul<CE>(inv, inv, den);   // ij = 1/(dy·dx)
      f_mul<CE>(num, qy, c_ety[j]); f_mul<CE>(t1, qx, c_etx[j]); f_add<CE>(num, num, t1);
      f_mul<CE>(t1, dx, ij); f_mul<CE>(y3, num, t1);           // y3 = num_y / dy
      bool needx = full || j == NB - 1;
      if (needx) {
        f_mul<CE>(num, qx, c_ety[j]); f_mul<CE>(t1, qy, c_etx[j]); f_add<CE>(num, num, t1);
        f_mul<CE>(t1, dy, ij); f_mul<CE>(x3, num, t1);         // x3 = num_x / dx
      }
      if (j == NB - 1) { nx = x3; ny = y3; }
      ed_canon(y3);
      u64 rel = relbase + (u64)it * NB + j + 1;
      bool rec = dbgOn && t < 16 && (j == 0 || j == NB - 1);
      if (kind == 0) xmr_check(y3, t, rel, fd, dbg, ndbg, rec);
      else { if (full) ed_canon(x3); onion_check(x3, y3, full, t, rel, fd, dbg, ndbg, rec); }
    }
    qx = nx; qy = ny;
  }
  QX[t] = qx; QY[t] = qy;
}

__global__ void __launch_bounds__(256) k_peer(const niels *tab, int n, int iters, u64 relbase, Found *fd, Dbg *dbg, u32 *ndbg, int dbgOn) {
  int t = blockIdx.x * blockDim.x + threadIdx.x;
  if (t >= n) return;
  const char NET[7] = {'N', 'E', 'T', 'W', 'O', 'R', 'K'};
  const char LIB[15] = {'L', 'I', 'B', 'P', '2', 'P', '_', 'I', 'D', 'E', 'N', 'T', 'I', 'T', 'Y'};
  for (int it = 0; it < iters; it++) {
    ext R[PB];
    fe pre[PB];
    fe acc; f_one(acc);
    for (int c = 0; c < PB; c++) {
      u64 rel = relbase + (u64)it * PB + c;
      u64 ctr = ((u64)t << STRIDE_BITS) | rel;
      u8 m[47];
      for (int i = 0; i < 32; i++) m[i] = c_seed[i];
      for (int i = 0; i < 8; i++) m[24 + i] ^= (u8)(ctr >> (56 - 8 * i));
      for (int i = 0; i < 7; i++) m[32 + i] = NET[i];
      u8 h1[32];
      sha256_1(m, 39, h1);
      for (int i = 0; i < 32; i++) m[i] = h1[i];
      for (int i = 0; i < 15; i++) m[32 + i] = LIB[i];
      u8 sec[32], hh[64];
      sha256_1(m, 47, sec);
      sha512_1(sec, 32, hh);
      hh[0] &= 248; hh[31] &= 127; hh[31] |= 64;
      ed_fixed(R[c], hh, tab);
      pre[c] = acc; f_mul<CE>(acc, acc, R[c].Z);
    }
    fe inv; ed_inv(inv, acc);
    for (int c = PB - 1; c >= 0; c--) {
      fe zi, x, y;
      f_mul<CE>(zi, inv, pre[c]); f_mul<CE>(inv, inv, R[c].Z);
      f_mul<CE>(x, R[c].X, zi); f_mul<CE>(y, R[c].Y, zi);
      ed_canon(x); ed_canon(y);
      // multihash identity(protobuf(ed25519)): 00 24 08 01 12 20 + clave; base58 → "12D3KooW…"
      u8 num[40] = {0, 0, 0, 0x24, 0x08, 0x01, 0x12, 0x20};
      le_bytes(y, num + 8, 32);
      num[39] |= (u8)((x.v[0] & 1) << 7);
      u32 w[10];
      for (int i = 0; i < 10; i++) w[i] = ((u32)num[4 * i] << 24) | ((u32)num[4 * i + 1] << 16) | ((u32)num[4 * i + 2] << 8) | num[4 * i + 3];
      u8 dig[55]; int nd = 0;
      for (int pass = 0; pass < 11; pass++) {
        u64 rem = 0;
        for (int k = 0; k < 10; k++) { u64 cur = (rem << 32) | w[k]; w[k] = (u32)(cur / 656356768ULL); rem = cur % 656356768ULL; }
        for (int q = 0; q < 5; q++) { dig[nd++] = (u8)(rem % 58); rem /= 58; }
      }
      while (nd > 0 && dig[nd - 1] == 0) nd--;
      char s[60];
      s[0] = '1';
      for (int i = 0; i < nd; i++) s[1 + i] = c_b58[dig[nd - 1 - i]];
      int slen = 1 + nd;
      u64 rel = relbase + (u64)it * PB + c;
      bool rec = dbgOn && t < 16 && (c == 0 || c == PB - 1);
      report(match_body(s + 8, slen - 8), s + 8, slen - 8, t, rel, fd, dbg, ndbg, rec);
    }
  }
}

// ================================================================ autoprueba de hashes
__global__ void k_selftest(u8 *out) {
  const u8 abc[3] = {'a', 'b', 'c'};
  sha256_1(abc, 3, out);
  sha512_1(abc, 3, out + 32);
  ripemd160_1(abc, 3, out + 96);
  sha3_256_1(abc, 3, out + 116);
}

// ================================================================ lado del host
static void hexout(const u8 *b, int n) { for (int i = 0; i < n; i++) printf("%02x", b[i]); }
static void rnd(void *p, size_t n) {
  u8 *b = (u8 *)p;
  while (n) { ssize_t k = getrandom(b, n, 0); if (k <= 0) { perror("getrandom"); exit(2); } b += k; n -= k; }
}
static fe from4(const u64 a[4]) { fe r; for (int i = 0; i < 4; i++) r.v[i] = a[i]; return r; }
static bool feq_secp(fe a, fe b) { secp_canon(a); secp_canon(b); return !memcmp(&a, &b, sizeof a); }

// 256 bits + (valor de hasta 128 bits)
static fe add128(fe a, u128 x) {
  u128 t = (u128)a.v[0] + (u64)x; a.v[0] = (u64)t;
  t = (t >> 64) + a.v[1] + (u64)(x >> 64); a.v[1] = (u64)t;
  t = (t >> 64) + a.v[2]; a.v[2] = (u64)t;
  t = (t >> 64) + a.v[3]; a.v[3] = (u64)t;
  return a;
}

// --- secp256k1 afín (solo para tablas en el host)
static void secp_aadd(fe &x3, fe &y3, const fe &x1, const fe &y1, const fe &x2, const fe &y2) {
  fe lam, t, u;
  if (feq_secp(x1, x2)) {  // doblado (en las tablas nunca sale P + (-P))
    f_mul<CS>(t, x1, x1); f_add<CS>(u, t, t); f_add<CS>(t, u, t);
    f_add<CS>(u, y1, y1); secp_inv(u, u); f_mul<CS>(lam, t, u);
  } else {
    f_sub<CS>(t, y2, y1); f_sub<CS>(u, x2, x1); secp_inv(u, u); f_mul<CS>(lam, t, u);
  }
  fe X, Y;
  f_mul<CS>(X, lam, lam); f_sub<CS>(X, X, x1); f_sub<CS>(X, X, x2);
  f_sub<CS>(t, x1, X); f_mul<CS>(Y, lam, t); f_sub<CS>(Y, Y, y1);
  secp_canon(X); secp_canon(Y);
  x3 = X; y3 = Y;
}

// --- ed25519 afín unificada (solo host)
static fe g_d;
static void ed_aadd(fe &x3, fe &y3, const fe &x1, const fe &y1, const fe &x2, const fe &y2) {
  fe a, b, e, one, nx, ny, dx, dy;
  f_one(one);
  f_mul<CE>(a, x1, x2); f_mul<CE>(b, y1, y2);
  f_mul<CE>(e, a, b); f_mul<CE>(e, e, g_d);
  f_mul<CE>(nx, x1, y2); f_mul<CE>(dx, y1, x2); f_add<CE>(nx, nx, dx);
  f_add<CE>(ny, b, a);
  f_add<CE>(dx, one, e); f_sub<CE>(dy, one, e);
  ed_inv(dx, dx); ed_inv(dy, dy);
  fe X, Y;
  f_mul<CE>(X, nx, dx); f_mul<CE>(Y, ny, dy);
  ed_canon(X); ed_canon(Y);
  x3 = X; y3 = Y;
}

static double now_ms() { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6; }

int main(int argc, char **argv) {
  setvbuf(stdout, NULL, _IOLBF, 0);
  if (argc >= 2 && !strcmp(argv[1], "selftest")) {
    CK(cudaMemcpyToSymbol(cK256, H_K256, sizeof H_K256)); CK(cudaMemcpyToSymbol(cIV256, H_IV256, sizeof H_IV256));
    CK(cudaMemcpyToSymbol(cK512, H_K512, sizeof H_K512)); CK(cudaMemcpyToSymbol(cIV512, H_IV512, sizeof H_IV512));
    CK(cudaMemcpyToSymbol(cRC, H_RC, sizeof H_RC));
    u8 *d; CK(cudaMalloc(&d, 160));
    k_selftest<<<1, 1>>>(d); CK(cudaDeviceSynchronize());
    u8 h[160]; CK(cudaMemcpy(h, d, 160, cudaMemcpyDeviceToHost));
    printf("sha256 "); hexout(h, 32); printf("\nsha512 "); hexout(h + 32, 64);
    printf("\nripemd160 "); hexout(h + 96, 20); printf("\nsha3_256 "); hexout(h + 116, 32); printf("\n");
    return 0;
  }
  if (argc < 5) {
    fprintf(stderr, "uso: %s <btc|xmr|onion|peer> <texto> <start|middle|end> <icase 0|1> [--test]\n       %s selftest\n", argv[0], argv[0]);
    return 1;
  }
  const char *kind = argv[1], *pat = argv[2], *posS = argv[3];
  int icase = atoi(argv[4]);
  bool test = argc > 5 && !strcmp(argv[5], "--test");
  int K = !strcmp(kind, "btc") ? 0 : !strcmp(kind, "xmr") ? 1 : !strcmp(kind, "onion") ? 2 : !strcmp(kind, "peer") ? 3 : -1;
  int pos = !strcmp(posS, "start") ? 0 : !strcmp(posS, "middle") ? 1 : !strcmp(posS, "end") ? 2 : -1;
  int plen = (int)strlen(pat);
  if (K < 0 || pos < 0 || plen < 1 || plen > 12) { fprintf(stderr, "parámetros no válidos\n"); return 1; }
  if (K == 1 && (pos == 2 || plen > (pos == 0 ? 9 : 8))) { fprintf(stderr, "Monero: al principio (hasta 9) o en medio del primer bloque (hasta 8)\n"); return 1; }
  char lp[16] = {0};
  for (int i = 0; i < plen; i++) lp[i] = (icase && pat[i] >= 'A' && pat[i] <= 'Z') ? pat[i] + 32 : pat[i];
  int full = (K == 0 || K == 2) && pos != 0;

  int dev = 0;
  cudaDeviceProp prop;
  if (cudaGetDeviceProperties(&prop, dev) != cudaSuccess) { fprintf(stderr, "sin GPU CUDA\n"); return 2; }
  printf("G %s\n", prop.name);

  CK(cudaMemcpyToSymbol(cK256, H_K256, sizeof H_K256)); CK(cudaMemcpyToSymbol(cIV256, H_IV256, sizeof H_IV256));
  CK(cudaMemcpyToSymbol(cK512, H_K512, sizeof H_K512)); CK(cudaMemcpyToSymbol(cIV512, H_IV512, sizeof H_IV512));
  CK(cudaMemcpyToSymbol(cRC, H_RC, sizeof H_RC));
  CK(cudaMemcpyToSymbol(c_b58, H_B58, 59)); CK(cudaMemcpyToSymbol(c_b32, H_B32, 33)); CK(cudaMemcpyToSymbol(c_bech, H_BECH, 33));
  CK(cudaMemcpyToSymbol(c_pat, lp, 16)); CK(cudaMemcpyToSymbol(c_plen, &plen, sizeof plen));
  CK(cudaMemcpyToSymbol(c_pos, &pos, sizeof pos)); CK(cudaMemcpyToSymbol(c_icase, &icase, sizeof icase));
  CK(cudaMemcpyToSymbol(c_full, &full, sizeof full));

  int threads = 256;
  int blocks = prop.multiProcessorCount * (K == 3 ? 4 : 2);
  if (getenv("VANITY_GPU_BLOCKS")) blocks = atoi(getenv("VANITY_GPU_BLOCKS"));
  int n = blocks * threads;
  if (test) { blocks = 1; threads = 32; n = 32; }

  Found *dfd; Dbg *ddbg; u32 *dndbg;
  CK(cudaMalloc(&dfd, sizeof(Found))); CK(cudaMemset(dfd, 0, sizeof(Found)));
  CK(cudaMalloc(&ddbg, sizeof(Dbg) * NDBG)); CK(cudaMalloc(&dndbg, 4)); CK(cudaMemset(dndbg, 0, 4));

  fe *QX = NULL, *QY = NULL;
  fe base;            // btc: k0 · xmr/onion: a0
  u8 prefix[32], seed[32];
  niels *dEtab = NULL;

  if (K == 0) {
    // tabla fija i·16^j·G y tabla de pasos (j+1)·G
    fe gx = from4(SECP_GX), gy = from4(SECP_GY);
    fe *tab = (fe *)malloc(sizeof(fe) * 2 * 64 * 15);
    fe px = gx, py = gy;
    for (int i = 0; i < 64; i++) {
      fe cx = px, cy = py;
      for (int j = 0; j < 15; j++) {
        tab[2 * (i * 15 + j)] = cx; tab[2 * (i * 15 + j) + 1] = cy;
        if (j < 14) secp_aadd(cx, cy, cx, cy, px, py);
      }
      for (int k = 0; k < 4; k++) secp_aadd(px, py, px, py, px, py);
    }
    fe stx[NB], sty[NB];
    stx[0] = gx; sty[0] = gy;
    for (int j = 1; j < NB; j++) secp_aadd(stx[j], sty[j], stx[j - 1], sty[j - 1], gx, gy);
    CK(cudaMemcpyToSymbol(c_stx, stx, sizeof stx)); CK(cudaMemcpyToSymbol(c_sty, sty, sizeof sty));
    fe *dtab; CK(cudaMalloc(&dtab, sizeof(fe) * 2 * 64 * 15));
    CK(cudaMemcpy(dtab, tab, sizeof(fe) * 2 * 64 * 15, cudaMemcpyHostToDevice));
    rnd(&base, 32);
    base.v[3] &= 0x7FFFFFFFFFFFFFFFULL;  // < 2^255 < n - 2^64: nunca se sale del rango válido
    base.v[0] |= 1;
    fe *sc = (fe *)malloc(sizeof(fe) * n);
    for (int t = 0; t < n; t++) sc[t] = add128(base, (u128)t << STRIDE_BITS);
    fe *dsc; CK(cudaMalloc(&dsc, sizeof(fe) * n)); CK(cudaMemcpy(dsc, sc, sizeof(fe) * n, cudaMemcpyHostToDevice));
    CK(cudaMalloc(&QX, sizeof(fe) * n)); CK(cudaMalloc(&QY, sizeof(fe) * n));
    k_secp_start<<<(n + 255) / 256, 256>>>(dsc, dtab, QX, QY, n);
    CK(cudaDeviceSynchronize());
    cudaFree(dsc); cudaFree(dtab); free(sc); free(tab);
  } else {
    g_d = from4(ED_D);
    fe d2; f_add<CE>(d2, g_d, g_d);
    fe bx = from4(ED_BX), by = from4(ED_BY);
    niels *tab = (niels *)malloc(sizeof(niels) * 64 * 15);
    fe px = bx, py = by;
    for (int i = 0; i < 64; i++) {
      fe cx = px, cy = py;
      for (int j = 0; j < 15; j++) {
        niels &q = tab[i * 15 + j];
        f_add<CE>(q.ypx, cy, cx); f_sub<CE>(q.ymx, cy, cx);
        f_mul<CE>(q.xy2d, cx, cy); f_mul<CE>(q.xy2d, q.xy2d, d2);
        if (j < 14) ed_aadd(cx, cy, cx, cy, px, py);
      }
      for (int k = 0; k < 4; k++) ed_aadd(px, py, px, py, px, py);
    }
    CK(cudaMalloc(&dEtab, sizeof(niels) * 64 * 15));
    CK(cudaMemcpy(dEtab, tab, sizeof(niels) * 64 * 15, cudaMemcpyHostToDevice));
    free(tab);
    if (K == 1 || K == 2) {
      fe sx = bx, sy = by;  // paso: G (Monero) u 8·G (onion, el escalar sigue siendo múltiplo de 8)
      if (K == 2) for (int k = 0; k < 3; k++) ed_aadd(sx, sy, sx, sy, sx, sy);
      fe etx[NB], ety[NB], etd[NB];
      etx[0] = sx; ety[0] = sy;
      for (int j = 1; j < NB; j++) ed_aadd(etx[j], ety[j], etx[j - 1], ety[j - 1], sx, sy);
      for (int j = 0; j < NB; j++) { f_mul<CE>(etd[j], etx[j], ety[j]); f_mul<CE>(etd[j], etd[j], g_d); }
      CK(cudaMemcpyToSymbol(c_etx, etx, sizeof etx)); CK(cudaMemcpyToSymbol(c_ety, ety, sizeof ety));
      CK(cudaMemcpyToSymbol(c_etd, etd, sizeof etd));
      rnd(&base, 32);
      if (K == 1) {
        base.v[3] &= 0x07FFFFFFFFFFFFFFULL;  // < 2^251: con los desplazamientos sigue siendo < L
      } else {
        base.v[0] &= ~7ULL;                                         // múltiplo de 8
        base.v[3] = (base.v[3] & 0x1FFFFFFFFFFFFFFFULL) | (1ULL << 62);  // bit 254 a 1; 253 a 0 de margen
        rnd(prefix, 32);
      }
      fe *sc = (fe *)malloc(sizeof(fe) * n);
      for (int t = 0; t < n; t++) sc[t] = add128(base, ((u128)t << STRIDE_BITS) * (K == 2 ? 8 : 1));
      fe *dsc; CK(cudaMalloc(&dsc, sizeof(fe) * n)); CK(cudaMemcpy(dsc, sc, sizeof(fe) * n, cudaMemcpyHostToDevice));
      CK(cudaMalloc(&QX, sizeof(fe) * n)); CK(cudaMalloc(&QY, sizeof(fe) * n));
      k_ed_start<<<(n + 255) / 256, 256>>>(dsc, dEtab, QX, QY, n);
      CK(cudaDeviceSynchronize());
      cudaFree(dsc); free(sc);
    } else {
      rnd(seed, 32);
      CK(cudaMemcpyToSymbol(c_seed, seed, 32));
    }
  }

  // Secreto de un candidato (hilo t, desplazamiento rel)
  auto secret = [&](u32 t, u64 rel) {
    if (K == 0) {
      fe k = add128(base, ((u128)t << STRIDE_BITS) + rel);
      for (int i = 3; i >= 0; i--) printf("%016llx", (unsigned long long)k.v[i]);
    } else if (K == 1 || K == 2) {
      u128 off = ((u128)t << STRIDE_BITS) + rel;
      fe a = add128(base, K == 2 ? off * 8 : off);
      u8 b[32];
      for (int i = 0; i < 32; i++) b[i] = (u8)(a.v[i / 8] >> (8 * (i % 8)));
      hexout(b, 32);
      if (K == 2) hexout(prefix, 32);
    } else {
      u64 ctr = ((u64)t << STRIDE_BITS) | rel;
      u8 s[32];
      memcpy(s, seed, 32);
      for (int i = 0; i < 8; i++) s[24 + i] ^= (u8)(ctr >> (56 - 8 * i));
      hexout(s, 32);
    }
  };

  int per = K == 3 ? PB : NB;
  int iters = 1;
  u64 relbase = 0, tries = 0;
  double t0 = now_ms(), last = t0;
  for (int launch = 0;; launch++) {
    double a = now_ms();
    if (K == 0) k_btc<<<blocks, threads>>>(QX, QY, n, iters, relbase, dfd, ddbg, dndbg, test);
    else if (K == 3) k_peer<<<blocks, threads>>>(dEtab, n, iters, relbase, dfd, ddbg, dndbg, test);
    else k_edinc<<<blocks, threads>>>(QX, QY, n, iters, relbase, K == 2 ? 1 : 0, dfd, ddbg, dndbg, test);
    CK(cudaGetLastError());
    CK(cudaDeviceSynchronize());
    double b = now_ms();
    relbase += (u64)iters * per;
    tries += (u64)n * iters * per;
    if (test && launch == 1) {
      u32 nd; CK(cudaMemcpy(&nd, dndbg, 4, cudaMemcpyDeviceToHost));
      if (nd > NDBG) nd = NDBG;
      Dbg *h = (Dbg *)malloc(sizeof(Dbg) * NDBG);
      CK(cudaMemcpy(h, ddbg, sizeof(Dbg) * NDBG, cudaMemcpyDeviceToHost));
      for (u32 i = 0; i < nd; i++) { printf("T "); secret(h[i].tid, h[i].rel); printf(" %s\n", h[i].body); }
      return 0;
    }
    Found f; CK(cudaMemcpy(&f, dfd, sizeof f, cudaMemcpyDeviceToHost));
    if (f.flag && !test) {
      printf("P %llu %.0f\n", (unsigned long long)tries, b - t0);
      printf("F "); secret(f.tid, f.rel); printf("\n");
      return 0;
    }
    if (b - last >= 1000) { printf("P %llu %.0f\n", (unsigned long long)tries, b - t0); last = b; }
    if (!test) {  // lanzamientos de ~0,3 s para que cancelar responda rápido
      double ms = b - a;
      if (ms < 150 && iters < 1 << 16) iters *= 2;
      else if (ms > 600 && iters > 1) iters /= 2;
    }
    if (relbase > (1ULL << STRIDE_BITS) - (u64)iters * per * 4) { fprintf(stderr, "rango agotado\n"); return 3; }
  }
}
