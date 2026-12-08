#!/usr/bin/env python3
"""The workload acceptance test against a real cluster (the live twin of the in-process scenario).

    uv run python scripts/acceptance/workload_acceptance.py --context CTX --out DIR \\
        [--manage-schedule] [--deploy] [--groups 2000] [--max-workers 2] [--kill-pods 1] [--dry-run]
    uv run python scripts/acceptance/workload_acceptance.py --context CTX --out DIR --judge WID

Five steps, through the real laptop path (``lab workload ...``, JSON on stdout): append the
kill targets (items that hold their lease, so a kill lands mid-item), then the groups; once an
item is running, append more (a duplicate append, and one whose acknowledgement is lost); kill
the kill targets' worker pods and let the planned faults fire; a client restart -- the workload's
pointer file moved aside, so that read and every later command go from the workload ID alone;
seal and wait for ``finished``. Then the independent oracle (``scripts/acceptance/oracle.py``)
judges, the ledger first (one ``kubectl exec ... cat``: concurrency, overlaps, duplicate
accepts, fences, the planned losses), then the manifest, then the values -- read back with
``lab workload results`` one page at a time, each page with a timeout sized to it and retried (a
retry resumes: files already there are skipped). A download that still fails is a failed check,
never a lost verdict; its wall time and rate are reported on their own, never in the processing
rate.

``--judge WID`` judges a finished workload without running anything: step 5 alone, resuming the
download into ``DIR/workloads/WID/results/`` and taking the run's own checks (appends, replays,
kills, restart) from ``DIR/workloads/WID/run.json`` when the run that made the workload wrote
one there (a run writes it as it goes). It reads only: no busy check, no schedule change.
Without a run.json, ``--groups`` and ``--kill-pods`` must say what the run appended (a workload
made before the kill targets existed: ``--kill-pods 0``).

Writes ``DIR/acceptance.json`` and ``DIR/report.md`` (``scripts/acceptance/report.py``'s
rendering, after the safety checks are in: a schedule not put back shows there too), the
workload's evidence under ``DIR/workloads/WID/`` and the stress runner's ``DIR/<scenario>/``
samples and summary.

Every safety piece is ``scripts/stress/ocp_stress.py``'s, loaded by path and not copied: the
pinned target, the busy-namespace refusal, scrubbing, the schedule backup/restore
(``--manage-schedule`` only), the scratch project locked to a wheel built from this checkout --
which a later run into the same ``--out`` reuses only while this checkout is still the one it
was built from. Exit codes are the stress runner's: 0 pass, 1 fail, 2 usage, 3 refused, 4
something we changed was not confirmed put back, 130 interrupted. The controller is rolled
forward only with ``--deploy`` and never rolled back (the command is printed). Stdlib only.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses resolve their module by name
    spec.loader.exec_module(mod)
    return mod


st = _load("ocp_stress", REPO / "scripts/stress/ocp_stress.py")
oracle = _load("acc_oracle", HERE / "oracle.py")
report = _load("acc_report", HERE / "report.py")

SCENARIO = "workload-acceptance"
FIXTURE = REPO / "experiments/example_workload.py"
LEDGER_ROOT = "/lab-data/workloads"  # the controller's volume mount, then workloads/<wid>/
SLEEP_S = "0.002"
NEW_GROUPS, P2_GROUPS, FINAL_GROUPS = 100, 200, 10
FAULTS = {"p3m": ("g0300", {"k": 3, "fault": "die_mid"}),
          "p3c": ("g0301", {"k": 3, "fault": "die_after_commit"})}
FAULT_KEYS = frozenset(f"{g}/{pid}" for pid, (g, _) in FAULTS.items())
WORKLOAD_ID = re.compile(r"w-[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
#: Status fields that move while items run; everything else must read the same from a fresh
#: client (``items`` keeps its ``accepted`` total, which only an append moves) -- the in-process
#: test's ``MOVING``.
MOVING = ("last_event_seq", "workers", "progress", "waiting_reason")
#: How long after ``load-1`` an item must be running before step 2's appends begin (the first
#: worker pod may have to be scheduled and install the lab first), and how often to look.
RUNNING_WITHIN_S, POLL_S = 600.0, 5.0
#: How long to keep looking for a running kill target whose worker can be killed.
KILL_WITHIN_S = 300.0
#: The kill's targets (live run 3: an ordinary item -- 0.002 s of work -- was done before the
#: delete landed, so the kill cost no lease and tested nothing). One item per ``--kill-pods``,
#: param KILL_PARAM on a group of its own, whose attempt 1 holds its lease HOLD_S (the
#: fixture's ``hold_s``; the SDK heartbeats meanwhile). Appended right after ``create``, they
#: are the first items claimed (acceptance order); the kill comes about a minute later (step
#: 2's appends), so it lands mid-item. A kill that never lands costs HOLD_S of one worker and
#: fails ``lease_losses_as_planned``; the re-run (attempt 2) does not hold.
KILL_PARAM, HOLD_S = "p5", 600.0
#: ``lab workload results --to`` downloads one page of results per call. Live run 3 measured
#: FILE_S per file, serially, through the port-forward tunnel; a result is FILES_PER_RESULT files
#: (its ``result.json`` and the fixture's ``value.json``). A page's timeout is its own expected
#: serial time x PAGE_MARGIN plus a call's fixed cost (``uv run``, the tunnel, the manifest walk):
#: sized to the page, never one hour for everything -- 2,314 results took ~62 min, past the old
#: fixed 3,600 s. A failed page is tried PAGE_TRIES times; a retry resumes it.
RESULTS_PAGE = 200
FILE_S, FILES_PER_RESULT = 0.81, 2
PAGE_MARGIN, PAGE_OVERHEAD_S, PAGE_TRIES, PAGE_RETRY_AFTER_S = 3.0, 180.0, 3, 10.0
_DELETED = re.compile(r'^pods?(?:/(\S+)|\s+"([^"]+)"\s+(?:force\s+)?deleted)\s*$', re.M)


def gname(i: int) -> str:
    return f"g{i:04d}"


def p1(groups: Sequence[str]) -> dict[str, Any]:
    return {"params": [{"id": "p1", "values": {"k": 1}}],
            "items": [{"group": g, "params": ["p1"]} for g in groups]}


def kill_targets(n: int, kills: int) -> list[str]:
    """The kill targets' keys: groups after every other batch's, so each is its own."""
    base = n + NEW_GROUPS + FINAL_GROUPS
    return [f"{gname(base + i)}/{KILL_PARAM}" for i in range(kills)]


def requests(n: int, kills: int) -> dict[str, dict[str, Any]]:
    """The appends, keyed by request id. Expected items follow from these alone."""
    first = [gname(i) for i in range(n)]
    new = [gname(i) for i in range(n, n + NEW_GROUPS)]
    last = [gname(i) for i in range(n + NEW_GROUPS, n + NEW_GROUPS + FINAL_GROUPS)]
    add_p2 = {"params": [{"id": "p2", "values": {"k": 2}}],
              "items": [{"group": gname(i), "params": ["p2"]} for i in range(P2_GROUPS)]}
    faults = {"params": [{"id": pid, "values": v} for pid, (_, v) in FAULTS.items()],
              "items": [{"group": g, "params": [pid]} for pid, (g, _) in FAULTS.items()]}
    # One item waits behind each fault's group fence: the fence is challenged (P3-R8).
    behind = {"params": [{"id": "p4", "values": {"k": 4}}],
              "items": [{"group": g, "params": ["p4"]} for g, _ in FAULTS.values()]}
    out = {"load-1": p1(first), "add-groups": p1(new), "add-p2": add_p2,
           "add-faults": faults, "behind-fences": behind, "final": p1(last)}
    if kills:
        out["kill-targets"] = {
            "params": [{"id": KILL_PARAM, "values": {"k": 5, "hold_s": HOLD_S}}],
            "items": [{"group": k.split("/")[0], "params": [KILL_PARAM]}
                      for k in kill_targets(n, kills)]}
    return out


def expected(n: int, kills: int) -> dict[str, int]:
    out: dict[str, int] = {}
    for req in requests(n, kills).values():
        ks = {p["id"]: int(p["values"]["k"]) for p in req["params"]}
        for it in req["items"]:
            for pid in it["params"]:
                out[f"{it['group']}/{pid}"] = oracle.expected_value(it["group"], ks[pid])
    return out


def plan(a: argparse.Namespace) -> list[str]:
    step5 = (f"step 5, the ledger first: ONE kubectl exec cat of the ledger -> audit_ledger, "
             "fences, the planned losses; then lab workload manifest; then lab workload results "
             f"-> DIR/workloads/<wid>/results in pages of {RESULTS_PAGE} (each page's timeout "
             f"{page_timeout(RESULTS_PAGE):.0f} s, tried {PAGE_TRIES} times, resumed on retry); "
             "oracle compare")
    if a.judge:
        return [
            f"target: kubeconfig context {a.context!r}; read only (no busy check, no schedule "
            "change, nothing created or cancelled)",
            f"scratch project in {a.out}/project (reused only if built from this checkout)",
            f"refuse unless workload {a.judge} is finished; take the run's own checks from "
            f"{a.out}/workloads/{a.judge}/run.json if it is there",
            step5,
            "write acceptance.json and report.md",
        ]
    ctl = ("roll the controller forward with `lab openshift setup --lab-wheel` if it is not at "
           "this checkout's wheel" if a.deploy else "refuse (exit 3) if the controller is not at "
           "this checkout's wheel (pass --deploy to roll it forward)")
    return [
        f"target: kubeconfig context {a.context!r}; refuse if the namespace has live lab work",
        f"scratch project in {a.out}/project: uv build a wheel of this checkout, copy "
        f"{FIXTURE.name} (a project built from another checkout is refused)",
        ctl,
        ("set an all-day window (00:00-24:00 UTC) with the schedule backed up first, restored on "
         "every exit" if a.manage_schedule else
         "leave the schedule alone; refuse unless its window is open"),
        f"create a workload (max_workers={a.max_workers}, item sleep {SLEEP_S}s)",
        (f"append kill-targets first ({a.kill_pods} item(s), {KILL_PARAM} on groups of their "
         f"own, attempt 1 holding its lease {HOLD_S:g} s): the first items claimed, so each "
         "kill lands mid-item" if a.kill_pods else "no kill targets (--kill-pods 0)"),
        f"step 1: append load-1 ({a.groups} groups x p1); wait (up to "
        f"{RUNNING_WITHIN_S / 60:g} min) until an item is running",
        f"step 2, while items run: append add-faults (die_mid, die_after_commit), behind-fences "
        f"(p4 for g0300 and g0301, waiting behind each fence), add-p2 (g0000..g{P2_GROUPS - 1:04d}"
        " x p2); resend add-p2 (expect replayed, count unchanged); append add-groups, SIGKILL "
        "the client once the count has risen by the batch, then resend (expect replayed, count "
        "unchanged)",
        f"step 3: force-delete the pod of each kill target's worker ({a.kill_pods}), the target "
        "confirmed running at attempt 1 by a fresh read right before the delete (counted from "
        "what kubectl says it deleted); move the workload's pointer file aside: a fresh client "
        "reads the status from the ID alone and carries the rest of the run",
        "step 4: wait caught-up; append final; seal; wait finished (budget "
        f"{a.budget_min} min, naming unresolved items on expiry)",
        step5,
        "restore the schedule; write acceptance.json and report.md (with the restore's check); "
        "print the controller reminder; put the pointer file back",
    ]


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="workload_acceptance.py", description=__doc__.split("\n\n")[0])
    p.add_argument("--context", required=True, help="kubeconfig context (never the current one)")
    p.add_argument("--out", required=True, help="output directory (also holds the scratch project)")
    p.add_argument("--manage-schedule", action="store_true",
                   help="sandbox only: set an all-day window (backed up first, restored exactly)")
    p.add_argument("--deploy", action="store_true",
                   help="roll the controller forward to this checkout's wheel if it differs")
    p.add_argument("--storage-class", help="passed to `lab openshift setup` with --deploy")
    p.add_argument("--groups", type=st._positive_int, default=2000)
    p.add_argument("--max-workers", type=st._positive_int, default=2)
    p.add_argument("--kill-pods", type=int, default=1, help="worker pods to force-delete")
    p.add_argument("--budget-min", type=st._positive_int, default=45,
                   help="minutes each wait may take before the run fails naming unresolved items")
    p.add_argument("--judge", metavar="WID",
                   help="judge this finished workload (step 5 only; resumes its download)")
    p.add_argument("--dry-run", action="store_true", help="print the plan; touch nothing")
    a = p.parse_args(argv)
    if a.kill_pods < 0:
        p.error("--kill-pods must be >= 0")
    if a.kill_pods > a.max_workers and a.judge is None:
        p.error("--kill-pods may not exceed --max-workers: each kill target holds a worker "
                "until it is killed")
    if a.judge is not None and not WORKLOAD_ID.fullmatch(a.judge):
        p.error(f"--judge needs a workload id (w-YYYYMMDD-HHMMSS-xxxxxx), not {a.judge!r}")
    a.scenario = SCENARIO  # what Ctx names its output directory by
    return a


# ---------------------------------------------------------------- live steps


def lab_error(r: Any, data: Any) -> str:
    """Why a ``lab`` call failed: the CLI's ``{"error": ...}`` when it printed one (its JSON
    is pretty-printed, so the last line of its output is ``}``), else that last line."""
    if isinstance(data, dict) and data.get("error"):
        return str(data["error"])[:300]
    return st.first_line(r.err or r.out)


def wl(cx: Any, *args: str, ok: tuple[int, ...] = (0,), timeout: float = 900.0) -> Any:
    r, data = cx.lab("workload", *args, timeout=timeout)
    if r.rc not in ok or not isinstance(data, (dict, list)):
        raise st.ClusterError(f"lab workload {args[0]} failed (rc {r.rc}): {lab_error(r, data)}")
    return data


def append(cx: Any, wid: str, rid: str, body: dict[str, Any], *, timeout: float = 900.0) -> Any:
    f = cx.dir / "requests" / f"{rid}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"request_id": rid, **body}))
    return wl(cx, "append", wid, "--file", str(f), timeout=timeout)


def ensure_controller(cx: Any, meta: dict[str, Any]) -> dict[str, Any]:
    """The controller must run this checkout's wheel (RECORD digest, as preflight judges it)."""
    def state() -> tuple[bool, Any]:
        inst, h = cx.exec_py(st.RECORD_PY), cx.exec_py(st.HEALTH_PY)
        body = h.get("body") if isinstance(h.get("body"), dict) else {}
        return inst.get("digest") == meta.get("record_digest") and h.get("status") == 200, \
            body.get("lab_version")
    at_head, version = state()
    cmd = (f"LAB_OCP_CONTEXT={cx.target.context} uv run --no-sync lab openshift setup "
           f"--lab-wheel wheels/{meta['wheel']}")
    if not at_head and not cx.args.deploy:
        raise st.Refused(f"the controller (lab {version}) is not at this checkout's wheel "
                         f"({meta['wheel']}): pass --deploy, or run `{cmd}` from {cx.project}")
    deployed = False  # only a setup this run made counts, never the flag alone
    if not at_head:
        extra = ["--storage-class", cx.args.storage_class] if cx.args.storage_class else []
        r, _ = cx.lab("openshift", "setup", "--lab-wheel", f"wheels/{meta['wheel']}", *extra,
                      timeout=1800)
        if r.rc != 0:
            raise st.ClusterError(f"lab openshift setup failed: {st.first_line(r.err)}")
        deployed = True
        for _ in range(60):
            try:
                at_head, version = state()
            except (st.ClusterError, ValueError, IndexError):
                at_head = False
            if at_head:
                break
            cx.sleep(10)
        if not at_head:
            raise st.ClusterError("the controller did not come up at this wheel within 10 minutes")
    cx.notes["controller"] = {"lab_version": version, "wheel": meta["wheel"],
                              "deployed": deployed}
    return {"lab_version": version, "reminder": f"the controller was not rolled back; to change "
            f"it: {cmd}"}


