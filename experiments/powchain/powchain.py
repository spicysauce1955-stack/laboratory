"""powchain: a multiply-hash-XOR proof-of-work chain over a 2048-bit prime (a live-task workload).
Two modes of the shared value v (``v_mode``, default ``chain``).

One try is ``y = v^b mod p``, ``h = SHA-1(y as 256 bytes)``; it matches key ``K^i_j`` when h and
the key agree in their last ``difficulty`` bits (every key of every group is checked on every
try). Task seed s covers the exponents ``[1 + s*work, 1 + (s+1)*work)`` split into ``chains``
contiguous chains; step t tries ``b = chain_start(c) + t`` for every chain c, each chain advancing
by one multiplication (``y <- y * v mod p``). The shared value v comes from ``LAB_LIVE_IN``
(``public = {"swaps": e, "v": hex}``), else v_0; it is re-read between units of work and on a
higher ``swaps`` every chain restarts from ``pow(v, b, p)`` at its current exponent. Each match is
appended to ``LAB_LIVE_OUT`` as a ``hit`` line and the scan carries on.

``v_mode=rotate``: every epoch has its own v that never repeats (derive.py: ``v_e`` from a hash
of the epoch number), and each machine steps through them on its own clock: the epoch
``e = floor(unix_time / rotate_s)`` (``rotate_s``, default 30) puts v_e in force. The epoch is read where ``LAB_LIVE_IN`` is
re-read (the CPU path every ``CPU_CHECK_STEPS`` steps, the GPU path once per launch) and a higher
epoch is a switch exactly as above (switch record ``{"epoch", "v", "first_step", "at"}``, every
chain restarts from ``pow(v, b, p)``). Hits carry ``epoch`` instead of ``swaps``. ``LAB_LIVE_IN``
is read only for ``public.solved_hex`` (bit i-1 set = group i solved): a hit on a solved group is
not written, every key is still checked. The clock is injectable (``clock=``; ``wall_clock``).

Parameters (``key=value`` argv): work, chains, difficulty, groups, group_size (M or lo-hi),
prime_seed, key_seed, backend=auto|cpu|gpu (auto = gpu when usable, else cpu), launch_s (target
seconds per GPU launch), v_mode=chain|rotate, rotate_s (seconds per epoch),
mul_impl=auto|shoup|shoupf|shoupl|eo|eo16|mont32|r28 (GPU multiplication kernel, same results),
lookup=auto|plain|cs|csb|pipe|pipe_cs|pipe_csb|fence|csb_fence|pipe_fence|pipe_csb_fence (GPU
key-table lookup schedule, same results; gpu_powchain.LOOKUPS, auto per architecture in
gpu_powchain.resolve_lookup), stat_every (rotate mode only: epochs per ``stat`` line, default 1;
see ``EpochStats``), mode=search|measure (default search) and measure mode's stop-rule keys
measure_target_matches (>= 1, default 1537), measure_max_s (>= 60, default 1200) and
measure_max_tries (>= 0, default 0 = none), which only the referee reads.

``mode=measure`` (needs ``v_mode=rotate``): nothing is solved and every match counts. The task
writes no hit lines and never reads ``LAB_LIVE_IN``; every owner goes into its epoch's stat line
(``matches``, the first ``MATCH_LIST_CAP`` listed, ``matches_n`` exact; ``gpu`` the telemetry
read started as that epoch began, with its own ``read_s``, never waited for: null on the first
line, when the read has not finished, and on the CPU path) and into result.json's ``matches``,
which also gains
``mode: "measure"`` and carries no ``solved_matches``. Search mode's outputs are unchanged byte for
byte.
Env: LAB_SEED, LAB_RUN_DIR, optional LAB_LIVE_IN, LAB_LIVE_OUT. Outputs in
$LAB_RUN_DIR: result.json, metrics.jsonl (cumulative ``tries``, final ``tries_per_s``),
effective_config.json. Exit 1 on a bad config (before any work). No dependency on ``lab``.
The CPU backend (pure Python: ``pow``, ``hashlib``) is the ground truth.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import derive

DEFAULTS: dict[str, str] = {
    "work": str(1 << 34), "chains": "4096", "difficulty": "52", "groups": "1024",
    "group_size": "4096", "prime_seed": "0", "key_seed": "0", "backend": "auto", "launch_s": "0.5",
    "v_mode": "chain", "rotate_s": str(derive.DEFAULT_ROTATE_S),
    "mul_impl": "auto", "lookup": "auto", "stat_every": "1",
    "mode": "search", **{k: str(d) for k, (d, _least) in derive.MEASURE_KEYS.items()},
}
BACKENDS = ("auto", "cpu", "gpu")
SAMPLE_K = 64
MAX_WORK = 1 << 50
REPORT_EVERY_S = 5.0  # progress is flushed at least this often (contract: <= 10 s)
CPU_CHECK_STEPS = 1 << 10  # CPU path: steps between LAB_LIVE_IN re-reads and progress checks
SOLVED_HITS_CAP = 60  # [b, i, j] entries one stat line lists (its count stays exact); ~2 KB
MAX_STAT_EVERY = 1 << 16
LIVE_MAX_MESSAGES = 1000  # lines one attempt may send (lab.fleet.live); later ones are dropped
#: Lines kept free for hit lines: per-epoch stat lines stop once this many fewer than the budget
#: are written, and the rest of the span goes out as the one closing line. A 2^40-try task at
#: D=56 writes ~64 hit lines (Poisson mean 2^40 * 2^22 keys / 2^56; 99.9th percentile ~90), so
#: 250 is ~2.7x that; hits themselves are never held back.
HIT_RESERVE = 250
MAX_SOLVED_MATCHES = 1 << 13  # result.json's solved_matches (= verify.MAX_MATCHES)
#: measure mode: matches one stat line lists (``matches_n`` stays exact); 40 entries of
#: [e, b, i, j] at their largest are 2,080 bytes and the whole line 2,427 (gpu filled, read_s
#: included), under the lab's 4,096 (pinned by a test)
MATCH_LIST_CAP = 40


def parse_args(argv: list[str]) -> dict[str, str]:
    out = dict(DEFAULTS)
    for tok in argv:
        if "=" not in tok or tok.startswith("-"):
            continue
        k, _, v = tok.partition("=")
        out[k] = v
    return out


def argv_keys(argv: list[str]) -> list[str]:
    return [t.partition("=")[0] for t in argv if "=" in t and not t.startswith("-")]


def _as_int(name: str, raw: str) -> int:
    try:
        return int(raw.strip(), 10)
    except ValueError:
        raise SystemExit(f"{name} must be a decimal integer, got {raw!r}") from None


def sample_indices(seed: int, digest_xor: str, work: int) -> list[int]:
    """64 distinct indices in [0, work), unknowable before ``digest_xor`` is committed:
    sha256-counter draws of (seed, digest_xor, counter), rejecting repeats."""
    k = min(SAMPLE_K, work)
    out: list[int] = []
    seen: set[int] = set()
    counter = 0
    while len(out) < k:
        raw = hashlib.sha256(b"powchain-sample:%d:%s:%d" % (seed, digest_xor.encode(), counter))
        counter += 1
        i = int.from_bytes(raw.digest()) % work
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def validate(cfg: dict[str, str], seed_raw: str) -> dict[str, Any]:
    """Every check before any work: a bad value exits non-zero with a message, nothing runs."""
    work, chains = _as_int("work", cfg["work"]), _as_int("chains", cfg["chains"])
    diff, groups = _as_int("difficulty", cfg["difficulty"]), _as_int("groups", cfg["groups"])
    pseed, kseed = _as_int("prime_seed", cfg["prime_seed"]), _as_int("key_seed", cfg["key_seed"])
    seed = _as_int("LAB_SEED", seed_raw)
    try:
        launch_s = float(cfg["launch_s"])
    except ValueError:
        raise SystemExit(f"launch_s must be a number, got {cfg['launch_s']!r}") from None
    v_mode = cfg["v_mode"].strip()
    if v_mode not in derive.V_MODES:
        raise SystemExit(f"v_mode must be one of {derive.V_MODES}, got {cfg['v_mode']!r}")
    rotate_s = _as_int("rotate_s", cfg["rotate_s"])
    if not 1 <= rotate_s <= derive.MAX_ROTATE_S:
        raise SystemExit(f"rotate_s must be in 1..{derive.MAX_ROTATE_S} seconds, got {rotate_s}")
    backend = cfg["backend"]
    if backend not in BACKENDS:
        raise SystemExit(f"backend must be one of {BACKENDS}, got {backend!r}")
    if chains < 1:
        raise SystemExit(f"chains must be >= 1, got {chains}")
    if work < chains or work % chains:
        raise SystemExit(f"work must be a positive multiple of chains ({chains}), got {work}")
    if work > MAX_WORK:
        raise SystemExit(f"work must be <= {MAX_WORK} (2^50), got {work}")
    if not 1 <= diff <= derive.MAX_DIFFICULTY:
        raise SystemExit(f"difficulty must be in 1..{derive.MAX_DIFFICULTY}, got {diff}")
    if groups < 1:
        raise SystemExit(f"groups must be >= 1, got {groups}")
    try:
        derive.parse_group_size(cfg["group_size"])
    except ValueError as e:
        raise SystemExit(f"group_size: {e}") from None
    if pseed < 0 or kseed < 0:
        raise SystemExit("prime_seed and key_seed must be >= 0")
    if seed < 0:
        raise SystemExit(f"LAB_SEED must be >= 0, got {seed}")
    if (seed + 1) * work >= 1 << 63:
        raise SystemExit("exponents [1 + seed*work, 1 + (seed+1)*work) exceed 2^63")
    if not 0 < launch_s <= 60:
        raise SystemExit(f"launch_s must be in (0, 60], got {launch_s}")
    stat_every = _as_int("stat_every", cfg["stat_every"])
    if not 1 <= stat_every <= MAX_STAT_EVERY:
        raise SystemExit(f"stat_every must be in 1..{MAX_STAT_EVERY}, got {stat_every}")
    mode = cfg["mode"].strip()
    if mode not in derive.MODES:
        raise SystemExit(f"mode must be one of {derive.MODES}, got {cfg['mode']!r}")
    try:
        measure = derive.measure_params(cfg)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    if mode == "measure" and v_mode != "rotate":
        raise SystemExit("mode=measure needs v_mode=rotate (its matches are judged under each "
                         "epoch's own v)")
    from gpu_powchain import AUTO_IMPL, AUTO_LOOKUP, IMPLS, LOOKUPS  # cupy-free import

    if cfg["mul_impl"] not in (*IMPLS, AUTO_IMPL):
        raise SystemExit(f"mul_impl must be one of {(*IMPLS, AUTO_IMPL)}, got {cfg['mul_impl']!r}")
    if cfg["lookup"] not in (*LOOKUPS, AUTO_LOOKUP):
        raise SystemExit(f"lookup must be one of {(*LOOKUPS, AUTO_LOOKUP)}, got {cfg['lookup']!r}")
    return {"work": work, "chains": chains, "difficulty": diff, "groups": groups,
            "group_size": cfg["group_size"].strip(), "prime_seed": pseed, "key_seed": kseed,
            "seed": seed, "backend": backend, "launch_s": launch_s,
            "v_mode": v_mode, "rotate_s": rotate_s, "mul_impl": cfg["mul_impl"],
            "lookup": cfg["lookup"], "stat_every": stat_every, "mode": mode, **measure}


def gpu_usable() -> bool:
    """True when ``gpu_powchain`` is importable and reports a usable CUDA device."""
    try:
        import gpu_powchain  # type: ignore[import-not-found]

        return bool(gpu_powchain.gpu_available())
    except Exception:  # not shipped yet, no cupy, no driver, no device: all mean "not usable"
        return False


def resolve_backend(backend: str) -> str:
    if backend == "auto":
        return "gpu" if gpu_usable() else "cpu"
    if backend == "gpu" and not gpu_usable():
        raise SystemExit("backend=gpu needs a usable CUDA device with cupy (none found)")
    return backend


def read_live(path: str | None, p: int | None = None) -> tuple[int, int] | None:
    """(swaps, v) from the ``LAB_LIVE_IN`` file, or None when absent/unreadable/malformed (and,
    given the modulus ``p``, when v is outside [2, p-2]: 0, 1 and -1 are degenerate chains). The
    lab replaces the file atomically, so a failed read just means 'no news'."""
    if not path:
        return None
    try:
        pub = json.loads(Path(path).read_text())["public"]
        swaps, v = pub["swaps"], int(pub["v"], 16)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if isinstance(swaps, bool) or not isinstance(swaps, int) or swaps < 0:
        return None
    if p is not None and not 2 <= v <= p - 2:
        return None
    return swaps, v


MAX_SOLVED_HEX = 1 << 14  # chars: 2^16 groups at most (verify.MAX_GROUPS); longer is garbage


def read_solved(path: str | None) -> int:
    """The solved-groups mask of a rotate run from ``LAB_LIVE_IN`` (bit i-1 set = group i is
    solved), 0 (report everything) when the file is absent, unreadable or not a rotate public."""
    if not path:
        return 0
    try:
        pub = json.loads(Path(path).read_text())["public"]
        raw = pub["solved_hex"]
        if pub.get("mode") != "rotate" or not isinstance(raw, str) or len(raw) > MAX_SOLVED_HEX:
            return 0
        return int(raw, 16)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return 0


def wall_clock() -> float:
    """Unix time: the rotate epoch's clock (tests replace it, or pass ``clock=`` to a scan)."""
    return time.time()


