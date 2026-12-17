// 2048-bit Montgomery multiplication chains for backend=gpu-own (compiled at start-up by NVRTC
// through cupy.RawModule, for the device's own sm_XY).
//
// One chain = x sequential steps r <- r * a mod m. Operands are 64 little-endian 32-bit limbs and
// stay in Montgomery form (r*R mod m, R = 2^2048) for the whole chain: one Montgomery product
// mont(x, y) = x*y/R mod m per step, with y = a*R mod m. Entry and exit are one extra product each
// (y = R^2 mod m, then y = 1) plus a final full reduction; no division anywhere.
//
// Algorithm: CIOS (coarsely integrated operand scanning). For each limb y_i of the constant
// operand (read from __constant__ memory -- every lane of a warp reads the same word, so it is a
// broadcast): t += x*y_i ; u = t_0 * m' mod 2^32 ; t = (t + m*u) / 2^32. Each multiply-accumulate
// row is two carry chains in inline PTX (mad.lo.cc / madc.lo.cc / madc.hi.cc / addc): one chain
// takes the products of the even limbs, the other those of the odd limbs, so every 32x32->64
// product costs exactly two IMADs and no carry ever leaves the carry flag. The division by 2^32 is
// fused into the odd chain of the reduction (it writes limb j into register j-1).
//
// Threads per number (TPI) in {1, 4, 8, 16, 32}: a chain's 64 limbs are split across a group of
// TPI consecutive lanes, L = 64/TPI limbs each. Inside a row a lane only touches its own limbs;
// what crosses a lane boundary is
//   * u, computed by group lane 0 (which owns limb 0) and broadcast with one __shfl_sync;
//   * the shift: lane k's new top limb is lane k+1's old bottom limb (one __shfl_down_sync);
//   * carries out of a lane's top limb, which are *not* propagated per row. Each lane keeps them
//     in a small overflow word `o` that logically sits on the next lane's bottom limb; because the
//     shift moves that position onto the lane's own top limb, `o` is folded back in locally at the
//     end of the row. So a row costs exactly two shuffles, and the representation stays exact.
// Once per product the overflows are resolved: one __shfl_up_sync, then a warp-wide carry
// look-ahead from two ballots (generate / propagate bits per lane, one 32-bit add). The
// conditional subtraction of m propagates its borrows the same way.
//
// Range invariant: x < R always (not necessarily < m). With y < m the CIOS result is
// T < (x*y + R*m)/R < 2m < 2R, so the only reduction needed per step is "subtract m if T >= R",
// i.e. if the top word is set -- a branch-free masked subtraction. The exit product with y = 1
// gives T <= m and the final kernel subtracts m once more if T >= m, so results are canonical.
// This holds for any odd m < R, so bits <= 2048 all work.

typedef unsigned int u32;

#define NLIMBS 64
#define FULL_MASK 0xffffffffu

__constant__ u32 c_m[NLIMBS];          // modulus m (odd, m < 2^2048)
__constant__ u32 c_y[3 * NLIMBS];      // y operands: [0] a*R mod m, [1] R^2 mod m, [2] 1
__constant__ u32 c_mprime;             // -m^{-1} mod 2^32

// ---- PTX carry-chain primitives -------------------------------------------------------------
// `asm volatile` keeps NVVM from reordering them relative to each other, so the carry flag set
// by one statement is the one the next statement consumes (the same convention as CGBN).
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

// ---- group helpers ---------------------------------------------------------------------------
// Bit k*TPI + TPI-1 set for every group k of a warp: the lanes holding a number's top limbs.
template <int TPI>
__device__ __forceinline__ constexpr u32 top_lanes() {
  return TPI == 32 ? 0x80000000u : (FULL_MASK / ((1u << TPI) - 1u)) << (TPI - 1);
}