def check_project(cx: Any, meta: dict[str, Any], *, reused: bool) -> dict[str, Any]:
    """M7: ``DIR/project`` is built once and reused, so a later run into the same ``--out``
    would test the lab and fixture it was built from -- and ``ensure_controller`` would hold
    the controller to *that* wheel. Reused, it must provably be this checkout's: the same HEAD,
    no uncommitted change in ``src/`` or ``pyproject.toml`` then or now (what the wheel is built
    from: a dirty tree's wheel cannot be told apart), and a fixture identical to this
    checkout's. Else refused (exit 3). Returns what ``acceptance.json`` records of the build."""
    lab = {"wheel": meta.get("wheel"), "repo_head": meta.get("repo_head"),
           "repo_dirty": meta.get("repo_dirty"), "project_reused": reused}
    if not reused:
        return lab
    head = cx.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], timeout=30)
    dirty = cx.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "src",
                    "pyproject.toml"], timeout=30)
    now = head.out.strip() if head.rc == 0 else ""
    copy = cx.project / "experiments" / FIXTURE.name
    why: list[str] = []
    if not now:
        why.append("this checkout's HEAD cannot be read")
    elif now != meta.get("repo_head"):
        why.append(f"it was built from {meta.get('repo_head')} and this checkout is at {now}")
    if meta.get("repo_dirty") or dirty.rc != 0 or dirty.out.strip():
        why.append("its build or this checkout has uncommitted changes in src/ or "
                   "pyproject.toml, so its wheel cannot be proven current")
    if not copy.is_file() or copy.read_bytes() != FIXTURE.read_bytes():
        why.append(f"its experiments/{FIXTURE.name} differs from this checkout's")
    if why:
        raise st.Refused(f"{cx.project} would test another lab than this checkout's: "
                         f"{'; '.join(why)}. Use a fresh --out (or delete {cx.project})")
    return lab


