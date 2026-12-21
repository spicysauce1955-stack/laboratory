// powchain.cu -- the GPU kernels of the powchain benchmark (compiled at start-up by NVRTC through
// cupy.RawModule; gpu_powchain.build_source prepends the variant #defines).
//
// One internal chain = one thread. Its value y (normal form, fully reduced: 0 <= y < p) is 64
// little-endian 32-bit limbs in registers. One step:
//     h = SHA-1(y as 256 bytes big-endian)         -> XOR into the thread's accumulator,
//                                                     pre-filter + exact lookup, record a hit
//     y <- MonPro(y, c_step) reduced to [0, p)     c_step = w*R mod p, so MonPro = y*w mod p
// The host picks w = v^split and gives each internal chain (c, s) the exponents
// b = base + c*steps_user + s + k*split, k = 0, 1, ... (split internal chains per user chain
// interleave in time), so the multiset of tried exponents is exactly the CPU path's.
//
// Variants (compile-time, via the host's #defines): none = full; MUL_ONLY (no hash, no lookup);
// HASH_ONLY (no multiplication: y[0] is bumped so the hash cannot be hoisted); NO_LOOKUP
// (multiply + hash + XOR, no table).
//
// Multiplication implementations (compile-time): by default the 64 x 32-bit Montgomery product
// below; with PC_MUL_EO a two-lane reorganisation of it (same limbs, same R); with PC_MUL_R28 the chain step and pc_pow use pc_mul28, a radix-2^28 product (74
// limbs, 64-bit lazy accumulators, no carry chains in the row loop), which is the same value
// bit for bit (both return the canonical y*w mod p).
//
// Montmul and the carry-chain primitives are modmult/montmul.cu with TPI fixed to 1 (every
// TPI > 1 branch dropped, line for line). SHA-1 rounds are sha1pow/sha1pow.cu's sha1pow_rounds
// (T0 = 0); block 5 is the same constant padding block. The device code outside the PTX
// primitives and the __global__ wrappers also builds as host C++ (tests/host_pc.cpp models the
// primitives exactly and checks every function against Python integers and hashlib).

#if defined(MUL_ONLY) + defined(HASH_ONLY) + defined(NO_LOOKUP) > 1
#error "at most one of MUL_ONLY, HASH_ONLY, NO_LOOKUP"
#endif

typedef unsigned int u32;
typedef unsigned long long u64;

#define NLIMBS 64
#define FULL_MASK 0xffffffffu

__constant__ u32 c_m[NLIMBS];      // modulus p (odd, 2048 bits)
__constant__ u32 c_step[NLIMBS];   // w*R mod p, w = v^split: the per-step multiplier
__constant__ u32 c_base[NLIMBS];   // v*R mod p: the base of the exponentiation kernel
__constant__ u32 c_mprime;         // -p^{-1} mod 2^32

