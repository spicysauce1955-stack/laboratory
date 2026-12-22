// Host build of powchain.cu's device code for tests/test_gpu_host.py. The PTX carry-chain
// primitives are modelled exactly (one global carry flag; CF = carry for add/mad, borrow for
// sub), everything else is the kernel source itself, included from -DRENDERED=<file>.
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

typedef unsigned int u32;
typedef unsigned long long u64;

#define POWCHAIN_HOST 1
#define __device__
#define __constant__
#define __forceinline__ inline

static u32 CF = 0;
static inline u32 mad_lo_cc(u32 a, u32 b, u32 c) {
  u64 s = (u64)(u32)(a * b) + c; CF = (u32)(s >> 32); return (u32)s;
}
static inline u32 mad_hi_cc(u32 a, u32 b, u32 c) {
  u64 s = (((u64)a * b) >> 32) + c; CF = (u32)(s >> 32); return (u32)s;
}
static inline u32 madc_lo_cc(u32 a, u32 b, u32 c) {
  u64 s = (u64)(u32)(a * b) + c + CF; CF = (u32)(s >> 32); return (u32)s;
}
static inline u32 madc_hi_cc(u32 a, u32 b, u32 c) {
  u64 s = (((u64)a * b) >> 32) + c + CF; CF = (u32)(s >> 32); return (u32)s;
}
static inline u32 add_cc(u32 a, u32 b) { u64 s = (u64)a + b; CF = (u32)(s >> 32); return (u32)s; }
static inline u32 addc_cc(u32 a, u32 b) {
  u64 s = (u64)a + b + CF; CF = (u32)(s >> 32); return (u32)s;
}
static inline u32 addc(u32 a, u32 b) { return (u32)((u64)a + b + CF); }
static inline u32 sub_cc(u32 a, u32 b) { u32 r = a - b; CF = a < b; return r; }
static inline u32 subc_cc(u32 a, u32 b) {
  u32 r = a - b - CF; CF = (u64)a < (u64)b + CF; return r;
}
static inline u32 subc(u32 a, u32 b) { return a - b - CF; }
static inline u64 mad_wide(u32 a, u32 b, u64 cc) { return (u64)a * b + cc; }
static inline u32 __funnelshift_r(u32 lo, u32 hi, u32 n) {
  return n == 0 ? lo : (lo >> n) | (hi << (32 - n));
}
static inline int __any_sync(u32, int p) { return p; }
static inline u32 __activemask() { return 1; }
static inline u32 __funnelshift_l(u32 a, u32 b, u32 n) { return (a << n) | (b >> (32 - n)); }
static inline int __clzll(long long x) { return __builtin_clzll((unsigned long long)x); }
static inline u64 atomicAdd(u64* p, u64 v) { u64 o = *p; *p += v; return o; }

#include RENDERED

static std::vector<u32> limbs_in(std::istringstream& in) {
  std::vector<u32> v(64);
  for (auto& x : v) { std::string t; in >> t; x = (u32)std::stoul(t, nullptr, 16); }
  return v;
}
static u64 hex_in(std::istringstream& in) { std::string t; in >> t; return std::stoull(t, 0, 16); }
static void print_number(const u32* ys, int batch, int n) {
  for (int j = 63; j >= 0; --j) printf("%08x", ys[(u64)j * batch + n]);
  printf("\n");
}

