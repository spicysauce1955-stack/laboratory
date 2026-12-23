#!/usr/bin/env python3
"""Turn measure-mode powchain run directories into tidy CSVs, PNG figures and a summary
(spec docs/superpowers/specs/2026-12-22-powchain-d64-measurement-design.md, plan Task 5).

    python scripts/powchain_measure.py RUN_DIR [RUN_DIR ...] --out DIR [--label NAME]

Pure read of each run directory: ``manifest.json``, ``fleet_state.json``, ``fleet_spec.json``,
``fleet_decisions.jsonl``, ``fleet_loop.log``, ``live/state.json`` and ``live/log.jsonl`` (the
``call`` lines' ``ids``, ``payloads``, ``machines``, ``read_at``, ``received_at`` and the
``seen`` lines). No network. The tables need only the standard library; the figures need
matplotlib and are skipped (and said so in ``summary.json``) without it. A file that is missing
or unreadable is named in ``summary.json``'s ``problems`` and the numbers that needed it are left
empty; the script never raises on a partial run. Exit 2 when a RUN_DIR is not a directory.

**Units are powers of two for work:** tries as 2^x (``log2_*`` columns), rates as 2^x tries/s,
money as $ per 2^40 tries. A stat line's own exact count stays in ``stat_lines.csv``'s ``tries``.

**Every number carries its kind** -- in the ``kind`` column (setups.csv, scaling.csv), in a
``*_kind`` column where it varies by row, in ``summary.json``'s ``columns`` record for the wide
tables, and as ``{"value", "kind", ...}`` records in ``summary.json``:

* ``measured``: read from the run's files as the lab or a worker recorded it (a setting, a count,
  a time, a price the provider billed), or a sum, median or percentile of such values;
* ``derived``: computed by a formula from measured values (rates, expected matches, ratios and
  their intervals, $ per 2^40 tries, efficiency);
* ``estimated``: a stand-in where the files lack the value (a Vast machine's offer x 1.10 when
  no billed price was seen, R39, another provider's offer as it is; the run's end for a machine
  with no end; 0 for a machine that ended before it was rented; this run's own median machine
  as the single-machine rate when the inputs hold no one-machine run of the same card, vendor,
  K and D), and every number using one;
* ``assumed``: a stated assumption the files cannot check -- the billing tail after a machine
  ends (Salad 1,860 s, unmeasured: Salad has no spend API; Vast 600 s, the lab's rule R37) and
  Salad's batch list price taken as what Salad bills (spec 8a) -- and every number using one.

Definitions:

* **Stat lines** are the ``type == "stat"`` payloads of the log's call lines, each message once:
  (task, attempt, seq) + the payload's digest, computed as the lab computes it (so a repeated
  line, with or without digests, adds nothing). A line the referee judged ``invalid`` is listed
  and counts for nothing. A line's matches are ``matches_n`` (``owners`` in search mode); a
  line with neither keeps its tries (rates, cost) and is left out of observed and expected.
* **Sustained tries/s** of a machine: the median, over its stat lines after the first two of
  each attempt (table build and warm-up), of ``tries / dt``, dt the gap to the attempt's
  previous stat line, counted or not, on the worker's own clock (``t``; lines put back in the
  worker's order). A gap over epochs x rotate_s + max(10 s, 2 x launch_s) (a line missing) gives no rate.
* **Expected matches** = tries x K / 2^D, K = N x M the run's key count (group sizes drawn as
  experiments/powchain/derive.py draws them). The observed/expected ratio's interval is the exact
  (Garwood) Poisson 95% interval of the observed count over the expected one.
* **Intervals over machines** are 95% percentile bootstraps (4,000 resamples, seeded per row).
* **Cost bases**, each in $ per 2^40 tries: *in-task* = a machine's $/h over its sustained
  tries/s (median over machines); *all rented* = the machines' $/h x rented time (rent to end,
  dead launches included) over the tries they searched (machines with no price or no times are
  left out, and named); *+ k x tail* adds k x each machine's tail at its $/h, k = 1, 2 (k = 0 is
  all rented) -- only where every machine's provider has an assumed tail (Salad, Vast), else no
  value, said why. Matches per $ = (K / 2^D) x tries per $ on a basis.
* **matches(t)**: cumulative counts against minutes since the run started, on the loop's clock
  (``received_at``), with the central 95% Poisson band of the expected count. The time-rescaling
  check bins the run in rescaled time (cumulative expected matches) into equal bins and tests the
  observed counts against the expected shape (chi-square, df = bins - 1).
* **Scaling** (loop clock): the steady minutes are the whole minutes from the first one in which
  90% of the most "warm" machines (alive, i.e. ready and not ended, and past their third line)
  are warm, in which at least 90% of the run's most machines are alive, the first and last
  minute with lines left out -- so a late replacement's warm-up counts as running cost, not as
  a longer ramp. Aggregate tries/s = a minute's received tries over 60 s (median over steady
  minutes, the tries of the machines alive all through the minute only); efficiency = aggregate
  / the sum over those machines of their single-machine rate (= n x single for one card),
  median over steady minutes. A single-machine rate is the sustained rate of a run among the
  inputs that rented exactly one machine of the same card, vendor, K and D; without one, the
  run's own median machine stands in, and the row is ``estimated`` with its ``reason``. Up
  latency = the referee call minus the worker's read of the line, each message once (negative
  samples left out and counted); down = the ``seen`` lines' publish-to-worker times. Pass p50
  and max are the lab's own (manifest ``fleet.live.pass_s``); pass p95 is not kept anywhere.
  Tick p50/p95 per kind come from ``fleet_loop.log``'s ``[tick] n=<int>
  kind=<scheduled|handoff> s=<float> machines=<int>`` lines (ruling R-M3); a log without them
  leaves those rows empty, said so.
* **Checks** (``checks.csv``, counts in ``summary.json`` ``runs[].checks`` and ``problems``;
  flags only, nothing is filtered): per task with a ``tasks/<task>/result.json``, the sum of its
  counted lines' ``matches_n`` against ``len(result.matches)`` (a task whose seq restarts within an
  attempt has several passes; the last is named); listed hit records ``(epoch, b, i, j)`` unique
  across the run (``[b, i, j]``: b the searched counter value, i the group 1..N, j the entry in the
  group 1..M_i; ``[e, b, i, j]`` on a multi-epoch line); the Poisson fit of per-line ``matches_n``
  to tries x K / 2^D: Pearson dispersion, conditional on the run's total (df = lines - 1; isolates
  dispersion; the run flag) and unconditional (means taken as known; also raised by a rate that is
  off), each standardised with its exact variance (a chi-square reference would assume 2 per term,
  Poisson gives 2 + 1/lambda) on a normal tail, both tails; and each line's exact two-sided
  Poisson p (2 x the nearer tail), Sidak-adjusted over the run's lines.
* **Solved groups** (``solved_groups_t.csv``): a group is solved at its first listed hit. Expected
  = sum over groups of 1 - exp(-tries x M_g / 2^D) (the drawn sizes when key_seed is known, else
  the mean M, said so); band = 1.96 sd, variance sum p_g (1 - p_g) (independent Bernoullis). A line
  with matches_n above its listed records hit the 40-record cap: observed is a lower bound from it
  on (``lower_bound``); ``s_since_run_start`` counts from ``run.t0`` like matches_t. setups.csv
  carries the run-level rows under card/vendor ``run``; the ``all`` rows are the machines pooled
  and repeat the sole setup when a run has one.
* **Figures are drawn last**, after the CSVs and ``summary.json`` are written; a renderer failure
  is recorded under ``problems`` and never stops the tables.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import re
import statistics
import sys
import zlib
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

KINDS = ("measured", "derived", "estimated", "assumed")
_RANK = {k: i for i, k in enumerate(KINDS)}
TAIL_S = {"salad": 1860.0, "vast": 600.0}
TAIL_NOTE = {
    "salad": "assumed: when Salad stops billing after a delete is unmeasured (Salad has no spend "
             "API); 900 s + 960 s, the lab's own provisional figure",
    "vast": "assumed: the lab rule R37 (a 10 min billing tail per machine)",
}
UNSEEN_DPH_FACTOR = 1.10  # R39: an offer's price x 1.10 until a listing shows the billed one
WARMUP_LINES = 2
BOOT_B = 4000
GAP_SLACK_S = 10.0
#: R-M3: the loop's one line per tick in fleet_loop.log
TICK_RE = re.compile(r"\[tick\] n=(\d+) kind=(scheduled|handoff) s=([0-9]+(?:\.[0-9]*)?"
                     r"(?:[eE][-+]?[0-9]+)?) machines=(\d+)\b")
TICK_KINDS = ("scheduled", "handoff")
STEADY_FRAC = 0.9
P40 = 2.0**40
TRIES_UNIT, RATE_UNIT, USD_UNIT = "2^x tries", "2^x tries/s", "$ per 2^40 tries"
MPU_UNIT = "matches/$ (expected, at the run's D)"
COST_BASES = ("in_task", "all_rented", "all_rented_tail_k1", "all_rented_tail_k2")


# --- small helpers -------------------------------------------------------------------------------


def weakest(*kinds: str) -> str:
    """The least certain of ``kinds`` (measured < derived < estimated < assumed)."""
    return max(kinds, key=_RANK.__getitem__)


def derived(*kinds: str) -> str:
    """The kind of a number computed from numbers of ``kinds``."""
    return weakest("derived", *kinds)


def ts(v: object) -> float | None:
    """An ISO time (``Z`` or an offset) or unix seconds -> unix seconds; None if neither."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    return None


def num(v: object) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def log2(x: float | None) -> float | None:
    return math.log2(x) if x is not None and x > 0 and math.isfinite(x) else None


def median(xs: Iterable[float | None]) -> float | None:
    v = [x for x in xs if x is not None]
    return statistics.median(v) if v else None


def percentile(xs: list[float], q: float) -> float | None:
    """Linear interpolation between closest ranks (numpy's default); ``inf`` stays ``inf``."""
    v = sorted(xs)
    if not v:
        return None
    pos = (len(v) - 1) * q / 100.0
    i = int(math.floor(pos))
    frac = pos - i
    if i + 1 >= len(v) or frac == 0:
        return v[i]
    a, b = v[i], v[i + 1]
    if math.isinf(a) or math.isinf(b):
        return b
    return a + (b - a) * frac


def _rng(*parts: object) -> random.Random:
    return random.Random(zlib.crc32("|".join(map(str, parts)).encode()))


def bootstrap(items: list[Any], stat: Callable[[list[Any]], float | None], rng: random.Random,
              b: int = BOOT_B) -> tuple[float | None, float | None]:
    """95% percentile bootstrap interval of ``stat`` over ``items`` resampled with replacement
    (a resample whose statistic is undefined is left out)."""
    if not items:
        return None, None
    vals = [s for s in (stat(rng.choices(items, k=len(items))) for _ in range(b))
            if s is not None]
    return percentile(vals, 2.5), percentile(vals, 97.5)


# --- exact Poisson / gamma -----------------------------------------------------------------------


def _gamma_prefactor(a: float, x: float) -> float:
    return math.exp(-x + a * math.log(x) - math.lgamma(a))


def _gamma_p_series(a: float, x: float) -> float:
    ap, s = a, 1.0 / a
    d = s
    for _ in range(1_000_000):
        ap += 1.0
        d *= x / ap
        s += d
        if abs(d) < abs(s) * 1e-16:
            break
    return s * _gamma_prefactor(a, x)