#ifndef POWCHAIN_HOST
// ---- PTX carry-chain primitives (montmul.cu) ----------------------------------------------------
__device__ __forceinline__ u32 mad_lo_cc(u32 a, u32 b, u32 c) {
  u32 r; asm volatile("mad.lo.cc.u32 %0, %1, %2, %3;" : "=r"(r) : "r"(a), "r"(b), "r"(c));
  return r;
}
__device__ __forceinline__ u32 madc_lo_cc(u32 a, u32 b, u32 c) {
  u32 r; asm volatile("madc.lo.cc.u32 %0, %1, %2, %3;" : "=r"(r) : "r"(a), "r"(b), "r"(c));
  return r;
}
__device__ __forceinline__ u32 madc_hi_cc(u32 a, u32 b, u32 c) {
  u32 r; asm volatile("madc.hi.cc.u32 %0, %1, %2, %3;" : "=r"(r) : "r"(a), "r"(b), "r"(c));
  return r;
}
__device__ __forceinline__ u32 add_cc(u32 a, u32 b) {
  u32 r; asm volatile("add.cc.u32 %0, %1, %2;" : "=r"(r) : "r"(a), "r"(b));
  return r;
}
__device__ __forceinline__ u32 addc_cc(u32 a, u32 b) {
  u32 r; asm volatile("addc.cc.u32 %0, %1, %2;" : "=r"(r) : "r"(a), "r"(b));
  return r;
}
__device__ __forceinline__ u32 addc(u32 a, u32 b) {
  u32 r; asm volatile("addc.u32 %0, %1, %2;" : "=r"(r) : "r"(a), "r"(b));
  return r;
}
__device__ __forceinline__ u32 sub_cc(u32 a, u32 b) {
  u32 r; asm volatile("sub.cc.u32 %0, %1, %2;" : "=r"(r) : "r"(a), "r"(b));
  return r;
}
__device__ __forceinline__ u32 subc_cc(u32 a, u32 b) {
  u32 r; asm volatile("subc.cc.u32 %0, %1, %2;" : "=r"(r) : "r"(a), "r"(b));
  return r;
}
__device__ __forceinline__ u32 subc(u32 a, u32 b) {
  u32 r; asm volatile("subc.u32 %0, %1, %2;" : "=r"(r) : "r"(a), "r"(b));
  return r;
}
// a*b + c with a 64-bit addend: one IMAD.WIDE.U32.
__device__ __forceinline__ u64 mad_wide(u32 a, u32 b, u64 c) {
  u64 r; asm("mad.wide.u32 %0, %1, %2, %3;" : "=l"(r) : "r"(a), "r"(b), "l"(c));
  return r;
}
#endif  // POWCHAIN_HOST

// ---- the Montgomery product (montmul.cu, TPI = 1) ----------------------------------------------
// x <- MonPro(x, yv) = x*y/R mod p up to one multiple of p: with x < R and y < p the result is
// < 2p, and the only reduction here is "subtract p when T >= R" (top word set), so x < R after.
// Callers follow with pc_reduce to get x < p. yv: 64 limbs (constant memory or a local array).
__device__ __forceinline__ void pc_montmul(u32 (&x)[NLIMBS], const u32* yv) {
  constexpr int L = NLIMBS;
  u32 s[L];
#pragma unroll
  for (int j = 0; j < L; ++j) s[j] = 0;
  u32 o = 0;  // overflow word: the position just above the top limb
  u32 e = 0;  // overflow of o (a few units at most)
  const u32 mp = c_mprime;

#pragma unroll 1
  for (int i = 0; i < NLIMBS; ++i) {
    const u32 y = yv[i];
    // t += x * y: even limbs' products, then odd limbs' products.
    s[0] = mad_lo_cc(x[0], y, s[0]);
    s[1] = madc_hi_cc(x[0], y, s[1]);
#pragma unroll
    for (int j = 2; j < L; j += 2) {
      s[j] = madc_lo_cc(x[j], y, s[j]);
      s[j + 1] = madc_hi_cc(x[j], y, s[j + 1]);
    }
    o = addc_cc(o, 0);
    e = addc(e, 0);
    s[1] = mad_lo_cc(x[1], y, s[1]);
#pragma unroll
    for (int j = 3; j < L; j += 2) {
      s[j - 1] = madc_hi_cc(x[j - 2], y, s[j - 1]);
      s[j] = madc_lo_cc(x[j], y, s[j]);
    }
    o = madc_hi_cc(x[L - 1], y, o);
    e = addc(e, 0);

    // u = t_0 * m' mod 2^32
    const u32 u = s[0] * mp;

    // t += m * u, even limbs in place.
    s[0] = mad_lo_cc(c_m[0], u, s[0]);
    s[1] = madc_hi_cc(c_m[0], u, s[1]);
#pragma unroll
    for (int j = 2; j < L; j += 2) {
      s[j] = madc_lo_cc(c_m[j], u, s[j]);
      s[j + 1] = madc_hi_cc(c_m[j], u, s[j + 1]);
    }
    o = addc_cc(o, 0);
    e = addc(e, 0);

    // t += m * u, odd limbs, writing limb j into register j-1 (the division by 2^32).
    s[0] = mad_lo_cc(c_m[1], u, s[1]);
#pragma unroll
    for (int j = 3; j < L; j += 2) {
      s[j - 2] = madc_hi_cc(c_m[j - 2], u, s[j - 1]);
      s[j - 1] = madc_lo_cc(c_m[j], u, s[j]);
    }
    s[L - 1] = madc_hi_cc(c_m[L - 1], u, o);
    o = addc(e, 0);
    e = 0;
  }

  // T < 2p < 2R: subtract p exactly when T >= R (top word o set). Branch-free.
  const u32 mask = o ? FULL_MASK : 0u;
  s[0] = sub_cc(s[0], c_m[0] & mask);
#pragma unroll
  for (int j = 1; j < L; ++j) s[j] = subc_cc(s[j], c_m[j] & mask);
#pragma unroll
  for (int j = 0; j < L; ++j) x[j] = s[j];
}

