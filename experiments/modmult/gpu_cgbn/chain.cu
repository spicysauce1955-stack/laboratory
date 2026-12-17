// 2048-bit Montgomery multiplication chains for backend=gpu-cgbn, written on NVIDIA's CGBN
// (vendored in ./cgbn, upstream commit 114601b07ae8c3e4d46b250208ea8d9def7a12f0). Compiled at
// start-up by nvcc into a cubin for the device's own sm_XY (build.py) and loaded by CuPy.
//
// Same chain semantics as backend=gpu-own: one chain = x sequential steps r <- r * a mod m, all in
// Montgomery form (R = 2^2048: 2048 bits split into 64/TPI limbs per thread, so CGBN pads nothing)
// using CGBN's own Montgomery support:
//   * cgbn_to_mont_32:      r <- cgbn_bn2mont(r) = r*R mod m      (once per chain, needs r < m;
//                                                                  also converts a -> aR)
//   * cgbn_chain_<TPI>:     `steps` x  r <- cgbn_mont_mul(r, aR)
//   * cgbn_from_mont_<TPI>: r <- cgbn_mont2bn(r) = r/R mod m      (once per chain, canonical)
// There is no shortcut: every step is one full mont_mul. CGBN keeps r, aR and m in registers,
// spread across TPI consecutive lanes (TPI in {4, 8, 16, 32}: CGBN's supported values).
// The entry conversion exists only at TPI=32: bn2mont divides, and upstream CGBN never implemented
// the distributed-limb division it needs when a thread holds more limbs than the group has threads
// (dispatch_dlimbs_t<..., dlimbs_algs_multi> is declared but not defined: TPI=4 at 2048 bits has
// 16 limbs per thread and fails to compile). The layout is the same for every TPI, so one
// conversion kernel serves them all (gpu-own does the same with its entry product).
//
// Memory layout: instance-major, one cgbn_mem_t<2048> (64 little-endian uint32 limbs) per chain;
// `consts` holds [m, aR]. Kernels exit per whole instance group (CGBN's shuffles use the
// instance's own lane mask), so a partial last group is safe.

#include "cgbn/cgbn.h"

#define BITS 2048

template <uint32_t tpi>
struct chain_params_t {
  static const uint32_t TPB = 0;               // take threads-per-block from blockDim.x
  static const uint32_t MAX_ROTATION = 4;      // CGBN's recommended default
  static const uint32_t SHM_LIMIT = 0;         // no shared memory
  static const bool CONSTANT_TIME = false;
  static const uint32_t TPI = tpi;
};

template <uint32_t TPI>
struct chain_t {
  typedef cgbn_context_t<TPI, chain_params_t<TPI> > context_t;
  typedef cgbn_env_t<context_t, BITS> env_t;
  typedef typename env_t::cgbn_t bn_t;
};

template <uint32_t TPI>
__device__ __forceinline__ void to_mont(cgbn_mem_t<BITS>* xs, cgbn_mem_t<BITS>* consts,
                                        uint32_t* np0_out, int batch) {
  typedef chain_t<TPI> C;
  const int instance = (blockIdx.x * blockDim.x + threadIdx.x) / TPI;
  if (instance >= batch) return;
  typename C::context_t ctx(cgbn_no_checks);
  typename C::env_t env(ctx.template env<typename C::env_t>());
  typename C::bn_t r, m;
  cgbn_load(env, m, consts + 0);
  cgbn_load(env, r, xs + instance);
  const uint32_t np0 = cgbn_bn2mont(env, r, r, m);
  cgbn_store(env, xs + instance, r);
  if (instance == 0 && (threadIdx.x & (TPI - 1)) == 0) *np0_out = np0;
}

template <uint32_t TPI>
__device__ __forceinline__ void chain(cgbn_mem_t<BITS>* xs, cgbn_mem_t<BITS>* consts,
                                      uint32_t np0, int batch, int steps) {
  typedef chain_t<TPI> C;
  const int instance = (blockIdx.x * blockDim.x + threadIdx.x) / TPI;
  if (instance >= batch) return;
  typename C::context_t ctx(cgbn_no_checks);
  typename C::env_t env(ctx.template env<typename C::env_t>());
  typename C::bn_t r, y, m;
  cgbn_load(env, m, consts + 0);
  cgbn_load(env, y, consts + 1);
  cgbn_load(env, r, xs + instance);
#pragma nounroll
  for (int s = 0; s < steps; s++) cgbn_mont_mul(env, r, r, y, m, np0);
  cgbn_store(env, xs + instance, r);
}

template <uint32_t TPI>
__device__ __forceinline__ void from_mont(cgbn_mem_t<BITS>* xs, cgbn_mem_t<BITS>* consts,
                                          uint32_t np0, int batch) {
  typedef chain_t<TPI> C;
  const int instance = (blockIdx.x * blockDim.x + threadIdx.x) / TPI;
  if (instance >= batch) return;
  typename C::context_t ctx(cgbn_no_checks);
  typename C::env_t env(ctx.template env<typename C::env_t>());
  typename C::bn_t r, m;
  cgbn_load(env, m, consts + 0);
  cgbn_load(env, r, xs + instance);
  cgbn_mont2bn(env, r, r, m, np0);
  cgbn_store(env, xs + instance, r);
}

// Unmangled entry points, one per TPI, so the cubin's functions can be looked up by name.
extern "C" __global__ void cgbn_to_mont_32(cgbn_mem_t<BITS>* xs, cgbn_mem_t<BITS>* consts,
                                           uint32_t* np0_out, int batch) {
  to_mont<32>(xs, consts, np0_out, batch);
}

#define CGBN_ENTRY_POINTS(T)                                                                  \
  extern "C" __global__ void cgbn_chain_##T(cgbn_mem_t<BITS>* xs, cgbn_mem_t<BITS>* consts,   \
                                            uint32_t np0, int batch, int steps) {             \
    chain<T>(xs, consts, np0, batch, steps);                                                  \
  }                                                                                           \
  extern "C" __global__ void cgbn_from_mont_##T(cgbn_mem_t<BITS>* xs,                         \
                                                cgbn_mem_t<BITS>* consts, uint32_t np0,       \
                                                int batch) {                                  \
    from_mont<T>(xs, consts, np0, batch);                                                     \
  }

CGBN_ENTRY_POINTS(4)
CGBN_ENTRY_POINTS(8)
CGBN_ENTRY_POINTS(16)
CGBN_ENTRY_POINTS(32)
