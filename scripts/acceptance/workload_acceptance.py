#!/usr/bin/env python3
"""The workload acceptance test against a real cluster (the live twin of the in-process scenario).

    uv run python scripts/acceptance/workload_acceptance.py --context CTX --out DIR \\
        [--manage-schedule] [--deploy] [--groups 2000] [--max-workers 2] [--kill-pods 1] [--dry-run]

Five steps, through the real laptop path (``lab workload ...``, JSON on stdout): append the
groups; append more while items run (a duplicate append, and one whose acknowledgement is lost);
kill worker pods and let the planned faults fire; a client restart; seal and wait for
``finished``; then the independent oracle (``scripts/acceptance/oracle.py``) judges the values
(read back with ``lab workload results``) and the ledger (one ``kubectl exec ... cat``).
Writes ``DIR/acceptance.json``, ``DIR/report.md`` and the stress runner's ``DIR/<scenario>/``
samples and summary.

Every safety piece is ``scripts/stress/ocp_stress.py``'s, loaded by path and not copied: the
pinned target, the busy-namespace refusal, scrubbing, the schedule backup/restore
(``--manage-schedule`` only), the scratch project locked to a wheel built from this checkout.
Exit codes are the stress runner's: 0 pass, 1 fail, 2 usage, 3 refused, 4 something we changed
was not confirmed put back, 130 interrupted. The controller is rolled forward only with
``--deploy`` and never rolled back (the command is printed). Stdlib only.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import signal
import sys
import threading
import time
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

SCENARIO = "workload-acceptance"
FIXTURE = REPO / "experiments/example_workload.py"
LEDGER_ROOT = "/lab-data/workloads"  # the controller's volume mount, then workloads/<wid>/
SLEEP_S = "0.002"
NEW_GROUPS, P2_GROUPS, FINAL_GROUPS = 100, 200, 10
FAULTS = {"p3m": ("g0300", {"k": 3, "fault": "die_mid"}),
          "p3c": ("g0301", {"k": 3, "fault": "die_after_commit"})}


def gname(i: int) -> str:
    return f"g{i:04d}"


def p1(groups: Sequence[str]) -> dict[str, Any]:
    return {"params": [{"id": "p1", "values": {"k": 1}}],
            "items": [{"group": g, "params": ["p1"]} for g in groups]}


def requests(n: int) -> dict[str, dict[str, Any]]:
    """The appends, keyed by request id. Expected items follow from these alone."""
    first = [gname(i) for i in range(n)]
    new = [gname(i) for i in range(n, n + NEW_GROUPS)]
    last = [gname(i) for i in range(n + NEW_GROUPS, n + NEW_GROUPS + FINAL_GROUPS)]
    add_p2 = {"params": [{"id": "p2", "values": {"k": 2}}],
              "items": [{"group": gname(i), "params": ["p2"]} for i in range(P2_GROUPS)]}
    faults = {"params": [{"id": pid, "values": v} for pid, (_, v) in FAULTS.items()],
              "items": [{"group": g, "params": [pid]} for pid, (g, _) in FAULTS.items()]}
    return {"load-1": p1(first), "add-groups": p1(new), "add-p2": add_p2,
            "add-faults": faults, "final": p1(last)}


def expected(n: int) -> dict[str, int]:
    out: dict[str, int] = {}
    for req in requests(n).values():
        ks = {p["id"]: int(p["values"]["k"]) for p in req["params"]}
        for it in req["items"]:
            for pid in it["params"]:
                out[f"{it['group']}/{pid}"] = oracle.expected_value(it["group"], ks[pid])
    return out


def plan(a: argparse.Namespace) -> list[str]:
    ctl = ("roll the controller forward with `lab openshift setup --lab-wheel` if it is not at "
           "this checkout's wheel" if a.deploy else "refuse (exit 3) if the controller is not at "
           "this checkout's wheel (pass --deploy to roll it forward)")
    return [
        f"target: kubeconfig context {a.context!r}; refuse if the namespace has live lab work",
        f"scratch project in {a.out}/project: uv build a wheel of this checkout, copy {FIXTURE.name}",
        ctl,
        ("set an all-day window (00:00-24:00 UTC) with the schedule backed up first, restored on "
         "every exit" if a.manage_schedule else "leave the schedule alone; refuse unless its window is open"),
        f"create a workload (max_workers={a.max_workers}, item sleep {SLEEP_S}s)",
        f"step 1: append load-1 ({a.groups} groups x p1)",
        f"step 2: append add-groups ({NEW_GROUPS} groups), add-p2 (g0000..g{P2_GROUPS - 1:04d} x "
        "p2) and add-faults (die_mid, die_after_commit); resend add-p2 (expect replayed); "
        "append add-groups with the client killed before the reply, then resend (the groups end up in once)",
        f"step 3: force-delete {a.kill_pods} worker pod(s) whose item is running; fresh client reads status",
        "step 4: wait caught_up; append final; seal; wait finished (budget "
        f"{a.budget_min} min, naming unresolved items on expiry)",
        "step 5: lab workload results -> DIR/results; ONE kubectl exec cat of the ledger; "
        "oracle compare + audit_ledger",
        "write acceptance.json and report.md; restore the schedule; print the controller reminder",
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
    p.add_argument("--lost-ack-s", type=float, default=4.0,
                   help="seconds the lost-acknowledgement append's client lives before it is killed")
    p.add_argument("--dry-run", action="store_true", help="print the plan; touch nothing")
    a = p.parse_args(argv)
    if a.kill_pods < 0:
        p.error("--kill-pods must be >= 0")
    a.scenario = SCENARIO  # what Ctx names its output directory by
    return a


# ---------------------------------------------------------------- live steps


def wl(cx: Any, *args: str, ok: tuple[int, ...] = (0,), timeout: float = 900.0) -> Any:
    r, data = cx.lab("workload", *args, timeout=timeout)
    if r.rc not in ok or not isinstance(data, (dict, list)):
        raise st.ClusterError(f"lab workload {args[0]} failed (rc {r.rc}): {st.first_line(r.err or r.out)}")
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
    if not at_head:
        extra = ["--storage-class", cx.args.storage_class] if cx.args.storage_class else []
        r, _ = cx.lab("openshift", "setup", "--lab-wheel", f"wheels/{meta['wheel']}", *extra,
                      timeout=1800)
        if r.rc != 0:
            raise st.ClusterError(f"lab openshift setup failed: {st.first_line(r.err)}")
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
                              "deployed": not at_head or bool(cx.args.deploy)}
    return {"lab_version": version, "reminder": f"the controller was not rolled back; to change "
            f"it: {cmd}"}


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


def kill_workers(cx: Any, wid: str, n: int) -> list[str]:
    """Force-delete the pods of up to ``n`` workers that hold a running item (a worker killed
    before its first claim would count toward the controller's 'blocked' rule)."""
    killed: list[str] = []
    deadline = time.monotonic() + 300
    while len(killed) < n and time.monotonic() < deadline:
        d = wl(cx, "items", wid, "--state", "running", "--limit", "50")
        for it in d.get("items", []):
            hist = it.get("history") or []
            w = hist[-1].get("worker_id") if hist else None
            if w and w not in killed and len(killed) < n:
                r = cx.kubectl("delete", "pod", "-l", f"lab-job-id={w}", "--grace-period=0",
                               "--force", timeout=60)
                if r.rc != 0:
                    raise st.ClusterError(f"deleting the pod of worker {w}: {st.first_line(r.err)}")
                killed.append(w)
                st.say(f"force-deleted the pod of worker {w} (item {it['key']})")
        if len(killed) < n:
            cx.sleep(5)
    return killed


def read_ledger(cx: Any, wid: str) -> Path:
    r = cx.kubectl("exec", st.CONTROLLER, "--", "cat", f"{LEDGER_ROOT}/{wid}/ledger.jsonl",
                   timeout=600)
    if r.rc != 0 or not r.out.strip():
        raise st.ClusterError(f"reading the ledger: {st.first_line(r.err)}")
    path = cx.out / "ledger.jsonl"
    path.write_text(st.scrub(r.out, cx.terms))  # what is kept is what is audited
    return path


def scenario(cx: Any) -> int:
    a = cx.args
    meta = st.ensure_project(cx, torch=False, fixtures=[FIXTURE])
    reqs, want = requests(a.groups), expected(a.groups)
    crit: list[dict[str, Any]] = []
    t_start = time.monotonic()
    with st.session(cx, manage=a.manage_schedule):
        note = ensure_controller(cx, meta)
        open_window(cx)
        cmd = f"env LAB_FIXTURE_ITEM_SLEEP_S={SLEEP_S} uv run python experiments/example_workload.py"
        wid = wl(cx, "create", "--command", cmd, "--max-workers", str(a.max_workers), "--name",
                 SCENARIO, "--request-id", f"acc-{int(cx.started_wall)}")["workload_id"]
        cx.notes["workload_id"] = wid
        st.say(f"workload {wid} created; if this run dies it keeps running: the controller owns it")
        t_run = time.monotonic()
        # 1
        append(cx, wid, "load-1", reqs["load-1"])
        # 2
        append(cx, wid, "add-faults", reqs["add-faults"])
        first = append(cx, wid, "add-p2", reqs["add-p2"])
        again = append(cx, wid, "add-p2", reqs["add-p2"])
        crit.append(st.criterion("replayed_append", bool(again.get("replayed"))
                                 and not first.get("replayed"), {"first": first.get("replayed"),
                                 "again": again.get("replayed")}, "the resend is a replay"))
        before = wl(cx, "status", wid)
        # add-groups: the client is killed at --lost-ack-s, probably after sending, so the reply
        # is lost; then it resends. Whether the first send landed is unknowable from here; either
        # way the groups must be in exactly once afterwards.
        f = cx.dir / "requests" / "add-groups.json"
        f.write_text(json.dumps({"request_id": "add-groups", **reqs["add-groups"]}))
        before = _count(wl(cx, "status", wid))
        r, _ = cx.lab("workload", "append", wid, "--file", str(f), timeout=a.lost_ack_s)
        resend = wl(cx, "append", wid, "--file", str(f))
        again2 = wl(cx, "append", wid, "--file", str(f))
        after = _count(wl(cx, "status", wid))
        crit.append(st.criterion(
            "lost_ack_append", bool(again2.get("replayed")) and after == before + NEW_GROUPS
            and (r.rc == 124 or bool(resend.get("replayed"))),
            {"client_killed": r.rc == 124, "resend_replayed": resend.get("replayed"),
             "items_before": before, "items_after": after},
            f"the groups are in exactly once (+{NEW_GROUPS} items); a further resend is a replay"))
        # 3
        killed = kill_workers(cx, wid, a.kill_pods)
        crit.append(st.criterion("workers_killed", len(killed) == a.kill_pods, len(killed),
                                 a.kill_pods))
        s1 = wl(cx, "status", wid)
        s2 = wl(cx, "status", wid)  # a fresh client process holding only the workload id
        crit.append(st.criterion("client_restart", _count(s1) == _count(s2), [_count(s1), _count(s2)],
                                 "a fresh client reads the same item count"))
        # 4
        wait_for(cx, wid, "caught_up", "after the kills and faults")
        append(cx, wid, "final", reqs["final"])
        wl(cx, "seal", wid)
        wait_for(cx, wid, "finished", "after the seal")
        wall = time.monotonic() - t_run
        # 5
        results = cx.dir / "results"
        wl(cx, "results", wid, "--to", str(results), timeout=3600)
        manifest = wl(cx, "manifest", wid, timeout=1800)
        mpath = cx.dir / "manifest.json"
        mpath.write_text(st.scrub(json.dumps(manifest), cx.terms))
        ledger = read_ledger(cx, wid)

        def read_value(_key: str, view: dict[str, Any]) -> int | None:
            try:
                return int(json.loads((results / view["group"] / view["param_id"]
                                       / "value.json").read_text())["value"])
            except (OSError, ValueError, KeyError, TypeError):
                return None

        cmp_ = oracle.compare(manifest, want, read_value)
        audit = oracle.audit_ledger(ledger)
    counts = {"missing": len(cmp_["missing"]) + len(cmp_["unexpected"]),
              "duplicate_accepts": audit.duplicate_accepts,
              "wrong_values": len(cmp_["wrong_values"]) + len(cmp_["not_succeeded"]),
              "limit_violations": max(0, audit.max_leases_out - a.max_workers),
              "same_group_overlaps": audit.same_group_overlaps}
    lat = sorted(audit.queue_latency_s)

    def pct(q: float) -> float | None:
        return lat[min(len(lat) - 1, int(q * len(lat)))] if lat else None

    result = {"counts": counts, "peak_rss_kib": {"controller_process": None, "workers": None},
              "queue_latency_s": {"p50": pct(0.5), "p95": pct(0.95), "max": lat[-1] if lat else None},
              "items_per_s": round(len(want) / wall, 3) if wall > 0 else None,
              "recovery_s": audit.recovery_s, "wall_s": round(time.monotonic() - t_start, 1),
              "workload_id": wid, "max_leases_out": audit.max_leases_out,
              "compare": cmp_["counts"], "controller": note["lab_version"]}
    for k, v in counts.items():
        crit.append(st.criterion(k, v == 0, v, 0))
    crit.append(st.criterion("items_expected", cmp_["counts"]["expected"] == len(want)
                             and cmp_["counts"]["succeeded"] == len(want), cmp_["counts"],
                             "every expected item succeeded"))
    (cx.out / "acceptance.json").write_text(json.dumps(st.clean(
        {**result, "criteria": crit}, cx.terms), indent=1, sort_keys=True) + "\n")
    (cx.out / "report.md").write_text(st.scrub(render(result, crit, cmp_), cx.terms))
    st.say(note["reminder"])
    return cx.finish(crit)


def _count(status: dict[str, Any]) -> int:
    """Items the workload holds: the per-state counts of ``lab workload status`` summed."""
    return sum(int(v) for v in (status.get("items") or {}).values())


def render(result: dict[str, Any], crit: Sequence[dict[str, Any]], cmp_: dict[str, Any]) -> str:
    rows = "\n".join(f"| {c['id']} | {'PASS' if c['pass'] else 'FAIL'} | {c['measured']} |"
                     for c in crit)
    wrong = "\n".join(f"- {w}" for w in cmp_["wrong_values"][:20]) or "none"
    return (f"# Workload acceptance (live)\n\nworkload `{result['workload_id']}`, controller lab "
            f"{result['controller']}, wall {result['wall_s']} s, {result['items_per_s']} items/s, "
            f"max leases out {result['max_leases_out']}\n\n| criterion | result | measured |\n"
            f"|---|---|---|\n{rows}\n\nQueue latency (s): {result['queue_latency_s']}\n\n"
            f"Recovery (s): {result['recovery_s']}\n\nWrong values:\n{wrong}\n")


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