// x <- x - p if x >= p (x < R, and R < 2p because p has its top bit set), so x is canonical.
// This is montmul.cu's finalize_kernel with TPI = 1.
__device__ __forceinline__ void pc_reduce(u32 (&x)[NLIMBS]) {
  u32 d[NLIMBS];
  d[0] = sub_cc(x[0], c_m[0]);
#pragma unroll
  for (int j = 1; j < NLIMBS; ++j) d[j] = subc_cc(x[j], c_m[j]);
  const u32 borrow = subc(0, 0) & 1u;  // borrow out of the whole number: x < p
#pragma unroll
  for (int j = 0; j < NLIMBS; ++j) x[j] = borrow ? x[j] : d[j];
}

#ifdef PC_MUL_R28
// ---- radix-2^28 Montgomery product (mul_impl=r28) ---------------------------------------------
// x (64 limbs, x < 2^2048) is repacked to NL28 = 74 limbs of 28 bits; the 74 accumulators are u64,
// so a product (< 2^56) can be added without any carry handling: a column takes at most 2 x 74
// products plus a carry below 2^36, under 2^63.4. Row i adds a*y_i and m*u_i (u_i = t_0 * m' mod
// 2^28, so t_0 = 0 mod 2^28), then shifts one limb down (a rename, no data movement) with t_0's
// carry folded into the new t_0. After 74 rows T = (x*y + m*p) / R', R' = 2^2072, and with x <
// 2^2048, y < p: T < p * (1 + 2^-24) < 2p. The limbs are normalised once at the end, repacked to
// 65 words and p subtracted when T >= p, so the result is canonical (0 <= x < p) and the callers
// need no pc_reduce. All the independent column updates of a row are IMAD.WIDE; unlike the
// 32-bit schedule above there is nothing for the compiler to realign between rows.
#define NL28 74
#define MASK28 0x0fffffffu

__constant__ u32 c_m28[NL28];     // modulus p, 28-bit limbs
__constant__ u32 c_y28[NL28];     // w*R' mod p, 28-bit limbs (the per-step multiplier)
__constant__ u32 c_b28[NL28];     // v*R' mod p, 28-bit limbs (the base of pc_pow)
__constant__ u32 c_mp28;          // -p^{-1} mod 2^28

struct Y28Step { __device__ __forceinline__ u32 operator()(int i) const { return c_y28[i]; } };
struct Y28Base { __device__ __forceinline__ u32 operator()(int i) const { return c_b28[i]; } };
struct Y28Ptr {
  const u32* p;
  __device__ __forceinline__ u32 operator()(int i) const { return p[i]; }
};

__device__ __forceinline__ void pc_pack28(const u32 (&x)[NLIMBS], u32 (&a)[NL28]) {
#pragma unroll
  for (int k = 0; k < NL28; ++k) {
    const int bit = 28 * k, w = bit >> 5, sh = bit & 31;
    const u32 v = (w + 1 < NLIMBS) ? __funnelshift_r(x[w], x[w + 1], sh) : (x[w] >> sh);
    a[k] = v & MASK28;
  }
}