int main() {
  std::string line;
  while (std::getline(std::cin, line)) {
    std::istringstream in(line);
    std::string cmd;
    in >> cmd;
    if (cmd == "setup") {
      auto m = limbs_in(in);
      u32 mp = (u32)hex_in(in);
      auto base = limbs_in(in), step = limbs_in(in);
      for (int j = 0; j < 64; ++j) { c_m[j] = m[j]; c_base[j] = base[j]; c_step[j] = step[j]; }
      c_mprime = mp;
#ifdef PC_MUL_R28
    } else if (cmd == "setup28") {  // m28 y28 b28 (74 hex limbs each) mp28
      std::vector<u32> v[3];
      for (auto& q : v) {
        q.resize(74);
        for (auto& x : q) { std::string t; in >> t; x = (u32)std::stoul(t, nullptr, 16); }
      }
      for (int j = 0; j < 74; ++j) { c_m28[j] = v[0][j]; c_y28[j] = v[1][j]; c_b28[j] = v[2][j]; }
      c_mp28 = (u32)hex_in(in);
    } else if (cmd == "step") {  // x <- the chain step applied to x (one multiplication)
      auto y = limbs_in(in);
      u32 x[64];
      for (int j = 0; j < 64; ++j) x[j] = y[j];
      pc_mul28(x, Y28Step());
      print_number(x, 1, 0);
#elif defined(PC_MUL_SHOUP)
    } else if (cmd == "setups") {  // w, w' (64 hex limbs each)
      auto w = limbs_in(in), wq = limbs_in(in);
      for (int j = 0; j < 64; ++j) { c_ws[j] = w[j]; c_wq[j] = wq[j]; }
      for (int j = 0; j < 65; ++j) { std::string t; in >> t; c_np[j] = (u32)std::stoul(t, nullptr, 16); }
    } else if (cmd == "step") {
      auto y = limbs_in(in);
      u32 x[64];
      for (int j = 0; j < 64; ++j) x[j] = y[j];
      pc_mul_shoup(x);
      print_number(x, 1, 0);
#elif defined(PC_MUL_EO)
    } else if (cmd == "step") {
      auto y = limbs_in(in);
      u32 x[64];
      for (int j = 0; j < 64; ++j) x[j] = y[j];
      pc_mont_eo(x, Y32Step());
      print_number(x, 1, 0);
#else
    } else if (cmd == "step") {
      auto y = limbs_in(in);
      u32 x[64];
      for (int j = 0; j < 64; ++j) x[j] = y[j];
      pc_montmul(x, c_step);
      pc_reduce(x);
      print_number(x, 1, 0);
#endif
    } else if (cmd == "sha") {
      auto y = limbs_in(in);
      u32 x[64], out[5];
      for (int j = 0; j < 64; ++j) x[j] = y[j];
      pc_sha1(x, out);
      printf("%x %x %x %x %x\n", out[0], out[1], out[2], out[3], out[4]);
    } else if (cmd == "pow") {
      u64 b = hex_in(in);
      u32 ys[64];
      pc_pow_body(0, ys, 1, b, 1, 1, 0);
      print_number(ys, 1, 0);
    } else if (cmd == "powat") {
      int n = (int)hex_in(in);
      u64 base = hex_in(in), su = hex_in(in);
      u32 split = (u32)hex_in(in);
      u64 k0 = hex_in(in);
      std::vector<u32> ys((u64)64 * (n + 1));
      pc_pow_body(n, ys.data(), n + 1, base, su, split, k0);
      print_number(ys.data(), n + 1, n);
    } else if (cmd == "chain") {
      int batch = (int)hex_in(in);
      u64 t0 = hex_in(in);
      u32 steps = (u32)hex_in(in);
      u64 lowmask = hex_in(in), fmask = hex_in(in);
      size_t nb = hex_in(in);
      std::vector<u32> bitmap(nb);
      for (auto& w : bitmap) w = (u32)hex_in(in);
      size_t nl = hex_in(in);
      std::vector<u64> lows(nl);
      for (auto& w : lows) w = hex_in(in);
      u32 fshift = (u32)hex_in(in);
      size_t nf = hex_in(in);
      std::vector<u32> fence(nf);
      for (auto& w : fence) w = (u32)hex_in(in);
      std::vector<u32> ys((u64)64 * batch);
      for (int c = 0; c < batch; ++c) {
        auto y = limbs_in(in);
        for (int j = 0; j < 64; ++j) ys[(u64)j * batch + c] = y[j];
      }
      const u32 cap = 1u << 16;
      u64 count = 0;
      std::vector<u32> hc(cap), hh((size_t)cap * 5);
      std::vector<u64> hs(cap);
      u32 acc[5] = {0, 0, 0, 0, 0};
      for (int c = 0; c < batch; ++c)
        pc_chain_body(c, ys.data(), batch, t0, steps, bitmap.data(), lows.data(), (u32)nl,
                      fence.data(), fshift, lowmask, fmask, &count, hc.data(), hs.data(),
                      hh.data(), cap, acc);
      printf("xor %x %x %x %x %x\n", acc[0], acc[1], acc[2], acc[3], acc[4]);
      for (u64 i = 0; i < count && i < cap; ++i)
        printf("hit %x %llx %x %x %x %x %x\n", hc[i], hs[i], hh[i * 5], hh[i * 5 + 1],
               hh[i * 5 + 2], hh[i * 5 + 3], hh[i * 5 + 4]);
      for (int c = 0; c < batch; ++c) { printf("y "); print_number(ys.data(), batch, c); }
    }
  }
  return 0;
}