def open_window(cx: Any) -> None:
    if cx.args.manage_schedule:
        r, _ = cx.lab("openshift", "window", "set", "00:00-24:00", "--tz", "UTC", "--gpus",
                      st.SANDBOX_CAPS, "--grace", "600s", timeout=300)
        if r.rc != 0:
            raise st.ClusterError(f"lab openshift window set failed: {st.first_line(r.err)}")
    elif not st.show_window(cx).open_now:
        raise st.Refused("the schedule's window is closed (and --manage-schedule was not given): "
                         "workers would not run")


def wait_for(cx: Any, wid: str, until: str, what: str) -> dict[str, Any]:
    r, data = cx.lab("workload", "wait", wid, "--until", until,
                     "--timeout", f"{cx.args.budget_min}m", timeout=cx.args.budget_min * 60 + 300)
    if r.rc == 0 and isinstance(data, dict):
        return data
    left = unresolved(cx, wid)
    raise st.ClusterError(f"{what}: not {until} within {cx.args.budget_min} min (rc {r.rc}); "
                          f"unresolved items: {left}")


def unresolved(cx: Any, wid: str) -> list[str]:
    out: list[str] = []
    for state in ("running", "queued", "failed", "cancelled"):
        try:
            d = wl(cx, "items", wid, "--state", state, "--limit", "20")
            out += [f"{i['key']} ({state}: {i.get('last_reason')})" for i in d.get("items", [])]
        except st.ClusterError:
            out.append(f"({state} items unreadable)")
    return out[:30]


def wait_running(cx: Any, wid: str) -> dict[str, Any]:
    """I1: the status once an item is running -- step 2 is "while workers are active", so the
    appends wait for it. Bounded by RUNNING_WITHIN_S; then (or once nothing is left to run) the
    run fails, naming why, rather than appending to an idle queue and calling it mid-run."""
    deadline = time.monotonic() + RUNNING_WITHIN_S
    while True:
        s = wl(cx, "status", wid)
        items = s.get("items") or {}
        if int(items.get("running") or 0) >= 1:
            return dict(s)
        if s.get("progress") in ("caught_up", "finished", "cancelled") or \
                time.monotonic() >= deadline:
            raise st.ClusterError(
                f"no item was running {RUNNING_WITHIN_S / 60:g} min after load-1 (progress "
                f"{s.get('progress')}, waiting: {s.get('waiting_reason')}, items {items}): the "
                "step-2 appends could not be made while workers were active")
        cx.sleep(POLL_S)


def appends_mid_run(at_step2: dict[str, Any]) -> dict[str, Any]:
    it = at_step2.get("items") or {}
    return st.criterion("appends_mid_run",
                        int(it.get("queued") or 0) > 0 and int(it.get("running") or 0) >= 1,
                        {"queued": it.get("queued"), "running": it.get("running"),
                         "succeeded": it.get("succeeded")},
                        "items still queued and running when the extra batches began")


def deleted_pods(out: str) -> list[str]:
    """The pods kubectl says it deleted (``-o name``: ``pod/<name>``; else ``pod "<name>" force
    deleted``). Nothing for "No resources found": an exit code of 0 is no proof of a kill."""
    return [a or b for a, b in _DELETED.findall(out or "")]


def _holder(it: dict[str, Any]) -> tuple[str | None, int | None]:
    """The worker and attempt number of an item's open attempt (``(None, None)``: none open)."""
    hist = it.get("history") or []
    att = hist[-1] if hist else {}
    if att.get("outcome") is not None:
        return None, None
    return att.get("worker_id"), att.get("n")


def _running_targets(cx: Any, wid: str, targets: set[str]) -> dict[str, tuple[str, int]]:
    """The kill targets running now at attempt 1 (only attempt 1 holds): key -> (worker, 1)."""
    d = wl(cx, "items", wid, "--state", "running", "--limit", "200")
    out: dict[str, tuple[str, int]] = {}
    for it in d.get("items", []):
        w, n = _holder(it)
        if it.get("key") in targets and w and n == 1:
            out[str(it["key"])] = (str(w), 1)
    return out


def kill_workers(cx: Any, wid: str, n: int, targets: set[str]) -> list[dict[str, Any]]:
    """Force-delete the pods of up to ``n`` workers, each holding a kill target (an item whose
    attempt 1 holds its lease HOLD_S) -- never an ordinary item's worker (its 0.002 s of work
    ends before a delete lands: live run 3) nor a fault's (the fault is its to end). Each
    target is confirmed still running at attempt 1, under the same worker, by a fresh read right
    before its delete. A kill counts only if kubectl names a pod it deleted: a selector that
    matched nothing killed nothing. Each kill keeps its cluster time (recovery is measured from
    it); what it cost is judged on the ledger (:func:`lease_losses_as_planned`)."""
    killed: list[dict[str, Any]] = []
    tried: set[str] = set()
    deadline = time.monotonic() + KILL_WITHIN_S
    while len(killed) < n and time.monotonic() < deadline:
        for key, (w, att) in sorted(_running_targets(cx, wid, targets).items()):
            if len(killed) >= n:
                break
            if w in tried:
                continue
            if _running_targets(cx, wid, {key}).get(key) != (w, att):
                continue  # it ended, or another attempt holds it: not this one
            tried.add(w)
            r = cx.kubectl("delete", "pod", "-l", f"lab-job-id={w}", "--grace-period=0",
                           "--force", "-o", "name", timeout=60)
            at = cx.cluster_now()
            if r.rc != 0:
                raise st.ClusterError(f"deleting the pod of worker {w}: {st.first_line(r.err)}")
            pods = deleted_pods(r.out)
            if not pods:
                st.say(f"worker {w} had no pod left to delete ({st.first_line(r.err or r.out)}); "
                       "trying the next kill target")
                continue
            killed.append({"worker": w, "key": key, "attempt": att, "at": at.isoformat(),
                           "pods_deleted": len(pods)})
            st.say(f"force-deleted the pod of worker {w} (kill target {key})")
        if len(killed) < n:
            cx.sleep(POLL_S)
    return killed


def read_ledger(cx: Any, wid: str) -> str:
    r = cx.kubectl("exec", st.CONTROLLER, "--", "cat", f"{LEDGER_ROOT}/{wid}/ledger.jsonl",
                   timeout=600)
    if r.rc != 0 or not r.out.strip():
        raise st.ClusterError(f"reading the ledger: {st.first_line(r.err)}")
    # Only the scrubbed copy is kept; the raw text is audited in memory.
    (evidence(cx, wid) / "ledger.jsonl").write_text(st.scrub(r.out, cx.terms))
    return str(r.out)


