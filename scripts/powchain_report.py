#!/usr/bin/env python3
"""Turn a finished (or failed) live powchain run's files into the markdown tables the
proof-of-concept report needs (spec docs/superpowers/specs/2026-12-21-live-tasks-powchain-design.md).

    python scripts/powchain_report.py runs/<run_id> [--out research/20-live-tasks/<label>.md]

Pure read: no network, standard library only. Reads ``manifest.json``, ``fleet_state.json``,
``fleet_decisions.jsonl``, ``fleet_spec.json``, ``live/log.jsonl``, ``live/state.json`` and
``tasks/*/result.json`` (+ ``metrics.jsonl``) of one run directory. A file that is missing or
unreadable is named in the output's "Missing or unreadable" section and the tables that needed it
say so; the script never raises on a partial run.

What the tables mean (every figure is computed here from the files, none is taken from a report):

* **Rate**: ``tries`` of each verified task over its attempt's wall time (start of the assignment
  to the result; boot-free but it includes the upload) and over the task's own measured
  ``tries_per_s``; per (provider, card). **$ per 10^12 tries** is the machine's billed $/h times
  the attempt time, over the tries, so it ignores boot and the billing tail; the run-level figure
  (spend over all verified tries) includes them.
* **Swap times**: the intervals between accepted solutions (a ``call`` log line carrying an
  ``accepted`` verdict), the first from the publish of version 0. Expected: with open groups u
  and mean group size M, the next solution takes an exponential time of mean
  2^D / (L * u * M), L = the sum over machines of the median in-task rate. The observed intervals
  include the round trip, so a latency-bound stretch reads above the expectation.
* **Round trip**: per accepted solution, up = the worker reading the line to the verdict,
  referee = the loop reading the outbox to the verdict (the call and its state write), the
  rest of up is the worker's upload and the loop's poll; down = publish of the new version to a
  worker writing it (R2's clock, from the ``seen`` lines); task switch = a task's switch record
  (its own clock, uncorrected: it carries the skew between that machine and R2) minus the
  moment the worker wrote that version for it. A negative or absurd switch time means skew.

**Rotate mode** (run params ``v_mode=rotate``, spec ``2026-12-21-powchain-rotating-v-design.md``):
no swap happens (each epoch has its own v, nothing a match does changes anyone's work), so the
swap-time and round-trip sections are replaced by "Solutions (rotate mode)": every accepted
verdict (several can come from one call) as one solution, the intervals between them (the first
from version 0's publish), ``already_solved`` / ``duplicate`` / ``invalid`` counts, messages per
solution, the measured fleet rate, and the time the search alone needs: the sum over the open-group
counts u = G .. 1 of ``2^D / (rate * u * M)`` (u open groups of mean size M, every try checks every
key), against the observed total.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SOLUTION_BUCKETS = (512, 128, 32, 8, 1)  # lower bounds of "groups open before the solution"


# --- reading -------------------------------------------------------------------------------------


class RunFiles:
    """A run directory's files as read; what could not be is named in ``problems``."""

    def __init__(self, run_dir: Path) -> None:
        self.dir = run_dir
        self.problems: list[str] = []
        self.manifest = self._json("manifest.json")
        self.state = self._json("fleet_state.json")
        self.spec = self._json("fleet_spec.json", required=False)
        self.decisions = self._jsonl("fleet_decisions.jsonl")
        self.live_state = self._json("live/state.json")
        self.log = self._jsonl("live/log.jsonl")
        self.results: dict[str, dict[str, Any]] = {}
        self.metrics: dict[str, dict[str, float]] = {}
        self._tasks()

    def _json(self, rel: str, required: bool = True) -> dict[str, Any]:
        path = self.dir / rel
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if required:
                self.problems.append(f"{rel}: missing")
            return {}
        except (OSError, ValueError) as e:
            self.problems.append(f"{rel}: unreadable ({type(e).__name__})")
            return {}
        if not isinstance(doc, dict):
            self.problems.append(f"{rel}: not a JSON object")
            return {}
        return doc

    def _jsonl(self, rel: str) -> list[dict[str, Any]]:
        path = self.dir / rel
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self.problems.append(f"{rel}: missing")
            return []
        except (OSError, ValueError) as e:
            self.problems.append(f"{rel}: unreadable ({type(e).__name__})")
            return []
        out: list[dict[str, Any]] = []
        bad = 0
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
            self.problems.append(f"{rel}: {bad} line(s) skipped (not JSON objects)")
        return out

    def _tasks(self) -> None:
        root = self.dir / "tasks"
        if not root.is_dir():
            self.problems.append("tasks/: missing")
            return
        for d in sorted(p for p in root.iterdir() if p.is_dir()):
            try:
                res = json.loads((d / "result.json").read_text(encoding="utf-8"))
                if isinstance(res, dict):
                    self.results[d.name] = res
            except (OSError, ValueError):
                self.problems.append(f"tasks/{d.name}/result.json: missing or unreadable")
            last: dict[str, float] = {}
            try:
                for line in (d / "metrics.jsonl").read_text(encoding="utf-8").splitlines():
                    try:
                        m = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(m, dict) and isinstance(m.get("name"), str) \
                            and _num(m.get("value")) is not None:
                        last[m["name"]] = float(m["value"])
            except OSError:
                pass
            self.metrics[d.name] = last


