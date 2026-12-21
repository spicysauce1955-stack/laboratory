// sha1pow.cu -- SHA-1 over 2048-bit numbers whose low 64 bits are a nonce.
//
// A direct transcription of sha1_midstate.hash_words (read that first). Compiled at start-up by
// NVRTC through cupy.RawModule for the device's own sm_XY. The host prepends #defines made by
// gpu_sha1.build_source from sha1_midstate.precompute, so every per-run constant is a literal
// and the compiler folds whatever depends only on them:
//   MID0..MID4   SHA-1 state after blocks 0..2 (bytes 0..191 of the number)
//   S14A..S14E   (a..e) after rounds 0..13 of block 3 (they read only W0..W13)
//   W00..W13     block 3's constant message words (bytes 192..247)
// Block 4 is the constant padding block (0x80, zeros, bit length 2048), so its whole message
// schedule folds to constants as well.
//
// The hash function (sha1pow_hash) also builds as host C++ (tests/test_cuda_host.py defines
// __device__/__forceinline__/__funnelshift_l and checks it against hashlib on the CPU); the
// kernels are compiled only by a CUDA compiler (__CUDACC__).

#ifndef MID0
#error "sha1pow.cu needs the per-run #defines from gpu_sha1.build_source"
#endif

#define SHA1POW_ROTL(x, n) __funnelshift_l((x), (x), (n))

#define SHA1POW_K0 0x5A827999u
#define SHA1POW_K1 0x6ED9EBA1u
#define SHA1POW_K2 0x8F1BBCDCu
#define SHA1POW_K3 0xCA62C1D6u

// sha1_midstate.rounds: rounds T0..79 on (a..e) with the 16-word circular schedule w, where
// w[t & 15] holds W[t-16] when round t >= 16 needs it.
template <int T0>
__device__ __forceinline__ void sha1pow_rounds(
    unsigned int& a, unsigned int& b, unsigned int& c, unsigned int& d, unsigned int& e,
    unsigned int w[16])
{
#pragma unroll
    for (int t = T0; t < 80; ++t) {
        unsigned int wt;
        if (t < 16) {
            wt = w[t];
        } else {  // sha1_midstate.schedule
            wt = SHA1POW_ROTL(w[(t - 3) & 15] ^ w[(t - 8) & 15] ^ w[(t - 14) & 15] ^ w[t & 15], 1);
            w[t & 15] = wt;
        }
        unsigned int f, k;
        if (t < 20) {
            f = d ^ (b & (c ^ d));  // Ch
            k = SHA1POW_K0;
        } else if (t < 40) {
            f = b ^ c ^ d;  // Parity
            k = SHA1POW_K1;
        } else if (t < 60) {
            f = (b & c) | (d & (b | c));  // Maj
            k = SHA1POW_K2;
        } else {
            f = b ^ c ^ d;  // Parity
            k = SHA1POW_K3;
        }
        unsigned int tmp = SHA1POW_ROTL(a, 5) + f + e + k + wt;
        e = d;
        d = c;
        c = SHA1POW_ROTL(b, 30);
        b = a;
        a = tmp;
    }
}

// sha1_midstate.hash_words: the five digest words of SHA-1(prefix || nonce, 8 bytes BE).
__device__ __forceinline__ void sha1pow_hash(unsigned long long nonce, unsigned int out[5])
{
    // block 3, rounds 14..79 from the precomputed state14
    unsigned int w[16] = {W00, W01, W02, W03, W04, W05, W06, W07, W08, W09, W10, W11, W12, W13,
                          (unsigned int)(nonce >> 32), (unsigned int)(nonce & 0xFFFFFFFFull)};
    unsigned int a = S14A, b = S14B, c = S14C, d = S14D, e = S14E;
    sha1pow_rounds<14>(a, b, c, d, e, w);
    const unsigned int h0 = MID0 + a, h1 = MID1 + b, h2 = MID2 + c, h3 = MID3 + d,
                       h4 = MID4 + e;
    // block 4: the constant padding of a 256-byte message (sha1_midstate.PAD_WORDS)
    unsigned int p[16] = {0x80000000u, 0u, 0u, 0u, 0u, 0u, 0u, 0u,
                          0u, 0u, 0u, 0u, 0u, 0u, 0u, 2048u};
    a = h0; b = h1; c = h2; d = h3; e = h4;
    sha1pow_rounds<0>(a, b, c, d, e, p);
    out[0] = h0 + a;
    out[1] = h1 + b;
    out[2] = h2 + c;
    out[3] = h3 + d;
    out[4] = h4 + e;
}