def switch_record(swaps: int, v: int, first_step: int, field: str = "swaps") -> dict[str, Any]:
    """A switch-log entry; ``field`` is ``swaps`` (chain mode) or ``epoch`` (rotate mode)."""
    return {field: swaps, "v": f"{v:x}", "first_step": first_step, "at": time.time()}


def hit_record(swaps: int, b: int, i: int, j: int, h: int, field: str = "swaps") -> dict[str, Any]:
    """One hit line (the LAB_LIVE_OUT line and the result.json entry): both backends use this."""
    return {"type": "hit", field: swaps, "b": b, "group": i, "key": j, "digest": f"{h:040x}",
            "found_at": time.time()}


def start_state(
    live_in: str | None, r: derive.Run
) -> tuple[int, int, bool, list[dict[str, Any]]]:
    """(swaps, v, started_live, switch log) at step 0: the live value if the file has one."""
    live = read_live(live_in, r.p)
    swaps, v = live if live is not None else (0, r.v0)
    return swaps, v, live is not None, [switch_record(swaps, v, 0)]


def rotate_start(
    c: dict[str, Any], r: derive.Run, clock: Callable[[], float]
) -> tuple[int, int, list[dict[str, Any]]]:
    """(epoch, v, switch log) at step 0 of a rotate task: v_e for the epoch the clock says now."""
    e = derive.epoch_of(clock(), c["rotate_s"])
    v = derive.derive_v(c["key_seed"], e, r.p)
    return e, v, [switch_record(e, v, 0, "epoch")]


