#!/usr/bin/env python3
"""Render a workload acceptance result (``acceptance.json``) as a markdown report.

    python scripts/acceptance/report.py DIR/acceptance.json [--out DIR/report.md]

The reader is the requesting research team, so the report says what was checked and what was
measured in plain words, and keeps the engineering detail (criterion ids, raw numbers) in the
JSON. It renders the in-process scenario's result (``tests/test_workload_acceptance.py``) in
full, and a live run's (``scripts/acceptance/workload_acceptance.py``) with what that has.
Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

#: The five numbers the team asked to be zero (plus one the scenario adds), in plain words.
COUNTS: dict[str, tuple[str, str]] = {
    "missing": ("Missing results",
                "items that should have a result but have none (never added, or never finished)"),
    "unexpected": ("Unexpected items", "items the system holds that nobody asked for"),
    "duplicate_accepts": ("Duplicate results", "items whose result was accepted more than once"),
    "wrong_values": ("Wrong values",
                     "results that differ from the independently computed value, or that could "
                     "not be read"),
    "limit_violations": ("Worker cap exceeded",
                         "how far the items counted against the cap at once went over it: an "
                         "item counts while it is being computed, or while it is held by a "
                         "worker that died and whose hold has not yet expired (an item already "
                         "handed in, only waiting to be checked, no longer counts)"),
    "same_group_overlaps": ("Same-group overlaps",
                            "times two jobs worked in the same group at the same time"),
}

#: What each check means, in the order a reader would ask about it.
CHECKS: dict[str, str] = {
    "every_item_succeeded": "Every item we asked for finished successfully",
    "values_match_oracle": "Every result equals the value computed independently",
    "appends_mid_run": "The extra batches were added while earlier items were still running",
    "duplicate_append_replayed": "Sending the same batch twice added nothing the second time",
    "lost_ack_append": ("A batch whose confirmation never reached us was applied once; "
                        "resending it added nothing"),
    "requests_applied_once": "Every batch appears exactly once in the workload's record",
    "receipts": "Each batch, the first time it was sent, added exactly the items it asked for",
    "worker_killed_mid_item": "One worker was killed while it was working on an item",
    "faults_fired": "The two planned crashes happened",
    "die_mid_recovered": ("The item whose worker crashed mid-computation was run again and its "
                          "result is right"),
    "die_after_commit_kept": ("The item whose worker crashed right after saving its result was "
                              "kept as saved: accepted once, never run again, right value"),
    "fence_held": ("After each crash, nothing else ran in that group until the crashed worker "
                   "was confirmed gone"),
    "fence_challenged": ("In each planned crash's group another item was already waiting when "
                         "the crash was handled, and it started only after the crashed worker "
                         "was confirmed gone"),
    "hand_in_final": ("Once a worker handed in a result, nothing more was done on that item "
                      "before it was checked"),
    "lease_counts_agree": ("Two independent counts of the work held against the cap agree"),
    "lease_losses_as_planned": ("Only the planned crashes lost work: no item was taken away "
                                "from a healthy worker"),
    "client_restart": ("A fresh client, given only the workload ID, read the same status and "
                       "carried the run to its end"),
    "concurrency_exercised": "Several workers really did work at the same time",
    "workers_within_cap": ("No more worker processes were alive at any moment than the cap "
                           "allows (from each process's start and end times), and no more "
                           "items were held by living workers"),
    "workers_exited_cleanly": "Every other worker stopped on its own once the work was done",
    "controller_clean": "The controller reported no errors",
    "items_expected": "Every item we asked for finished successfully",
    "replayed_append": "Sending the same batch twice added nothing the second time",
    "workers_killed": "Workers were killed while working on items",
    "kill_targets_recovered": ("Each item whose worker was killed was run again (or its saved "
                               "result kept), finished once, with the right value"),
    "worker_pods_within_cap": ("No more worker pods were running at any sampled moment than the "
                               "cap allows"),
    "results_downloaded": ("Every result was downloaded and checked against its recorded "
                           "checksum"),
    "schedule_restored": "The cluster's schedule was put back exactly as it was before the run",
    "completed": "The run reached its end",
}


def _num(v: Any, unit: str = "", digits: int = 2) -> str:
    if v is None:
        return "not measured"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, int):
        return f"{v:,}{unit}"
    if isinstance(v, float):
        return f"{v:,.{digits}f}{unit}"
    return f"{v}{unit}"


def _mib(kib: Any) -> str:
    return "not measured" if not isinstance(kib, (int, float)) else f"{kib / 1024:,.0f} MiB"


def _short(v: Any, limit: int = 160) -> str:
    text = json.dumps(v, sort_keys=True, default=str) if not isinstance(v, str) else v
    text = text.replace("|", "\\|")
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _verdict(result: dict[str, Any]) -> str:
    if result.get("aborted"):
        return "DID NOT FINISH"
    crit = result.get("criteria") or []
    if crit and all(c.get("pass") for c in crit):
        return "PASSED"
    if "passed" in result:
        return "PASSED" if result["passed"] else "FAILED"
    return "FAILED" if crit else "UNKNOWN"


def _counts_table(counts: dict[str, Any]) -> list[str]:
    rows = ["| What we counted | Count | Required | Meaning |", "|---|---|---|---|"]
    for key, (label, meaning) in COUNTS.items():
        if key in counts:
            v = counts[key]
            ok = "" if v == 0 else " (not met)"
            rows.append(f"| {label} | {_num(v)} | 0{ok} | {meaning} |")
    for key, v in counts.items():
        if key not in COUNTS:
            rows.append(f"| {key} | {_num(v)} | 0 | |")
    return rows


def _checks_table(crit: Sequence[dict[str, Any]]) -> list[str]:
    rows = ["| Check | Result | What was seen |", "|---|---|---|"]
    for c in crit:
        if c.get("id") in COUNTS:
            continue  # the counts have their own table
        label = CHECKS.get(str(c.get("id")), str(c.get("id")))
        rows.append(f"| {label} | {'yes' if c.get('pass') else 'NO'} | "
                    f"{_short(c.get('measured'))} |")
    return rows


def _settings(result: dict[str, Any]) -> list[str]:
    s = result.get("settings") or {}
    if not s:
        return []
    groups = s.get("groups")
    items = (result.get("items") or {}).get("expected")
    out = [
        f"- **Size:** {_num(groups)} groups of {_num(s.get('records_per_group'))} records in the "
        f"first batch; {_num(items)} items in all after the later batches.",
        f"- **Worker cap:** at most {_num(s.get('max_workers'))} workers at once.",
        f"- **Work per item:** read the group's records and sum them times `k`, plus a "
        f"{_num(s.get('item_sleep_s'), ' s', 3)} pause.",
    ]
    if s.get("lease_ttl_s") is not None:
        out.append(
            f"- **Where it ran:** on one machine, with the real controller, the real worker "
            f"library and real worker processes; only the cluster itself is simulated. A worker "
            f"that goes silent loses its item after {_num(s.get('lease_ttl_s'), ' s', 0)} here "
            f"instead of {_num(s.get('production_lease_ttl_s'), ' s', 0)} in production, so the "
            "recovery times below are shorter than a real cluster's.")
    return out


def _timeline(result: dict[str, Any]) -> list[str]:
    steps = result.get("timeline") or []
    if not steps:
        return []
    out = ["## What happened, in order", "",
           "| Time (s) | Step | Items done / running / waiting / failed |", "|---|---|---|"]
    for st in steps:
        it = st.get("items") or {}
        done = "/".join(_num(it.get(k)) for k in ("succeeded", "running", "queued", "failed"))
        out.append(f"| {_num(st.get('t_s'), '', 1)} | {_short(st.get('step'), 200)} | {done} |")
    return out + [""]


def _measurements(result: dict[str, Any]) -> list[str]:
    out = ["## Measurements", ""]
    rate, items = result.get("items_per_s"), (result.get("items") or {}).get("expected")
    span = result.get("run_s")
    out.append(f"- **Rate, overall:** {_num(rate, ' items per second')}"
               + (f" ({_num(items)} items in {_num(span, ' s', 1)}, from the first batch to "
                  "the end, recoveries included)." if items and span else "."))
    steady = result.get("steady_state") or {}
    if steady.get("items_per_s") is not None:
        out.append(f"- **Rate, before the planned crashes:** "
                   f"{_num(steady['items_per_s'], ' items per second')} ({_num(steady.get('items'))}"
                   f" results in {_num(steady.get('window_s'), ' s', 1)}). "
                   + str(steady.get("what", "")) + " The overall rate is lower because the end "
                   "of the run is mostly waiting for crashed workers' holds to expire.")
    q = result.get("queue_latency_s") or {}
    out.append(
        f"- **Waiting time before an item was first picked up:** half of the items waited "
        f"less than {_num(q.get('p50'), ' s')}, 95% less than {_num(q.get('p95'), ' s')}, the "
        f"longest {_num(q.get('max'), ' s')}. Most of this is queueing: the first batch adds "
        "every item at once, and the cap lets only a few run at a time.")
    rec = result.get("recoveries") or []
    if rec:
        out.append("- **Recovery after losing a worker**, counted from the moment the worker "
                   "died:")
        for r in rec:
            again = ("" if r.get("retried_after_s") is None else
                     f"picked up again after {_num(r.get('retried_after_s'), ' s', 1)}, ")
            out.append(f"  - {r.get('what')}: item `{r.get('key')}` {again}result accepted "
                       f"after {_num(r.get('recovered_after_s'), ' s', 1)} ({r.get('how')}).")
    if result.get("recovery_s") is not None:
        out.append(f"- **Recovery times (s):** {_short(result.get('recovery_s'))}"
                   + (f". {result['recovery_s_what']}" if result.get("recovery_s_what") else ""))
    if result.get("client_restart_s") is not None:
        out.append(f"- **Client restart:** a new client, given only the workload ID, read the "
                   f"status in {_num(result['client_restart_s'], ' s', 3)}.")
    dl = result.get("download") or {}
    if dl:
        out.append(
            f"- **Results download** (after the run, to check the values; not part of the rates "
            f"above): {_num(dl.get('results'))} results, {_num(dl.get('files_downloaded'))} "
            f"files fetched ({_num(dl.get('files_present'))} already there) in "
            f"{_num(dl.get('wall_s'), ' s', 1)}, {_num(dl.get('files_per_s'), ' files per second')}"
            f", in {_num(dl.get('pages'))} pages of {_num(dl.get('page_size'))}"
            f" (pages retried: {_num(dl.get('retries'))})"
            + (f". **It stopped:** {dl['error']}." if dl.get("error") else "."))
    conc = result.get("concurrency") or {}
    if conc and "max_worker_pods_running_sampled" in conc:
        out.append(
            f"- **Work in flight at once** (cap {_num(conc.get('cap'))}): items counted against "
            f"the cap at most {_num(conc.get('max_leases_out'))}, from the workload's record; "
            f"worker pods running at once, from the cluster sampled every 10 s: at most "
            f"{_num(conc.get('max_worker_pods_running_sampled'))} "
            f"({_num(conc.get('pod_samples'))} samples).")
    elif conc:
        procs = conc.get("max_worker_processes_at_once")
        out.append(
            f"- **Work in flight at once** (cap {_num(conc.get('cap'))}): items counted against "
            f"the cap (being computed, or held by a worker that died and whose hold had not "
            f"yet expired), at most {_num(conc.get('max_leases_out'))}; of those, held by a "
            f"worker that was still alive, at most "
            f"{_num(conc.get('max_leases_held_by_live_workers'))}; adding items already handed "
            f"in and only waiting to be checked, at most "
            f"{_num(conc.get('max_leases_open_incl_being_verified'))}. "
            + (f"Worker processes alive at the same moment, from each process's start and end "
               f"times: at most {_num(procs)}." if procs is not None else
               f"Worker processes running at once (sampled): at most "
               f"{_num(conc.get('max_live_worker_processes_sampled'))}."))
    rss = result.get("peak_rss_kib") or {}
    if rss:
        what = rss.get("what") or {}
        grew = rss.get("controller_process_growth")
        out.append(f"- **Memory, controller:** {_mib(rss.get('controller_process'))} at most"
                   + ("" if grew is None else f" ({_mib(grew)} more than before the run)")
                   + ". " + str(what.get("controller_process", "")))
        out.append(f"- **Memory, one worker:** {_mib(rss.get('workers'))} at most. "
                   + str(what.get("workers", "")))
    if result.get("wall_s") is not None:
        out.append(f"- **Whole test, start to finish:** {_num(result['wall_s'], ' s', 1)}.")
    return out + [""]


def _problems(result: dict[str, Any]) -> list[str]:
    d = result.get("details") or {}
    out: list[str] = []
    for key, label in (("missing", "Missing"), ("not_succeeded", "Did not finish"),
                       ("unexpected", "Unexpected"), ("wrong_values", "Wrong values")):
        rows = d.get(key) or []
        if rows:
            out.append(f"- **{label}** ({len(rows)}): {_short(rows[:20], 600)}")
    return (["## Problems found", ""] + out + [""]) if out else []


def render(result: dict[str, Any]) -> str:
    """``acceptance.json`` as markdown."""
    verdict = _verdict(result)
    where = result.get("scenario") or "workload acceptance test"
    lines = [f"# Workload acceptance test: {verdict}", "", f"_{where}_", ""]
    if result.get("aborted"):
        lines += [f"**The run stopped early:** {result['aborted']}", ""]
    crit = result.get("criteria") or []
    if crit:
        failed = [c for c in crit if not c.get("pass")]
        lines.append(f"**{len(crit) - len(failed)} of {len(crit)} checks passed.**"
                     + ("" if not failed else " Not met: " + "; ".join(
                         COUNTS.get(str(c.get("id")), (CHECKS.get(str(c.get("id")),
                                                                  str(c.get("id"))),))[0]
                         for c in failed) + "."))
        lines.append("")
    lines += _settings(result) + [""]
    counts = result.get("counts") or result.get("gathered") or {}
    if counts:
        lines += ["## The numbers that must be zero", ""] + _counts_table(counts) + [""]
    notes = result.get("notes") or []
    if notes:
        lines += ["## Notes", ""] + [f"- {n}" for n in notes] + [""]
    if crit:
        lines += ["## Everything that was checked", ""] + _checks_table(crit) + [""]
    lines += _problems(result)
    lines += _timeline(result)
    lines += _measurements(result)
    if result.get("workload_id"):
        lines.append(f"Workload ID: `{result['workload_id']}`")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("result", help="acceptance.json")
    p.add_argument("--out", help="write the report here (default: stdout)")
    a = p.parse_args(argv)
    text = render(json.loads(Path(a.result).read_text()))
    if a.out:
        Path(a.out).write_text(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
