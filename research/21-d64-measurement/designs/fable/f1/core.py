"""Number formatting and the record of which fact was printed where."""
from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal

import facts

USED: dict[tuple[str, str], str] = {}
C40 = 2.0**40 / 1e12
MINUS = "−"


def _n(x: float, d: int) -> str:
    q = Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-d), rounding=ROUND_HALF_UP)
    s = f"{q:,.{d}f}"
    if float(s.replace(",", "")) == 0:
        s = s.lstrip("-")
    return s.replace("-", MINUS)


def pow2(x: float, d: int = 2) -> str:
    return f"2<sup>{_n(x, d)}</sup>"


def pval(p: float) -> str:
    if p >= 0.0995:
        return _n(p, 2)
    if p >= 0.00995:
        return _n(p, 3)
    e = math.floor(math.log10(p))
    m = p / 10**e
    if round(m, 1) >= 10:
        m, e = m / 10, e + 1
    return f"{m:.1f}&nbsp;×&nbsp;10<sup>{MINUS if e < 0 else ''}{abs(e)}</sup>"


def fmt(v, f: str) -> str:
    """Format a value. Formats: i, 0..4, s2/s3, e/e1/e3 (v is a log2 -> 2^x), t/t1 (tries -> 2^x), g (G tries/s -> 2^x),
    lt/lt1/lg (the same, exponent only), c (USD per 1e12 tries -> per 2^40), u0/u2/u3 (USD), pct0..2, apct0/1 (absolute),
    p (p-value), sci (m x 10^e), raw."""
    if f == "raw":
        return str(v)
    if v is None:
        raise ValueError("no value")
    v = float(v)
    if f == "i":
        return _n(round(v), 0)
    if f in ("0", "1", "2", "3", "4"):
        return _n(v, int(f))
    if f in ("s2", "s3"):
        sig = int(f[1])
        d = max(0, sig - 1 - int(math.floor(math.log10(abs(v))))) if v else 0
        return _n(v, d)
    if f in ("e", "e1", "e3"):
        return pow2(v, {"e": 2, "e1": 1, "e3": 3}[f])
    if f in ("t", "t1"):
        return pow2(math.log2(v), 2 if f == "t" else 1)
    if f == "g":
        return pow2(math.log2(v * 1e9), 2)
    if f == "c":
        return _n(v * C40, 3)
    if f in ("u0", "u2", "u3"):
        return "$" + _n(v, int(f[1]))
    if f in ("pct0", "pct1", "pct2"):
        return _n(100 * v, int(f[3])) + "%"
    if f in ("apct0", "apct1"):
        return _n(100 * abs(v), int(f[4])) + "%"
    if f in ("lt", "lt1"):
        return _n(math.log2(v), 2 if f == "lt" else 1)
    if f == "lg":
        return _n(math.log2(v * 1e9), 2)
    if f == "sci":
        e = math.floor(math.log10(abs(v)))
        return f"{_n(v / 10**e, 3)}&nbsp;×&nbsp;10<sup>{MINUS if e < 0 else ''}{abs(e)}</sup>"
    if f == "p":
        return pval(v)
    raise ValueError("unknown format " + f)


def fx(fid: str, f: str = "i", part: str = "value") -> str:
    """Format a registered fact (or its lo/hi bound) and record the use."""
    if fid not in facts.FACTS:
        raise KeyError("unknown fact: " + fid)
    rec = facts.FACTS[fid]
    v = rec.get(part) if part != "value" else rec["value"]
    if v is None:
        raise KeyError(f"fact {fid} has no {part}")
    s = fmt(v, f)
    USED[(fid, f if part == "value" else part + ":" + f)] = s
    return s


def ci(fid: str, f: str, sep: str = " to ") -> str:
    return fx(fid, f, "lo") + sep + fx(fid, f, "hi")