// x <- x * y / R' mod p, canonical; y(i) is limb i (28 bits) of a number below p.
template <class Y>
__device__ __forceinline__ void pc_mul28(u32 (&x)[NLIMBS], const Y& yf) {
  u32 a[NL28];
  pc_pack28(x, a);
  u64 t[NL28];
#pragma unroll
  for (int j = 0; j < NL28; ++j) t[j] = 0;
  const u32 mp = c_mp28;
#pragma unroll 1
  for (int i = 0; i < NL28; ++i) {
    const u32 y = yf(i);
#pragma unroll
    for (int j = 0; j < NL28; ++j) t[j] = mad_wide(a[j], y, t[j]);
    const u32 u = ((u32)t[0] * mp) & MASK28;
#pragma unroll
    for (int j = 0; j < NL28; ++j) t[j] = mad_wide(c_m28[j], u, t[j]);
    const u64 carry = t[0] >> 28;
#pragma unroll
    for (int j = 0; j < NL28 - 1; ++j) t[j] = t[j + 1];
    t[NL28 - 1] = 0;
    t[0] += carry;
  }
  u32 r[NL28];
  u64 c = 0;
#pragma unroll
  for (int j = 0; j < NL28; ++j) {
    const u64 v = t[j] + c;
    r[j] = (u32)v & MASK28;
    c = v >> 28;
  }
  // T < 2p < 2^2049: 65 words (word k = bits 32k..32k+31; 32k mod 28 <= 24 so two limbs cover it).
  u32 z[NLIMBS + 1];
#pragma unroll
  for (int k = 0; k <= NLIMBS; ++k) {
    const int bit = 32 * k, l = bit / 28, sh = bit % 28;
    u32 v = r[l] >> sh;
    if (l + 1 < NL28) v |= r[l + 1] << (28 - sh);
    z[k] = v;
  }
  u32 d[NLIMBS + 1];
  d[0] = sub_cc(z[0], c_m[0]);
#pragma unroll
  for (int j = 1; j < NLIMBS; ++j) d[j] = subc_cc(z[j], c_m[j]);
  d[NLIMBS] = subc_cc(z[NLIMBS], 0u);
  const u32 borrow = subc(0, 0) & 1u;  // borrow out of the whole number: T < p
#pragma unroll
  for (int j = 0; j < NLIMBS; ++j) x[j] = borrow ? z[j] : d[j];
}
#endif  // PC_MUL_R28

#ifdef PC_MUL_EO
// ---- two-lane 32-bit Montgomery product (mul_impl=eo) ------------------------------------------
// The arithmetic of pc_montmul (R = 2^2048, x < R, y < p -> T < 2p), reorganised so that every
// carry chain is made of whole IMAD.WIDE pairs. pc_montmul adds x's even limbs into the pairs
// (s0 s1), (s2 s3), .. and its odd limbs into (s1 s2), (s3 s4), ..: the register s1 sits in two
// different pairs, and the compiler pays ~300 register moves per row to realign them. Here the
// accumulator is T = P + Q*2^32 in two lanes: lane P holds the pairs aligned at even positions
// (it takes x's even limbs and m's even limbs), lane Q the pairs at odd positions (the odd
// limbs); a row never moves data between lanes. Dividing by 2^32 swaps the roles (P' = Q, Q' = P
// shifted by one pair, position 1 of P folded into position 0 of Q), so over arrays that grow an
// offset of two limbs per two rows an unrolled body of EO_U rows renames everything for free and
// only the loop's back edge moves the lanes (2 x 64 moves per EO_U rows; 8 by default, 16 for
// mul_impl=eo16: SASS-wise fewer moves, more code).
//   lane P limb i is at position i, lane Q limb i at position i + 1; cp (position 64) and cq
//   (position 65) are the carries out of the chains; pend (0 or 1: the sum folded
//   below is at most 2*(2^32-1) + 1) is a carry at position 1.
#ifndef EO_U
#define EO_U 8
#endif
#define EO_N (NLIMBS + EO_U + 2)