// Carry (or borrow) look-ahead across the lanes of each group. `g`: this lane's segment produced
// a carry out; `p`: a carry into this lane's segment would pass straight through it (all ones for
// an addition, all zeros for a subtraction). Returns this lane's carry in. Lanes are bits of a
// 32-bit word: carry into bit j = g_{j-1} | (p_{j-1} & c_{j-1}) is exactly the carry of the
// integer addition G + (G|P), read back as (A+B)^A^B. Top lanes are masked out so nothing crosses
// from one group into the next.
template <int TPI>
__device__ __forceinline__ u32 lookahead(bool g, bool p, u32 wl) {
  const u32 G = __ballot_sync(FULL_MASK, g);
  const u32 P = __ballot_sync(FULL_MASK, p);
  const u32 A = G & ~top_lanes<TPI>();
  const u32 B = (G | P) & ~top_lanes<TPI>();
  const u32 C = (A + B) ^ A ^ B;
  return (C >> wl) & 1u;
}

// ---- the Montgomery product ------------------------------------------------------------------
// x <- mont(x, y_sel) for this lane's L limbs. `mr` holds this lane's limbs of m when TPI > 1
// (lane-dependent addresses would serialise a constant-memory read); with TPI == 1 every lane
// reads the same m limb, so c_m is used directly as a broadcast operand.
template <int TPI>
__device__ __forceinline__ void montmul(u32 (&x)[NLIMBS / TPI], const u32 (&mr)[NLIMBS / TPI],
                                        const int ysel, const u32 gl, const u32 wl) {
  constexpr int L = NLIMBS / TPI;
#define MLIMB(j) (TPI == 1 ? c_m[(j)] : mr[(j)])
  u32 s[L];
#pragma unroll
  for (int j = 0; j < L; ++j) s[j] = 0;
  u32 o = 0;  // overflow word: the position just above this lane's top limb
  u32 e = 0;  // overflow of o (a few units at most)
  const u32 mp = c_mprime;
  const u32* yv = c_y + ysel * NLIMBS;

#pragma unroll (L >= 16 ? 1 : 4)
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

    // u = t_0 * m' mod 2^32 (limb 0 lives in group lane 0, and nothing carries into it).
    u32 u = s[0] * mp;
    if constexpr (TPI > 1) u = __shfl_sync(FULL_MASK, u, 0, TPI);

    // t += m * u, even limbs in place.
    s[0] = mad_lo_cc(MLIMB(0), u, s[0]);
    s[1] = madc_hi_cc(MLIMB(0), u, s[1]);
#pragma unroll
    for (int j = 2; j < L; j += 2) {
      s[j] = madc_lo_cc(MLIMB(j), u, s[j]);
      s[j + 1] = madc_hi_cc(MLIMB(j), u, s[j + 1]);
    }
    o = addc_cc(o, 0);
    e = addc(e, 0);

    // This lane's bottom limb is final now: it becomes the lower lane's new top limb.
    u32 recv = 0;
    if constexpr (TPI > 1) {
      recv = __shfl_down_sync(FULL_MASK, s[0], 1, TPI);
      if (gl == TPI - 1) recv = 0;
    }

    // t += m * u, odd limbs, writing limb j into register j-1 (the division by 2^32).
    s[0] = mad_lo_cc(MLIMB(1), u, s[1]);
#pragma unroll
    for (int j = 3; j < L; j += 2) {
      s[j - 2] = madc_hi_cc(MLIMB(j - 2), u, s[j - 1]);
      s[j - 1] = madc_lo_cc(MLIMB(j), u, s[j]);
    }
    s[L - 1] = madc_hi_cc(MLIMB(L - 1), u, o);
    o = addc(e, 0);
    e = 0;
    if constexpr (TPI > 1) {
      // The upper lane's old bottom limb lands on our new top limb.
      s[L - 1] = add_cc(s[L - 1], recv);
      o = addc(o, 0);
    }
  }

  // Resolve the per-lane overflows: T = sum_k (s_k + o_k * 2^(32L)) * 2^(32Lk).
  u32 top = o;  // TPI == 1: the word at 2^2048
  if constexpr (TPI > 1) {
    u32 oin = __shfl_up_sync(FULL_MASK, o, 1, TPI);
    if (gl == 0) oin = 0;
    s[0] = add_cc(s[0], oin);
#pragma unroll
    for (int j = 1; j < L; ++j) s[j] = addc_cc(s[j], 0);
    const u32 g = addc(0, 0);
    u32 ones = s[0];
#pragma unroll
    for (int j = 1; j < L; ++j) ones &= s[j];
    const bool p = ones == FULL_MASK;
    const u32 cin = lookahead<TPI>(g != 0, p, wl);
    s[0] = add_cc(s[0], cin);
#pragma unroll
    for (int j = 1; j < L - 1; ++j) s[j] = addc_cc(s[j], 0);
    s[L - 1] = addc(s[L - 1], 0);
    top = __shfl_sync(FULL_MASK, o + (g | (p ? cin : 0u)), TPI - 1, TPI);
  }

  // T < 2m < 2R: subtract m exactly when T >= R (top word set). Branch-free.
  const u32 mask = top ? FULL_MASK : 0u;
  s[0] = sub_cc(s[0], MLIMB(0) & mask);