def stable(status: dict[str, Any]) -> dict[str, Any]:
    """The status without the fields that move while items run (the in-process ``stable``)."""
    out = {k: v for k, v in status.items() if k not in MOVING}
    out["items"] = {"accepted": (status.get("items") or {}).get("accepted")}
    return out


def pointer_path(cx: Any, wid: str) -> Path:
    """Where ``lab workload create`` left the workload's pointer in the scratch project (the
    home ``Workloads._client`` reads it from first)."""
    return Path(cx.project) / "runs" / "workloads" / f"{wid}.json"


def restart_client(cx: Any, wid: str, g: dict[str, Any], state: dict[str, Any]
                   ) -> dict[str, Any]:
    """Review Focus 3, live: a new ``lab`` process holding only the workload ID reads the same
    status (moving fields aside; the item count is compared -- nothing appends between the two
    reads). The pointer file is moved aside before the second read, so it is routed by the ID
    and the pinned context alone, not by the pointer ``create`` wrote; it stays aside, so that
    client carries the rest of the run, and :func:`put_pointer_back` restores it however the run
    ends. No pointer to move is a failure: the read would prove nothing."""
    old = wl(cx, "status", wid)
    ptr = pointer_path(cx, wid)
    aside = ptr.with_name(ptr.name + ".aside")
    had = ptr.is_file()
    if had:
        ptr.replace(aside)
        g["pointer"] = (ptr, aside)
    t0 = time.monotonic()
    new = wl(cx, "status", wid)
    read_s = round(time.monotonic() - t0, 3)
    state["client_restart_s"] = read_s
    same = stable(old) == stable(new)
    diff = sorted(k for k in set(stable(old)) | set(stable(new))
                  if stable(old).get(k) != stable(new).get(k))
    return st.criterion("client_restart", had and same, {
        "pointer_moved_aside": had, "same_status": same, "fields_compared": sorted(stable(old)),
        "fields_differing": diff, "read_in_s": read_s},
        "a fresh client with the pointer file moved aside -- the workload ID alone -- reads the "
        "same status (moving fields aside) and carries the rest of the run")


def put_pointer_back(g: dict[str, Any]) -> None:
    moved = g.get("pointer")
    if not moved:
        return
    ptr, aside = moved
    try:
        if aside.exists() and not ptr.exists():
            aside.replace(ptr)
        g["pointer"] = None
    except OSError as e:
        st.say(f"could not put the workload's pointer file back ({e}): rename {aside} to {ptr}")