// Row with lane P = PA[PO..] and lane Q = QA[QO..]; afterwards lane P' = QA[QO..] and lane
// Q' = PA[PO+2..] (its two top limbs, PA[PO+64..65], hold the carries out).
__device__ __forceinline__ void pc_eo_row(
    u32* PA, u32* QA, const u32 (&x)[NLIMBS], const u32 y, const u32 mp, u32& pend) {
  PA[0] = mad_lo_cc(x[0], y, PA[0]);
  PA[1] = madc_hi_cc(x[0], y, PA[1]);
#pragma unroll
  for (int j = 2; j < NLIMBS; j += 2) {
    PA[j] = madc_lo_cc(x[j], y, PA[j]);
    PA[j + 1] = madc_hi_cc(x[j], y, PA[j + 1]);
  }
  u32 cp = addc(0, 0);
  QA[0] = mad_lo_cc(x[1], y, QA[0]);
  QA[1] = madc_hi_cc(x[1], y, QA[1]);
#pragma unroll
  for (int j = 2; j < NLIMBS; j += 2) {
    QA[j] = madc_lo_cc(x[j + 1], y, QA[j]);
    QA[j + 1] = madc_hi_cc(x[j + 1], y, QA[j + 1]);
  }
  u32 cq = addc(0, 0);
  const u32 u = PA[0] * mp;
  PA[0] = mad_lo_cc(c_m[0], u, PA[0]);
  PA[1] = madc_hi_cc(c_m[0], u, PA[1]);
#pragma unroll
  for (int j = 2; j < NLIMBS; j += 2) {
    PA[j] = madc_lo_cc(c_m[j], u, PA[j]);
    PA[j + 1] = madc_hi_cc(c_m[j], u, PA[j + 1]);
  }
  cp = addc(cp, 0);
  QA[0] = mad_lo_cc(c_m[1], u, QA[0]);
  QA[1] = madc_hi_cc(c_m[1], u, QA[1]);
#pragma unroll
  for (int j = 2; j < NLIMBS; j += 2) {
    QA[j] = madc_lo_cc(c_m[j + 1], u, QA[j]);
    QA[j + 1] = madc_hi_cc(c_m[j + 1], u, QA[j + 1]);
  }
  cq = addc(cq, 0);
  // position 0 is now zero. Positions 1: P[1] + Q[0] + pend becomes the new position 0 (lane P').
  const u64 s = (u64)QA[0] + (u64)PA[1] + (u64)pend;
  QA[0] = (u32)s;
  pend = (u32)(s >> 32);
  PA[64] = cp;
  PA[65] = cq;
}

struct Y32Step { __device__ __forceinline__ u32 operator()(int i) const { return c_step[i]; } };
struct Y32Base { __device__ __forceinline__ u32 operator()(int i) const { return c_base[i]; } };
struct Y32Ptr {
  const u32* p;
  __device__ __forceinline__ u32 operator()(int i) const { return p[i]; }
};

// x <- x*y/R mod p, canonical; y(i) is limb i (32 bits) of a number below p.
template <class Y>
__device__ __forceinline__ void pc_mont_eo(u32 (&x)[NLIMBS], const Y& yf) {
  u32 A[EO_N], B[EO_N];
#pragma unroll
  for (int j = 0; j < EO_N; ++j) { A[j] = 0; B[j] = 0; }
  u32 pend = 0;
  const u32 mp = c_mprime;
#pragma unroll 1
  for (int i = 0; i < NLIMBS; i += EO_U) {
#pragma unroll
    for (int r = 0; r < EO_U; ++r) {
      const u32 y = yf(i + r);
      if ((r & 1) == 0) pc_eo_row(A + r, B + r, x, y, mp, pend);
      else pc_eo_row(B + (r - 1), A + (r + 1), x, y, mp, pend);
    }
    // back edge: both lanes start at offset EO_U (an even number of rows swapped the roles twice
    // per pair of rows): lane P = A[EO_U..], lane Q = B[EO_U..].
#pragma unroll
    for (int j = 0; j < NLIMBS; ++j) { A[j] = A[j + EO_U]; B[j] = B[j + EO_U]; }
  }
  // T = P + Q*2^32 + pend*2^32, 65 words (T < 2p < 2^2049).
  u32 z[NLIMBS + 1];
  z[0] = A[0];
  u64 s = (u64)A[1] + (u64)B[0] + (u64)pend;
  z[1] = (u32)s;
#pragma unroll
  for (int j = 2; j < NLIMBS; ++j) {
    s = (u64)A[j] + (u64)B[j - 1] + (s >> 32);
    z[j] = (u32)s;
  }
  z[NLIMBS] = B[NLIMBS - 1] + (u32)(s >> 32);
  u32 d[NLIMBS + 1];
  d[0] = sub_cc(z[0], c_m[0]);
#pragma unroll
  for (int j = 1; j < NLIMBS; ++j) d[j] = subc_cc(z[j], c_m[j]);
  d[NLIMBS] = subc_cc(z[NLIMBS], 0u);
  const u32 borrow = subc(0, 0) & 1u;  // T < p
#pragma unroll
  for (int j = 0; j < NLIMBS; ++j) x[j] = borrow ? z[j] : d[j];
}
#endif  // PC_MUL_EO