#pragma unroll
  for (int j = 1; j < L; ++j) s[j] = subc_cc(s[j], MLIMB(j) & mask);
  if constexpr (TPI > 1) {
    const u32 b = subc(0, 0) & 1u;
    u32 any = s[0];
#pragma unroll
    for (int j = 1; j < L; ++j) any |= s[j];
    const u32 bin = lookahead<TPI>(b != 0, any == 0, wl);
    s[0] = sub_cc(s[0], bin);
#pragma unroll
    for (int j = 1; j < L - 1; ++j) s[j] = subc_cc(s[j], 0);
    s[L - 1] = subc(s[L - 1], 0);
  }
#pragma unroll
  for (int j = 0; j < L; ++j) x[j] = s[j];
#undef MLIMB
}

// ---- kernels -----------------------------------------------------------------------------------
// Layout: limb-major, xs[limb * batch + chain]. Every lane of a launch takes part in the shuffles
// and ballots, so lanes past the last chain work on a copy of it and just do not store.

template <int TPI>
__global__ void chain_kernel(u32* xs, const int batch, const int steps, const int ysel) {
  constexpr int L = NLIMBS / TPI;
  const int tid = blockIdx.x * blockDim.x + threadIdx.x;
  const int chain = tid / TPI;
  const u32 gl = threadIdx.x % TPI;
  const u32 wl = threadIdx.x & 31u;
  const int src = chain < batch ? chain : batch - 1;
  u32 x[L], mr[L];
#pragma unroll
  for (int j = 0; j < L; ++j) {
    x[j] = xs[(gl * L + j) * batch + src];
    mr[j] = TPI == 1 ? 0u : c_m[gl * L + j];
  }
#pragma unroll 1
  for (int k = 0; k < steps; ++k) montmul<TPI>(x, mr, ysel, gl, wl);
  if (chain < batch) {
#pragma unroll
    for (int j = 0; j < L; ++j) xs[(gl * L + j) * batch + chain] = x[j];
  }
}

// x <- x - m if x >= m (x < R). Run once, after the exit product, to make results canonical.
template <int TPI>
__global__ void finalize_kernel(u32* xs, const int batch) {
  constexpr int L = NLIMBS / TPI;
  const int tid = blockIdx.x * blockDim.x + threadIdx.x;
  const int chain = tid / TPI;
  const u32 gl = threadIdx.x % TPI;
  const u32 wl = threadIdx.x & 31u;
  const int src = chain < batch ? chain : batch - 1;
  u32 x[L], d[L];
#pragma unroll
  for (int j = 0; j < L; ++j) x[j] = xs[(gl * L + j) * batch + src];
  d[0] = sub_cc(x[0], c_m[gl * L]);
#pragma unroll
  for (int j = 1; j < L; ++j) d[j] = subc_cc(x[j], c_m[gl * L + j]);
  u32 borrow = subc(0, 0) & 1u;  // TPI == 1: borrow out of the whole number
  if constexpr (TPI > 1) {
    u32 any = d[0];
#pragma unroll
    for (int j = 1; j < L; ++j) any |= d[j];
    const bool p = any == 0;
    const u32 bin = lookahead<TPI>(borrow != 0, p, wl);
    d[0] = sub_cc(d[0], bin);
#pragma unroll
    for (int j = 1; j < L - 1; ++j) d[j] = subc_cc(d[j], 0);
    d[L - 1] = subc(d[L - 1], 0);
    borrow = __shfl_sync(FULL_MASK, borrow | (p ? bin : 0u), TPI - 1, TPI);
  }
  if (chain < batch) {
#pragma unroll
    for (int j = 0; j < L; ++j) xs[(gl * L + j) * batch + chain] = borrow ? x[j] : d[j];
  }
}
