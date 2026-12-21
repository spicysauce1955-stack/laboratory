"""Pure-Python reference of the GPU kernel's SHA-1 algorithm. Standard library only.

A message is a 256-byte (2048-bit) big-endian number whose first 248 bytes are fixed per run and
whose last 8 bytes are a 64-bit nonce. SHA-1 of 256 bytes is five 64-byte compressions:

* blocks 0..2 (bytes 0..191) are constant: their result, the **midstate**, is computed once;
* block 3 (bytes 192..255) holds message words W0..W13 (constant, bytes 192..247) and W14, W15
  (the nonce's high and low 32 bits). Rounds 0..13 read only W0..W13, so the state after them
  (``state14``) is constant too and is computed once as well;
* block 4 is the padding: 0x80, zeros, then the 64-bit bit length 2048. Every word is a literal,
  so its whole message schedule is a compile-time constant on the GPU.

Per nonce the kernel therefore runs rounds 14..79 of block 3 and rounds 0..79 of block 4.
``sha1pow.cu`` is a direct transcription of :func:`hash_nonce`; :func:`precompute` is what the
host feeds it (as ``#define``s, see ``gpu_sha1.build_source``). Tests prove this equals
``hashlib.sha1`` on many nonces, and the C++ host build of ``sha1pow.cu`` equals it in turn.
"""

from __future__ import annotations

from dataclasses import dataclass

MASK = 0xFFFFFFFF
H_INIT = (0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0)
K = (0x5A827999, 0x6ED9EBA1, 0x8F1BBCDC, 0xCA62C1D6)
NUMBER_BYTES = 256  # 2048 bits
NONCE_BYTES = 8
PREFIX_BYTES = NUMBER_BYTES - NONCE_BYTES  # 248: the constant part of every number
MIDSTATE_BLOCKS = 3  # blocks 0..2 = bytes 0..191
CONST_ROUNDS = 14  # rounds 0..13 of block 3 read only W0..W13
# Block 4 = SHA-1 padding of a 256-byte message: 0x80, 55 zero bytes, length 2048 bits (64-bit BE).
PAD_WORDS = (0x80000000,) + (0,) * 14 + (NUMBER_BYTES * 8,)


def rotl(x: int, n: int) -> int:
    return ((x << n) | (x >> (32 - n))) & MASK


def words(block: bytes) -> list[int]:
    """A 64-byte block as 16 big-endian 32-bit words."""
    if len(block) != 64:
        raise ValueError("a SHA-1 block is 64 bytes")
    return [int.from_bytes(block[i : i + 4], "big") for i in range(0, 64, 4)]


def schedule(w16: list[int] | tuple[int, ...]) -> list[int]:
    """W0..W79: W[t] = rotl1(W[t-3] ^ W[t-8] ^ W[t-14] ^ W[t-16]) for t >= 16."""
    w = list(w16)
    for t in range(16, 80):
        w.append(rotl(w[t - 3] ^ w[t - 8] ^ w[t - 14] ^ w[t - 16], 1))
    return w


State = tuple[int, int, int, int, int]


def rounds(state: State, w: list[int], t0: int, t1: int) -> State:
    """SHA-1 rounds t0..t1-1 on (a, b, c, d, e) with the expanded schedule ``w``."""
    a, b, c, d, e = state
    for t in range(t0, t1):
        if t < 20:
            f, k = d ^ (b & (c ^ d)), K[0]  # Ch
        elif t < 40:
            f, k = b ^ c ^ d, K[1]  # Parity
        elif t < 60:
            f, k = (b & c) | (d & (b | c)), K[2]  # Maj
        else:
            f, k = b ^ c ^ d, K[3]  # Parity
        tmp = (rotl(a, 5) + f + e + k + w[t]) & MASK
        a, b, c, d, e = tmp, a, rotl(b, 30), c, d
    return a, b, c, d, e


def add(h: State, s: State) -> State:
    return tuple((x + y) & MASK for x, y in zip(h, s, strict=True))  # type: ignore[return-value]


def compress(h: State, block: bytes) -> State:
    return add(h, rounds(h, schedule(words(block)), 0, 80))


@dataclass(frozen=True)
class Precomp:
    """Everything per-nonce hashing needs that does not depend on the nonce."""

    mid: State  # SHA-1 state after blocks 0..2
    w: tuple[int, ...]  # W0..W13 of block 3
    state14: State  # (a..e) after rounds 0..13 of block 3, starting from ``mid``


def precompute(prefix: bytes) -> Precomp:
    """``prefix`` = the 248 constant bytes of every number (``derive_prefix``)."""
    if len(prefix) != PREFIX_BYTES:
        raise ValueError(f"prefix must be {PREFIX_BYTES} bytes")
    h: State = H_INIT
    for i in range(MIDSTATE_BLOCKS):
        h = compress(h, prefix[64 * i : 64 * (i + 1)])
    w = tuple(words(prefix[192:248] + bytes(8))[:CONST_ROUNDS])
    # rounds 0..13 read schedule entries 0..13 only, which are the message words themselves
    s14 = rounds(h, list(w), 0, CONST_ROUNDS)
    return Precomp(mid=h, w=w, state14=s14)


def hash_words(pre: Precomp, nonce: int) -> State:
    """The five digest words of SHA-1(prefix || nonce as 8 big-endian bytes)."""
    w = schedule([*pre.w, (nonce >> 32) & MASK, nonce & MASK])
    h = add(pre.mid, rounds(pre.state14, w, CONST_ROUNDS, 80))  # block 3, rounds 14..79
    return add(h, rounds(h, schedule(PAD_WORDS), 0, 80))  # block 4: constant padding


def hash_nonce(pre: Precomp, nonce: int) -> bytes:
    if not 0 <= nonce < 1 << 64:
        raise ValueError("nonce must be a 64-bit unsigned integer")
    return b"".join(x.to_bytes(4, "big") for x in hash_words(pre, nonce))