// ---- SHA-1 of a 2048-bit number (sha1pow.cu) ---------------------------------------------------
#define PC_ROTL(x, n) __funnelshift_l((x), (x), (n))

#define PC_K0 0x5A827999u
#define PC_K1 0x6ED9EBA1u
#define PC_K2 0x8F1BBCDCu
#define PC_K3 0xCA62C1D6u

// sha1pow_rounds<0>: 80 rounds on (a..e) with the 16-word circular schedule w.
__device__ __forceinline__ void pc_rounds(
    u32& a, u32& b, u32& c, u32& d, u32& e, u32 w[16]) {
#pragma unroll
  for (int t = 0; t < 80; ++t) {
    u32 wt;
    if (t < 16) {
      wt = w[t];
    } else {
      wt = PC_ROTL(w[(t - 3) & 15] ^ w[(t - 8) & 15] ^ w[(t - 14) & 15] ^ w[t & 15], 1);
      w[t & 15] = wt;
    }
    u32 f, k;
    if (t < 20) {
      f = d ^ (b & (c ^ d));  // Ch
      k = PC_K0;
    } else if (t < 40) {
      f = b ^ c ^ d;  // Parity
      k = PC_K1;
    } else if (t < 60) {
      f = (b & c) | (d & (b | c));  // Maj
      k = PC_K2;
    } else {
      f = b ^ c ^ d;  // Parity
      k = PC_K3;
    }
    const u32 tmp = PC_ROTL(a, 5) + f + e + k + wt;
    e = d;
    d = c;
    c = PC_ROTL(b, 30);
    b = a;
    a = tmp;
  }
}

// out[0..4] = SHA-1 of the 256 bytes big-endian of x: message word i is limb 63 - i, in four
// 16-word blocks; the fifth block is the constant padding of a 2048-bit message.
__device__ __forceinline__ void pc_sha1(const u32 (&x)[NLIMBS], u32 out[5]) {
  u32 h0 = 0x67452301u, h1 = 0xEFCDAB89u, h2 = 0x98BADCFEu, h3 = 0x10325476u, h4 = 0xC3D2E1F0u;
#pragma unroll
  for (int blk = 0; blk < 4; ++blk) {
    u32 w[16];
#pragma unroll
    for (int i = 0; i < 16; ++i) w[i] = x[63 - 16 * blk - i];
    u32 a = h0, b = h1, c = h2, d = h3, e = h4;
    pc_rounds(a, b, c, d, e, w);
    h0 += a; h1 += b; h2 += c; h3 += d; h4 += e;
  }
  u32 p[16] = {0x80000000u, 0u, 0u, 0u, 0u, 0u, 0u, 0u, 0u, 0u, 0u, 0u, 0u, 0u, 0u, 2048u};
  u32 a = h0, b = h1, c = h2, d = h3, e = h4;
  pc_rounds(a, b, c, d, e, p);
  out[0] = h0 + a;
  out[1] = h1 + b;
  out[2] = h2 + c;
  out[3] = h3 + d;
  out[4] = h4 + e;
}