#ifdef __CUDACC__

// Scan nonces [start, start + count), grid-stride (each thread takes many). A hit -- the last
// zero_bytes bytes of the digest zero, i.e. (out[3] & m3) == 0 and (out[4] & m4) == 0 -- takes a
// slot with atomicAdd on the 64-bit hit_count; the first hit_cap slots store nonce + digest, the
// rest are only counted. Every digest is XORed into xor_acc[5] (the task's commitment): per
// thread in registers, then a warp reduction and one atomicXor per word per warp. Call with
// blockDim a multiple of 32 (every lane reaches the shuffles).
extern "C" __global__ void sha1pow_scan(
    unsigned long long start, unsigned long long count, unsigned int m3, unsigned int m4,
    unsigned long long* hit_count, unsigned long long* hit_nonce, unsigned int* hit_digest,
    unsigned int hit_cap, unsigned int* xor_acc)
{
    const unsigned long long stride = (unsigned long long)gridDim.x * blockDim.x;
    unsigned int x0 = 0, x1 = 0, x2 = 0, x3 = 0, x4 = 0;
    for (unsigned long long i = (unsigned long long)blockIdx.x * blockDim.x + threadIdx.x;
         i < count; i += stride) {
        const unsigned long long nonce = start + i;
        unsigned int dg[5];
        sha1pow_hash(nonce, dg);
        x0 ^= dg[0];
        x1 ^= dg[1];
        x2 ^= dg[2];
        x3 ^= dg[3];
        x4 ^= dg[4];
        if (((dg[3] & m3) | (dg[4] & m4)) == 0u) {
            const unsigned long long slot = atomicAdd(hit_count, 1ull);
            if (slot < hit_cap) {
                hit_nonce[slot] = nonce;
#pragma unroll
                for (int j = 0; j < 5; ++j) hit_digest[slot * 5 + j] = dg[j];
            }
        }
    }
#pragma unroll
    for (int off = 16; off > 0; off >>= 1) {
        x0 ^= __shfl_xor_sync(0xFFFFFFFFu, x0, off);
        x1 ^= __shfl_xor_sync(0xFFFFFFFFu, x1, off);
        x2 ^= __shfl_xor_sync(0xFFFFFFFFu, x2, off);
        x3 ^= __shfl_xor_sync(0xFFFFFFFFu, x3, off);
        x4 ^= __shfl_xor_sync(0xFFFFFFFFu, x4, off);
    }
    if ((threadIdx.x & 31u) == 0u) {
        atomicXor(&xor_acc[0], x0);
        atomicXor(&xor_acc[1], x1);
        atomicXor(&xor_acc[2], x2);
        atomicXor(&xor_acc[3], x3);
        atomicXor(&xor_acc[4], x4);
    }
}

// The commit-then-sample digests: the same sha1pow_hash for each nonce in nonces[0..n).
extern "C" __global__ void sha1pow_sample(
    const unsigned long long* nonces, unsigned int n, unsigned int* out)
{
    const unsigned int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i < n) {
        unsigned int dg[5];
        sha1pow_hash(nonces[i], dg);
#pragma unroll
        for (int j = 0; j < 5; ++j) out[i * 5 + j] = dg[j];
    }
}

#endif  // __CUDACC__