def spawn_append(cx: Any, wid: str, path: Path) -> Any:
    """The lost-ack step's client, ``lab workload append`` as a process of its own (a seam:
    the tests replace it)."""
    return subprocess.Popen(["uv", "run", "--no-sync", "lab", "workload", "append", wid,
                             "--file", str(path)], env=cx.env(), cwd=cx.project,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def lost_ack(cx: Any, wid: str, body: dict[str, Any]) -> dict[str, Any]:
    """Append ``add-groups`` with a client that is SIGKILLed once the controller has taken the
    groups (the item count rose by exactly their number) but before it need have printed the
    reply; then resend. The first send has provably landed, so the resend must be a replay."""
    f = cx.dir / "requests" / "add-groups.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"request_id": "add-groups", **body}))
    before = _count(wl(cx, "status", wid))
    proc = spawn_append(cx, wid, f)
    landed, deadline = False, time.monotonic() + 120
    try:
        while time.monotonic() < deadline and not landed:
            landed = _count(wl(cx, "status", wid)) == before + NEW_GROUPS
            if not landed:
                cx.sleep(1)
    finally:
        killed = proc.poll() is None
        if killed:
            proc.kill()
        proc.wait()
    mid = _count(wl(cx, "status", wid))
    resend = wl(cx, "append", wid, "--file", str(f))
    after = _count(wl(cx, "status", wid))
    ok = landed and resend.get("replayed") is True and after == mid == before + NEW_GROUPS
    return st.criterion("lost_ack_append", ok, {
        "first_send_landed": landed, "client_killed_before_reply": killed,
        "resend_replayed": resend.get("replayed"), "items_before": before,
        "items_after_drop": mid, "items_after_resend": after},
        f"applied once (+{NEW_GROUPS}); the resend is a replay, count unchanged")


def cancel_workload(cx: Any, wid: str) -> None:
    """Best effort: a failure is said, never raised."""
    try:
        r, d = cx.lab("workload", "cancel", wid, timeout=300)
        st.say(f"cancelled workload {wid}" if r.rc == 0 else
               f"could not cancel workload {wid}: {lab_error(r, d)}")
    except Exception as e:  # noqa: BLE001
        st.say(f"could not cancel workload {wid}: {e}")
    st.say(f"workload id: {wid}")


# ---------------------------------------------------------------- evidence


def evidence(cx: Any, wid: str) -> Path:
    """``DIR/workloads/<wid>/``: the workload's own evidence (run state, ledger, manifest,
    results). Keyed by the workload, outside the scenario directory a later run moves aside, so
    ``--judge`` finds -- and resumes -- what the run left."""
    d = Path(cx.out) / "workloads" / wid
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_state(cx: Any, state: dict[str, Any], crit: list[dict[str, Any]]) -> None:
    """``run.json``: what only the run knows (its kills, its own checks, its timeline), written
    after every step, so a run that stops later can still be judged with it."""
    try:
        (evidence(cx, state["workload_id"]) / "run.json").write_text(json.dumps(
            st.clean({**state, "criteria": crit}, cx.terms), indent=1, sort_keys=True,
            default=str) + "\n")
    except OSError as e:
        st.say(f"could not write run.json ({e})")


def load_state(cx: Any, wid: str) -> dict[str, Any] | None:
    try:
        data = json.loads((Path(cx.out) / "workloads" / wid / "run.json").read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("workload_id") == wid else None


def write_outputs(cx: Any, result: dict[str, Any], crit: list[dict[str, Any]]) -> None:
    """acceptance.json and report.md, with the safety checks (``schedule_restored``) beside the
    scenario's -- so call it once they are in: after the session, after ``cx.finish``."""
    criteria = [*crit, *cx.safety.values()]
    full = {**result, "criteria": criteria,
            "passed": not result.get("aborted") and bool(criteria)
            and all(c["pass"] for c in criteria)}
    text = json.dumps(st.clean(full, cx.terms), indent=1, sort_keys=True, default=str) + "\n"
    (cx.out / "acceptance.json").write_text(text)
    (cx.out / "report.md").write_text(st.scrub(report.render(json.loads(text)), cx.terms))


# ---------------------------------------------------------------- the run


def scenario(cx: Any) -> int:
    a = cx.args
    reused = (cx.project / st.PROJECT_META).exists()
    meta = st.ensure_project(cx, torch=False, fixtures=[FIXTURE])
    lab = check_project(cx, meta, reused=reused)
    if a.judge:  # refused before anything is written: an earlier verdict here stays
        phase = wl(cx, "status", a.judge).get("phase")
        if phase != "finished":
            raise st.Refused(f"workload {a.judge} is {phase}, not finished: --judge judges a "
                             "finished workload only")
    crit: list[dict[str, Any]] = []
    t_start = time.monotonic()
    g: dict[str, Any] = {"wid": a.judge, "result": {"lab": lab}, "pointer": None}
    try:
        if a.judge:
            return _judge_only(cx, crit, t_start, g)
        return _run(cx, meta, crit, t_start, g)
    except BaseException as e:
        what = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
        crit.append(st.criterion("completed", False, what, "the scenario ran to its end"))
        try:  # whatever was judged before the stop is kept (the ledger's checks come first)
            write_outputs(cx, {**g["result"], "aborted": what, "workload_id": g["wid"],
                               "wall_s": round(time.monotonic() - t_start, 1)}, crit)
        except Exception as w:  # noqa: BLE001
            st.say(f"could not write acceptance.json: {w}")
        if g["wid"] and not a.judge:
            cancel_workload(cx, g["wid"])
        raise
    finally:
        put_pointer_back(g)


def _run(cx: Any, meta: dict[str, Any], crit: list[dict[str, Any]], t_start: float,
         g: dict[str, Any]) -> int:
    a = cx.args
    with st.session(cx, manage=a.manage_schedule):
        note = ensure_controller(cx, meta)
        g["result"]["controller"] = note["lab_version"]
        open_window(cx)
        state = drive(cx, crit, g)
        judge(cx, state["workload_id"], state, crit, g)
    st.say(note["reminder"])
    return finish(cx, crit, t_start, g)


def _judge_only(cx: Any, crit: list[dict[str, Any]], t_start: float, g: dict[str, Any]) -> int:
    wid = g["wid"]
    cx.acted = True  # from here on a summary is written, however it ends
    state = load_state(cx, wid)
    notes = g["result"].setdefault("notes", [])
    if state is None:
        state = {"workload_id": wid, "groups": cx.args.groups,
                 "max_workers": cx.args.max_workers}
        notes.append(f"Judged afterwards (--judge) with no run.json from the run: the run's own "
                     f"checks (appends, replays, kills, client restart) are not in this verdict, "
                     f"and the item set is the one --groups {cx.args.groups} asks for.")
    else:
        crit.extend(state.get("criteria") or [])
        notes.append("Judged afterwards (--judge): the run's own checks (appends, replays, "
                     "kills, client restart) are the ones its run.json recorded.")
    try:
        body = cx.exec_py(st.HEALTH_PY).get("body") or {}
        g["result"]["controller"] = body.get("lab_version")
    except (st.ClusterError, ValueError, IndexError, AttributeError):
        pass
    judge(cx, wid, state, crit, g)
    return finish(cx, crit, t_start, g)


def finish(cx: Any, crit: list[dict[str, Any]], t_start: float, g: dict[str, Any]) -> int:
    rc = int(cx.finish(crit))  # summary.json; the schedule's restore is in cx.safety by now
    g["result"]["wall_s"] = round(time.monotonic() - t_start, 1)
    write_outputs(cx, g["result"], crit)
    if rc != st.OK and g["wid"] and not cx.args.judge:
        cancel_workload(cx, g["wid"])  # a failed verdict: nothing should keep running
    return rc


def drive(cx: Any, crit: list[dict[str, Any]], g: dict[str, Any]) -> dict[str, Any]:
    """Steps 1-4: the workload from create to ``finished``. Returns the run's state (also kept
    in ``run.json``)."""
    a = cx.args
    reqs = requests(a.groups, a.kill_pods)
    cmd = f"env LAB_FIXTURE_ITEM_SLEEP_S={SLEEP_S} uv run python experiments/example_workload.py"
    wid = g["wid"] = wl(cx, "create", "--command", cmd, "--max-workers", str(a.max_workers),
                        "--name", SCENARIO, "--request-id",
                        f"acc-{int(cx.started_wall)}")["workload_id"]
    cx.notes["workload_id"] = wid
    st.say(f"workload {wid} created")
    state: dict[str, Any] = {"workload_id": wid, "groups": a.groups,
                             "max_workers": a.max_workers, "kill_pods": a.kill_pods,
                             "killed": [], "timeline": []}
    t_load = time.monotonic()

    def mark(step: str, status: dict[str, Any]) -> None:
        state["timeline"].append({"step": step, "t_s": round(time.monotonic() - t_load, 1),
                                  "items": dict(status.get("items") or {})})

    # the kill targets first: the first items claimed, each holding its worker until killed
    kt = append(cx, wid, "kill-targets", reqs["kill-targets"]) if a.kill_pods else {}
    # 1
    r1 = append(cx, wid, "load-1", reqs["load-1"])
    at_step2 = wait_running(cx, wid)
    mark(f"1. added {a.groups:,} groups x p1 (load-1); an item is running", at_step2)
    save_state(cx, state, crit)
    # 2, while items run
    faults = append(cx, wid, "add-faults", reqs["add-faults"])
    behind = append(cx, wid, "behind-fences", reqs["behind-fences"])
    first = append(cx, wid, "add-p2", reqs["add-p2"])
    before = _count(wl(cx, "status", wid))
    again = append(cx, wid, "add-p2", reqs["add-p2"])
    after = _count(wl(cx, "status", wid))
    crit.append(st.criterion(
        "duplicate_append_replayed",
        first.get("replayed") is False and first.get("items_added") == P2_GROUPS
        and again.get("replayed") is True and after == before,
        {"first_replayed": first.get("replayed"), "first_items_added": first.get("items_added"),
         "again_replayed": again.get("replayed"), "items_before": before, "items_after": after},
        "the second send is a replay and the item count does not move"))
    crit.append(lost_ack(cx, wid, reqs["add-groups"]))
    crit.append(appends_mid_run(at_step2))
    save_state(cx, state, crit)
    # 3
    killed = kill_workers(cx, wid, a.kill_pods, set(kill_targets(a.groups, a.kill_pods)))
    state["killed"] = killed
    crit.append(st.criterion("workers_killed", len(killed) == a.kill_pods,
                             [{"worker": k["worker"], "key": k["key"]} for k in killed],
                             f"{a.kill_pods} worker pod(s) force-deleted while holding a kill "
                             "target, as kubectl reports"))
    save_state(cx, state, crit)
    crit.append(restart_client(cx, wid, g, state))
    save_state(cx, state, crit)
    # 4 -- every command from here on is the fresh, pointer-less client's
    caught = wait_for(cx, wid, "caught-up", "after the kills and faults")
    mark("4. caught up", caught)
    final = append(cx, wid, "final", reqs["final"])
    sealed = wl(cx, "seal", wid)
    done = wait_for(cx, wid, "finished", "after the seal")
    state["run_s"] = round(time.monotonic() - t_load, 2)
    mark("4. finished", done)
    crit.append(st.criterion(
        "receipts", r1.get("items_added") == a.groups
        and kt.get("items_added", 0) == a.kill_pods
        and faults.get("items_added") == len(FAULTS) and behind.get("items_added") == len(FAULTS)
        and final.get("items_added") == FINAL_GROUPS and sealed.get("workload_id") == wid,
        {"kill-targets": kt.get("items_added"), "load-1": r1.get("items_added"),
         "add-faults": faults.get("items_added"),
         "behind-fences": behind.get("items_added"), "final": final.get("items_added"),
         "sealed": sealed.get("phase")}, "each first send added what it asked for"))
    state["pods_sampled"] = worker_pods(cx.sink.of("pods"))
    save_state(cx, state, crit)
    return state


# ---------------------------------------------------------------- step 5: the verdict


def judge(cx: Any, wid: str, state: dict[str, Any], crit: list[dict[str, Any]],
          g: dict[str, Any]) -> None:
    """Step 5, in the order that keeps a verdict: the ledger first (one read: every
    concurrency, overlap, duplicate, fence and loss check), then the manifest (the planned
    faults' items), then the values -- whose download is the long part and may fail without
    taking anything above with it. Fills ``g["result"]`` as it goes (an abort writes what is
    there)."""
    n = int(state.get("groups") or cx.args.groups)
    cap = int(state.get("max_workers") or cx.args.max_workers)
    kills = int(state["kill_pods"] if state.get("kill_pods") is not None else cx.args.kill_pods)
    want, reqs = expected(n, kills), requests(n, kills)
    res = g["result"]
    notes = res.setdefault("notes", [])
    res.update({
        "scenario": ("Live run on an OpenShift cluster: scripts/acceptance/workload_acceptance.py "
                     "(the real controller, worker pods and cluster)"
                     + (" -- judged afterwards (--judge)" if cx.args.judge else "")),
        "workload_id": wid,
        "settings": {"groups": n, "records_per_group": oracle.RECORDS_PER_GROUP,
                     "max_workers": cap, "item_sleep_s": float(SLEEP_S),
                     "kill_targets": kills, "kill_target_hold_s": HOLD_S},
        "timeline": state.get("timeline") or [],
        "client_restart_s": state.get("client_restart_s"),
    })
    lost = next((c["measured"] for c in crit if c["id"] == "lost_ack_append"), None)
    if isinstance(lost, dict) and not lost.get("client_killed_before_reply"):
        notes.append("The lost-acknowledgement step's client had finished before it was killed, "
                     "so this run did not exercise a lost reply (the resend was still a replay).")

    # -- the ledger
    raw = st.retrying(cx, "reading the ledger", lambda: read_ledger(cx, wid))
    events = parse_events(raw)
    audit = audit_text(cx, raw)
    counts = ledger_counts(audit, cap)
    res["counts"] = counts
    for k, v in counts.items():
        crit.append(st.criterion(k, v == 0, v, 0))
    crit.append(st.criterion("concurrency_exercised", audit.max_leases_out >= min(2, cap),
                             {"max_leases_out": audit.max_leases_out, "cap": cap},
                             f"at least {min(2, cap)} leases counted against the cap at once "
                             "(else the cap was never tested)"))
    crit.append(st.criterion("hand_in_final", audit.activity_after_hand_in == (),
                             {"activity_after_hand_in_seqs":
                              list(audit.activity_after_hand_in)[:20]},
                             "nothing happens on a lease between its hand-in "
                             "(completion_claimed) and its verdict"))
    applied = Counter(str(ev["data"]["receipt"]["request_id"]) for ev in events
                      if ev["kind"] == "appended")
    crit.append(st.criterion("requests_applied_once", dict(applied) == dict.fromkeys(reqs, 1),
                             dict(applied), "each request id applied exactly once"))
    fences = fence_challenged(raw)
    crit.append(fences)
    killed = state.get("killed")
    if killed is not None:
        crit.append(lease_losses_as_planned(events, killed))
    else:
        notes.append("Planned losses not judged: which workers were killed is known only to the "
                     "run, and it left no run.json.")
    samples = cx.sink.of("pods")
    pods = worker_pods(samples) if samples else state.get("pods_sampled")
    if pods is not None:
        crit.append(worker_pods_within_cap(pods, cap))
    else:
        notes.append("Worker pods at once not judged: no pod samples from the run.")
    lat = audit.queue_latency_s
    res.update({
        "max_leases_out": audit.max_leases_out, "fence_seqs": fences["measured"],
        "queue_latency_s": {"p50": pct(lat, 0.5), "p95": pct(lat, 0.95),
                            "max": round(max(lat), 3) if lat else None},
        "recovery_s": [round(x, 2) for x in audit.recovery_s],
        "recovery_s_what": (
            "The oracle's list, one entry per attempt whose worker was lost (its lease expired, "
            "or its saved result was accepted when the lease expired): seconds from that "
            "attempt's claim to the item's accepted result. 'recoveries' counts each killed "
            "pod's from the kill instead."),
        "recoveries": kill_recoveries(events, killed or []),
        "concurrency": {"cap": cap, "max_leases_out": audit.max_leases_out,
                        **({"max_worker_pods_running_sampled": pods["max_worker_pods_running"],
                            "max_unfinished_worker_jobs_sampled":
                            pods["max_unfinished_worker_jobs"], "pod_samples": pods["samples"]}
                           if pods else {})},
    })
    if state.get("run_s"):
        res["run_s"] = state["run_s"]
        res["items_per_s"] = round(len(want) / float(state["run_s"]), 3)

    # -- the manifest
    manifest = st.retrying(cx, "reading the manifest",
                           lambda: wl(cx, "manifest", wid, timeout=1800))
    (evidence(cx, wid) / "manifest.json").write_text(st.scrub(json.dumps(manifest), cx.terms))
    items = {str(v["key"]): v for v in manifest.get("items", [])}
    crit.append(die_mid_recovered(items, audit))
    crit.append(die_after_commit_kept(items, events))
    if killed:
        crit.append(kill_targets_recovered(items, events, killed, audit))

    # -- the values: downloaded last, in resumable pages
    dest = evidence(cx, wid) / "results"
    download = download_results(cx, wid, dest)
    res["download"] = download
    crit.append(st.criterion("results_downloaded", download["error"] is None, download,
                             "every accepted result downloaded and verified (in pages, a "
                             "failed page retried and resumed)"))
    cmp_ = oracle.compare(manifest, want, value_reader(dest))
    counts.update(value_counts(cmp_))
    for k in ("missing", "wrong_values", "unexpected"):
        crit.append(st.criterion(k, counts[k] == 0, counts[k], 0))
    crit.append(st.criterion(
        "every_item_succeeded",
        cmp_["counts"]["succeeded"] == len(want) == cmp_["counts"]["manifest"],
        cmp_["counts"], "every expected item succeeded, nothing else"))
    try:
        rss = int(cx.exec_py(st.HEALTH_PY)["body"]["peak_rss_bytes"]) // 1024
    except (st.ClusterError, ValueError, IndexError, KeyError, TypeError, AttributeError):
        rss = None
    res.update({
        "items": cmp_["counts"],
        "peak_rss_kib": {"controller_process": rss, "workers": None, "what": {
            "controller_process": "The controller pod's process, from its /healthz after the "
                                  "workload finished (its peak since it started).",
            "workers": "Not measured live: nothing in the product records a worker's peak."}},
        "details": {"missing": cmp_["missing"][:50],
                    "not_succeeded": [{"key": k, "state": items[k].get("state"),
                                       "last_reason": items[k].get("last_reason")}
                                      for k in cmp_["not_succeeded"][:50]],
                    "unexpected": cmp_["unexpected"][:50],
                    "wrong_values": cmp_["wrong_values"][:50]},
    })


def parse_events(raw: str) -> list[dict[str, Any]]:
    """The ledger's events; a torn *last* line is tolerated, as the oracle does."""
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    out: list[dict[str, Any]] = []
    for n, ln in enumerate(lines):
        try:
            out.append(json.loads(ln))
        except ValueError:
            if n != len(lines) - 1:
                raise
    return out


def ledger_counts(audit: Any, cap: int) -> dict[str, int]:
    """The counts the ledger alone decides (the in-process test's definitions)."""
    return {"duplicate_accepts": audit.duplicate_accepts,
            "limit_violations": max(0, audit.max_leases_out - cap),
            "same_group_overlaps": audit.same_group_overlaps}


def value_counts(cmp_: dict[str, Any]) -> dict[str, int]:
    """The counts the manifest and the values decide, as the in-process test and report.py's
    COUNTS define them: ``missing`` is no result at all (never added, or never succeeded),
    ``wrong_values`` a result that differs or cannot be read, ``unexpected`` its own count."""
    return {"missing": len(cmp_["missing"]) + len(cmp_["not_succeeded"]),
            "wrong_values": len(cmp_["wrong_values"]),
            "unexpected": len(cmp_["unexpected"])}


def value_reader(dest: Path) -> Callable[[str, dict[str, Any]], int | None]:
    """``results --to DIR`` writes ``DIR/<group>/<param_id>/value.json`` (the fixture's
    ``output_dir`` is the result's staging root)."""
    def read_value(_key: str, view: dict[str, Any]) -> int | None:
        try:
            got = json.loads((dest / view["group"] / view["param_id"] / "value.json")
                             .read_text())["value"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return got if isinstance(got, int) and not isinstance(got, bool) else None
    return read_value


def page_timeout(n: int) -> float:
    """One ``results`` page of ``n`` results: its expected serial time x PAGE_MARGIN, plus a
    call's fixed cost."""
    return PAGE_OVERHEAD_S + n * FILES_PER_RESULT * FILE_S * PAGE_MARGIN


def download_results(cx: Any, wid: str, dest: Path, *, page: int = RESULTS_PAGE
                     ) -> dict[str, Any]:
    """Every accepted result to ``dest``, ``page`` results per ``lab workload results --to``
    call (``--limit``, then the answer's ``next_cursor``), each call with its own
    :func:`page_timeout`. A failed page is tried again (PAGE_TRIES in all): the files already
    there and identical are skipped, so a retry resumes it. Never raises for the download: a
    page that keeps failing ends it with ``error`` set -- a failed check, not a lost verdict.
    Its wall time and rates are the download's own: they never enter the processing rate."""
    dest.mkdir(parents=True, exist_ok=True)
    out: dict[str, Any] = {
        "to": f"workloads/{wid}/results", "page_size": page,
        "page_timeout_s": round(page_timeout(page), 1), "pages": 0, "retries": 0, "results": 0,
        "files_downloaded": 0, "files_present": 0, "error": None}
    t0 = time.monotonic()
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        args = ["results", wid, "--to", str(dest), "--limit", str(page)]
        if cursor is not None:
            args += ["--cursor", cursor]
        data: dict[str, Any] | None = None
        why = ""
        for attempt in range(1, PAGE_TRIES + 1):
            r, d = cx.lab("workload", *args, timeout=page_timeout(page))
            if r.rc == 0 and isinstance(d, dict):
                data = d
                break
            why = f"rc {r.rc}: {lab_error(r, d)}"
            if attempt < PAGE_TRIES:
                out["retries"] += 1
                st.say(f"results page {out['pages'] + 1} failed ({why}); retrying -- the files "
                       "already there are skipped")
                cx.sleep(PAGE_RETRY_AFTER_S)
        if data is None:
            out["error"] = (f"page {out['pages'] + 1} (cursor {cursor}) failed {PAGE_TRIES} "
                            f"times: {why}")
            break
        out["pages"] += 1
        out["results"] += len(data.get("results") or [])
        out["files_downloaded"] += int(data.get("files_downloaded") or 0)
        out["files_present"] += int(data.get("files_present") or 0)
        nxt = data.get("next_cursor")
        if not nxt:
            break
        if str(nxt) == cursor or str(nxt) in seen:
            out["error"] = f"the results cursor did not advance past {nxt}"
            break
        cursor = str(nxt)
        seen.add(cursor)
    wall = time.monotonic() - t0
    out["wall_s"] = round(wall, 1)
    out["results_per_s"] = round(out["results"] / wall, 2) if wall > 0 else None
    out["files_per_s"] = round(out["files_downloaded"] / wall, 2) if wall > 0 else None
    return out


def pct(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile (the in-process test's)."""
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[max(0, math.ceil(q * len(ordered)) - 1)], 3)


def first_claimant(events: list[dict[str, Any]], key: str) -> str | None:
    ev = next((e for e in events if e["kind"] == "claimed" and e["data"]["key"] == key), None)
    return None if ev is None else str(ev["data"].get("worker_id"))


def ledger_losses(events: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    """Every lease the ledger says a worker lost, as (how, key, worker): an expiry, an accept at
    expiry (``accepted`` naming a ``fence_worker``), or -- older ledgers -- a ``fence_set``."""
    out: list[tuple[str, str, str]] = []
    for ev in events:
        d = ev.get("data") or {}
        if ev["kind"] == "lease_expired":
            out.append(("lease_expired", str(d["key"]), str(d["worker_id"])))
        elif ev["kind"] == "accepted" and d.get("fence_worker") is not None:
            out.append(("accepted_at_expiry", str(d["key"]), str(d["fence_worker"])))
        elif ev["kind"] == "fence_set":
            out.append(("fence_set", str(d["key"]), str(d["worker_id"])))
    return out


def lease_losses_as_planned(events: list[dict[str, Any]], killed: Sequence[dict[str, Any]]
                            ) -> dict[str, Any]:
    """I3: the losses were exactly the planned ones. Each killed worker lost exactly its kill
    target's lease -- by expiry, or accepted at expiry had it committed (else the kill tested
    nothing); die_mid's worker lost only its item, by expiry; die_after_commit's only its item,
    accepted at expiry (its committed result kept, never run again); and no other worker lost
    anything (a spurious expiry is a finding)."""
    lost = ledger_losses(events)
    by_worker: dict[str, list[tuple[str, str]]] = {}
    for kind, key, w in lost:
        by_worker.setdefault(w, []).append((kind, key))
    kills = [str(k["worker"]) for k in killed]
    w_mid, w_commit = first_claimant(events, "g0300/p3m"), first_claimant(events, "g0301/p3c")
    planned = set(kills) | {w for w in (w_mid, w_commit) if w is not None}
    unplanned = sorted(f"{kind} {key}@{w}" for kind, key, w in lost if w not in planned)
    no_cost = sorted(w for w in kills if w not in by_worker)
    off_target = sorted(
        str(k["worker"]) for k in killed if str(k["worker"]) in by_worker
        and by_worker[str(k["worker"])] not in ([("lease_expired", str(k["key"]))],
                                                [("accepted_at_expiry", str(k["key"]))]))
    mid = by_worker.get(w_mid or "", [])
    commit = by_worker.get(w_commit or "", [])
    ok = (not unplanned and not no_cost and not off_target
          and w_mid not in kills and w_commit not in kills
          and mid == [("lease_expired", "g0300/p3m")]
          and commit == [("accepted_at_expiry", "g0301/p3c")])
    return st.criterion("lease_losses_as_planned", ok, {
        "lease_expired": sum(1 for k, *_ in lost if k == "lease_expired"),
        "accepted_at_expiry": sum(1 for k, *_ in lost if k == "accepted_at_expiry"),
        "kills": {w: [f"{kind} {key}" for kind, key in by_worker.get(w, [])] for w in kills},
        "kills_that_cost_no_lease": no_cost,
        "kills_that_lost_other_than_their_target": off_target,
        "die_mid": [f"{kind} {key}" for kind, key in mid],
        "die_after_commit": [f"{kind} {key}" for kind, key in commit],
        "unplanned": unplanned[:20]},
        "each killed worker lost its kill target's lease; die_mid expired, die_after_commit was "
        "accepted at expiry; nothing else was lost")


def die_after_commit_kept(items: dict[str, dict[str, Any]], events: list[dict[str, Any]]
                          ) -> dict[str, Any]:
    """Review Focus 1, live: the item whose worker died right after committing ends succeeded
    with its one attempt, accepted once (at expiry), never claimed again. Its value is judged
    with every other value (``wrong_values``)."""
    key = "g0301/p3c"
    view = items.get(key) or {}
    accepts = sum(1 for ev in events if ev["kind"] == "accepted" and ev["data"]["key"] == key)
    claims = sum(1 for ev in events if ev["kind"] == "claimed" and ev["data"]["key"] == key)
    return st.criterion(
        "die_after_commit_kept",
        view.get("state") == "succeeded" and view.get("accepted_attempt") == 1
        and view.get("attempts") == 1 and accepts == 1 and claims == 1,
        {"state": view.get("state"), "accepted_attempt": view.get("accepted_attempt"),
         "attempts": view.get("attempts"), "accept_events": accepts, "claims": claims},
        "one attempt, accepted once from its committed result")


def die_mid_recovered(items: dict[str, dict[str, Any]], audit: Any) -> dict[str, Any]:
    key = "g0300/p3m"
    view = items.get(key) or {}
    return st.criterion(
        "die_mid_recovered",
        view.get("state") == "succeeded" and view.get("accepted_attempt") == 2
        and audit.accepted.get(key) == 2,
        {"state": view.get("state"), "accepted_attempt": view.get("accepted_attempt"),
         "attempts": view.get("attempts")}, "succeeded at attempt 2 (its value is judged with "
        "every other value)")


def kill_targets_recovered(items: dict[str, dict[str, Any]], events: list[dict[str, Any]],
                           killed: Sequence[dict[str, Any]], audit: Any) -> dict[str, Any]:
    """Each killed worker's target ended right: succeeded, accepted once, and from the attempt
    its loss allows -- a re-run after an expiry, or attempt 1's committed result after an
    accept at expiry. Its value is judged with every other value (``wrong_values``)."""
    lost = {(key, w): kind for kind, key, w in ledger_losses(events)}
    seen: dict[str, Any] = {}
    ok = bool(killed)
    for k in killed:
        key, w = str(k["key"]), str(k["worker"])
        view = items.get(key) or {}
        how = lost.get((key, w))
        accepts = sum(1 for ev in events if ev["kind"] == "accepted" and ev["data"]["key"] == key)
        acc = view.get("accepted_attempt")
        right = (acc is not None and acc >= 2) if how == "lease_expired" else (
            acc == 1 if how == "accepted_at_expiry" else False)
        good = (view.get("state") == "succeeded" and accepts == 1 and right
                and audit.accepted.get(key) == acc)
        ok = ok and good
        seen[key] = {"worker": w, "lost_by": how, "state": view.get("state"),
                     "accepted_attempt": acc, "attempts": view.get("attempts"),
                     "accept_events": accepts, "pass": good}
    return st.criterion("kill_targets_recovered", ok, seen,
                        "each killed worker's item succeeded once: re-run after its lease "
                        "expired (or its committed result accepted at expiry)")


def kill_recoveries(events: list[dict[str, Any]], killed: Sequence[dict[str, Any]]
                    ) -> list[dict[str, Any]]:
    """M6: per killed pod, the spec's kill -> next claim -> acceptance, counted from the kill's
    cluster time (the ledger is stamped on the controller's clock; the runner's kill time on
    the cluster's, skew applied). The item is the one the ledger says that worker lost."""
    out: list[dict[str, Any]] = []
    losses = ledger_losses(events)
    for k in killed:
        t = st._dt(k.get("at"))
        mine = [(kind, key) for kind, key, w in losses if w == k["worker"]]
        for kind, key in mine or [("", str(k.get("key")))]:
            retry = None if t is None else next(
                (ev for ev in events if ev["kind"] == "claimed" and ev["data"]["key"] == key
                 and _at(ev) > t), None)
            accept = next((ev for ev in events if ev["kind"] == "accepted"
                           and ev["data"]["key"] == key), None)
            how = {"lease_expired": "its lease expired and the item was run again",
                   "accepted_at_expiry": "its saved result was accepted when its lease expired",
                   "fence_set": "its saved result was accepted when its lease expired",
                   }.get(kind, "the kill cost no lease: nothing to recover")
            out.append({
                "what": "worker pod force-deleted", "key": key, "worker": k["worker"],
                "how": how,
                "retried_after_s": None if t is None or retry is None or not mine
                else round((_at(retry) - t).total_seconds(), 2),
                "recovered_after_s": None if t is None or accept is None or not mine
                else round((_at(accept) - t).total_seconds(), 2)})
    return out


def _at(ev: dict[str, Any]) -> datetime:
    t = st._dt(ev.get("at"))
    assert t is not None, ev
    return t


def worker_pods(samples: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """M2: the sampled ``pods`` lines (every 10 s): the most worker pods ``Running`` at once,
    and -- reported, not judged -- the most unfinished worker Jobs (a Job's ``Complete``
    condition can trail its pod's end, so a replacement may overlap it there). Every lab pod
    but the controller is a worker: the busy check refused a namespace with any other lab
    work."""
    most_pods = most_jobs = 0
    for s in samples:
        running = {p.get("job") for p in s.get("pods") or [] if p.get("phase") == "Running"}
        open_jobs = {j.get("job") for j in s.get("jobs") or [] if not j.get("finished")}
        most_pods, most_jobs = max(most_pods, len(running)), max(most_jobs, len(open_jobs))
    return {"samples": len(samples), "max_worker_pods_running": most_pods,
            "max_unfinished_worker_jobs": most_jobs}


def worker_pods_within_cap(pods: dict[str, Any], cap: int) -> dict[str, Any]:
    return st.criterion("worker_pods_within_cap",
                        pods.get("samples", 0) > 0 and pods["max_worker_pods_running"] <= cap,
                        pods, f"at most {cap} worker pods Running in any sample (and at least "
                        "one sample)")


def fence_challenged(raw: str) -> dict[str, Any]:
    """P3-R8: in each fault's group an item (``<group>/p4``) existed before the fence went up and
    was claimed only after it cleared: appended < fence up < fence cleared < claimed (ledger
    seqs). The fence goes up at the lost lease's ``lease_expired``, at an ``accepted`` naming
    ``fence_worker``, or at ``fence_set``; the worker is the fault's first claimant."""
    events = [json.loads(ln) for ln in raw.splitlines() if ln.strip()]
    added: dict[str, int] = {}
    for ev in events:
        if ev["kind"] == "appended":  # p4 is added only by behind-fences
            for grp, pid in (ev.get("data") or {}).get("items", []):
                added.setdefault(f"{grp}/{pid}", int(ev["seq"]))
    seen, ok = [], True
    for pid, (group, _) in FAULTS.items():
        key, other = f"{group}/{pid}", f"{group}/p4"
        first = next((e for e in events if e["kind"] == "claimed" and e["data"]["key"] == key), None)
        w = None if first is None else first["data"].get("worker_id")
        up = next((e for e in events if (e.get("data") or {}).get("key") == key and (
            (e["kind"] == "lease_expired" and e["data"].get("worker_id") == w)
            or (e["kind"] == "accepted" and e["data"].get("fence_worker") == w)
            or (e["kind"] == "fence_set" and e["data"].get("worker_id") == w))), None)
        cleared = next((e for e in events if e["kind"] == "fence_cleared"
                        and e["data"]["key"] == key and e["data"]["worker_id"] == w), None)
        claim = next((e for e in events if e["kind"] == "claimed" and e["data"]["key"] == other),
                     None)
        seqs = [added.get(other), None if up is None else up["seq"],
                None if cleared is None else cleared["seq"], None if claim is None else claim["seq"]]
        this = (w is not None and None not in seqs
                and all(a < b for a, b in zip(seqs, seqs[1:], strict=False)))  # type: ignore[operator]
        ok = ok and this
        seen.append({"fault": key, "challenger": other, "worker": w,
                     **dict(zip(("appended_seq", "fence_up_seq", "fence_cleared_seq",
                                 "claimed_seq"), seqs, strict=True))})
    return st.criterion("fence_challenged", ok, seen, "an item was waiting in each fault's group "
                        "and only ran after the dead worker was confirmed gone (appended < fence "
                        "up < fence cleared < claimed)")


def audit_text(cx: Any, raw: str) -> Any:
    """The oracle's audit of the raw ledger text (it reads files: a private temp copy, deleted)."""
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "ledger.jsonl"
        p.write_text(raw)
        return oracle.audit_ledger(p)


def _count(status: dict[str, Any]) -> int:
    """Items the workload holds: ``items.accepted`` of ``lab workload status`` (every item the
    appends took in; the per-state counts beside it partition the same items, so summing them
    all counted each item twice)."""
    return int((status.get("items") or {}).get("accepted", 0))


def main(argv: Sequence[str] | None = None, *, run: Any = None,
         now: Callable[[], datetime] = st._utcnow,
         sleep: Callable[[float], None] = time.sleep) -> int:
    args = parse_args(argv)
    if args.dry_run:
        for i, line in enumerate(plan(args), 1):
            print(f"{i:>2}. {line}")
        return st.OK
    run = run or st.real_run
    if not args.context.strip():
        st.say("--context must name a kubeconfig context")
        return st.USAGE
    try:
        target = st.resolve_target(run, args.context)
        st.refuse_if_controller_down(Path(args.out).resolve(), target)
    except st.Refused as e:
        st.say(f"refusing: {e}")
        return st.REFUSED
    st.say(f"target: context {target.context} ({target.host}), namespace {target.namespace}")
    on_main = threading.current_thread() is threading.main_thread()
    old = ({s: signal.signal(s, st._as_interrupt) for s in (signal.SIGTERM, signal.SIGHUP)}
           if on_main else {})
    cx = st.Ctx(args, target, run, now, sleep)
    try:
        return int(scenario(cx))
    except st.Refused as e:
        st.say(f"refusing: {e}")
        return int(st._aborted(cx, e, st.REFUSED))
    except st.ClusterError as e:
        st.say(f"failed: {e}")
        return int(st._aborted(cx, e, st.FAILED))
    except KeyboardInterrupt as e:
        st.say("interrupted")
        return int(st._aborted(cx, e, st.INTERRUPTED))
    except Exception as e:  # noqa: BLE001 -- a bug must still leave a summary and a restore
        import traceback
        traceback.print_exc()
        return int(st._aborted(cx, e, st.FAILED))
    finally:
        for s, h in old.items():
            signal.signal(s, h)


if __name__ == "__main__":
    sys.exit(main())