// ---- one thread's work -------------------------------------------------------------------------
// Chain n of `batch`, ``steps`` steps starting at absolute internal step t0. Hits go to the
// bounded buffer (chain, step, h[5]); the slot counter keeps counting past ``hit_cap`` so the host
// can tell an overflow from a full buffer. acc[5] receives the XOR of every digest.
__device__ __forceinline__ void pc_chain_body(
    const int n, u32* ys, const int batch, const u64 t0, const u32 steps, const u32* bitmap,
    const u64* lows, const u32 nlows, const u64 lowmask, const u64 fmask, u64* hit_count,
    u32* hit_chain, u64* hit_step, u32* hit_h, const u32 hit_cap, u32 acc[5]) {
  u32 x[NLIMBS];
#pragma unroll
  for (int j = 0; j < NLIMBS; ++j) x[j] = ys[(u64)j * batch + n];
#pragma unroll 1
  for (u32 k = 0; k < steps; ++k) {
#if !defined(MUL_ONLY)
    u32 dg[5];
    pc_sha1(x, dg);
    acc[0] ^= dg[0];
    acc[1] ^= dg[1];
    acc[2] ^= dg[2];
    acc[3] ^= dg[3];
    acc[4] ^= dg[4];
#if !defined(HASH_ONLY) && !defined(NO_LOOKUP)
    // h's low 64 bits are digest words 3 (high) and 4 (low).
    const u64 low = (((u64)dg[3] << 32) | (u64)dg[4]) & lowmask;
    const u64 fi = low & fmask;
    if ((bitmap[fi >> 5] >> (u32)(fi & 31u)) & 1u) {
      u32 lo = 0, hi = nlows;  // lower_bound of low in the sorted table
      while (lo < hi) {
        const u32 mid = lo + ((hi - lo) >> 1);
        if (lows[mid] < low) lo = mid + 1; else hi = mid;
      }
      if (lo < nlows && lows[lo] == low) {
        const u64 slot = atomicAdd(hit_count, 1ull);
        if (slot < hit_cap) {
          hit_chain[slot] = (u32)n;
          hit_step[slot] = t0 + k;
#pragma unroll
          for (int q = 0; q < 5; ++q) hit_h[slot * 5 + q] = dg[q];
        }
      }
    }
#endif
#endif
#if defined(HASH_ONLY)
    x[0] += 1u;  // keeps the next hash from being hoisted out of the loop
#elif defined(PC_MUL_R28)
    pc_mul28(x, Y28Step());
#elif defined(PC_MUL_EO)
    pc_mont_eo(x, Y32Step());
#else
    pc_montmul(x, c_step);
    pc_reduce(x);
#endif
  }
#pragma unroll
  for (int j = 0; j < NLIMBS; ++j) ys[(u64)j * batch + n] = x[j];
}

// pc_pow's three multiplications (all canonical in, canonical out): acc <- acc^2, acc <- acc*v,
// acc <- acc / R (out of Montgomery form).
#ifdef PC_MUL_R28
__device__ __forceinline__ void pc_pow_square(u32 (&acc)[NLIMBS]) {
  u32 y28[NL28];
  pc_pack28(acc, y28);
  pc_mul28(acc, Y28Ptr{y28});
}
__device__ __forceinline__ void pc_pow_mul_base(u32 (&acc)[NLIMBS]) { pc_mul28(acc, Y28Base()); }
__device__ __forceinline__ void pc_pow_from_mont(u32 (&acc)[NLIMBS]) {
  u32 one[NL28];
  for (int j = 0; j < NL28; ++j) one[j] = (j == 0) ? 1u : 0u;
  pc_mul28(acc, Y28Ptr{one});
}
#elif defined(PC_MUL_EO)
__device__ __forceinline__ void pc_pow_square(u32 (&acc)[NLIMBS]) {
  u32 yy[NLIMBS];
  for (int j = 0; j < NLIMBS; ++j) yy[j] = acc[j];
  pc_mont_eo(acc, Y32Ptr{yy});
}
__device__ __forceinline__ void pc_pow_mul_base(u32 (&acc)[NLIMBS]) { pc_mont_eo(acc, Y32Base()); }
__device__ __forceinline__ void pc_pow_from_mont(u32 (&acc)[NLIMBS]) {
  u32 one[NLIMBS];
  for (int j = 0; j < NLIMBS; ++j) one[j] = (j == 0) ? 1u : 0u;
  pc_mont_eo(acc, Y32Ptr{one});
}
#else
__device__ __forceinline__ void pc_pow_square(u32 (&acc)[NLIMBS]) {
  u32 yy[NLIMBS];
  for (int j = 0; j < NLIMBS; ++j) yy[j] = acc[j];
  pc_montmul(acc, yy);
  pc_reduce(acc);
}
__device__ __forceinline__ void pc_pow_mul_base(u32 (&acc)[NLIMBS]) {
  pc_montmul(acc, c_base);
  pc_reduce(acc);
}
__device__ __forceinline__ void pc_pow_from_mont(u32 (&acc)[NLIMBS]) {
  u32 yy[NLIMBS];
  for (int j = 0; j < NLIMBS; ++j) yy[j] = (j == 0) ? 1u : 0u;
  pc_montmul(acc, yy);
  pc_reduce(acc);
}
#endif