class EpochStats:
    """Rotate mode's per-epoch ``stat`` lines (both backends share this, so their fields agree).

    What a task did under each epoch it searched in, appended to ``LAB_LIVE_OUT`` as
    ``{"type": "stat", "epoch", "tries", "rows", "owners", "owners_open", "solved_view",
    "solved_hits": [[b, i, j], ...], "solved_hits_n", "t"}``: ``tries`` exact (launch-granular on
    the GPU), ``rows`` the matching tries / kernel hit rows, ``owners`` the (i, j) they resolved
    to, ``owners_open`` those written as hit lines, ``solved_hits`` the owners skipped because
    the task's solved mask said so (at most ``SOLVED_HITS_CAP`` listed, ``solved_hits_n`` exact),
    ``solved_view`` the popcount of that mask at the last launch/re-read, ``t`` the worker's wall
    clock. A line is written when the task moves to a higher epoch and once when the search ends.
    With ``every`` > 1 one line covers that many epochs (``epoch`` = the last, ``epochs`` = how
    many, all sums exact over the span); at ``every`` = 1 the line has no ``epochs`` key.

    Message budget: the lab drops every line of an attempt past its ``LIVE_MAX_MESSAGES`` = 1,000th
    (by position, hit or stat). A 2^40-try task lasts ~60-110 epochs (30 s each) plus ~64 hit
    lines, so a stat line per epoch fits; a slower or longer task would not, so this class counts
    every line the task writes (``hit_rows``' ``opened``, its own stat lines) and, once that
    reaches ``LIVE_MAX_MESSAGES - HIT_RESERVE``, stops writing per-epoch lines: the span keeps
    accumulating (sums stay exact) and ``close`` writes it as one line with ``epochs`` > 1. Hit
    lines are never held back. With ``every`` > 1, or a span over several epochs, ``solved_hits``
    entries are ``[epoch, b, i, j]`` (``[b, i, j]`` for one epoch). ``out`` None counts only.
    ``clock`` is the line's ``t`` source (default ``time.time``).

    **Measure mode** (``measure=True``, ``mode=measure``): every owner is a match and nothing is
    solved, so the line is ``{"type": "stat", "mode": "measure", "epoch", ["epochs",] "tries",
    "rows", "owners", "matches": [[b, i, j], ...], "matches_n", "gpu", "t"}``: ``matches`` lists
    the first ``MATCH_LIST_CAP`` owners found (``[epoch, b, i, j]`` when the line spans several
    epochs, as above), ``matches_n`` (= ``owners``) is exact, and ``gpu`` is the GPU telemetry
    (``self.gpu``, null until something sets it). Same spans and the same line budget; the task
    writes no hit lines, so every line it writes is a stat line."""

    def __init__(self, epoch: int, out: Any, every: int = 1,
                 clock: Callable[[], float] = time.time, measure: bool = False) -> None:
        self.out, self.every, self.clock = out, max(1, every), clock
        self.epoch, self.closed_epochs = epoch, 0
        self.tries = self.rows = self.owners = self.owners_open = 0
        self.solved_view = self.solved_hits_n = 0
        self.solved_hits: list[list[int]] = []
        self.lines = 0
        self.wrote = 0  # lines this task has written to LAB_LIVE_OUT: hits and stats
        self.measure = measure
        self.matches_n = 0
        self.matches: list[list[int]] = []
        self.gpu: dict[str, Any] | None = None

    def hit_rows(self, rows: int, owners: int, opened: int) -> None:
        self.rows += rows
        self.owners += owners
        self.owners_open += opened
        self.wrote += opened  # each opened owner is one hit line

    def skipped(self, b: int, i: int, j: int) -> None:
        """An owner skipped because the solved mask said so."""
        self.solved_hits_n += 1
        if len(self.solved_hits) < SOLVED_HITS_CAP:
            self.solved_hits.append([self.epoch, b, i, j])

    def matched(self, b: int, i: int, j: int) -> None:
        """Measure mode: an owner, i.e. a match (the caller also counts it in ``hit_rows``)."""
        self.matches_n += 1
        if len(self.matches) < MATCH_LIST_CAP:
            self.matches.append([self.epoch, b, i, j])

    def switch(self, epoch: int) -> None:
        """The task moves to a higher epoch: the one it leaves is complete."""
        self.closed_epochs += 1
        if self.closed_epochs >= self.every and self.wrote < LIVE_MAX_MESSAGES - HIT_RESERVE:
            self.flush(0)
        self.epoch = epoch

    def flush(self, open_epochs: int) -> None:
        """Write the pending span: the epochs closed so far plus ``open_epochs`` (1 for the
        epoch the task is still in, if it searched anything). Nothing when it spans none."""
        epochs = self.closed_epochs + open_epochs
        if not epochs:
            return
        if self.measure:
            self._write(self._measure_line(epochs))
            return
        line: dict[str, Any] = {
            "type": "stat", "epoch": self.epoch, "tries": self.tries, "rows": self.rows,
            "owners": self.owners, "owners_open": self.owners_open,
            "solved_view": self.solved_view,
            "solved_hits": ([x[1:] for x in self.solved_hits] if epochs == 1
                            else self.solved_hits),
            "solved_hits_n": self.solved_hits_n, "t": round(self.clock(), 3)}
        if self.every > 1 or epochs > 1:
            line["epochs"] = epochs
        self._write(line)

    def _measure_line(self, epochs: int) -> dict[str, Any]:
        line: dict[str, Any] = {"type": "stat", "mode": "measure", "epoch": self.epoch}
        if self.every > 1 or epochs > 1:
            line["epochs"] = epochs
        line.update(tries=self.tries, rows=self.rows, owners=self.owners,
                    matches=[x[1:] for x in self.matches] if epochs == 1 else self.matches,
                    matches_n=self.matches_n, gpu=self.gpu, t=round(self.clock(), 3))
        return line

    def _write(self, line: dict[str, Any]) -> None:
        """Append ``line`` and start the next span."""
        if self.out:
            self.out.write(json.dumps(line) + "\n")
            self.out.flush()
        self.lines += 1
        self.wrote += 1
        self.closed_epochs = 0
        self.tries = self.rows = self.owners = self.owners_open = self.solved_hits_n = 0
        self.solved_hits = []
        self.matches_n = 0
        self.matches = []

    def close(self) -> None:
        """The search ended (also the normal end of the last epoch): write what is pending."""
        self.flush(1 if self.tries else 0)