def _gamma_q_cf(a: float, x: float) -> float:
    tiny = 1e-300
    b = x + 1.0 - a
    c, d = 1.0 / tiny, 1.0 / b
    h = d
    for i in range(1, 1_000_000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = tiny if abs(d) < tiny else d
        c = b + an / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-16:
            break
    return h * _gamma_prefactor(a, x)


def gamma_p(a: float, x: float) -> float:
    """The regularized lower incomplete gamma function P(a, x)."""
    if x <= 0:
        return 0.0
    return _gamma_p_series(a, x) if x < a + 1.0 else 1.0 - _gamma_q_cf(a, x)


def gamma_q(a: float, x: float) -> float:
    """The regularized upper incomplete gamma function Q(a, x) = 1 - P(a, x)."""
    if x <= 0:
        return 1.0
    return 1.0 - _gamma_p_series(a, x) if x < a + 1.0 else _gamma_q_cf(a, x)


def gamma_ppf(a: float, p: float) -> float:
    """x with P(a, x) = p (bisection to double precision)."""
    lo, hi = 0.0, a + 20.0 * math.sqrt(a) + 40.0
    while gamma_p(a, hi) < p:
        hi *= 2.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if gamma_p(a, mid) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo <= 1e-15 * hi:
            break
    return (lo + hi) / 2.0


def poisson_ci(k: int, conf: float = 0.95) -> tuple[float, float]:
    """The exact (Garwood) two-sided interval for a Poisson mean given ``k`` counts."""
    alpha = 1.0 - conf
    lo = gamma_ppf(k, alpha / 2.0) if k > 0 else 0.0
    return lo, gamma_ppf(k + 1, 1.0 - alpha / 2.0)


def poisson_cdf(k: int, lam: float) -> float:
    return 1.0 if lam <= 0 else gamma_q(k + 1, lam)


def poisson_quantile(lam: float, q: float) -> int:
    """The smallest k with P(X <= k) >= q for X ~ Poisson(lam)."""
    if lam <= 0:
        return 0
    z = statistics.NormalDist().inv_cdf(min(max(q, 1e-12), 1 - 1e-12))
    k = max(0, int(math.floor(lam + z * math.sqrt(lam))))
    while poisson_cdf(k, lam) < q:
        k += 1
    while k > 0 and poisson_cdf(k - 1, lam) >= q:
        k -= 1
    return k


def chi2_sf(x: float, df: int) -> float:
    return gamma_q(df / 2.0, x / 2.0)


def parse_group_size(spec: str) -> tuple[int, int]:
    """``"M"`` -> (M, M); ``"lo-hi"`` -> (lo, hi) (experiments/powchain/derive.py)."""
    lo_s, sep, hi_s = str(spec).strip().partition("-")
    lo = int(lo_s, 10)
    hi = int(hi_s, 10) if sep else lo
    if lo < 1 or hi < lo:
        raise ValueError(f"group size must be M or lo-hi with 1 <= lo <= hi, got {spec!r}")
    return lo, hi


def payload_digest(p: dict[str, Any]) -> str:
    """A payload's identity as lab.fleet.live computes it: SHA-256 of its canonical JSON."""
    return hashlib.sha256(json.dumps(p, sort_keys=True, separators=(",", ":"))
                          .encode("ascii")).hexdigest()


def group_count_k(groups: str | int, spec: str, key_seed: int) -> int:
    """K = the sum of the group sizes, as experiments/powchain/derive.py draws them (``M`` or
    ``lo-hi``; per group i: lo + SHA-256("powchain-size:<key_seed>:<i>") mod (hi - lo + 1))."""
    n = int(groups)
    lo, hi = parse_group_size(spec)
    if lo == hi:
        return n * lo
    return sum(lo + int.from_bytes(hashlib.sha256(b"powchain-size:%d:%d" % (key_seed, i))
                                   .digest()) % (hi - lo + 1) for i in range(1, n + 1))


def q(value: float | int | None, kind: str, unit: str = "", **extra: Any) -> dict[str, Any]:
    """A summary.json number with its kind; an empty value reads as kind ``missing``."""
    rec: dict[str, Any] = {"value": value, "kind": kind if value is not None else "missing"}
    if unit:
        rec["unit"] = unit
    rec.update({k: v for k, v in extra.items() if v is not None})
    return rec


# --- reading -------------------------------------------------------------------------------------


class Run:
    """One run directory as read; what could not be read is named in ``problems``."""

    def __init__(self, path: Path) -> None:
        self.dir = path
        self.problems: list[str] = []
        self.manifest = self._json("manifest.json")
        self.id = str(self.manifest.get("job_id") or path.name)
        self.state = self._json("fleet_state.json")
        self.spec = self._json("fleet_spec.json", required=False)
        self.live_state = self._json("live/state.json", required=False)
        self.decisions = self._jsonl("fleet_decisions.jsonl")
        #: the log's stat messages, up and down latency samples: one streamed pass over
        #: live/log.jsonl (a long run's log is far larger than what is kept of it)
        self.stat_msgs: list[dict[str, Any]] = []
        self.up: list[float] = []
        self.up_negative = 0  # up samples below 0 (the worker's clock ahead): left out
        self.down: list[float] = []
        self.first_call_at: float | None = None
        self._scan_log()
        self.ticks: dict[str, list[float]] = {k: [] for k in TICK_KINDS}
        self.tick_log = self._scan_ticks()
        self.params = self._params()
        self.D = self._int("difficulty")
        self.N = self._int("groups")
        self.M = self.params.get("group_size")
        self.rotate_s = float(self.params.get("rotate_s") or 30)
        self.launch_s = float(self.params.get("launch_s") or 2)
        self.K: int | None = None
        if self.N is not None and self.M is not None:
            try:
                lo, hi = parse_group_size(self.M)
            except ValueError:
                self.problems.append(f"{self.id}: group_size {self.M!r} is not M or lo-hi")
            else:
                seed = self._int("key_seed")
                if lo != hi and seed is None:
                    self.problems.append(
                        f"{self.id}: key_seed is missing, so the drawn group sizes "
                        f"({self.M}) and K cannot be known: no expected matches")
                else:
                    self.K = group_count_k(self.N, self.M, seed if seed is not None else 0)
        self.t0 = ts(self.manifest.get("started_at"))
        if self.t0 is None:
            self.t0 = self.first_call_at
        self.t_end = ts(self.manifest.get("ended_at")) or ts(self.state.get("observed_at"))

    def _rel(self, rel: str, why: str) -> None:
        self.problems.append(f"{self.dir.name}: {rel}: {why}")

    def _json(self, rel: str, required: bool = True) -> dict[str, Any]:
        path = self.dir / rel
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if required:
                self._rel(rel, "missing")
            return {}
        except (OSError, ValueError) as e:
            self._rel(rel, f"unreadable ({type(e).__name__})")
            return {}
        if not isinstance(doc, dict):
            self._rel(rel, "not a JSON object")
            return {}
        return doc

    def _jsonl(self, rel: str) -> list[dict[str, Any]]:
        path = self.dir / rel
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._rel(rel, "missing")
            return []
        except OSError as e:
            self._rel(rel, f"unreadable ({type(e).__name__})")
            return []
        out, bad = [], 0
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(rec, dict):
                out.append(rec)
            else:
                bad += 1
        if bad:
            self._rel(rel, f"{bad} line(s) skipped (not JSON objects)")
        return out

    def _scan_log(self) -> None:
        rel = "live/log.jsonl"
        try:
            f = open(self.dir / rel, encoding="utf-8")
        except FileNotFoundError:
            self._rel(rel, "missing")
            return
        except OSError as e:
            self._rel(rel, f"unreadable ({type(e).__name__})")
            return
        bad = no_payloads = 0
        seen: set[tuple[Any, ...]] = set()
        with f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    bad += 1
                    continue
                if not isinstance(rec, dict):
                    bad += 1
                elif rec.get("kind") == "seen":
                    for x in rec.get("seen") or []:
                        d = num(x[2]) if isinstance(x, list) and len(x) >= 3 else None
                        if d is not None:
                            self.down.append(d)
                elif rec.get("kind") == "call":
                    no_payloads += self._call(rec, seen)
        if bad:
            self._rel(rel, f"{bad} line(s) skipped (not JSON objects)")
        if no_payloads:
            self.problems.append(
                f"{self.id}: {no_payloads} call line(s) carry no payloads (a lab from before "
                f"payloads were logged): their stat lines cannot be read")

    def _call(self, rec: dict[str, Any], seen: set[tuple[Any, ...]]) -> int:
        """One call line: its messages' up latencies and stat payloads, each message once --
        (task, attempt, seq) + the payload's digest, computed here as the lab computes it, so a
        repeated line, with or without its digests, adds nothing. 1 when it has messages but no
        payloads (an older lab's line), else 0."""
        at = ts(rec.get("at"))
        if at is not None and (self.first_call_at is None or at < self.first_call_at):
            self.first_call_at = at
        ids = rec.get("ids") or []
        pls = rec.get("payloads")
        for i in range(len(ids) if isinstance(ids, list) else 0):
            ident = _ident(ids, i)
            if ident is None:
                continue
            p = _at(pls, i)
            digest = payload_digest(p) if isinstance(p, dict) else _at(
                rec.get("payload_sha256"), i)
            if (*ident, digest) in seen:
                continue
            seen.add((*ident, digest))
            rt = ts(_at(rec.get("read_at"), i))
            if at is not None and rt is not None:
                if at - rt >= 0:
                    self.up.append(at - rt)
                else:
                    self.up_negative += 1
            if not isinstance(p, dict) or p.get("type") != "stat":
                continue
            v = _at(rec.get("verdicts"), i)
            listed = p.pop("matches", None)  # kept as ``hits`` (<= 40 records per line)
            self.stat_msgs.append({
                "ident": ident, "machine": str(_at(rec.get("machines"), i) or "?"),
                "verdict": str(v.get("verdict")) if isinstance(v, dict) else "",
                "received_at": ts(_at(rec.get("received_at"), i)), "payload": p,
                "matches_listed": len(listed) if isinstance(listed, list) else None,
                "hits": listed if isinstance(listed, list) else None})
        return 0 if isinstance(pls, list) or not ids else 1

    def _scan_ticks(self) -> str:
        """R-M3's ``[tick] n= kind= s= machines=`` lines of fleet_loop.log into ``ticks``;
        returns why there are none ("" when there are some)."""
        try:
            f = open(self.dir / "fleet_loop.log", encoding="utf-8", errors="replace")
        except OSError as e:
            return f"fleet_loop.log could not be read ({type(e).__name__})"
        with f:
            for line in f:
                m = TICK_RE.search(line)
                if m:
                    self.ticks[m.group(2)].append(float(m.group(3)))
        return ""

    def _params(self) -> dict[str, str]:
        p = self.live_state.get("params")
        if isinstance(p, dict) and p:
            return {str(k): str(v) for k, v in p.items()}
        grid = (((self.manifest.get("run") or {}).get("resolved_config") or {}).get("grid") or {})
        out: dict[str, str] = {}
        for k, v in grid.items() if isinstance(grid, dict) else []:
            vals = v if isinstance(v, list) else [v]
            if len(vals) == 1:
                out[str(k)] = str(vals[0])
            else:
                self.problems.append(f"{self.id}: grid key {k} has {len(vals)} values: not one "
                                     f"setting")
        return out

    def _int(self, key: str) -> int | None:
        try:
            return int(self.params[key])
        except (KeyError, ValueError):
            return None

    @property
    def mode(self) -> str:
        return self.params.get("mode", "search")

    def machines(self) -> dict[str, dict[str, Any]]:
        m = self.state.get("machines")
        return {str(k): v for k, v in m.items() if isinstance(v, dict)} \
            if isinstance(m, dict) else {}


# --- per machine ---------------------------------------------------------------------------------


def machine_info(run: Run) -> dict[str, dict[str, Any]]:
    """Per rented machine: card, vendor, $/h and its kind, boot, life, tail and $."""
    destroy_reason: dict[str, str] = {}
    for d in run.decisions:
        if d.get("kind") == "destroy" and isinstance(d.get("target"), str):
            destroy_reason[d["target"]] = str(d.get("reason") or "")
    first_task: dict[str, float] = {}
    tasks = run.state.get("tasks")
    for t in tasks.values() if isinstance(tasks, dict) else []:
        for a in (t.get("attempts") or []) if isinstance(t, dict) else []:
            s = ts(a.get("started_at")) if isinstance(a, dict) else None
            mk = a.get("machine_key") if isinstance(a, dict) else None
            if s is not None and isinstance(mk, str):
                first_task[mk] = min(s, first_task.get(mk, s))
    out: dict[str, dict[str, Any]] = {}
    for key, m in sorted(run.machines().items()):
        provider = str(m.get("provider") or "vast")
        billed, offer = num(m.get("billed_dph")), num(m.get("offer_dph"))
        if provider == "salad":
            dph, dph_kind = (billed if billed else offer), "assumed"
        elif billed is not None and billed > 0:
            dph, dph_kind = billed, "measured"
        elif provider == "vast" and offer is not None:  # R39 is Vast's rule
            dph, dph_kind = offer * UNSEEN_DPH_FACTOR, "estimated"
        else:  # another provider's offer price, as it is
            dph, dph_kind = offer, "estimated"
        rented, ready, ended = ts(m.get("rented_at")), ts(m.get("ready_at")), ts(m.get("ended_at"))
        life_kind = "measured"
        if ended is None:
            ended, life_kind = run.t_end, "estimated"
        life = ended - rented if rented is not None and ended is not None else None
        if life is not None and life < 0:
            run.problems.append(f"{run.id}: {key} ended {-life:.0f} s before it was rented: its "
                                f"life is read as 0")
            life, life_kind = 0.0, "estimated"
        tail = TAIL_S.get(provider)  # only Salad's and Vast's tails are assumed
        rented_usd = dph * life / 3600 if dph is not None and life is not None else None
        no_cost = ("no $/h" if dph is None else "no rent or end time" if life is None else "")
        out[key] = {
            "machine": key, "card": str(m.get("gpu_name") or "?"), "vendor": provider,
            "interruptible": bool(m.get("interruptible")), "dph": dph, "dph_kind": dph_kind,
            "rented_at": rented, "ready_at": ready,
            "first_task_at": first_task.get(key),
            "boot_s": ready - rented if ready is not None and rented is not None else None,
            "first_task_s": (first_task[key] - rented
                             if key in first_task and rented is not None else None),
            "life_s": life, "life_kind": life_kind, "ended_at": ended,
            "end_reason": m.get("end_reason") or destroy_reason.get(key) or "",
            "rented_usd": rented_usd,
            "rented_usd_kind": derived(dph_kind, life_kind), "no_cost": no_cost,
            "tail_s": tail,
            "tail_usd": dph * tail / 3600 if dph is not None and tail is not None else None,
        }
    return out


# --- stat lines ----------------------------------------------------------------------------------


def _ident(ids: list[Any], i: int) -> tuple[str, int, int] | None:
    x = ids[i] if i < len(ids) else None
    if isinstance(x, list) and len(x) == 3:
        try:
            return str(x[0]), int(x[1]), int(x[2])
        except (TypeError, ValueError):
            return None
    return None


def _at(xs: object, i: int) -> object:
    return xs[i] if isinstance(xs, list) and i < len(xs) else None


def stat_lines(run: Run, minfo: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every stat line delivered to the referee, in log order, with its rate where it has one."""
    out: list[dict[str, Any]] = []
    unknown: set[str] = set()
    for msg in run.stat_msgs:
        ident, p, mk, verdict = msg["ident"], msg["payload"], msg["machine"], msg["verdict"]
        if mk not in minfo:
            unknown.add(mk)
        tries = p.get("tries")
        ok = isinstance(tries, int) and not isinstance(tries, bool) and tries >= 0
        matches = p.get("matches_n", p.get("owners"))
        if not (isinstance(matches, int) and not isinstance(matches, bool) and matches >= 0):
            matches = None  # unknown: the tries still count, the match law leaves it out
        m = minfo.get(mk, {})
        gpu = p.get("gpu") if isinstance(p.get("gpu"), dict) else {}
        out.append({
            "run": run.id, "task": ident[0], "attempt": ident[1], "seq": ident[2],
            "machine": mk, "card": m.get("card", "?"), "vendor": m.get("vendor", "?"),
            "interruptible": m.get("interruptible", False),
            "dph": m.get("dph"), "dph_kind": m.get("dph_kind", ""),
            "mode": str(p.get("mode") or "search"), "verdict": verdict,
            "counted": ok and verdict != "invalid",
            "matches_known": ok and verdict != "invalid" and matches is not None,
            "epoch": p.get("epoch"), "epochs": p.get("epochs", 1), "t": num(p.get("t")),
            "received_at": msg["received_at"],
            "tries": tries if ok else None, "log2_tries": log2(tries) if ok else None,
            "rows": p.get("rows"), "owners": p.get("owners"), "matches_n": matches,
            "matches_listed": msg["matches_listed"], "hits": msg["hits"],
            "dt_s": None, "log2_tries_per_s": None, "rate": None, "sustained": False,
            **{f"gpu_{k}": gpu.get(k)
               for k in ("sm_mhz", "mem_mhz", "temp_c", "power_w", "throttle", "read_s")},
        })
    if unknown:
        run.problems.append(f"{run.id}: stat lines from machine(s) not in fleet_state.json "
                            f"({', '.join(sorted(unknown))}): in the run's totals, in no setup")
    _rates(out, run.rotate_s, run.launch_s)
    return out


def _rates(lines: list[dict[str, Any]], rotate_s: float, launch_s: float = 2.0) -> None:
    """Each counted line's rate from the gap to the attempt's previous stat line, counted or
    not, on the worker's clock (``t``). The attempt's lines are put in the worker's order (by
    ``t``, whatever order they reached the loop in); a re-run of the attempt (its seq going
    back) starts a new chain. A gap longer than the line's epochs x rotate_s + max(10 s,
    2 x launch_s) means a line is missing between the two: no rate. A line with no ``t`` is
    left out of the chain (no rate of its own, the chain goes on past it). The first two lines of each chain are warm-up."""
    slack = max(GAP_SLACK_S, 2 * launch_s)
    by_attempt: dict[tuple[str, int], list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for i, r in enumerate(lines):
        if r["t"] is not None:
            by_attempt[(r["task"], r["attempt"])].append((i, r))
    for items in by_attempt.values():
        chain = [r for _, r in sorted(items, key=lambda x: (x[1]["t"], x[0]))]
        idx, prev = 0, None
        for r in chain:
            if prev is not None and r["seq"] <= prev["seq"]:
                idx, prev = 0, None
            if prev is not None and r["counted"]:
                dt = r["t"] - prev["t"]
                epochs = r["epochs"] if isinstance(r["epochs"], int) and r["epochs"] > 0 else 1
                if 0 < dt <= epochs * rotate_s + slack:
                    r["dt_s"] = dt
                    r["rate"] = r["tries"] / dt
                    r["log2_tries_per_s"] = log2(r["rate"])
                    r["sustained"] = idx >= WARMUP_LINES and r["rate"] > 0
            idx += 1
            prev = r


def attach_rates(minfo: dict[str, dict[str, Any]], lines: list[dict[str, Any]]) -> None:
    by_m: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in lines:
        by_m[r["machine"]].append(r)
    for key, m in minfo.items():
        ls = by_m.get(key, [])
        counted = [r for r in ls if r["counted"]]
        known = [r for r in counted if r["matches_known"]]
        sus = [r["rate"] for r in counted if r["sustained"]]
        tries = sum(r["tries"] for r in counted)
        m.update({
            "stat_lines": len(ls), "sustained_lines": len(sus), "tries": tries,
            "log2_tries": log2(tries), "matches": sum(r["matches_n"] for r in known),
            "tries_matched": sum(r["tries"] for r in known),
            "lines_matches_unknown": len(counted) - len(known),
            "rate": median(sus), "log2_tries_per_s_sustained": log2(median(sus)),
            "gpu_sm_mhz_median": median(num(r["gpu_sm_mhz"]) for r in counted),
            "gpu_temp_c_max": max((x for x in (num(r["gpu_temp_c"]) for r in counted)
                                   if x is not None), default=None),
            "gpu_power_w_median": median(num(r["gpu_power_w"]) for r in counted),
        })


# --- setups (long form) --------------------------------------------------------------------------


SETUP_COLS = ["label", "run", "card", "vendor", "N", "M", "K", "log2_K", "D", "quantity", "value",
              "ci_lo", "ci_hi", "n", "unit", "kind", "method", "note"]


def _row(base: dict[str, Any], quantity: str, value: float | int | None, kind: str, unit: str,
         *, lo: float | None = None, hi: float | None = None, n: int | None = None,
         method: str = "", note: str = "", why_missing: str = "",
         reason: str = "") -> dict[str, Any]:
    row = dict(base, quantity=quantity, value=value, ci_lo=lo, ci_hi=hi, n=n, unit=unit,
               kind=kind, method=method, note=note, reason=reason)
    if value is None:
        row.update(kind="missing", ci_lo=None, ci_hi=None, note=why_missing or note or "no data")
    return row


def _ratio_sum(pairs: list[tuple[float, float]]) -> float | None:
    usd, tries = sum(p[0] for p in pairs), sum(p[1] for p in pairs)
    return usd / tries * P40 if tries > 0 else None


def setup_rows(run: Run, label: str, keys: list[str], card: str, vendor: str,
               minfo: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    base = {"label": label, "run": run.id, "card": card, "vendor": vendor, "N": run.N,
            "M": run.M, "K": run.K, "log2_K": log2(run.K), "D": run.D}
    ms = [minfo[k] for k in keys]
    rng = _rng(run.id, card, vendor)
    rows: list[dict[str, Any]] = []
    add = rows.append
    lines_n = sum(m.get("stat_lines", 0) for m in ms)
    tries = sum(m.get("tries", 0) for m in ms)
    tries_m = sum(m.get("tries_matched", 0) for m in ms)  # lines whose matches are known
    obs = sum(m.get("matches", 0) for m in ms)
    unknown = sum(m.get("lines_matches_unknown", 0) for m in ms)
    unknown_note = (f"{unknown} line(s) with no match fields left out of observed and expected "
                    f"(their tries count for rates and cost)" if unknown else "")
    add(_row(base, "machines", len(ms), "measured", "machines", n=len(ms),
             method="machines rented (dead launches included)"))
    add(_row(base, "machines_searching", sum(1 for m in ms if m.get("tries")), "measured",
             "machines", method="machines with at least one counted stat line"))
    add(_row(base, "machines_bid", sum(1 for m in ms if m["interruptible"]), "measured",
             "machines", method="interruptible (bid) rentals"))
    add(_row(base, "log2_tries", log2(tries), "measured", TRIES_UNIT, n=lines_n,
             method="sum of the counted stat lines' tries", why_missing="no tries counted"))
    rated = [m for m in ms if m.get("rate")]
    rates = [m["rate"] for m in rated]
    lo, hi = bootstrap(rates, median, rng)
    add(_row(base, "log2_tries_per_s", log2(median(rates)), "derived", RATE_UNIT,
             lo=log2(lo), hi=log2(hi), n=len(rates),
             method="median over machines of each machine's sustained rate; 95% bootstrap",
             why_missing="no machine has a sustained rate"))
    for qn, key, unit, kinds in (
            ("dph", "dph", "$/h", [m["dph_kind"] for m in ms if m["dph"] is not None]),
            ("boot_s", "boot_s", "s", ["measured"]),
            ("life_s", "life_s", "s", [m["life_kind"] for m in ms if m["life_s"] is not None])):
        vals = [m[key] for m in ms if m[key] is not None]
        lo, hi = bootstrap(vals, median, rng)
        add(_row(base, qn, median(vals), weakest(*kinds) if kinds else "measured", unit,
                 lo=lo, hi=hi, n=len(vals), method="median over machines; 95% bootstrap",
                 note=("Salad: its batch list price, assumed billed" if qn == "dph"
                       and any(m["vendor"] == "salad" for m in ms) else "")))
    add(_row(base, "matches_observed", obs, "measured", "matches", n=lines_n - unknown,
             method="sum of the counted stat lines' matches_n", note=unknown_note))
    exp = tries_m * run.K / 2.0**run.D if run.K is not None and run.D is not None else None
    no_k = "the run's difficulty, groups, group_size or key_seed could not be read"
    add(_row(base, "matches_expected", exp, "derived", "matches",
             method="tries x K / 2^D", note=unknown_note, why_missing=no_k))
    ratio = obs / exp if exp else None
    plo, phi = poisson_ci(obs)
    add(_row(base, "match_ratio", ratio, "derived", "observed/expected",
             lo=plo / exp if exp else None, hi=phi / exp if exp else None, n=obs,
             method="observed / expected; exact (Garwood) Poisson 95% interval of the count "
                    "over the expected count", why_missing=no_k if exp is None else "no tries"))
    # cost bases
    in_task = [(m["dph"] / 3600 / m["rate"] * P40, m["dph_kind"]) for m in rated
               if m["dph"] is not None]
    lo, hi = bootstrap([x[0] for x in in_task], median, rng)
    costs: dict[str, tuple[float | None, float | None, float | None, str, int]] = {
        "in_task": (median(x[0] for x in in_task), lo, hi,
                    derived(*[x[1] for x in in_task]), len(in_task))}
    billable = [m for m in ms if m["rented_usd"] is not None]
    left_out = ", ".join(f"{m['machine']} ({m['no_cost']})" for m in ms if m["no_cost"])
    left_note = f"left out of the cost: {left_out}" if left_out else ""
    rkind = derived(*[m["rented_usd_kind"] for m in billable])
    no_tail = sorted({m["vendor"] for m in billable if m["tail_usd"] is None})
    no_tail_why = (f"no assumed billing tail for {', '.join(no_tail)} (machines "
                   + ", ".join(m["machine"] for m in billable if m["tail_usd"] is None)
                   + "): only Salad's 1,860 s and Vast's 600 s are assumed")
    for k in (0, 1, 2):
        name = "all_rented" + (f"_tail_k{k}" if k else "")
        if k and no_tail:
            costs[name] = (None, None, None, "assumed", 0)
            continue
        pairs = [(m["rented_usd"] + k * (m["tail_usd"] or 0.0), float(m.get("tries", 0)))
                 for m in billable]
        lo, hi = bootstrap(pairs, _ratio_sum, rng)
        costs[name] = (_ratio_sum(pairs), lo, hi, rkind if k == 0 else "assumed", len(pairs))
    tail_note = "; ".join(f"{v}: {TAIL_S[v]:.0f} s" for v in sorted({m["vendor"] for m in ms})
                          if v in TAIL_S)
    methods = {
        "in_task": "a machine's $/h over its sustained tries/s, median over machines; 95% "
                   "bootstrap",
        "all_rented": "machines' $/h x rented time (dead launches included) over the tries "
                      "they searched; 95% bootstrap over machines",
        "all_rented_tail_k1": "all rented + 1 x each machine's billing tail at its $/h",
        "all_rented_tail_k2": "all rented + 2 x each machine's billing tail at its $/h",
    }
    def why(name: str) -> str:
        if "tail" in name and no_tail:
            return no_tail_why
        return "no machine with both a price and searched tries" + (
            f"; {left_note}" if left_note else "")
    for name in COST_BASES:
        v, lo, hi, kind, n = costs[name]
        notes = [f"tails {tail_note}" if "tail" in name else "",
                 left_note if name != "in_task" else ""]
        add(_row(base, f"usd_per_2p40_{name}", v, kind, USD_UNIT, lo=lo, hi=hi, n=n,
                 method=methods[name], note="; ".join(x for x in notes if x),
                 why_missing=why(name)))
    per_try = run.K / 2.0**run.D if run.K is not None and run.D is not None else None
    for name in COST_BASES:
        v, lo, hi, kind, n = costs[name]
        f = (lambda x: per_try * P40 / x if per_try is not None and x else None)  # noqa: E731
        add(_row(base, f"matches_per_usd_{name}", f(v), kind, MPU_UNIT, lo=f(hi), hi=f(lo), n=n,
                 method=f"(K / 2^D) x tries per $ on the {name.replace('_', ' ')} basis",
                 why_missing=no_k if per_try is None else (
                     why(name) if v is None else "no cost on this basis")))
    return rows


# --- matches(t) ----------------------------------------------------------------------------------


MATCHES_T_COLS = ["label", "run", "D", "log2_K", "minute", "log2_cum_tries",
                  "cum_matches_observed", "cum_matches_expected", "band_lo", "band_hi",
                  "machines_reporting"]


def _counted_by_time(run: Run, lines: list[dict[str, Any]],
                     known: bool = False) -> list[dict[str, Any]]:
    """Counted lines in the loop's order of receipt; ``known``: only those whose matches are
    known (the match law needs both counts from the same lines)."""
    return sorted((r for r in lines if r["counted"] and r["received_at"] is not None
                   and (r["matches_known"] or not known)), key=lambda r: r["received_at"])


def matches_t_rows(run: Run, label: str, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    got = _counted_by_time(run, lines, known=True)
    if not got or run.t0 is None:
        return []
    per_try = run.K / 2.0**run.D if run.K is not None and run.D is not None else None
    minutes = max(1, math.ceil((got[-1]["received_at"] - run.t0) / 60.0))
    rows, i, tries, obs = [], 0, 0, 0
    for minute in range(1, minutes + 1):
        end = run.t0 + 60.0 * minute
        who: set[str] = set()
        while i < len(got) and got[i]["received_at"] <= end:
            tries += got[i]["tries"]
            obs += got[i]["matches_n"]
            who.add(got[i]["machine"])
            i += 1
        exp = tries * per_try if per_try is not None else None
        rows.append({"label": label, "run": run.id, "D": run.D, "log2_K": log2(run.K),
                     "minute": minute, "log2_cum_tries": log2(tries),
                     "cum_matches_observed": obs, "cum_matches_expected": exp,
                     "band_lo": poisson_quantile(exp, 0.025) if exp is not None else None,
                     "band_hi": poisson_quantile(exp, 0.975) if exp is not None else None,
                     "machines_reporting": len(who)})
    return rows


def rescaling(run: Run, lines: list[dict[str, Any]]) -> dict[str, Any]:
    """Time-rescaling check: the counted lines in rescaled time (cumulative expected matches)
    split into equal bins; chi-square of the observed counts against the expected shape."""
    method = ("time-rescaling, binned: the run's counted stat lines in rescaled time (cumulative "
              "expected matches) cut into equal bins, each line in the bin of its midpoint; "
              "chi-square of observed against expected counts given the total, df = bins - 1")
    got = _counted_by_time(run, lines, known=True)
    if run.K is None or run.D is None:
        return {"kind": "missing", "note": "no K or D", "method": method}
    per_try = run.K / 2.0**run.D
    total = sum(r["matches_n"] for r in got)
    lam = sum(r["tries"] for r in got) * per_try
    bins = min(20, total // 5)
    if bins < 2 or lam <= 0:
        return {"kind": "missing", "note": f"too few matches ({total}) for two bins of 5",
                "method": method}
    o, e = [0] * bins, [0.0] * bins
    cum = 0.0
    for r in got:
        d = r["tries"] * per_try
        b = min(bins - 1, int((cum + d / 2) / lam * bins))
        o[b] += r["matches_n"]
        e[b] += d
        cum += d
    e = [total * x / lam for x in e]
    stat = sum((oi - ei) ** 2 / ei for oi, ei in zip(o, e) if ei > 0)
    df = sum(1 for ei in e if ei > 0) - 1
    return {"kind": "derived", "statistic": stat, "df": df, "bins": bins,
            "p_value": chi2_sf(stat, df) if df > 0 else 1.0, "method": method}


# --- scaling (long form) -------------------------------------------------------------------------


SCALING_COLS = ["label", "run", "card", "vendors", "machines", "quantity", "value", "ci_lo",
                "ci_hi", "n", "unit", "kind", "method", "note", "reason"]
PASS_NOTE = ("the lab keeps only the median and max of live pass durations (manifest "
             "fleet.live.pass_s); fleet_loop.log carries none")


RefKey = tuple[str, str, int | None, int | None]  # card, vendor, K, D


def _dominant(minfo: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """The (card, vendor) with the most machines with a rate (else the most machines)."""
    keys = [(m["card"], m["vendor"]) for m in minfo.values() if m.get("rate")] or \
        [(m["card"], m["vendor"]) for m in minfo.values()]
    return max(sorted(set(keys)), key=keys.count) if keys else ("?", "?")


def single_refs(runs: list[tuple[Run, dict[str, dict[str, Any]]]]
                ) -> dict[RefKey, list[tuple[str, float]]]:
    """(card, vendor, K, D) -> (run id, rate) of every input run that rented exactly one
    machine and measured its sustained rate: the single-machine references."""
    out: dict[RefKey, list[tuple[str, float]]] = defaultdict(list)
    for run, minfo in runs:
        if len(minfo) == 1:
            m = next(iter(minfo.values()))
            if m.get("rate"):
                out[(m["card"], m["vendor"], run.K, run.D)].append((run.id, m["rate"]))
    return out


def _ref_text(key: RefKey) -> str:
    card, vendor, k, d = key
    return f"{card} · {vendor} · K=2^{_k_text(log2(k))} · D={d}"


def scaling_rows(run: Run, label: str, minfo: dict[str, dict[str, Any]],
                 lines: list[dict[str, Any]],
                 refs: dict[RefKey, list[tuple[str, float]]]) -> list[dict[str, Any]]:
    card, vendor = _dominant(minfo)
    vendors = "+".join(sorted({m["vendor"] for m in minfo.values()})) or "?"
    own_all = median(m["rate"] for m in minfo.values() if m.get("rate"))
    # single-machine rate per (card, vendor): a one-machine run of the same card, vendor, K and
    # D among the inputs; else (a fallback, so estimated) this run's own median machine
    singles: dict[tuple[str, str], tuple[float | None, str, str]] = {}
    for c, v in sorted({(m["card"], m["vendor"]) for m in minfo.values()}):
        key = (c, v, run.K, run.D)
        if refs.get(key):
            singles[(c, v)] = (median(r for _, r in refs[key]), (
                f"{c} · {v}: the one-machine run(s) " + ", ".join(i for i, _ in refs[key])), "")
            continue
        own = median(m["rate"] for m in minfo.values()
                     if m.get("rate") and (m["card"], m["vendor"]) == (c, v))
        if own is None:
            own = median(m["rate"] for m in minfo.values() if m.get("rate") and m["card"] == c)
        if own is None:
            own = own_all
        singles[(c, v)] = (own, f"{c} · {v}: this run's median machine", (
            f"no one-machine run of {_ref_text(key)} among the inputs: this run's median "
            f"machine stands in, so this is not a measured scaling efficiency"))
    got = _counted_by_time(run, lines)
    # per steady minute: (tries/s of the machines alive, how many, their single-machine sum)
    steady: list[tuple[float, int, float]] = []
    if got and run.t0 is not None:
        t0 = run.t0
        first = int((got[0]["received_at"] - t0) // 60)
        last = int((got[-1]["received_at"] - t0) // 60)
        third: dict[str, float] = {}
        count: dict[str, int] = defaultdict(int)
        for r in got:
            count[r["machine"]] += 1
            if count[r["machine"]] == WARMUP_LINES + 1:
                third[r["machine"]] = r["received_at"]
        tries_in: dict[tuple[int, str], int] = defaultdict(int)
        for r in got:
            tries_in[(int((r["received_at"] - t0) // 60), r["machine"])] += r["tries"]

        def alive(b: int, warm: bool = False) -> list[str]:
            """Machines alive (ready, not ended) all through minute b; ``warm``: of those,
            the ones whose third line had arrived by its start."""
            s, e = t0 + 60 * b, t0 + 60 * (b + 1)
            return [k for k, m in minfo.items() if m["ready_at"] is not None
                    and m["ready_at"] <= s
                    and (m["ended_at"] if m["ended_at"] is not None else math.inf) >= e
                    and (not warm or third.get(k, math.inf) <= s)]
        inner = range(first + 1, last)
        most_warm = max((len(alive(b, warm=True)) for b in inner), default=0)
        # the ramp ends at the first minute with 90% of the most warm machines warm: a late
        # replacement's warm-up is then part of the steady state, not a longer ramp
        start = next((b for b in inner if most_warm
                      and len(alive(b, warm=True)) >= STEADY_FRAC * most_warm), last)
        cand = [b for b in inner if b >= start]
        most = max((len(alive(b)) for b in cand), default=0)
        for b in cand:
            ks = alive(b)
            if most and len(ks) >= STEADY_FRAC * most:
                # numerator and denominator over the same machines: those alive all minute
                agg = sum(tries_in.get((b, k), 0) for k in ks) / 60.0
                ideal = sum(singles[(minfo[k]["card"], minfo[k]["vendor"])][0] or 0.0
                            for k in ks)
                steady.append((agg, len(ks), ideal))
    single, _, main_reason = singles.get((card, vendor), (None, "", ""))
    ref_method = "single-machine rate per card and vendor: " + "; ".join(
        w for _, w, _ in singles.values())
    fallback = sorted({why for _, _, why in singles.values() if why})
    base = {"label": label, "run": run.id,
            "card": card if len({c for c, _ in singles}) < 2 else "mixed",
            "vendors": vendors, "machines": median(n for _, n, _ in steady)}
    rows: list[dict[str, Any]] = []
    add = rows.append
    no_steady = ("no whole minute of steady state (90% of the most warm machines past their "
                 "second line, 90% of the most machines alive)")
    add(_row(base, "machines_alive", median(n for _, n, _ in steady), "measured", "machines",
             n=len(steady), method="median over steady minutes of machines ready and not ended",
             why_missing=no_steady))
    add(_row(base, "log2_aggregate_tries_per_s", log2(median(a for a, _, _ in steady)),
             "derived", RATE_UNIT, n=len(steady),
             method="median over steady minutes of the tries received in the minute from the "
                    "machines alive all through it, / 60 s", why_missing=no_steady))
    add(_row(base, "log2_single_machine_tries_per_s", log2(single),
             "estimated" if main_reason else "derived", RATE_UNIT,
             method=f"the run's main card and vendor ({card} · {vendor}); " + ref_method,
             why_missing="no machine has a sustained rate", reason=main_reason))
    effs = [a / ideal for a, _, ideal in steady if ideal > 0]
    add(_row(base, "efficiency", median(effs), "estimated" if fallback else "derived",
             "fraction", n=len(effs),
             method="median over steady minutes of aggregate / the sum over the machines alive "
                    "of their card's single-machine rate (= n x single for one card); "
                    + ref_method, why_missing=no_steady, reason=" | ".join(fallback)))
    neg = (f"{run.up_negative} negative sample(s) (the worker's clock ahead) left out"
           if run.up_negative else "")
    for name, xs, how, note in (
            ("up", run.up, "the referee call minus the worker's read of the line, each message "
                           "once", neg),
            ("down", run.down, "a version's publish to a worker writing it (seen lines)", "")):
        for p in (50, 95):
            add(_row(base, f"{name}_s_p{p}", percentile(xs, p), "measured", "s", n=len(xs),
                     method=f"p{p} of {how}", note=note, why_missing="no samples"))
    ps = ((run.manifest.get("fleet") or {}).get("live") or {}).get("pass_s") or {}
    add(_row(base, "pass_s_p50", num(ps.get("median_s")), "measured", "s",
             n=ps.get("n") if isinstance(ps.get("n"), int) else None,
             method="the lab's own median (manifest fleet.live.pass_s)",
             why_missing="the manifest has no fleet.live.pass_s"))
    add(_row(base, "pass_s_p95", None, "measured", "s", why_missing=PASS_NOTE))
    add(_row(base, "pass_s_max", num(ps.get("max_s")), "measured", "s",
             method="the lab's own max (manifest fleet.live.pass_s)",
             why_missing="the manifest has no fleet.live.pass_s"))
    for kind in TICK_KINDS:  # R-M3: the loop's [tick] lines in fleet_loop.log
        xs = run.ticks[kind]
        why = run.tick_log or (f"fleet_loop.log has no [tick] lines of kind={kind} (a loop from "
                               f"before R-M3 logs none)")
        for p in (50, 95):
            add(_row(base, f"tick_s_p{p}_{kind}", percentile(xs, p), "measured", "s",
                     n=len(xs), method=f"p{p} of the {kind} ticks' s= in fleet_loop.log's "
                                       f"[tick] lines", why_missing=why))
    return rows


# --- writing -------------------------------------------------------------------------------------


STAT_COLS: list[tuple[str, str, str]] = [
    ("label", "", "label"), ("run", "", "label"), ("task", "", "label"), ("attempt", "", "label"),
    ("seq", "", "label"), ("machine", "", "label"), ("card", "", "label"),
    ("vendor", "", "label"), ("interruptible", "", "label"), ("mode", "", "label"),
    ("verdict", "", "label"), ("counted", "", "label"),
    ("dph", "$/h", "per row"), ("dph_kind", "", "label"),
    ("epoch", "epoch number", "measured"), ("epochs", "epochs", "measured"),
    ("t", "unix s (worker clock)", "measured"), ("received_at", "unix s (loop clock)",
                                                 "measured"),
    ("tries", "count (exact)", "measured"), ("log2_tries", TRIES_UNIT, "measured"),
    ("rows", "count", "measured"), ("owners", "count", "measured"),
    ("matches_n", "matches", "measured"), ("matches_listed", "count", "measured"),
    ("dt_s", "s (worker clock)", "derived"), ("log2_tries_per_s", RATE_UNIT, "derived"),
    ("sustained", "", "label"),
    ("gpu_sm_mhz", "MHz", "measured"), ("gpu_mem_mhz", "MHz", "measured"),
    ("gpu_temp_c", "deg C", "measured"), ("gpu_power_w", "W", "measured"),
    ("gpu_throttle", "throttle reasons bitmask", "measured"),
    ("gpu_read_s", "s (the nvidia-smi read itself, worker clock; started at the epoch's start, "
     "never waited for)", "measured"),
]
MACHINE_COLS: list[tuple[str, str, str]] = [
    ("label", "", "label"), ("run", "", "label"), ("machine", "", "label"),
    ("card", "", "label"), ("vendor", "", "label"), ("interruptible", "", "label"),
    ("dph", "$/h", "per row"), ("dph_kind", "", "label"),
    ("rented_at", "unix s (loop clock)", "measured"),
    ("ready_at", "unix s (loop clock)", "measured"),
    ("first_task_at", "unix s (loop clock)", "measured"),
    ("boot_s", "s (rent to ready)", "measured"), ("first_task_s", "s (rent to first task)",
                                                  "measured"),
    ("life_s", "s (rent to end)", "per row"), ("life_kind", "", "label"),
    ("end_reason", "", "label"), ("stat_lines", "count", "measured"),
    ("sustained_lines", "count", "measured"), ("log2_tries", TRIES_UNIT, "measured"),
    ("log2_tries_per_s_sustained", RATE_UNIT, "derived"), ("matches", "matches", "measured"),
    ("rented_usd", "$", "per row"), ("rented_usd_kind", "", "label"),
    ("tail_s", "s", "assumed"), ("tail_usd", "$", "assumed"),
    ("gpu_sm_mhz_median", "MHz", "measured"), ("gpu_temp_c_max", "deg C", "measured"),
    ("gpu_power_w_median", "W", "measured"),
]
MATCHES_T_META = {"label": ("", "label"), "run": ("", "label"), "D": ("bits", "measured"),
                  "log2_K": ("2^x keys", "derived"), "minute": ("min since the run started "
                                                                "(loop clock)", "measured"),
                  "log2_cum_tries": (TRIES_UNIT + " (lines whose matches are known)",
                                     "measured"),
                  "cum_matches_observed": ("matches", "measured"),
                  "cum_matches_expected": ("matches", "derived"),
                  "band_lo": ("matches (2.5% Poisson quantile of the expected)", "derived"),
                  "band_hi": ("matches (97.5% Poisson quantile of the expected)", "derived"),
                  "machines_reporting": ("machines", "measured")}


def _fmt(v: object) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return ""
        if math.isinf(v):
            return "inf" if v > 0 else "-inf"
        return format(v, ".12g")
    return str(v)


def write_csv(path: Path, cols: list[str], rows: list[dict[str, Any]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([_fmt(r.get(c)) for c in cols])


def _long_meta(cols: list[str]) -> dict[str, dict[str, str]]:
    out = {c: {"unit": "", "kind": "label"} for c in cols}
    for c in ("value", "ci_lo", "ci_hi"):
        out[c] = {"unit": "the row's unit", "kind": "per row"}
    out["n"] = {"unit": "count behind the value", "kind": "measured"}
    for c in ("K", "N", "D", "machines"):
        if c in out:
            out[c] = {"unit": "count" if c != "D" else "bits", "kind": "measured"}
    if "log2_K" in out:
        out["log2_K"] = {"unit": "2^x keys", "kind": "derived"}
    return out


# --- summary -------------------------------------------------------------------------------------


KIND_TEXT = {
    "measured": "read from the run's files as the lab or a worker recorded it (a setting, a "
                "count, a time, a billed price), or a sum, median or percentile of such values",
    "derived": "computed by a formula from measured values",
    "estimated": "a stand-in where the files lack the value (offer x 1.10 for an unseen billed "
                 "price, R39; the run's end for a machine with no end), or a number using one",
    "assumed": "a stated assumption the files cannot check (billing tails; Salad's list price as "
               "what Salad bills), or a number using one",
    "missing": "no value: the note says why",
}


def _ratio_record(obs: int, exp: float | None) -> dict[str, Any]:
    if not exp:
        return {"match_ratio": q(None, "derived", "observed/expected", note="no expected count")}
    lo, hi = poisson_ci(obs)
    return {"match_ratio": q(obs / exp, "derived", "observed/expected", ci_lo=lo / exp,
                             ci_hi=hi / exp, n=obs, method="exact (Garwood) Poisson 95%"),
            "match_ratio_half_width": q((hi - lo) / 2 / obs if obs else None, "derived",
                                        "fraction of the ratio",
                                        note="half the 95% interval over the observed count")}


def run_summary(run: Run, minfo: dict[str, dict[str, Any]],
                lines: list[dict[str, Any]]) -> dict[str, Any]:
    counted = [r for r in lines if r["counted"]]
    known = [r for r in counted if r["matches_known"]]
    tries = sum(r["tries"] for r in counted)
    obs = sum(r["matches_n"] for r in known)
    exp = (sum(r["tries"] for r in known) * run.K / 2.0**run.D
           if run.K is not None and run.D is not None else None)
    rented = [m for m in minfo.values() if m["rented_usd"] is not None]
    spent = num((run.manifest.get("fleet") or {}).get("spent_usd"))
    no_tail = sorted(k for k, m in minfo.items() if m["tail_usd"] is None)
    return {
        "run": run.id, "dir": str(run.dir), "status": run.manifest.get("status"),
        "end_reason": run.manifest.get("end_reason"), "mode": run.mode, "params": run.params,
        "git_commit": (run.manifest.get("code") or {}).get("git_commit"),
        "lab_version": run.manifest.get("lab_version"),
        "D": q(run.D, "measured", "bits"), "N": q(run.N, "measured", "groups"),
        "K": q(run.K, "derived", "keys", note=f"N x M, group_size {run.M}"),
        "log2_K": q(log2(run.K), "derived", "2^x keys"),
        "machines": q(len(minfo), "measured", "machines"),
        "stat_lines": q(len(lines), "measured", "lines"),
        "invalid_stat_lines": q(sum(1 for r in lines if not r["counted"]), "measured", "lines",
                                note="judged invalid by the referee or malformed: not counted"),
        "stat_lines_matches_unknown": q(len(counted) - len(known), "measured", "lines",
                                        note="no match fields: their tries count for rates and "
                                             "cost, not in observed or expected"),
        "log2_tries": q(log2(tries), "measured", TRIES_UNIT),
        "matches_observed": q(obs, "measured", "matches"),
        "matches_expected": q(exp, "derived", "matches",
                              method="tries x K / 2^D, over lines whose matches are known"),
        **_ratio_record(obs, exp),
        "rented_usd": q(sum(m["rented_usd"] for m in rented) if rented else None,
                        derived(*[m["rented_usd_kind"] for m in rented]), "$",
                        note="$/h x rent-to-end per machine, no tail"),
        "tail_usd": q(sum(m["tail_usd"] for m in minfo.values()) if minfo and not no_tail
                      else None, "assumed", "$",
                      note=(f"no assumed billing tail for {', '.join(no_tail)}" if no_tail
                            else "one billing tail per machine at its $/h")),
        "lab_spent_usd": q(spent, "assumed", "$",
                           note="the lab's accounted spend (manifest fleet.spent_usd): billed "
                                "$/h x time + its own billing tail per machine (R37)"),
        "rescaling": rescaling(run, lines),
    }


def pooled(runs: list[tuple[Run, list[dict[str, Any]]]]) -> dict[str, Any]:
    by_d: dict[str, dict[str, Any]] = {}
    for run, lines in runs:
        if run.K is None or run.D is None:
            continue
        g = by_d.setdefault(str(run.D), {"runs": [], "tries": 0, "obs": 0, "exp": 0.0})
        known = [r for r in lines if r["matches_known"]]
        t = sum(r["tries"] for r in known)
        g["runs"].append(run.id)
        g["tries"] += t
        g["obs"] += sum(r["matches_n"] for r in known)
        g["exp"] += t * run.K / 2.0**run.D
    return {d: {"runs": g["runs"], "log2_tries": q(log2(g["tries"]), "measured", TRIES_UNIT),
                "matches_observed": q(g["obs"], "measured", "matches"),
                "matches_expected": q(g["exp"], "derived", "matches",
                                      method="sum over runs of tries x K / 2^D"),
                **_ratio_record(g["obs"], g["exp"])}
            for d, g in sorted(by_d.items())}


# --- consistency checks, dispersion, solved groups ------------------------------------------------

#: a line lists at most this many hit records (experiments/powchain/powchain.py MATCH_LIST_CAP,
#: pinned equal to the referee's by a test there)
MATCH_LIST_CAP = 40
DISPERSION_ALPHA = 0.01  # two-sided, on the run's dispersion index
LINE_ALPHA = 0.05  # family-wise, on a run's most extreme line (Sidak over its lines)

CHECKS_COLS = ["label", "run", "check", "status", "task", "attempt", "seq", "machine",
               "observed", "expected", "p_value", "detail", "observed_unconditional",
               "p_value_unconditional"]
CHECKS_META = {
    "label": {"unit": "", "kind": "label"}, "run": {"unit": "", "kind": "label"},
    "check": {"unit": "matches_sum | duplicate_hit | hit_out_of_range | dispersion | "
                       "dispersion_line",
              "kind": "label"},
    "status": {"unit": "ok | flag | mismatch | explained_restart | skip", "kind": "label"},
    "task": {"unit": "", "kind": "label"}, "attempt": {"unit": "", "kind": "label"},
    "seq": {"unit": "", "kind": "label"}, "machine": {"unit": "", "kind": "label"},
    "observed": {"unit": "per check (matches / occurrences / dispersion index / line matches)",
                 "kind": "measured"},
    "expected": {"unit": "per check (the result's hit count / 1 / 1 / tries x K / 2^D)",
                 "kind": "derived"},
    "p_value": {"unit": "probability (per check; dispersion: conditional on the total)",
                "kind": "derived"},
    "detail": {"unit": "", "kind": "label"},
    "observed_unconditional": {"unit": "dispersion check only: chi2 / n with the means taken as "
                               "known (also raised by a rate that is off)", "kind": "derived"},
    "p_value_unconditional": {"unit": "dispersion check only: 2 x min tail of that index",
                              "kind": "derived"},
}
SOLVED_T_COLS = ["label", "run", "D", "N", "s_since_run_start", "log2_cum_tries", "cum_hits",
                 "cum_solved_observed", "cum_solved_expected", "band_lo", "band_hi",
                 "lines_at_cap", "lower_bound"]
SOLVED_T_META = {
    "label": {"unit": "", "kind": "label"}, "run": {"unit": "", "kind": "label"},
    "D": {"unit": "bits", "kind": "measured"}, "N": {"unit": "groups", "kind": "measured"},
    "s_since_run_start": {"unit": "s from run.t0 (manifest started_at, the origin of matches_t's "
                                  "minutes) to the line's received_at (loop clock)",
                          "kind": "measured"},
    "log2_cum_tries": {"unit": TRIES_UNIT, "kind": "measured"},
    "cum_hits": {"unit": "matches (sum of matches_n)", "kind": "measured"},
    "cum_solved_observed": {"unit": "distinct groups with a listed hit (a lower bound once "
                                    "lower_bound is True)", "kind": "measured"},
    "cum_solved_expected": {"unit": "groups: sum_g (1 - exp(-tries x M_g / 2^D))",
                            "kind": "derived"},
    "band_lo": {"unit": "groups (expected - 1.96 sd, sd^2 = sum p_g (1 - p_g))",
                "kind": "derived"},
    "band_hi": {"unit": "groups (expected + 1.96 sd)", "kind": "derived"},
    "lines_at_cap": {"unit": "lines so far whose matches_n exceeded the listed records",
                     "kind": "measured"},
    "lower_bound": {"unit": "True from the first line that hit the list cap", "kind": "measured"},
}


def group_sizes(run: Run) -> tuple[list[float] | None, str]:
    """Each group's size M_g (g = 1..N) and how it was got: the drawn sizes
    (experiments/powchain/derive.py, as ``group_count_k``) when they can be known, else the mean
    of a range ``a-b`` for every group (an approximation); (None, why) with no N or M."""
    if run.N is None or run.M is None:
        return None, "the run's groups or group_size could not be read"
    try:
        lo, hi = parse_group_size(run.M)
    except ValueError:
        return None, f"group_size {run.M!r} is not M or lo-hi"
    if lo == hi:
        return [float(lo)] * run.N, "equal group sizes"
    seed = run._int("key_seed")
    if seed is None:
        mean = (lo + hi) / 2.0
        return [mean] * run.N, f"approximation: mean M = {mean:g} for every group (no key_seed)"
    sizes = [float(lo + int.from_bytes(hashlib.sha256(b"powchain-size:%d:%d" % (seed, i)).digest())
             % (hi - lo + 1)) for i in range(1, run.N + 1)]
    return sizes, "group sizes as drawn from key_seed (sizes vary: a-b)"


def hit_key(line: dict[str, Any], rec: object) -> tuple[int, int, int, int] | None:
    """A listed hit record as (epoch, b, i, j). Record fields: ``[b, i, j]`` for a one-epoch line
    and ``[e, b, i, j]`` for a line spanning several; e epoch, b the searched counter value,
    i the group (1..N), j the entry within the group (1..M_i) (referee.py's range check)."""
    if not isinstance(rec, list) or len(rec) not in (3, 4):
        return None
    try:
        v = [int(x) for x in rec]
    except (TypeError, ValueError):
        return None
    if len(v) == 4:
        return v[0], v[1], v[2], v[3]
    ep = line.get("epoch")
    return (int(ep) if isinstance(ep, int) else -1), v[0], v[1], v[2]


def _poisson_tail(x: int, lam: float) -> tuple[float, str]:
    """The exact two-sided p of ``x`` under Poisson(lam): 2 x min(P(X >= x), P(X <= x)) capped at
    1 (the side is chosen after looking, so the one-sided tail is doubled); and the side."""
    upper = gamma_p(x, lam) if x >= 1 else 1.0
    lower = poisson_cdf(x, lam)
    return min(1.0, 2.0 * min(upper, lower)), "upper" if upper <= lower else "lower"


def _norm_tails(z: float) -> tuple[float, float]:
    """(P(Z >= z), P(Z <= z)) for a standard normal."""
    return 0.5 * math.erfc(z / math.sqrt(2.0)), 0.5 * math.erfc(-z / math.sqrt(2.0))


def two_sided(over: float | None, under: float | None) -> float | None:
    """min(1, 2 x the nearer tail); None when either tail is unknown (0.0 is a real value)."""
    if over is None or under is None:
        return None
    return min(1.0, 2.0 * min(over, under))


def dispersion_stats(xs: list[int], lams: list[float]) -> dict[str, float | None]:
    """Pearson dispersion of counts ``xs`` against Poisson means ``lams``, two ways, each
    standardised with its own exact variance and read on a normal tail (a chi-square(df)
    reference would assume variance 2 per term, but a Poisson term (x - l)^2 / l has
    2 + 1/l, so small means would raise false flags).

    * unconditional: chi2_u = sum (x - l)^2 / l; mean n, variance sum (2 + 1/l). It mixes
      overdispersion with a rate that is off (the means are taken as known);
    * conditional on the total X (multinomial, expected counts X l_k / sum l): chi2_c, mean n - 1,
      variance 2 (n - 1) + (sum 1/pi_k - n^2 - 2 n + 2) / X (Haldane). It isolates dispersion,
      whatever the rate. ``None`` when X = 0."""
    n = len(xs)
    chi_u = sum((x - lm) ** 2 / lm for x, lm in zip(xs, lams))
    var_u = sum(2.0 + 1.0 / lm for lm in lams)
    pu_over, pu_under = _norm_tails((chi_u - n) / math.sqrt(var_u))
    out: dict[str, float | None] = {
        "n": n, "chi_u": chi_u, "var_u": var_u, "index_u": chi_u / n,
        "p_u_over": pu_over, "p_u_under": pu_under,
        "chi_c": None, "var_c": None, "index_c": None, "p_c_over": None, "p_c_under": None}
    tot = sum(xs)
    if tot > 0 and n >= 2:
        lsum = sum(lams)
        pi = [lm / lsum for lm in lams]
        chi_c = sum((x - tot * pk) ** 2 / (tot * pk) for x, pk in zip(xs, pi))
        var_c = 2.0 * (n - 1) + (sum(1.0 / pk for pk in pi) - n * n - 2 * n + 2) / tot
        if var_c > 0:
            pc_over, pc_under = _norm_tails((chi_c - (n - 1)) / math.sqrt(var_c))
            out.update(chi_c=chi_c, var_c=var_c, index_c=chi_c / (n - 1), p_c_over=pc_over,
                       p_c_under=pc_under)
    return out


def _line_where(r: dict[str, Any]) -> dict[str, Any]:
    return {"task": r["task"], "attempt": r["attempt"], "seq": r["seq"], "machine": r["machine"]}


def check_rows(run: Run, label: str, lines: list[dict[str, Any]]
               ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Consistency checks and the dispersion flag; flags only, nothing is ever filtered."""
    rows: list[dict[str, Any]] = []
    base = {"label": label, "run": run.id}
    cnt: dict[str, Any] = {
        "tasks_with_result": 0, "tasks_mismatch": 0, "tasks_skipped": 0,
        "tasks_explained_restart": 0,
        "hits_listed": 0, "hits_out_of_range": 0, "duplicate_keys": 0, "duplicate_extra_records": 0,
        "dispersion_lines": 0, "dispersion_flag": 0, "lines_flagged": 0,
        "dispersion_index": None, "dispersion_p_over": None, "dispersion_p_under": None,
        "dispersion_index_unconditional": None, "dispersion_p_unconditional_over": None,
        "dispersion_p_unconditional_under": None,
        "extreme_p_adj": None}
    counted = [r for r in lines if r["counted"]]
    # 1. sum(matches_n) per task against the task's result file
    by_task: dict[str, dict[int, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for r in counted:
        by_task[r["task"]][r["attempt"]].append(r)
    for task in sorted(by_task):
        path = run.dir / "tasks" / task / "result.json"
        if not path.is_file():
            continue
        cnt["tasks_with_result"] += 1
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            hits = doc["matches"]
            if not isinstance(hits, list):
                raise TypeError("matches is not a list")
        except (OSError, ValueError, KeyError, TypeError) as e:
            cnt["tasks_skipped"] += 1
            run.problems.append(f"{run.id}: tasks/{task}/result.json: no hit list "
                                f"({type(e).__name__})")
            rows.append(dict(base, check="matches_sum", status="skip", task=task,
                             detail=f"result unreadable ({type(e).__name__})"))
            continue
        attempts = by_task[task]
        top = max(attempts)
        sums = {a: sum(r["matches_n"] for r in ls if r["matches_known"])
                for a, ls in attempts.items()}
        unknown = sum(1 for r in attempts[top] if not r["matches_known"])
        if unknown:
            status = "skip"
            cnt["tasks_skipped"] += 1
        elif sums[top] == len(hits):
            status = "ok"
        else:
            status = "mismatch"
        passes: list[int] = []  # a seq that does not rise starts a new pass of the same attempt
        prev = None
        for r in attempts[top]:
            if prev is None or r["seq"] <= prev:
                passes.append(0)
            passes[-1] += r["matches_n"] if r["matches_known"] else 0
            prev = r["seq"]
        restart = ""
        if status == "mismatch" and len(passes) > 1:
            restart = (f"; the attempt's seq restarted {len(passes) - 1} time(s): its passes sum "
                       f"to {passes} and the last one {'equals' if passes[-1] == len(hits) else 'differs from'}"
                       f" the result")
            if passes[-1] == len(hits):
                status = "explained_restart"
        if status == "mismatch":
            cnt["tasks_mismatch"] += 1
        elif status == "explained_restart":
            cnt["tasks_explained_restart"] += 1
        per = ", ".join(f"attempt {a}: {v}" for a, v in sorted(sums.items()))
        rows.append(dict(base, check="matches_sum", status=status, task=task, attempt=top,
                         observed=sums[top], expected=len(hits),
                         detail=f"sum of matches_n over the task's counted lines ({per}) vs "
                                f"len(result.matches)"
                                + (f"; {unknown} line(s) without match fields" if unknown
                                   else "") + restart))
    # 2. listed hit records are unique across the run's lines and machines
    seen: dict[tuple[int, int, int, int], list[dict[str, Any]]] = defaultdict(list)
    oor: list[tuple[tuple[int, int, int, int], dict[str, Any]]] = []
    for r in counted:
        for rec in r.get("hits") or []:
            k = hit_key(r, rec)
            if k is not None:
                cnt["hits_listed"] += 1
                seen[k].append(r)
                if run.N is not None and not 1 <= k[2] <= run.N:
                    cnt["hits_out_of_range"] += 1
                    oor.append((k, r))
    for k, r in oor:
        rows.append(dict(base, check="hit_out_of_range", status="flag", **_line_where(r),
                         observed=k[2], expected=run.N,
                         detail=f"record (epoch,b,i,j)={k}: group index i outside 1..{run.N}"))
    for k in sorted(k for k, v in seen.items() if len(v) > 1):
        v = seen[k]
        cnt["duplicate_keys"] += 1
        cnt["duplicate_extra_records"] += len(v) - 1
        where = "; ".join(f"{r['task']}/a{r['attempt']}/s{r['seq']}@{r['machine']}" for r in v[:6])
        rows.append(dict(base, check="duplicate_hit", status="flag", **_line_where(v[1]),
                         observed=len(v), expected=1,
                         detail=f"record (epoch,b,i,j)={k} listed {len(v)} times: {where}"))
    # 3. dispersion of the per-line match counts against Poisson(tries x K / 2^D)
    if run.K is not None and run.D is not None:
        per_try = run.K / 2.0**run.D
        tested = [r for r in counted if r["matches_known"] and r["tries"] > 0]
        n = len(tested)
        cnt["dispersion_lines"] = n
        if n >= 2:
            lam = [r["tries"] * per_try for r in tested]
            ds = dispersion_stats([r["matches_n"] for r in tested], lam)
            cnt.update(dispersion_index=ds["index_c"], dispersion_p_over=ds["p_c_over"],
                       dispersion_p_under=ds["p_c_under"],
                       dispersion_index_unconditional=ds["index_u"],
                       dispersion_p_unconditional_over=ds["p_u_over"],
                       dispersion_p_unconditional_under=ds["p_u_under"])
            pc = two_sided(ds["p_c_over"], ds["p_c_under"])
            flag = pc is not None and pc < DISPERSION_ALPHA
            cnt["dispersion_flag"] = int(flag)
            ext = [(*_poisson_tail(r["matches_n"], lm), r, lm) for r, lm in zip(tested, lam)]
            p_min = min(e[0] for e in ext)
            adj = -math.expm1(n * math.log1p(-p_min)) if p_min < 1 else 1.0
            cnt["extreme_p_adj"] = adj
            pu = two_sided(ds["p_u_over"], ds["p_u_under"])
            cond = (f"conditional on the total (df = n - 1 = {n - 1}): index = "
                    f"{ds['index_c']:.4g}, p_over = {ds['p_c_over']:.4g}, p_under = "
                    f"{ds['p_c_under']:.4g}; flag when 2 x min < {DISPERSION_ALPHA}"
                    if pc is not None else "conditional test undefined (no matches)")
            rows.append(dict(
                base, check="dispersion", status="flag" if flag else "ok",
                observed=ds["index_c"], expected=1.0, p_value=pc,
                observed_unconditional=ds["index_u"], p_value_unconditional=pu,
                detail=f"{cond}. Unconditional (means K/2^D taken as known, so a rate that is "
                       f"off also raises it): index = {ds['index_u']:.4g}, p_over = "
                       f"{ds['p_u_over']:.4g}, p_under = {ds['p_u_under']:.4g}. Both use the "
                       f"exact variance of Pearson's statistic on a normal tail; mean per-line "
                       f"expected {sum(lam) / n:.3g} (the tails are rough when it is below ~5 "
                       f"and lines are few). Most extreme line: two-sided exact p = "
                       f"{p_min:.4g}, Sidak-adjusted {adj:.4g}"))
            for p, side, r, lm in ext:
                adj_l = -math.expm1(n * math.log1p(-p)) if p < 1 else 1.0
                if adj_l < LINE_ALPHA:
                    cnt["lines_flagged"] += 1
                    rows.append(dict(
                        base, check="dispersion_line", status="flag", **_line_where(r),
                        observed=r["matches_n"], expected=lm, p_value=adj_l,
                        detail=f"exact two-sided Poisson p = {p:.4g} (2 x the {side} tail), "
                               f"Sidak-adjusted over {n} lines = {adj_l:.4g}"))
    return rows, cnt


def check_summary(cnt: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in cnt.items():
        floaty = (k.startswith("dispersion_") and k not in ("dispersion_lines", "dispersion_flag")
                  ) or k == "extreme_p_adj"
        out[k] = q(v, "derived" if floaty else "measured", "" if floaty else "count")
    return out


def check_problems(run_id: str, cnt: dict[str, Any]) -> list[str]:
    out = []
    if cnt["tasks_mismatch"]:
        out.append(f"{run_id}: checks: {cnt['tasks_mismatch']} of {cnt['tasks_with_result']} "
                   f"task(s) have sum(matches_n) different from their result's hit count")
    if cnt["tasks_explained_restart"]:
        out.append(f"{run_id}: checks: {cnt['tasks_explained_restart']} task(s) restarted a "
                   f"pass within an attempt: all lines sum above the result, the last pass "
                   f"equals it (explained_restart)")
    if cnt["hits_out_of_range"]:
        out.append(f"{run_id}: checks: {cnt['hits_out_of_range']} listed hit record(s) have a "
                   f"group index outside 1..N")
    if cnt["duplicate_keys"]:
        out.append(f"{run_id}: checks: {cnt['duplicate_keys']} listed hit record(s) occur more "
                   f"than once ({cnt['duplicate_extra_records']} extra occurrence(s) of "
                   f"{cnt['hits_listed']} listed)")
    if cnt["dispersion_flag"]:
        out.append(f"{run_id}: checks: per-line matches_n is overdispersed or underdispersed "
                   f"(conditional index {cnt['dispersion_index']:.3g}, p_over "
                   f"{cnt['dispersion_p_over']:.3g}, p_under {cnt['dispersion_p_under']:.3g}; "
                   f"flag only, nothing filtered)")
    if cnt["lines_flagged"]:
        out.append(f"{run_id}: checks: {cnt['lines_flagged']} line(s) flagged as Poisson "
                   f"outliers (see checks.csv)")
    return out


def solved_rows(run: Run, label: str, lines: list[dict[str, Any]]
                ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """solved_groups_t.csv rows: one per counted line (matches known) in the loop's order of
    receipt. A group is solved at its first listed hit. A line whose matches_n exceeds its listed
    records hit the list cap: hits beyond it are unseen, so the observed curve is a lower bound
    from that line on."""
    sizes, how = group_sizes(run)
    got = _counted_by_time(run, lines, known=True)
    info: dict[str, Any] = {"N": run.N, "how": how, "sizes_ok": sizes is not None,
                            "rows": 0, "observed": None, "expected": None, "sd": None,
                            "lines_at_cap": 0, "hits_unseen": 0}
    if not got:
        return [], info
    scale = 2.0**run.D if run.D is not None else None
    t0 = run.t0 if run.t0 is not None else got[0]["received_at"]  # matches_t's origin
    solved: set[int] = set()
    tries = hits = capped = unseen = 0
    rows: list[dict[str, Any]] = []
    for r in got:
        tries += r["tries"]
        hits += r["matches_n"]
        listed = r.get("hits") or []
        for rec in listed:
            k = hit_key(r, rec)
            if k is not None and (run.N is None or 1 <= k[2] <= run.N):
                solved.add(k[2])
        if r["matches_n"] > len(listed):
            capped += 1
            unseen += r["matches_n"] - len(listed)
        exp = lo = hi = None
        if sizes is not None and scale is not None:
            ps = [-math.expm1(-tries * m / scale) for m in sizes]
            exp = sum(ps)
            sd = math.sqrt(sum(p * (1.0 - p) for p in ps))
            lo, hi = max(0.0, exp - 1.96 * sd), min(float(len(sizes)), exp + 1.96 * sd)
            info["sd"] = sd
        rows.append({"label": label, "run": run.id, "D": run.D, "N": run.N,
                     "s_since_run_start": r["received_at"] - t0,
                     "log2_cum_tries": log2(tries), "cum_hits": hits,
                     "cum_solved_observed": len(solved), "cum_solved_expected": exp,
                     "band_lo": lo, "band_hi": hi, "lines_at_cap": capped,
                     "lower_bound": capped > 0})
    info.update(rows=len(rows), observed=len(solved), expected=rows[-1]["cum_solved_expected"],
                band=(rows[-1]["band_lo"], rows[-1]["band_hi"]), lines_at_cap=capped,
                hits_unseen=unseen)
    return rows, info


def solved_setup_rows(run: Run, label: str, info: dict[str, Any]) -> list[dict[str, Any]]:
    """Run-level rows (card "all": solved groups are not per card) for setups.csv."""
    base = {"label": label, "run": run.id, "card": "run", "vendor": "run", "N": run.N,
            "M": run.M, "K": run.K, "log2_K": log2(run.K), "D": run.D}
    cap = (f"{info['lines_at_cap']} line(s) hit the {MATCH_LIST_CAP}-record list cap "
           f"({info['hits_unseen']} hits unlisted): the observed count is a lower bound"
           if info["lines_at_cap"] else "")
    obs, exp = info["observed"], info["expected"]
    why = "no counted stat line with match fields"
    why_exp = "the run's difficulty, groups or group_size could not be read"
    lo, hi = info.get("band", (None, None))
    return [
        _row(base, "solved_groups_observed", obs, "measured", "groups", n=run.N,
             method="distinct groups with a listed hit at the end of the run", note=cap,
             why_missing=why),
        _row(base, "solved_groups_expected", exp, "derived", "groups", lo=lo, hi=hi, n=run.N,
             method="sum over groups of 1 - exp(-tries x M_g / 2^D); band = 1.96 sd, "
                    "variance = sum p_g (1 - p_g) (independent Bernoullis); " + info["how"],
             why_missing=why_exp if obs is not None else why),
        _row(base, "solved_groups_ratio", obs / exp if obs is not None and exp else None,
             "derived", "observed/expected", n=run.N,
             method="observed / expected solved groups", note=cap,
             why_missing=why_exp if obs is not None else why),
    ]


# --- figures -------------------------------------------------------------------------------------

# dataviz reference palette (light mode; validated with the skill's validate_palette.js:
# slots 1-4 pass the adjacent-pair CVD and normal-vision floors; contrast relief is the CSVs).
SURFACE, INK, INK2, GRID, AXIS = "#ffffff", "#191919", "#666666", "#e7e7e7", "#c2c2c2"
SERIES = ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")
CARD_ORDER = ("RTX 3090", "RTX 4090", "RTX 5080", "RTX 5090")
DPI = 144  # 1 pt = 2 px
LINE, HAIR, MARK = 1.0, 0.5, 4.0  # 2 px lines, 1 px hairlines, 8 px markers


VENDOR_MARKERS = {"salad": "o", "vast": "s", "runpod": "D"}


def _card_colors(cards: Iterable[str]) -> dict[str, str]:
    """Colour follows the card, never its rank: the known cards keep fixed slots (a ninth card
    gets none and is left out of the figure, named in its note)."""
    extra = sorted(set(cards) - set(CARD_ORDER))
    order = list(CARD_ORDER) + extra
    return {c: SERIES[i] for i, c in enumerate(order) if i < len(SERIES)}


def _k_text(lk: float | None) -> str:
    if lk is None:
        return "?"
    return f"{lk:g}" if lk == int(lk) else f"{lk:.2f}"


def _style(ax: Any, grid_axis: str = "y") -> None:
    ax.set_facecolor(SURFACE)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(AXIS)
        ax.spines[s].set_linewidth(HAIR)
    ax.grid(True, axis=grid_axis, color=GRID, linewidth=HAIR, linestyle="-")
    ax.set_axisbelow(True)
    ax.tick_params(colors=INK2, labelsize=7, width=HAIR, length=3)
    ax.xaxis.label.set_color(INK2)
    ax.yaxis.label.set_color(INK2)
    ax.xaxis.label.set_size(8)
    ax.yaxis.label.set_size(8)
    try:  # no "+2.199e1" offsets: ticks carry their own values
        ax.ticklabel_format(useOffset=False, style="plain")
    except AttributeError:
        pass


def _empty(ax: Any, why: str) -> None:
    ax.text(0.5, 0.5, why, ha="center", va="center", color=INK2, fontsize=8,
            transform=ax.transAxes)


def _short(run_id: str) -> str:
    return run_id[-6:]


def _pad_limits(ax: Any, xs: list[float], axis: str, pad: float) -> None:
    """Keep a nearly-degenerate axis readable: at least ``pad`` either side of the data."""
    lo, hi = min(xs), max(xs)
    if hi - lo < 2 * pad:
        mid = (lo + hi) / 2
        (ax.set_xlim if axis == "x" else ax.set_ylim)(mid - pad, mid + pad)


def figures(out: Path, label: str, setups: list[dict[str, Any]],
            mt: list[dict[str, Any]], scaling: list[dict[str, Any]]) -> tuple[dict[str, Any],
                                                                             str | None]:
    """The four PNGs (dataviz rules: thin 2 px marks, 8 px markers with a 2 px surface ring,
    hairline solid grid, text in ink never in series colour, fixed card-to-colour slots, vendor
    as marker shape, a legend for two or more series, one axis per chart). The CSVs are each
    figure's table view."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.ticker import FixedLocator, FuncFormatter, NullLocator
    except ImportError:
        return {}, "matplotlib is not installed: no figures (the CSVs hold every value)"
    plt.rcParams.update({"font.family": "sans-serif", "figure.facecolor": SURFACE,
                         "savefig.facecolor": SURFACE, "text.color": INK})
    figs: dict[str, Any] = {}

    def save(fig: Any, name: str, title: str, xl: str, yl: str, note: str = "") -> None:
        fig.suptitle(title, color=INK, fontsize=10, x=0.01, ha="left")
        fig.tight_layout(rect=(0, 0, 1, 0.96))
        fig.savefig(out / f"{name}.png", dpi=DPI, bbox_inches="tight")
        plt.close(fig)
        figs[name] = {"file": f"{name}.png", "title": title, "x_label": xl, "y_label": yl}
        if note:
            figs[name]["note"] = note

    def marker(vendor: str) -> str:
        return VENDOR_MARKERS.get(vendor, "^")

    # 1. matches(t) with the expected curve, one panel per run
    by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in mt:
        by_run[r["run"]].append(r)
    runs = sorted(by_run)[:12]
    left_out = sorted(by_run)[12:]
    xl, yl = "minutes since the run started (loop clock)", "matches, cumulative"
    cols = max(1, min(3, len(runs)))
    rows_n = max(1, math.ceil(len(runs) / cols))
    fig, axes = plt.subplots(rows_n, cols, figsize=(3.8 * cols, 2.8 * rows_n), squeeze=False)
    for ax in axes.flat:
        _style(ax)
    if not runs:
        _empty(axes[0][0], "no stat lines")
    for ax, rid in zip(axes.flat, runs):
        rs = by_run[rid]
        x = [r["minute"] for r in rs]
        exp = [r["cum_matches_expected"] for r in rs]
        if all(e is not None for e in exp):
            ax.fill_between(x, [r["band_lo"] for r in rs], [r["band_hi"] for r in rs],
                            color=INK2, alpha=0.10, linewidth=0,
                            label="expected, 95% Poisson band")
            ax.plot(x, exp, color=INK2, linewidth=LINE, linestyle=(0, (4, 3)),
                    label="expected = tries x K / 2^D")
        ax.step(x, [r["cum_matches_observed"] for r in rs], where="post", color=SERIES[0],
                linewidth=LINE, label="observed")
        last = rs[-1]
        e_txt = f" / {last['cum_matches_expected']:.1f} expected" if exp[-1] is not None else ""
        ax.text(0.98, 0.04, f"{last['cum_matches_observed']} observed{e_txt}",
                transform=ax.transAxes, ha="right", va="bottom", fontsize=7, color=INK2)
        ax.set_title(f"{_short(rid)} · D={last['D']} · K=2^{_k_text(last['log2_K'])}",
                     fontsize=8, color=INK, loc="left")
        ax.set_xlabel(xl)
        ax.set_ylabel(yl)
        ax.set_ylim(bottom=0)
    for ax in list(axes.flat)[len(runs):]:
        if runs:
            ax.set_visible(False)
    if runs:
        axes[0][0].legend(fontsize=7, frameon=False, labelcolor=INK2, loc="upper left")
    save(fig, "matches_t", f"Matches against time, observed and expected ({label})", xl, yl,
         note=f"runs left out (12 panels at most): {', '.join(left_out)}" if left_out else "")

    # 2. sustained tries/s per setup (2^x): dot + bootstrap interval, one series
    pts = [r for r in setups if r["quantity"] == "log2_tries_per_s" and r["card"] != "all"
           and r["value"] is not None]
    pts.sort(key=lambda r: r["value"])
    names = [f"{r['card']} · {r['vendor']} · K=2^{_k_text(r['log2_K'])} · D={r['D']} · "
             f"{_short(r['run'])}" for r in pts]
    xl = "sustained tries/s per machine (2^x): median, 95% bootstrap over machines"
    fig, ax = plt.subplots(figsize=(7.0, 1.0 + 0.32 * max(1, len(pts))))
    _style(ax, grid_axis="x")
    for i, r in enumerate(pts):
        if r["ci_lo"] is not None and r["ci_hi"] is not None:
            ax.plot([r["ci_lo"], r["ci_hi"]], [i, i], color=SERIES[0], linewidth=LINE,
                    solid_capstyle="round")
        ax.plot([r["value"]], [i], "o", color=SERIES[0], markersize=MARK,
                markeredgecolor=SURFACE, markeredgewidth=1.0)
        ax.annotate(f"n={r['n']}", (r["ci_hi"] if r["ci_hi"] is not None else r["value"], i),
                    xytext=(6, -2.5), textcoords="offset points", fontsize=6, color=INK2)
    ax.set_yticks(range(len(pts)), names)
    ax.yaxis.grid(False)
    if pts:
        _pad_limits(ax, [r["value"] for r in pts], "x", 0.25)
        ax.set_ylim(-0.6, len(pts) - 0.4)
    else:
        _empty(ax, "no machine has a sustained rate")
    ax.set_xlabel(xl)
    save(fig, "tries_per_s", f"Sustained tries/s per setup, 2^x tries/s ({label})", xl, "")

    # 3. expected matches per $ (in-task) against K: hue = card, marker = vendor
    mp = [r for r in setups if r["quantity"] == "matches_per_usd_in_task" and r["card"] != "all"
          and r["value"] is not None and r["log2_K"] is not None]
    many_d = len({r["D"] for r in mp}) > 1
    series: dict[tuple[str, str, Any], list[dict[str, Any]]] = defaultdict(list)
    for r in mp:
        series[(r["card"], r["vendor"], r["D"] if many_d else "")].append(r)
    colors = _card_colors(c for c, _, _ in series)
    xl = "keys K = N x M (2^x)"
    yl = "expected matches per $ (2^x), in-task"
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    _style(ax)
    order = list(colors)
    keys = sorted(series, key=lambda k: (order.index(k[0]) if k[0] in colors else 99, k[1],
                                         str(k[2])))
    shown = [k for k in keys if k[0] in colors]
    dropped = [k for k in keys if k[0] not in colors]
    xs_all: list[float] = []
    ys_all: list[float] = []
    for k in shown:
        rs = sorted(series[k], key=lambda r: r["log2_K"])
        name = " · ".join(p for p in (k[0], k[1], f"D={k[2]}" if k[2] != "" else "") if p)
        xs = [r["log2_K"] for r in rs]
        ys = [math.log2(r["value"]) for r in rs]
        xs_all += xs
        ys_all += ys
        for r, y in zip(rs, ys):
            if r["ci_lo"] and r["ci_hi"]:
                ax.plot([r["log2_K"]] * 2, [math.log2(r["ci_lo"]), math.log2(r["ci_hi"])],
                        color=colors[k[0]], linewidth=LINE, solid_capstyle="round")
        ax.plot(xs, ys, "-", marker=marker(k[1]), color=colors[k[0]], linewidth=LINE,
                markersize=MARK, markeredgecolor=SURFACE, markeredgewidth=1.0, label=name)
        if len(shown) <= 4:
            ax.annotate(name, (xs[-1], ys[-1]), xytext=(7, 0), textcoords="offset points",
                        va="center", fontsize=7, color=INK2)
    if shown:
        ax.legend(fontsize=7, frameon=False, labelcolor=INK2, loc="best")
        _pad_limits(ax, xs_all, "x", 1.0)
        _pad_limits(ax, ys_all, "y", 0.5)
    else:
        _empty(ax, "no setup has an in-task cost")
    ax.set_xlabel(xl)
    ax.set_ylabel(yl)
    save(fig, "matches_per_usd_vs_k",
         f"Expected matches per $ against K, at each run's D ({label})", xl, yl,
         note=("left out (no colour slot): " + ", ".join(k[0] for k in dropped))
         if dropped else "")

    # 4. scaling efficiency against machines alive (base-2 log axis)
    eff = [r for r in scaling if r["quantity"] == "efficiency" and r["value"] is not None
           and r["machines"]]
    by_card: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in eff:
        by_card[r["card"]].append(r)
    colors = _card_colors(by_card)
    xl = "machines alive (base-2 log scale)"
    yl = "efficiency: aggregate / ideal"
    fig, ax = plt.subplots(figsize=(6.4, 3.8))
    _style(ax)
    ax.axhline(1.0, color=AXIS, linewidth=HAIR)
    ax.annotate("linear (1.0)", (0.0, 1.0), xycoords=("axes fraction", "data"),
                xytext=(4, 3), textcoords="offset points", ha="left", fontsize=7, color=INK2)
    top = 1.1
    xs_all = []
    for c, rs in sorted(by_card.items(), key=lambda kv: list(colors).index(kv[0])
                        if kv[0] in colors else 99):
        if c not in colors:
            continue
        rs.sort(key=lambda r: r["machines"])
        xs, ys = [float(r["machines"]) for r in rs], [r["value"] for r in rs]
        xs_all += xs
        top = max(top, *ys)
        ax.plot(xs, ys, "-o", color=colors[c], linewidth=LINE, markersize=MARK,
                markeredgecolor=SURFACE, markeredgewidth=1.0, label=c)
        if len(by_card) == 1:  # several series: the legend names them (labels would collide)
            ax.annotate(f"{ys[-1]:.2f} at {xs[-1]:g}", (xs[-1], ys[-1]), xytext=(0, -12),
                        textcoords="offset points", ha="center", fontsize=7, color=INK2)
    if xs_all:
        ax.set_xscale("log", base=2)
        lo = 2.0 ** math.floor(math.log2(min(xs_all)) - 0.5)
        hi = 2.0 ** math.ceil(math.log2(max(xs_all)) + 0.5)
        ax.set_xlim(lo, hi)
        ticks = [2.0**e for e in range(int(math.log2(lo)), int(math.log2(hi)) + 1)]
        ax.xaxis.set_major_locator(FixedLocator(ticks))
        ax.xaxis.set_minor_locator(NullLocator())
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
        if len(by_card) > 1:
            ax.legend(fontsize=7, frameon=False, labelcolor=INK2, loc="lower left")
    else:
        _empty(ax, "no run has a steady state")
    ax.set_ylim(0, top * 1.08)
    ax.set_xlabel(xl)
    ax.set_ylabel(yl)
    save(fig, "scaling_efficiency", f"Scaling efficiency against fleet size ({label})", xl, yl,
         note="ideal = the sum over the machines alive of their card's single-machine rate "
              "(scaling.csv names the reference)")
    return figs, None


def solved_figure(out: Path, label: str, rows: list[dict[str, Any]]
                  ) -> tuple[dict[str, Any], str | None]:
    """Solved groups against time, observed vs expected with its 95% band, one panel per run;
    a dotted line marks the first line that hit the list cap (observed is a lower bound from
    there)."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return {}, "matplotlib is not installed: no figures (the CSVs hold every value)"
    by_run: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_run[r["run"]].append(r)
    runs = sorted(by_run)[:16]
    left_out = sorted(by_run)[16:]
    if not runs:
        return {}, None
    cols = max(1, min(4, len(runs)))
    rows_n = math.ceil(len(runs) / cols)
    fig, axes = plt.subplots(rows_n, cols, figsize=(3.4 * cols, 2.7 * rows_n), squeeze=False)
    xl, yl = "seconds since the run started (loop clock)", "groups solved, cumulative"
    for ax in axes.flat:
        _style(ax)
    for ax, rid in zip(axes.flat, runs):
        rs = by_run[rid]
        x = [r["s_since_run_start"] for r in rs]
        if all(r["cum_solved_expected"] is not None for r in rs):
            ax.fill_between(x, [r["band_lo"] for r in rs], [r["band_hi"] for r in rs],
                            color=INK2, alpha=0.10, linewidth=0, label="expected, 95% band")
            ax.plot(x, [r["cum_solved_expected"] for r in rs], color=INK2, linewidth=LINE,
                    linestyle=(0, (4, 3)), label="expected")
        ax.step(x, [r["cum_solved_observed"] for r in rs], where="post", color=SERIES[0],
                linewidth=LINE, label="observed")
        first_cap = next((r for r in rs if r["lower_bound"]), None)
        if first_cap is not None:
            ax.axvline(first_cap["s_since_run_start"], color=SERIES[1], linewidth=HAIR, linestyle=":")
            ax.text(first_cap["s_since_run_start"], 0.02, " list cap hit: observed is a lower bound from here",
                    transform=ax.get_xaxis_transform(), fontsize=6, color=INK2, va="bottom")
        last = rs[-1]
        e = last["cum_solved_expected"]
        ax.text(0.98, 0.04 if first_cap is None else 0.14,
                f"{last['cum_solved_observed']} observed"
                + (f" / {e:.0f} expected" if e is not None else ""),
                transform=ax.transAxes, ha="right", va="bottom", fontsize=7, color=INK2)
        ax.set_title(f"{_short(rid)} · D={last['D']} · N={last['N']}", fontsize=8, color=INK,
                     loc="left")
        ax.set_xlabel(xl)
        ax.set_ylabel(yl)
        ax.set_ylim(bottom=0)
    for ax in list(axes.flat)[len(runs):]:
        ax.set_visible(False)
    axes[0][0].legend(fontsize=7, frameon=False, labelcolor=INK2, loc="upper left")
    title = f"Solved groups against time, observed and expected ({label})"
    fig.suptitle(title, color=INK, fontsize=10, x=0.01, ha="left")
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(out / "solved_groups_t.png", dpi=DPI, bbox_inches="tight")
    plt.close(fig)
    rec = {"file": "solved_groups_t.png", "title": title, "x_label": xl, "y_label": yl}
    if left_out:
        rec["note"] = f"runs left out (16 panels at most): {', '.join(left_out)}"
    return {"solved_groups_t": rec}, None


# --- main ----------------------------------------------------------------------------------------


def analyse(paths: list[Path], out: Path, label: str) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    loaded: list[tuple[Run, dict[str, dict[str, Any]], list[dict[str, Any]]]] = []
    for p in paths:
        run = Run(p)
        minfo = machine_info(run)
        lines = stat_lines(run, minfo)
        attach_rates(minfo, lines)
        loaded.append((run, minfo, lines))
    refs = single_refs([(r, m) for r, m, _ in loaded])
    all_lines, all_machines, setups, mt, scaling = [], [], [], [], []
    solved: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    check_counts: dict[str, dict[str, int]] = {}
    for run, minfo, lines in loaded:
        all_lines += [dict(r, label=label) for r in lines]
        all_machines += [dict(m, label=label, run=run.id) for m in minfo.values()]
        groups: dict[tuple[str, str], list[str]] = defaultdict(list)
        for k, m in minfo.items():
            groups[(m["card"], m["vendor"])].append(k)
        for (card, vendor), keys in sorted(groups.items()):
            setups += setup_rows(run, label, keys, card, vendor, minfo)
        setups += setup_rows(run, label, sorted(minfo), "all", "all", minfo)
        sg_rows, sg_info = solved_rows(run, label, lines)
        solved += sg_rows
        setups += solved_setup_rows(run, label, sg_info)
        chk_rows, chk_counts = check_rows(run, label, lines)
        checks += chk_rows
        check_counts[run.id] = chk_counts
        mt += matches_t_rows(run, label, lines)
        scaling += scaling_rows(run, label, minfo, lines, refs)
    write_csv(out / "stat_lines.csv", [c for c, _, _ in STAT_COLS], all_lines)
    write_csv(out / "machines.csv", [c for c, _, _ in MACHINE_COLS], all_machines)
    write_csv(out / "setups.csv", SETUP_COLS, setups)
    write_csv(out / "matches_t.csv", MATCHES_T_COLS, mt)
    write_csv(out / "scaling.csv", SCALING_COLS, scaling)
    write_csv(out / "solved_groups_t.csv", SOLVED_T_COLS, solved)
    write_csv(out / "checks.csv", CHECKS_COLS, checks)
    summary: dict[str, Any] = {
        "label": label, "tool": "scripts/powchain_measure.py",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kinds": KIND_TEXT,
        "assumptions": {
            "billing_tail_s": {v: q(TAIL_S[v], "assumed", "s", note=TAIL_NOTE[v])
                               for v in sorted(TAIL_S)},
            "salad_price": {"kind": "assumed",
                            "note": "Salad's batch list price is taken as what Salad bills "
                                    "(spec 8a): every Salad $ figure is assumed"},
            "unseen_dph_factor": q(UNSEEN_DPH_FACTOR, "assumed", "x the offer's $/h",
                                   note="R39, Vast only: until a listing shows the billed "
                                        "price (another provider's offer stands in as it is)"),
        },
        "runs": [dict(run_summary(run, minfo, lines),
                      checks=check_summary(check_counts[run.id]))
                 for run, minfo, lines in loaded],
        "pooled_by_D": pooled([(run, lines) for run, _, lines in loaded]),
        "problems": [p for run, _, _ in loaded for p in run.problems],
        "columns": {
            "stat_lines.csv": {c: {"unit": u, "kind": k} for c, u, k in STAT_COLS},
            "machines.csv": {c: {"unit": u, "kind": k} for c, u, k in MACHINE_COLS},
            "matches_t.csv": {c: {"unit": u, "kind": k} for c, (u, k) in MATCHES_T_META.items()},
            "setups.csv": _long_meta(SETUP_COLS),
            "scaling.csv": _long_meta(SCALING_COLS),
            "solved_groups_t.csv": SOLVED_T_META,
            "checks.csv": CHECKS_META,
        },
        "figures": {},
    }
    for run, _, _ in loaded:  # the checks' counts, in the problems list too
        summary["problems"] += check_problems(run.id, check_counts[run.id])
    path = out / "summary.json"
    path.write_text(json.dumps(summary, indent=1, default=str) + "\n", encoding="utf-8")
    # figures last: nothing they do may cost the tables or the summary already written
    try:
        figs, skipped = figures(out, label, setups, mt, scaling)
        sg_figs, sg_skipped = solved_figure(out, label, solved)
        figs.update(sg_figs)
        skipped = skipped or sg_skipped
    except Exception as e:  # noqa: BLE001 -- any renderer failure is reported, never raised
        figs, skipped = {}, None
        why = f"figures: not drawn ({type(e).__name__}: {e})"
        summary["problems"].append(why)  # main() prints every problem to stderr
    summary["figures"] = figs
    if skipped:
        summary["figures_skipped"] = skipped
    path.write_text(json.dumps(summary, indent=1, default=str) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("runs", nargs="+", type=Path, help="run directories (runs/<job_id>)")
    ap.add_argument("--out", type=Path, required=True, help="directory for the CSVs, figures "
                                                            "and summary.json")
    ap.add_argument("--label", default=None, help="name of this set of runs (default: --out's "
                                                  "name)")
    a = ap.parse_args(argv)
    bad = [str(p) for p in a.runs if not p.is_dir()]
    if bad:
        print(f"not a run directory: {', '.join(bad)}", file=sys.stderr)
        return 2
    paths = list(dict.fromkeys(p.resolve() for p in a.runs))
    summary = analyse(paths, a.out, a.label or a.out.resolve().name)
    for p in summary["problems"]:
        print(f"problem: {p}", file=sys.stderr)
    print(json.dumps({"out": str(a.out), "runs": len(paths),
                      "figures": sorted(summary["figures"]),
                      "problems": len(summary["problems"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