// y = v^b mod p for b = base + c*steps_user + s + k0*split, c = n / split, s = n % split:
// left-to-right square-and-multiply in Montgomery form (acc = v^e * R), canonical at every step.
__device__ __forceinline__ void pc_pow_body(
    const int n, u32* ys, const int batch, const u64 base, const u64 steps_user, const u32 split,
    const u64 k0) {
  const u64 c = (u64)n / split;
  const u64 s = (u64)n % split;
  const u64 b = base + c * steps_user + s + k0 * (u64)split;  // >= 1
  u32 acc[NLIMBS];
#pragma unroll
  for (int j = 0; j < NLIMBS; ++j) acc[j] = c_base[j];
  for (int i = 62 - (int)__clzll((long long)b); i >= 0; --i) {  // bits below the top bit
    pc_pow_square(acc);
    if ((b >> i) & 1ull) pc_pow_mul_base(acc);
  }
  pc_pow_from_mont(acc);  // out of Montgomery form
  for (int j = 0; j < NLIMBS; ++j) ys[(u64)j * batch + n] = acc[j];
}

#ifdef __CUDACC__

// ys: limb-major [limb * batch + chain]. blockDim must be a multiple of 32 (warp reduction).
extern "C" __global__ void pc_chain(
    u32* ys, const int batch, const u64 t0, const u32 steps, const u32* bitmap, const u64* lows,
    const u32 nlows, const u64 lowmask, const u64 fmask, u64* hit_count, u32* hit_chain,
    u64* hit_step, u32* hit_h, const u32 hit_cap, u32* xor_acc) {
  const int n = blockIdx.x * blockDim.x + threadIdx.x;
  u32 acc[5] = {0u, 0u, 0u, 0u, 0u};
  if (n < batch)
    pc_chain_body(n, ys, batch, t0, steps, bitmap, lows, nlows, lowmask, fmask, hit_count,
                  hit_chain, hit_step, hit_h, hit_cap, acc);
#pragma unroll
  for (int off = 16; off > 0; off >>= 1) {
#pragma unroll
    for (int q = 0; q < 5; ++q) acc[q] ^= __shfl_xor_sync(FULL_MASK, acc[q], off);
  }
  if ((threadIdx.x & 31u) == 0u) {
#pragma unroll
    for (int q = 0; q < 5; ++q) atomicXor(&xor_acc[q], acc[q]);
  }
}

extern "C" __global__ void pc_pow(
    u32* ys, const int batch, const u64 base, const u64 steps_user, const u32 split,
    const u64 k0) {
  const int n = blockIdx.x * blockDim.x + threadIdx.x;
  if (n < batch) pc_pow_body(n, ys, batch, base, steps_user, split, k0);
}

// Diagnostics: SHA-1 of each number in ys (limb-major), five words each.
extern "C" __global__ void pc_sha1_test(const u32* ys, const int batch, u32* out) {
  const int n = blockIdx.x * blockDim.x + threadIdx.x;
  if (n >= batch) return;
  u32 x[NLIMBS], dg[5];
  for (int j = 0; j < NLIMBS; ++j) x[j] = ys[(u64)j * batch + n];
  pc_sha1(x, dg);
  for (int q = 0; q < 5; ++q) out[n * 5 + q] = dg[q];
}

#endif  // __CUDACC__