class Metrics:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.step = 0

    def log(self, name: str, value: float) -> None:
        with self.path.open("a") as f:
            f.write(json.dumps({"name": name, "value": value, "step": self.step}) + "\n")


def scan_cpu(
    c: dict[str, Any], r: derive.Run, live_in: str | None, live_out: str | None,
    metrics: Metrics, clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """The task in pure Python. Returns digest_xor, matches, switches, started_live. In rotate
    mode ``clock`` (default ``wall_clock``) gives the unix time the epoch comes from; rotate mode
    also appends one ``stat`` line per epoch (``EpochStats``) and returns ``solved_matches``, the
    hit records of the owners skipped as solved (at most ``MAX_SOLVED_MATCHES``).

    Measure mode (``mode=measure``, rotate epochs): ``LAB_LIVE_IN`` is never read (no solved
    mask), no hit line is written, and every owner is both a ``matches`` entry and one of its
    epoch's stat-line ``matches``."""
    p, work, chains, seed, d = r.p, c["work"], c["chains"], c["seed"], c["difficulty"]
    steps = work // chains
    starts = [derive.chain_start(seed, work, chains, k) for k in range(chains)]
    rotate = c.get("v_mode") == "rotate"
    measure = rotate and c.get("mode") == "measure"
    field = "epoch" if rotate else "swaps"
    solved = 0
    if rotate:
        clock = clock or wall_clock
        swaps, v, switches = rotate_start(c, r, clock)
        started_live, solved = False, 0 if measure else read_solved(live_in)
    else:
        swaps, v, started_live, switches = start_state(live_in, r)
    ys = [pow(v, b, p) for b in starts]  # y at t = 0 under v
    acc, matches, skipped = 0, [], []
    out = open(live_out, "a") if live_out else None  # noqa: SIM115 - closed in finally
    stats = EpochStats(swaps, out, c.get("stat_every", 1), measure=measure) if rotate else None
    view = solved.bit_count()
    last_report = time.monotonic()
    try:
        t = 0
        while t < steps:
            if t and t % CPU_CHECK_STEPS == 0:
                now = time.monotonic()
                if now - last_report >= REPORT_EVERY_S:
                    last_report = now
                    metrics.step += 1
                    metrics.log("tries", t * chains)
                if rotate:
                    if not measure:
                        solved = read_solved(live_in)
                    assert clock is not None
                    view = solved.bit_count()
                    e = derive.epoch_of(clock(), c["rotate_s"])
                    news = (e, derive.derive_v(c["key_seed"], e, p)) if e > swaps else None
                else:
                    news = read_live(live_in, p)
                if news is not None and news[0] > swaps:
                    swaps, v = news
                    switches.append(switch_record(swaps, v, t, field))
                    if stats is not None:
                        stats.switch(swaps)
                    ys = [pow(v, starts[k] + t, p) for k in range(chains)]
            if stats is not None:
                stats.tries += chains
                stats.solved_view = view  # the mask this step searches under
            for k in range(chains):
                y = ys[k]
                h = derive.digest(y)
                acc ^= h
                hit = r.index.get(derive.low(h, d))
                if hit:
                    opened = 0
                    for i, j in hit:
                        if solved >> (i - 1) & 1:
                            # rotate: the referee has this group; every key counted
                            assert stats is not None
                            stats.skipped(starts[k] + t, i, j)
                            if len(skipped) < MAX_SOLVED_MATCHES:
                                skipped.append(hit_record(swaps, starts[k] + t, i, j, h, field))
                            continue
                        m = hit_record(swaps, starts[k] + t, i, j, h, field)
                        matches.append(m)
                        if measure:  # counted in its stat line, never written as a hit
                            assert stats is not None
                            stats.matched(starts[k] + t, i, j)
                            continue
                        opened += 1
                        if out:
                            out.write(json.dumps(m) + "\n")
                            out.flush()
                    if stats is not None:
                        stats.hit_rows(1, len(hit), opened)
                ys[k] = y * v % p
            t += 1
        if stats is not None:
            stats.close()  # the search ended: the last epoch's line
    finally:
        if out:
            out.close()
    res = {"digest_xor": f"{acc:040x}", "matches": matches, "switches": switches,
           "started_live": started_live}
    if rotate and not measure:
        res["solved_matches"] = skipped
    return res


def switch_at(switches: list[dict[str, Any]], step: int) -> dict[str, Any]:
    """The switch-log entry in force at ``step``: the last whose first_step <= step."""
    cur = switches[0]
    for s in switches:
        if s["first_step"] <= step:
            cur = s
    return cur


def main(argv: list[str]) -> int:
    cfg = parse_args(argv)
    run_dir = Path(os.environ.get("LAB_RUN_DIR", "runs/local-dev"))
    run_dir.mkdir(parents=True, exist_ok=True)
    consumed = {k: cfg[k] for k in argv_keys(argv) if k in DEFAULTS}
    (run_dir / "effective_config.json").write_text(json.dumps(consumed, indent=2, sort_keys=True))
    unknown = [k for k in argv_keys(argv) if k not in DEFAULTS]
    if unknown:
        raise SystemExit(f"unknown config key(s): {', '.join(unknown)}")
    c = validate(cfg, os.environ.get("LAB_SEED", "0"))
    resolved = resolve_backend(c["backend"])
    r = derive.run(c["prime_seed"], c["key_seed"], c["groups"], c["group_size"], c["difficulty"])
    metrics = Metrics(run_dir / "metrics.jsonl")
    live_in, live_out = os.environ.get("LAB_LIVE_IN"), os.environ.get("LAB_LIVE_OUT")
    t0 = time.monotonic()
    if resolved == "gpu":
        import gpu_powchain  # type: ignore[import-not-found]

        scan = gpu_powchain.scan_gpu(c, r, live_in, live_out, metrics, run_dir)
    else:
        scan = scan_cpu(c, r, live_in, live_out, metrics)
    return write_result(c, r, scan, resolved, run_dir, metrics, time.monotonic() - t0)


def write_result(
    c: dict[str, Any], r: derive.Run, scan: dict[str, Any], resolved: str, run_dir: Path,
    metrics: Metrics, elapsed: float,
) -> int:
    """The end of a task, shared by both backends: final metrics, the 64 samples (recomputed on
    the host: pow + SHA-1), result.json."""
    work, chains, seed = c["work"], c["chains"], c["seed"]
    elapsed = max(elapsed, 1e-9)
    metrics.step += 1
    metrics.log("tries", work)
    metrics.log("tries_per_s", work / elapsed)

    # Commit to every h (digest_xor), then sample: indices unknowable before the commitment.
    # Index x is chain x // steps at step x % steps, i.e. exponent 1 + seed*work + x.
    steps = work // chains
    samples = []
    field = "epoch" if c.get("v_mode") == "rotate" else "swaps"
    for x in sample_indices(seed, scan["digest_xor"], work):
        e = switch_at(scan["switches"], x % steps)
        b = 1 + seed * work + x
        y = pow(int(e["v"], 16), b, r.p)
        samples.append({"index": x, "b": b, field: e[field],
                        "digest": f"{derive.digest(y):040x}"})
    res = {
        "seed": seed, "work": work, "chains": chains, "difficulty": c["difficulty"],
        "groups": c["groups"], "group_size": c["group_size"], "prime_seed": c["prime_seed"],
        "key_seed": c["key_seed"], "tries": work, "digest_xor": scan["digest_xor"],
        "samples": samples, "matches": scan["matches"], "switches": scan["switches"],
        "started_live": scan["started_live"], "backend": resolved,
    }
    if c.get("mode") == "measure":  # every owner is in matches; nothing is ever solved
        res.update(v_mode="rotate", rotate_s=c["rotate_s"], mode="measure")
    elif field == "epoch":  # chain-mode results carry none of these (byte-identical to before)
        res.update(v_mode="rotate", rotate_s=c["rotate_s"],
                   solved_matches=scan.get("solved_matches", []))
    (run_dir / "result.json").write_text(json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
