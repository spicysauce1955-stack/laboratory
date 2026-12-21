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
#else
    pc_montmul(x, c_step);
    pc_reduce(x);
#endif
  }
#pragma unroll
  for (int j = 0; j < NLIMBS; ++j) ys[(u64)j * batch + n] = x[j];
}

// y = v^b mod p for b = base + c*steps_user + s + k0*split, c = n / split, s = n % split:
// left-to-right square-and-multiply in Montgomery form (acc = v^e * R), canonical at every step.
__device__ __forceinline__ void pc_pow_body(
    const int n, u32* ys, const int batch, const u64 base, const u64 steps_user, const u32 split,
    const u64 k0) {
  const u64 c = (u64)n / split;
  const u64 s = (u64)n % split;
  const u64 b = base + c * steps_user + s + k0 * (u64)split;  // >= 1
  u32 acc[NLIMBS], yy[NLIMBS];
#pragma unroll
  for (int j = 0; j < NLIMBS; ++j) acc[j] = c_base[j];
  for (int i = 62 - (int)__clzll((long long)b); i >= 0; --i) {  // bits below the top bit
    for (int j = 0; j < NLIMBS; ++j) yy[j] = acc[j];
    pc_montmul(acc, yy);
    pc_reduce(acc);
    if ((b >> i) & 1ull) {
      pc_montmul(acc, c_base);
      pc_reduce(acc);
    }
  }
  for (int j = 0; j < NLIMBS; ++j) yy[j] = (j == 0) ? 1u : 0u;
  pc_montmul(acc, yy);  // out of Montgomery form
  pc_reduce(acc);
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