# --- small helpers -------------------------------------------------------------------------------


def _num(v: object) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _ts(v: object) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def _epoch(v: object) -> datetime | None:
    f = _num(v)
    if f is None:
        return None
    try:
        return datetime.fromtimestamp(f, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _dict(v: object) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _med(xs: list[float]) -> float | None:
    return statistics.median(xs) if xs else None


def _f(v: float | None, nd: int = 2) -> str:
    return "n/a" if v is None else f"{v:,.{nd}f}"


def _table(head: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return "_no data_\n"
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines) + "\n"


def _lat(xs: list[float]) -> list[str]:
    return [str(len(xs)), _f(_med(xs), 3), _f(max(xs) if xs else None, 3)]


# --- the computations ----------------------------------------------------------------------------


def calls(rf: RunFiles) -> list[dict[str, Any]]:
    """The log's referee calls (``kind == "call"``); ``seen`` lines are the other kind."""
    return [r for r in rf.log if r.get("kind") == "call"]


def _is_stat(r: dict[str, Any], i: int) -> bool:
    """Message ``i`` of call line ``r`` is a task's ``stat`` line (the call line's ``payloads``,
    aligned with its verdicts; a line from before payloads were logged has none: not a stat)."""
    pl = r.get("payloads")
    return (isinstance(pl, list) and i < len(pl) and isinstance(pl[i], dict)
            and pl[i].get("type") == "stat")


def stat_count(rf: RunFiles) -> int:
    """Delivered ``stat`` lines (diagnostics the referee ignores), counted apart from the
    claims so they do not inflate ``messages per solution`` or the ``ignored`` verdicts."""
    return sum(1 for r in calls(rf) for i, v in enumerate(r.get("verdicts") or [])
               if isinstance(v, dict) and _is_stat(r, i))


def verdict_counts(rf: RunFiles) -> Counter[str]:
    """Verdicts of the claims; ``stat`` lines are left out (see :func:`stat_count`)."""
    c: Counter[str] = Counter()
    for r in calls(rf):
        for i, v in enumerate(r.get("verdicts") or []):
            if isinstance(v, dict) and isinstance(v.get("verdict"), str) \
                    and not _is_stat(r, i):
                c[v["verdict"]] += 1
    return c


def _machine_of_task(rf: RunFiles) -> dict[str, dict[str, Any]]:
    """task_id -> the verified attempt: machine record, seconds, start."""
    machines = _dict(rf.state.get("machines"))
    out: dict[str, dict[str, Any]] = {}
    for tid, t in _dict(rf.state.get("tasks")).items():
        if not isinstance(t, dict) or t.get("state") != "verified":
            continue
        oks = [a for a in t.get("attempts") or [] if isinstance(a, dict)
               and a.get("outcome") == "ok"]
        if not oks:
            continue
        a = oks[-1]
        s, e = _ts(a.get("started_at")), _ts(a.get("ended_at"))
        m = _dict(machines.get(a.get("machine_key")))
        out[tid] = {"machine": a.get("machine_key"), "rec": m,
                    "secs": (e - s).total_seconds() if s and e else None}
    return out


def rate_rows(rf: RunFiles) -> tuple[list[list[str]], float | None, dict[str, float]]:
    """(table rows, fleet rate L in tries/s, machine -> its median in-task rate)."""
    by_card: dict[tuple[str, str], dict[str, list[float]]] = defaultdict(
        lambda: {"task": [], "in": [], "tries": [], "usd": [], "secs": []})
    per_machine: dict[str, list[float]] = defaultdict(list)
    for tid, info in _machine_of_task(rf).items():
        res = rf.results.get(tid)
        tries = _num(res.get("tries")) if res else None
        if tries is None:
            continue
        rec = info["rec"]
        key = (str(rec.get("provider") or "vast"), str(rec.get("gpu_name") or "?"))
        g = by_card[key]
        in_task = rf.metrics.get(tid, {}).get("tries_per_s")
        if in_task:
            g["in"].append(in_task)
            per_machine[str(info["machine"])].append(in_task)
        secs = info["secs"]
        if secs and secs > 0:
            g["task"].append(tries / secs)
            g["secs"].append(secs)
            dph = _num(rec.get("billed_dph")) or _num(rec.get("offer_dph"))
            if dph is not None:
                g["usd"].append(dph * secs / 3600)
                g["tries"].append(tries)
    rows = []
    for (prov, card), g in sorted(by_card.items()):
        usd, tr = sum(g["usd"]), sum(g["tries"])
        rows.append([prov, card, str(len(g["task"]) or len(g["in"])),
                     _f((_med(g["in"]) or 0) / 1e9 if g["in"] else None, 3),
                     _f((_med(g["task"]) or 0) / 1e9 if g["task"] else None, 3),
                     _f(usd / (tr / 1e12) if tr else None, 2)])
    machine_rate = {m: statistics.median(xs) for m, xs in per_machine.items()}
    fleet = sum(machine_rate.values()) if machine_rate else None
    return rows, fleet, machine_rate


def _params(rf: RunFiles) -> dict[str, str]:
    p = _dict(rf.live_state.get("params"))
    return {str(k): str(v) for k, v in p.items()}


def _mean_group_size(spec: str) -> float | None:
    try:
        lo, sep, hi = spec.partition("-")
        return (int(lo) + int(hi)) / 2 if sep else float(int(lo))
    except ValueError:
        return None


def accepted_calls(rf: RunFiles) -> list[tuple[datetime, dict[str, Any], int]]:
    """(call time, the call line, index of its accepted verdict) in log order."""
    out = []
    for r in calls(rf):
        at = _ts(r.get("at"))
        for i, v in enumerate(r.get("verdicts") or []):
            if at and isinstance(v, dict) and v.get("verdict") == "accepted":
                out.append((at, r, i))
                break
    return out


def run_mode(rf: RunFiles) -> str:
    return "rotate" if _params(rf).get("v_mode", "chain").strip() == "rotate" else "chain"


def accepted_all(rf: RunFiles) -> list[tuple[datetime, dict[str, Any], int]]:
    """Every accepted verdict as (call time, the call line, its index), in log order (a rotate
    call can accept several; ``accepted_calls`` keeps one per call, which the chain needs)."""
    out = []
    for r in calls(rf):
        at = _ts(r.get("at"))
        for i, v in enumerate(r.get("verdicts") or []):
            if at and isinstance(v, dict) and v.get("verdict") == "accepted":
                out.append((at, r, i))
    return out


def rotate_stats(rf: RunFiles, fleet_rate: float | None) -> dict[str, Any]:
    """The figures of the rotate-mode section (see the module docstring)."""
    params = _params(rf)
    acc = accepted_all(rf)
    pub0 = _ts(_dict(rf.live_state.get("published_at")).get("0"))
    intervals: list[float] = []
    if pub0 is not None:
        times = [pub0] + [a[0] for a in acc]
        intervals = [(times[i + 1] - times[i]).total_seconds() for i in range(len(acc))]
    vc = verdict_counts(rf)
    msgs = _num(_dict(_dict(rf.manifest.get("fleet")).get("live")).get("messages"))
    if msgs is None:
        msgs = _num(rf.live_state.get("messages"))
    if msgs is None:
        msgs = float(sum(vc.values()))
    else:
        msgs -= stat_count(rf)  # the manifest counts every delivered line; stats are not claims
    d, groups, mbar = params.get("difficulty"), params.get("groups"), _mean_group_size(
        params.get("group_size", ""))
    expected = None
    if d and d.isdigit() and groups and groups.isdigit() and mbar and fleet_rate:
        expected = sum(2.0 ** int(d) / (fleet_rate * u * mbar) for u in range(int(groups), 0, -1))
    return {"solutions": len(acc), "intervals": intervals, "messages": int(msgs),
            "messages_per_solution": msgs / len(acc) if acc else None,
            "measured_rate": fleet_rate, "expected_total_s": expected,
            "observed_total_s": sum(intervals) if intervals else None,
            "by_verdict": {k: n for k, n in sorted(vc.items()) if k != "accepted"}}


def swap_rows(rf: RunFiles, fleet_rate: float | None) -> tuple[list[list[str]], str]:
    params = _params(rf)
    acc = accepted_calls(rf)
    pub0 = _ts(_dict(rf.live_state.get("published_at")).get("0"))
    d, groups = params.get("difficulty"), params.get("groups")
    mbar = _mean_group_size(params.get("group_size", ""))
    if not acc or pub0 is None:
        return [], "no accepted solution in the log" if not acc else "version 0's publish time missing"
    times = [pub0] + [a[0] for a in acc]
    intervals = [(times[i + 1] - times[i]).total_seconds() for i in range(len(acc))]
    can_expect = (d and d.isdigit() and groups and groups.isdigit() and mbar and fleet_rate)
    buckets: dict[int, list[tuple[float, float | None]]] = defaultdict(list)
    for n, dt in enumerate(intervals):  # n solutions so far: groups - n open
        exp = None
        open_n = int(groups) - n if groups and groups.isdigit() else None
        if can_expect and open_n and open_n > 0:
            exp = 2.0 ** int(str(d)) / (float(fleet_rate or 0) * open_n * float(mbar or 0))
        lo = next((b for b in SOLUTION_BUCKETS if open_n is not None and open_n >= b), 0)
        buckets[lo].append((dt, exp))
    rows = []
    for lo in sorted(buckets, reverse=True):
        obs = [o for o, _ in buckets[lo]]
        exps = [e for _, e in buckets[lo] if e is not None]
        label = f">= {lo} open" if lo else "unknown"
        rows.append([label, str(len(obs)), _f(_med(obs), 1), _f(statistics.fmean(obs), 1),
                     _f(statistics.fmean(exps), 1) if exps else "n/a",
                     _f(math.log(2) * statistics.fmean(exps), 1) if exps else "n/a"])
    note = "" if can_expect else (
        "expected times need the run's difficulty/groups/group_size (live/state.json params) "
        "and measured in-task rates; missing here")
    return rows, note


def roundtrip(rf: RunFiles) -> dict[str, list[float]]:
    up: list[float] = []
    ref: list[float] = []
    for at, r, i in accepted_calls(rf):
        ra, rc = r.get("read_at") or [], r.get("received_at") or []
        t = _ts(ra[i]) if i < len(ra) else None
        if t:
            up.append((at - t).total_seconds())
        u = _ts(rc[i]) if i < len(rc) else None
        if u:
            ref.append((at - u).total_seconds())
    down: list[float] = []
    seen_at: dict[tuple[str, int], datetime] = {}
    for r in rf.log:
        if r.get("kind") != "seen":
            continue
        for s in r.get("seen") or []:
            if isinstance(s, list) and len(s) == 3 and _num(s[2]) is not None:
                down.append(float(s[2]))
                t = _ts(s[1])
                if t and isinstance(r.get("machine"), str) and isinstance(s[0], int):
                    seen_at[(r["machine"], s[0])] = t
    # a task's switch record against the moment its machine's worker wrote that version
    switch: list[float] = []
    for tid, info in _machine_of_task(rf).items():
        key = _dict(info["rec"]).get("key") or info["machine"]
        for sw in (rf.results.get(tid) or {}).get("switches") or []:
            if not isinstance(sw, dict) or not isinstance(sw.get("swaps"), int):
                continue
            t, w = _epoch(sw.get("at")), seen_at.get((str(key), sw["swaps"]))
            if t and w:
                switch.append((t - w).total_seconds())
    return {"up": up, "referee": ref, "down": down, "switch": switch}


def machine_latency(rf: RunFiles) -> dict[str, dict[str, list[float]]]:
    """machine key -> {"up": [...], "down": [...]} over every message / every version seen.

    Up: a call line's ``machines[i]`` sent message i, read at ``read_at[i]``, judged at the
    call's ``at``. Down: a ``seen`` line names its machine; the third element is the latency."""
    out: dict[str, dict[str, list[float]]] = defaultdict(lambda: {"up": [], "down": []})
    for r in calls(rf):
        at = _ts(r.get("at"))
        ms, ra = r.get("machines") or [], r.get("read_at") or []
        for i, m in enumerate(ms):
            t = _ts(ra[i]) if i < len(ra) else None
            if at and t and isinstance(m, str):
                out[m]["up"].append((at - t).total_seconds())
    for r in rf.log:
        if r.get("kind") == "seen" and isinstance(r.get("machine"), str):
            for s in r.get("seen") or []:
                if isinstance(s, list) and len(s) == 3 and _num(s[2]) is not None:
                    out[r["machine"]]["down"].append(float(s[2]))
    return out


def latency_rows(rf: RunFiles) -> tuple[list[list[str]], list[list[str]]]:
    """(per-provider rows, per-machine rows): n, median and max for up and down."""
    machines = _dict(rf.state.get("machines"))
    by_m = machine_latency(rf)
    by_p: dict[str, dict[str, list[float]]] = defaultdict(lambda: {"up": [], "down": []})
    mrows: list[list[str]] = []
    for key in sorted(by_m):
        prov = str(_dict(machines.get(key)).get("provider") or "unknown")
        for d in ("up", "down"):
            by_p[prov][d].extend(by_m[key][d])
        mrows.append([key, prov, *_lat(by_m[key]["up"]), *_lat(by_m[key]["down"])])
    prows = [[p, *_lat(v["up"]), *_lat(v["down"])] for p, v in sorted(by_p.items())]
    return prows, mrows


def render(rf: RunFiles) -> str:
    man, fleet = rf.manifest, _dict(rf.manifest.get("fleet"))
    out: list[str] = [f"# powchain run report: {man.get('job_id') or rf.dir.name}\n"]
    out.append(f"- status: **{man.get('status') or 'n/a'}**; end reason: "
               f"{man.get('end_reason') or 'n/a'}")
    out.append(f"- tasks verified: {fleet.get('tasks_verified', 'n/a')}/"
               f"{fleet.get('tasks_total', 'n/a')}; machines rented: "
               f"{fleet.get('machines_total', 'n/a')}")
    out.append(f"- spend: ${_f(_num(fleet.get('spent_usd')), 2)} "
               f"(committed ${_f(_num(fleet.get('committed_usd')), 2)}); loop's own accounting")
    p = _params(rf)
    if p:
        out.append("- run params: " + ", ".join(f"{k}={v}" for k, v in p.items()))
    live = _dict(fleet.get("live"))
    if live:
        out.append(f"- live: version {live.get('version')}, {live.get('messages')} messages "
                   f"delivered, {live.get('dropped')} dropped, done={live.get('done')}")

    rows, fleet_rate, _ = rate_rows(rf)
    out.append("\n## Tries per second and cost, per provider and card\n")
    out.append(_table(["provider", "card", "tasks", "G tries/s (in-task, median)",
                       "G tries/s (task time, median)", "$ per 10^12 tries (machine time)"], rows))
    verified_tries = sum(_num(r.get("tries")) or 0.0 for t, r in rf.results.items()
                         if t in _machine_of_task(rf))
    spent = _num(fleet.get("spent_usd"))
    out.append(f"Fleet rate used below (sum of the machines' median in-task rates): "
               f"{_f(fleet_rate / 1e9 if fleet_rate else None, 3)} G tries/s. "
               f"Whole run: {_f(verified_tries / 1e12, 3)} x 10^12 verified tries, "
               f"$ per 10^12 = {_f(spent / (verified_tries / 1e12) if spent is not None and verified_tries else None, 2)} "
               "(spend over verified tries only: boot, tail and unfinished tasks included "
               "in the spend).\n")

    if run_mode(rf) == "rotate":
        st = rotate_stats(rf, fleet_rate)
        iv = st["intervals"]
        out.append("## Solutions (rotate mode)\n")
        out.append(_table(["figure", "value"], [
            ["solutions (accepted verdicts)", str(st["solutions"])],
            ["interval between solutions, median s", _f(_med(iv), 2)],
            ["interval between solutions, mean s", _f(statistics.fmean(iv) if iv else None, 2)],
            ["interval between solutions, max s", _f(max(iv) if iv else None, 2)],
            ["messages delivered", str(st["messages"])],
            ["messages per solution", _f(st["messages_per_solution"], 2)],
            ["measured fleet rate, G tries/s",
             _f(fleet_rate / 1e9 if fleet_rate else None, 3)],
            ["expected total from search alone, s", _f(st["expected_total_s"], 1)],
            ["observed total (version 0 to last solution), s", _f(st["observed_total_s"], 1)],
            *[[k, str(n)] for k, n in st["by_verdict"].items()]]))
    else:
        out.append("## Swap times (seconds between accepted solutions)\n")
        srows, note = swap_rows(rf, fleet_rate)
        out.append(_table(["groups open before", "solutions", "observed median",
                           "observed mean", "expected mean", "expected median"], srows))
        if note:
            out.append(f"_{note}_\n")

        out.append("## Round trip per swap (seconds, R2's clock)\n")
        rt = roundtrip(rf)
        out.append(_table(
            ["part", "n", "median", "max"],
            [["up: worker read -> verdict", *_lat(rt["up"])],
             ["referee: loop read -> verdict", *_lat(rt["referee"])],
             ["down: publish -> worker wrote it (every machine, every version)",
              *_lat(rt["down"])],
             ["task switch: worker wrote it -> task's switch record (task clock, skew included)",
              *_lat(rt["switch"])]]))
    if live:
        out.append("Manifest's own medians (all messages, not only accepted): "
                   + "; ".join(f"{k} n={_dict(live.get(k)).get('n')} "
                               f"median={_dict(live.get(k)).get('median_s')} "
                               f"max={_dict(live.get(k)).get('max_s')}"
                               for k in ("up_s", "down_s")) + "\n")

    prows, mrows = latency_rows(rf)
    lat_head = ["up n", "up median", "up max", "down n", "down median", "down max"]
    out.append("## Latency per provider (seconds, every message / every version)\n")
    out.append(_table(["provider", *lat_head], prows))
    out.append("## Latency per machine (seconds)\n")
    out.append(_table(["machine", "provider", *lat_head], mrows))

    out.append("## Referee verdicts\n")
    vc = verdict_counts(rf)
    out.append(_table(["verdict", "count"],
                      [[k, str(vc[k])] for k in ("accepted", "stale", "already_solved",
                                                 "invalid", "duplicate", "ignored") if k in vc]
                      + [[k, str(n)] for k, n in sorted(vc.items())
                         if k not in ("accepted", "stale", "already_solved", "invalid",
                                      "duplicate", "ignored")]))
    if stat_count(rf):
        out.append(f"Stat lines (ignored by the referee, left out of the table and of messages "
                   f"per solution): {stat_count(rf)}.\n")
    out.append(f"Referee calls: {len(calls(rf))}; log lines of other kinds: "
               f"{len(rf.log) - len(calls(rf))}.\n")

    out.append("## Outbox pass times (the loop's live pass, this process only)\n")
    pas = _dict(live.get("pass_s"))
    out.append(_table(["n", "median s", "max s"],
                      [[str(pas.get("n")), _f(_num(pas.get("median_s")), 3),
                        _f(_num(pas.get("max_s")), 3)]] if pas else []))

    out.append("## Spend by provider (machine time at the billed $/h, no tail)\n")
    prov: dict[str, list[float]] = defaultdict(lambda: [0, 0.0, 0.0])
    for m in _dict(rf.state.get("machines")).values():
        if not isinstance(m, dict):
            continue
        s, e = _ts(m.get("rented_at")), _ts(m.get("ended_at"))
        dph = _num(m.get("billed_dph")) or _num(m.get("offer_dph")) or 0.0
        g = prov[str(m.get("provider") or "vast")]
        g[0] += 1
        if s and e:
            g[1] += (e - s).total_seconds() / 3600
            g[2] += dph * (e - s).total_seconds() / 3600
    out.append(_table(["provider", "machines", "machine hours", "usd"],
                      [[k, str(int(v[0])), _f(v[1], 3), _f(v[2], 3)]
                       for k, v in sorted(prov.items())]))

    out.append("## Missing or unreadable\n")
    out.append("\n".join(f"- {x}" for x in rf.problems) + "\n" if rf.problems else "none\n")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--out", type=Path, default=None, help="write the markdown here too")
    a = ap.parse_args(argv)
    if not a.run_dir.is_dir():
        print(f"powchain_report: {a.run_dir} is not a directory", file=sys.stderr)
        return 2
    text = render(RunFiles(a.run_dir))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
