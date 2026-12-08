"""The live acceptance runner (``scripts/acceptance/workload_acceptance.py``).

``--help`` and ``--dry-run`` run it as a script with an empty PATH (neither may reach kubectl,
lab or uv). Its step functions run on a fake ``cx`` (:class:`FakeCx`), and the whole runner --
``main`` at 200 groups -- runs against a :class:`~fakes.workload_world.WorkloadWorld`: every
``lab workload`` call goes through the real CLI to the world's controller, and kubectl's exec,
listing and pod delete are answered from the world (M8). Nothing reaches a real kubectl, lab
or uv."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from lab.workloads import wait_args

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts/acceptance/workload_acceptance.py"


def _run(*args: str, tmp: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                          env={"PATH": str(tmp)}, timeout=60, check=False)  # no kubectl, no uv


def test_help_lists_the_interface(tmp_path: Path) -> None:
    r = _run("--help", tmp=tmp_path)
    assert r.returncode == 0
    for flag in ("--context", "--out", "--manage-schedule", "--deploy", "--groups",
                 "--max-workers", "--kill-pods", "--dry-run"):
        assert flag in r.stdout


def test_dry_run_prints_the_plan_and_touches_nothing(tmp_path: Path) -> None:
    out = tmp_path / "out"
    r = _run("--context", "nowhere", "--out", str(out), "--dry-run", "--manage-schedule",
             tmp=tmp_path)
    assert r.returncode == 0, r.stderr
    for word in ("load-1", "add-p2", "replayed", "caught-up", "seal", "ledger", "oracle",
                 "restored on every exit"):
        assert word in r.stdout
    assert not out.exists()


def test_context_is_required(tmp_path: Path) -> None:
    assert _run("--out", str(tmp_path / "o"), "--dry-run", tmp=tmp_path).returncode == 2


def test_dry_run_plans_the_fence_challenger(tmp_path: Path) -> None:
    r = _run("--context", "nowhere", "--out", str(tmp_path / "o"), "--dry-run", tmp=tmp_path)
    assert "behind-fences" in r.stdout


def _runner() -> ModuleType:
    spec = importlib.util.spec_from_file_location("acc_runner_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_count_reads_the_items_taken_in_not_the_sum_of_the_counts() -> None:
    """The first live run (2026-12-08) read 4,408 for 2,204 items: ``items.accepted`` is the
    total and the states partition it, so a sum counted every item twice and the lost-ack step
    never saw its append land."""
    status = {"items": {"accepted": 2204, "queued": 1200, "running": 2, "succeeded": 1000,
                        "failed": 2, "cancelled": 0}}
    assert _runner()._count(status) == 2204


def test_every_wait_the_runner_sends_is_one_the_cli_accepts() -> None:
    """The first live run sent ``--until caught_up`` and the CLI refused it (exit 2, read as
    'not caught up within 45 min')."""
    mod = _runner()
    sent: list[tuple[str, ...]] = []

    class Cx:
        args = SimpleNamespace(budget_min=45)

        def lab(self, *argv: str, timeout: float) -> tuple[Any, Any]:
            sent.append(argv)
            return SimpleNamespace(rc=0), {"progress": "caught_up"}

    for until in ("caught-up", "finished"):
        mod.wait_for(Cx(), "w-20261208-000000-abcdef", until, "test")
    src = SCRIPT.read_text()
    assert src.count("wait_for(cx, wid, ") == 2  # the two waits the scenario makes
    assert 'wait_for(cx, wid, "caught-up"' in src and 'wait_for(cx, wid, "finished"' in src
    for argv in sent:
        i = argv.index("--until")
        wait_args(argv[i + 1], argv[argv.index("--timeout") + 1], None)  # raises on a bad value


# ---------------------------------------------------------------------- step functions, faked


WID = "w-20261208-000000-abcdef"
T0 = datetime(2026, 12, 8, 3, 0, 0, tzinfo=UTC)
#: A kill target's key at the default 2,000 groups (its own group, param p5).
KT = "g2110/p5"


def _ev(seq: int, kind: str, s: float, **data: Any) -> dict[str, Any]:
    return {"seq": seq, "kind": kind, "at": (T0 + timedelta(seconds=s)).isoformat(),
            "data": data}


def _ledger(*, commit_kept: bool = True, extra: list[dict[str, Any]] | None = None
            ) -> list[dict[str, Any]]:
    """A ledger with the two planned faults and one killed worker ``wk`` (lost its kill
    target, KT)."""
    evs = [
        _ev(1, "claimed", 1, key="g0300/p3m", lease_id="L1", worker_id="wm"),
        _ev(2, "claimed", 2, key="g0301/p3c", lease_id="L2", worker_id="wc"),
        _ev(3, "claimed", 3, key=KT, lease_id="L3", worker_id="wk"),
        _ev(4, "lease_expired", 13, key="g0300/p3m", lease_id="L1", worker_id="wm"),
        _ev(5, "lease_expired", 14, key=KT, lease_id="L3", worker_id="wk"),
        (_ev(6, "accepted", 15, key="g0301/p3c", lease_id="L2", fence_worker="wc")
         if commit_kept else _ev(6, "lease_expired", 15, key="g0301/p3c", lease_id="L2",
                                 worker_id="wc")),
        _ev(7, "claimed", 20, key=KT, lease_id="L4", worker_id="wn"),
        _ev(8, "accepted", 22, key=KT, lease_id="L4"),
    ]
    return evs + (extra or [])


class FakeCx:
    """Just enough of the stress runner's ``Ctx`` for one step function: ``lab`` answers from
    ``answers`` (argv prefix -> one answer, or a list of answers taken in turn), ``kubectl``
    from ``kubectl_answer``; every call is kept."""

    def __init__(self, tmp: Path, answers: dict[tuple[str, ...], Any] | None = None,
                 **args: Any) -> None:
        self.mod = _runner()
        self.args = SimpleNamespace(**{"budget_min": 45, "max_workers": 2, "deploy": False,
                                       "judge": None, **args})
        self.out = tmp / "out"
        self.dir = self.out / "workload-acceptance"
        self.project = self.out / "project"
        self.answers = dict(answers or {})
        self.calls: list[tuple[tuple[str, ...], float]] = []
        self.kubectl_calls: list[tuple[str, ...]] = []
        self.kubectl_answer: Callable[[tuple[str, ...]], Any] = lambda a: self.mod.st.Result(0)
        self.notes: dict[str, Any] = {}
        self.slept = 0.0

    def lab(self, *argv: str, timeout: float = 600.0) -> tuple[Any, Any]:
        self.calls.append((argv, timeout))
        for prefix, answer in self.answers.items():
            if argv[:len(prefix)] == prefix:
                if isinstance(answer, list):
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                if callable(answer):
                    answer = answer(argv)
                rc, data = answer
                return self.mod.st.Result(rc, json.dumps(data) if data is not None else "",
                                          "" if rc == 0 else "boom"), data
        raise AssertionError(f"unexpected lab call {argv}")

    def kubectl(self, *args: str, stdin: str | None = None, timeout: float = 120.0) -> Any:
        self.kubectl_calls.append(args)
        return self.kubectl_answer(args)

    def cluster_now(self) -> datetime:
        return T0 + timedelta(seconds=10)

    def sleep(self, s: float) -> None:
        self.slept += s


def _running(*rows: tuple[str, str]) -> dict[str, Any]:
    return {"items": [{"key": k, "history": [{"n": 1, "worker_id": w, "outcome": None}]}
                      for k, w in rows], "total": len(rows)}


def _running_n(*rows: tuple[str, str, int]) -> dict[str, Any]:
    return {"items": [{"key": k, "history": [{"n": n, "worker_id": w, "outcome": None}]}
                      for k, w, n in rows], "total": len(rows)}


def test_the_kill_targets_come_first_and_hold_their_lease() -> None:
    """Live run 3's kill cost no lease: its item (0.002 s of work) was done before the delete
    landed. So each kill has a target of its own -- an item whose attempt 1 holds its lease
    HOLD_S (the fixture's ``hold_s``), on a group of its own, appended right after ``create``
    so it is the first item claimed -- and the kill can only land mid-item."""
    mod = _runner()
    reqs = mod.requests(2000, 2)
    kt = reqs["kill-targets"]
    assert kt["params"] == [{"id": "p5", "values": {"k": 5, "hold_s": mod.HOLD_S}}]
    assert mod.kill_targets(2000, 2) == ["g2110/p5", "g2111/p5"]
    assert [f"{it['group']}/p5" for it in kt["items"]] == mod.kill_targets(2000, 2)
    others = {it["group"] for rid, r in reqs.items() if rid != "kill-targets"
              for it in r["items"]}
    assert not others & {it["group"] for it in kt["items"]}  # groups of their own
    assert mod.HOLD_S >= 300  # far past the minute between its claim and the kill
    want = mod.expected(2000, 2)
    assert want[KT] == mod.oracle.expected_value("g2110", 5)
    assert "kill-targets" not in mod.requests(2000, 0) and KT not in mod.expected(2000, 0)
    src = SCRIPT.read_text()
    assert src.index('"kill-targets", reqs["kill-targets"]') < src.index('"load-1", reqs["load-1"]')


def test_a_kill_is_aimed_at_a_target_confirmed_running_and_counted_from_kubectl(
        tmp_path: Path) -> None:
    """I3: only a kill target's worker is killed (never a fault's, never an ordinary item's,
    whose 0.002 s of work ends before a delete lands); the target is confirmed still running
    at attempt 1 by a fresh read right before the delete; and ``kubectl delete -l`` exits 0
    when its selector matches nothing, so only a pod kubectl names as deleted counts."""
    rows = [("g0300/p3m", "w-fault", 1), ("g0002/p1", "w-other", 1),
            ("g2111/p5", "w-again", 2), ("g2112/p5", "w-ended", 1), (KT, "w-gone", 1),
            ("g2113/p5", "w-live", 1)]
    reads = [0]

    def items(argv: tuple[str, ...]) -> tuple[int, dict[str, Any]]:
        reads[0] += 1
        live = rows if reads[0] == 1 else [r for r in rows if r[1] != "w-ended"]
        return 0, _running_n(*live)

    cx = FakeCx(tmp_path, {("workload", "items"): items})
    st = cx.mod.st

    def delete(args: tuple[str, ...]) -> Any:
        w = args[args.index("-l") + 1].split("=", 1)[1]
        if w == "w-live":
            return st.Result(0, "pod/lab-w-live-s1-x7k2p\n", "Warning: Immediate deletion\n")
        return st.Result(0, "", "No resources found\n")

    cx.kubectl_answer = delete
    targets = {KT, "g2111/p5", "g2112/p5", "g2113/p5"}
    killed = cx.mod.kill_workers(cx, WID, 1, targets)
    assert [k["worker"] for k in killed] == ["w-live"]
    assert killed[0]["key"] == "g2113/p5" and killed[0]["pods_deleted"] == 1
    assert killed[0]["at"] == cx.cluster_now().isoformat()
    deleted = [a[a.index("-l") + 1] for a in cx.kubectl_calls]
    # never a fault's or an ordinary item's worker, never a re-run (it does not hold), never
    # one the confirming read no longer shows running
    assert deleted == ["lab-job-id=w-gone", "lab-job-id=w-live"]
    assert reads[0] >= 3  # every delete was preceded by its own confirming read
    assert cx.mod.deleted_pods("pod \"a\" force deleted\npod/b\nNo resources found\n") == [
        "a", "b"]


def test_the_planned_losses_are_judged_on_the_ledger() -> None:
    """I3: each killed worker lost a lease, each fault lost its own the planned way (die_mid
    expired, die_after_commit accepted at expiry), and nothing else was lost."""
    mod = _runner()
    killed = [{"worker": "wk", "key": KT}]
    ok = mod.lease_losses_as_planned(_ledger(), killed)
    assert ok["pass"], ok
    missed = mod.lease_losses_as_planned(_ledger(), [{"worker": "wx", "key": KT}])
    assert not missed["pass"]  # the kill cost nothing, and wk's loss is unplanned
    assert missed["measured"]["kills_that_cost_no_lease"] == ["wx"]
    assert missed["measured"]["unplanned"] == [f"lease_expired {KT}@wk"]
    other = mod.lease_losses_as_planned(_ledger(), [{"worker": "wk", "key": "g2111/p5"}])
    assert not other["pass"]  # wk lost an item, but not the target the kill was aimed at
    assert other["measured"]["kills"] == {"wk": [f"lease_expired {KT}"]}
    stray = mod.lease_losses_as_planned(_ledger(extra=[
        _ev(9, "claimed", 30, key="g0009/p1", lease_id="L9", worker_id="wz"),
        _ev(10, "lease_expired", 40, key="g0009/p1", lease_id="L9", worker_id="wz")]), killed)
    assert not stray["pass"] and stray["measured"]["unplanned"] == ["lease_expired g0009/p1@wz"]
    retried = mod.lease_losses_as_planned(_ledger(commit_kept=False), killed)
    assert not retried["pass"]  # die_after_commit's result was not accepted at expiry


def test_die_after_commit_kept_needs_one_attempt_accepted_once() -> None:
    """I3 / Review Focus 1, live: the committed result is accepted at expiry, once, and the
    item is never run again."""
    mod = _runner()
    kept = {"g0301/p3c": {"state": "succeeded", "accepted_attempt": 1, "attempts": 1}}
    assert mod.die_after_commit_kept(kept, _ledger())["pass"]
    again = {"g0301/p3c": {"state": "succeeded", "accepted_attempt": 2, "attempts": 2}}
    evs = _ledger(commit_kept=False, extra=[
        _ev(9, "claimed", 30, key="g0301/p3c", lease_id="L9", worker_id="wq"),
        _ev(10, "accepted", 31, key="g0301/p3c", lease_id="L9")])
    assert not mod.die_after_commit_kept(again, evs)["pass"]
    assert not mod.die_after_commit_kept({}, _ledger())["pass"]


def test_a_killed_target_is_run_again_and_accepted_once() -> None:
    """The kill's item recovered: succeeded, from a re-run (its lease expired) -- or, had it
    committed, accepted at expiry -- and accepted once."""
    mod = _runner()
    killed = [{"worker": "wk", "key": KT}]
    audit = SimpleNamespace(accepted={KT: 2})
    rerun = {KT: {"state": "succeeded", "accepted_attempt": 2, "attempts": 2}}
    assert mod.kill_targets_recovered(rerun, _ledger(), killed, audit)["pass"]
    failed = {KT: {"state": "failed", "accepted_attempt": None, "attempts": 3}}
    assert not mod.kill_targets_recovered(failed, _ledger(), killed, audit)["pass"]
    first = {KT: {"state": "succeeded", "accepted_attempt": 1, "attempts": 1}}
    # it expired, yet attempt 1 was accepted: the result of a lost lease was taken
    assert not mod.kill_targets_recovered(first, _ledger(), killed,
                                          SimpleNamespace(accepted={KT: 1}))["pass"]
    twice = _ledger(extra=[_ev(9, "accepted", 30, key=KT, lease_id="L4")])
    assert not mod.kill_targets_recovered(rerun, twice, killed, audit)["pass"]


def test_more_kills_than_workers_is_refused() -> None:
    """Every kill target holds a worker until it is killed: more targets than workers and
    the last could only be claimed after a kill."""
    mod = _runner()
    with pytest.raises(SystemExit):
        mod.parse_args(["--context", "c", "--out", "o", "--max-workers", "2",
                        "--kill-pods", "3"])
    assert mod.parse_args(["--context", "c", "--out", "o", "--max-workers", "2",
                           "--kill-pods", "2"]).kill_pods == 2


def test_a_failed_lab_call_says_its_error_not_a_brace(tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Run 3: the cancel of a finished workload (409) printed ``}`` -- the last line of the
    CLI's pretty-printed ``{"error": ...}``. The error's own text is what is said."""
    body = {"error": "workload w-20261208-000000-abcdef is finished: nothing to cancel"}
    said: list[str] = []
    cx = FakeCx(tmp_path, {("workload", "cancel"): (1, body),
                           ("workload", "status"): (1, body)})
    monkeypatch.setattr(cx.mod.st, "say", said.append)
    pretty = json.dumps(body, indent=2)
    real = cx.lab

    def lab(*argv: str, timeout: float = 600.0) -> tuple[Any, Any]:
        r, d = real(*argv, timeout=timeout)
        return cx.mod.st.Result(r.rc, pretty + "\n", ""), d

    cx.lab = lab  # type: ignore[method-assign]
    cx.mod.cancel_workload(cx, WID)
    assert any("is finished: nothing to cancel" in x for x in said), said
    assert not any(x.rstrip().endswith(": }") for x in said), said
    with pytest.raises(cx.mod.st.ClusterError, match="is finished: nothing to cancel"):
        cx.mod.wl(cx, "status", WID)


def test_recovery_is_measured_from_the_kill() -> None:
    """M6: the spec asks for kill -> next claim -> acceptance; the runner knows when it
    killed (cluster clock), so recovery counts from there, not from the lost attempt's claim."""
    mod = _runner()
    killed = [{"worker": "wk", "key": KT, "at": (T0 + timedelta(seconds=10)).isoformat()}]
    rec = mod.kill_recoveries(_ledger(), killed)
    assert rec == [{"what": "worker pod force-deleted", "key": KT, "worker": "wk",
                    "how": "its lease expired and the item was run again",
                    "retried_after_s": 10.0, "recovered_after_s": 12.0}]


def test_results_are_downloaded_in_pages_each_with_its_own_timeout(tmp_path: Path) -> None:
    """C1: one call per page (``--limit``, then ``--cursor``), each with a timeout sized to
    the page and far below the old hour for everything; a failed page is retried, which
    resumes (files already there are skipped); the download's own wall time and rate are
    measured."""
    def page(n: int, nxt: str | None) -> tuple[int, dict[str, Any]]:
        return 0, {"results": [{"key": f"g{i}/p1"} for i in range(n)], "next_cursor": nxt,
                   "files_downloaded": n, "files_present": 0}

    cx = FakeCx(tmp_path, {("workload", "results"): [page(2, "7"), (124, None), page(1, None)]})
    mod = cx.mod
    dl = mod.download_results(cx, WID, tmp_path / "results")
    argvs = [a for a, _ in cx.calls]
    assert [a[a.index("--limit") + 1] for a in argvs] == [str(mod.RESULTS_PAGE)] * 3
    assert "--cursor" not in argvs[0] and argvs[1][-2:] == argvs[2][-2:] == ("--cursor", "7")
    timeouts = {t for _, t in cx.calls}
    assert timeouts == {mod.page_timeout(mod.RESULTS_PAGE)} and max(timeouts) < 3600
    assert mod.page_timeout(2 * mod.RESULTS_PAGE) > mod.page_timeout(mod.RESULTS_PAGE)
    assert dl["error"] is None and dl["pages"] == 2 and dl["retries"] == 1
    assert dl["results"] == 3 and dl["files_downloaded"] == 3
    assert dl["wall_s"] >= 0 and "files_per_s" in dl and "results_per_s" in dl


def test_a_page_that_keeps_failing_is_reported_not_raised(tmp_path: Path) -> None:
    """C1: a download that cannot finish is a failed check, never a lost verdict."""
    cx = FakeCx(tmp_path, {("workload", "results"): [(1, {"error": "sha256 mismatch"})]})
    dl = cx.mod.download_results(cx, WID, tmp_path / "results")
    assert dl["pages"] == 0 and "sha256 mismatch" in str(dl["error"])
    assert len(cx.calls) == cx.mod.PAGE_TRIES


def test_the_appends_wait_until_an_item_is_running(tmp_path: Path) -> None:
    """I1: step 2 is "while workers are active": the appends wait for a running item, and a
    run where none starts fails naming why instead of appending to an idle queue."""
    def status(running: int) -> tuple[int, dict[str, Any]]:
        return 0, {"progress": "working", "waiting_reason": None,
                   "items": {"accepted": 5, "queued": 5 - running, "running": running}}

    cx = FakeCx(tmp_path, {("workload", "status"): [status(0), status(0), status(1)]})
    got = cx.mod.wait_running(cx, WID)
    assert got["items"]["running"] == 1 and len(cx.calls) == 3
    crit = cx.mod.appends_mid_run(got)
    assert crit["id"] == "appends_mid_run" and crit["pass"]
    assert not cx.mod.appends_mid_run(status(0)[1])["pass"]
    never = FakeCx(tmp_path, {("workload", "status"): [status(0)]})
    never.mod.RUNNING_WITHIN_S = 0.0
    with pytest.raises(never.mod.st.ClusterError, match="no item was running"):
        never.mod.wait_running(never, WID)


def test_the_restart_reads_from_the_id_alone(tmp_path: Path) -> None:
    """I2 / Review Focus 3: the second read runs with the workload's pointer file moved aside
    (so it has the ID alone), compares the item count too, and the pointer stays aside for the
    rest of the run -- put back however the run ends."""
    cx = FakeCx(tmp_path)
    mod = cx.mod
    ptr = mod.pointer_path(cx, WID)
    ptr.parent.mkdir(parents=True)
    ptr.write_text("{}")
    seen: list[bool] = []
    status = {"workload_id": WID, "phase": "open", "progress": "working", "last_event_seq": 1,
              "items": {"accepted": 5, "running": 1}, "workers": {"limit": 2}}

    def read(argv: tuple[str, ...]) -> tuple[int, dict[str, Any]]:
        seen.append(ptr.exists())
        return 0, {**status, "last_event_seq": len(seen)}

    cx.answers = {("workload", "status"): read}
    g: dict[str, Any] = {"pointer": None}
    state: dict[str, Any] = {}
    crit = mod.restart_client(cx, WID, g, state)
    assert seen == [True, False] and crit["pass"], crit
    assert crit["measured"]["pointer_moved_aside"] is True and not ptr.exists()
    assert state["client_restart_s"] is not None
    mod.put_pointer_back(g)
    assert ptr.exists()
    moved = [0]

    def grows(argv: tuple[str, ...]) -> tuple[int, dict[str, Any]]:
        moved[0] += 1
        return 0, {**status, "items": {"accepted": 4 + moved[0], "running": 1}}

    cx.answers = {("workload", "status"): grows}
    assert not mod.restart_client(cx, WID, {"pointer": None}, {})["pass"]  # the count moved
    ptr.unlink(missing_ok=True)
    for f in ptr.parent.iterdir():
        f.unlink()
    cx.answers = {("workload", "status"): read}
    assert not mod.restart_client(cx, WID, {"pointer": None}, {})["pass"]  # no pointer: unproven


def test_worker_pods_are_judged_from_the_samples() -> None:
    """M2: the spec's second measure of the cap -- running worker pods, sampled."""
    mod = _runner()

    def sample(*pods: tuple[str, str], jobs: int = 0) -> dict[str, Any]:
        return {"pods": [{"job": j, "phase": p} for j, p in pods],
                "jobs": [{"job": f"j{i}", "finished": False} for i in range(jobs)]}

    seen = mod.worker_pods([sample(("a", "Running"), ("b", "Pending"), jobs=2),
                            sample(("a", "Running"), ("b", "Running"), ("c", "Succeeded"))])
    assert seen == {"samples": 2, "max_worker_pods_running": 2, "max_unfinished_worker_jobs": 2}
    assert mod.worker_pods_within_cap(seen, 2)["pass"]
    assert not mod.worker_pods_within_cap(seen, 1)["pass"]
    assert not mod.worker_pods_within_cap(mod.worker_pods([]), 2)["pass"]  # nothing sampled


def test_the_counts_mean_what_the_in_process_test_means() -> None:
    """M3: ``missing`` is missing + did not succeed, ``wrong_values`` only wrong values, and
    ``unexpected`` is its own count -- as report.py's COUNTS explain them."""
    mod = _runner()
    cmp_ = {"missing": ["a/p1"], "not_succeeded": ["b/p1"], "unexpected": ["c/p1", "d/p1"],
            "wrong_values": [{"key": "e/p1"}]}
    audit = SimpleNamespace(duplicate_accepts=0, max_leases_out=3, same_group_overlaps=0)
    assert mod.value_counts(cmp_) == {"missing": 2, "wrong_values": 1, "unexpected": 2}
    assert mod.ledger_counts(audit, 2) == {"duplicate_accepts": 0, "limit_violations": 1,
                                           "same_group_overlaps": 0}


def test_a_reused_project_from_another_checkout_is_refused(tmp_path: Path) -> None:
    """M7: DIR/project is built once; reused after new commits it would test the old lab and
    the old fixture, so the runner refuses instead."""
    cx = FakeCx(tmp_path)
    mod, st = cx.mod, cx.mod.st
    (cx.project / "experiments").mkdir(parents=True)
    (cx.project / "experiments" / mod.FIXTURE.name).write_bytes(mod.FIXTURE.read_bytes())
    head = ["abc1234"]

    def run(cmd: list[str], **kw: Any) -> Any:
        if "rev-parse" in cmd:
            return st.Result(0, head[0] + "\n")
        return st.Result(0, "")

    cx.run = run  # type: ignore[attr-defined]
    meta = {"wheel": "laboratory-1.0.0-py3-none-any.whl", "repo_head": "abc1234",
            "repo_dirty": False}
    assert mod.check_project(cx, meta, reused=True) == {
        "wheel": meta["wheel"], "repo_head": "abc1234", "repo_dirty": False,
        "project_reused": True}
    head[0] = "def5678"
    with pytest.raises(st.Refused, match="abc1234.*def5678"):
        mod.check_project(cx, meta, reused=True)
    assert mod.check_project(cx, {**meta, "repo_head": "def5678"}, reused=False)
    head[0] = "abc1234"
    (cx.project / "experiments" / mod.FIXTURE.name).write_text("# an older fixture\n")
    with pytest.raises(st.Refused, match="differs"):
        mod.check_project(cx, meta, reused=True)


def test_deployed_is_true_only_when_this_run_deployed(tmp_path: Path) -> None:
    """M9: ``--deploy`` against a controller already at this wheel deploys nothing."""
    cx = FakeCx(tmp_path, deploy=True)
    mod = cx.mod
    cx.target = SimpleNamespace(context="ctx")  # type: ignore[attr-defined]
    answers = {mod.st.RECORD_PY: {"found": 1, "digest": "d1"},
               mod.st.HEALTH_PY: {"status": 200, "body": {"lab_version": "1.0.0"}}}
    cx.exec_py = lambda code, timeout=120.0: answers[code]  # type: ignore[attr-defined]
    mod.ensure_controller(cx, {"record_digest": "d1", "wheel": "w.whl"})
    assert cx.notes["controller"]["deployed"] is False
    assert not cx.calls  # no `lab openshift setup`


def test_the_report_keeps_the_download_out_of_the_rate() -> None:
    """C1: the download's wall time and rate are their own line in the team's report, after the
    processing rate and never folded into it; the live concurrency reads as sampled pods."""
    mod = _runner()
    result = {
        "workload_id": WID, "items": {"expected": 514}, "run_s": 100.0, "items_per_s": 5.14,
        "download": {"results": 514, "files_downloaded": 500, "files_present": 14,
                     "wall_s": 250.0, "files_per_s": 2.0, "results_per_s": 2.06, "pages": 3,
                     "page_size": 200, "retries": 1, "error": None},
        "concurrency": {"cap": 2, "max_leases_out": 2, "max_worker_pods_running_sampled": 2,
                        "pod_samples": 40},
        "criteria": [{"id": "results_downloaded", "pass": True, "measured": {}, "threshold": ""},
                     {"id": "worker_pods_within_cap", "pass": True, "measured": {},
                      "threshold": ""},
                     {"id": "schedule_restored", "pass": True, "measured": {}, "threshold": ""}]}
    md = mod.report.render(result)
    rate = next(ln for ln in md.splitlines() if ln.startswith("- **Rate, overall:**"))
    assert "5.14 items per second" in rate and "250" not in rate
    dl = next(ln for ln in md.splitlines() if ln.startswith("- **Results download"))
    assert "514 results" in dl and "250.0 s" in dl and "2.00 files per second" in dl
    assert "not part of the rates" in dl and "pages retried: 1" in dl
    assert "worker pods running at once" in md and "40 samples" in md
    for cid in ("results_downloaded", "worker_pods_within_cap", "schedule_restored"):
        assert f"| {cid} |" not in md  # each has its plain-words label
    failed = mod.report.render({**result, "download": {**result["download"],
                                                       "error": "page 2 failed 3 times"}})
    assert "page 2 failed 3 times" in failed


# ---------------------------------------------------------------------- the whole runner, on a world


CONTEXT, NAMESPACE, USER = "acc-world", "accns", "accuser"
HEAD, DIGEST = "abc1234", "d" * 64
WORLD_GROUPS = 200


class _DroppedClient:
    """The lost-ack client once its request is on the wire: alive until it is killed."""

    def __init__(self) -> None:
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode if self.returncode is not None else 0


class WorldOps:
    """The runner's process seam (``Ctx.run``) answered by a :class:`WorkloadWorld`: ``uv run
    lab workload ...`` runs the real CLI in-process, its backend's client bound to the world (a
    fresh library per call, as a fresh process); kubectl's exec reads the world's volume, its
    listing renders the world's Jobs and pods, and a pod delete kills that worker at once, as
    kubectl does -- whatever it is doing: only the runner's aim (a kill target, confirmed
    running) can make the kill land mid-item. Anything else the runner tries to run fails the
    test."""

    def __init__(self, mod: ModuleType, world: Any, project: Path,
                 monkeypatch: pytest.MonkeyPatch) -> None:
        from lab import cli

        self.mod, self.st, self.world, self.project = mod, mod.st, world, project
        self.cli = cli
        self.lab_calls: list[tuple[tuple[str, ...], float | None]] = []
        self.via_pointer: list[tuple[str, ...]] = []  # lab calls routed by the pointer file
        self.errors: list[str] = []
        self.results_fail = False
        self.wid: str | None = None
        self._argv: tuple[str, ...] = ()
        self.configmap = {"apiVersion": "v1", "kind": "ConfigMap",
                          "metadata": {"name": "lab-schedule"},
                          "data": {"windows": "09:00-17:00"}}
        monkeypatch.setattr(cli, "_lab", self._lab)
        monkeypatch.setattr(mod, "spawn_append", self.spawn_append)

    def _lab(self, backend: str = "local") -> Any:
        from lab.backends.openshift import OpenShiftBackend
        from lab.workloads import Workloads

        assert backend == "openshift", backend
        b = OpenShiftBackend(self.project / "runs", self.project,
                             client_factory=self._client,
                             job_client_factory=self._pointer_client)
        return SimpleNamespace(workloads=Workloads(b, sleep=lambda s: time.sleep(min(s, 0.05))))

    def _client(self) -> Any:
        """The world's client, with a context: the pointer ``create`` writes then names one, so
        a read routed by the pointer is told apart from one by the ID alone (the world's own
        client has none, and a pointer without a context routes nothing)."""
        from fakes.workload_world import NAMESPACE as WORLD_NS
        from fakes.workload_world import TOKEN, HttpTransport

        from lab.openshift.client import ControllerClient

        return ControllerClient(None, WORLD_NS, TOKEN, transport=HttpTransport(self.world.port),
                                context=CONTEXT)

    def _pointer_client(self, wid: str, target: Any) -> Any:
        assert target.context == CONTEXT, target
        self.via_pointer.append(self._argv)
        return self._client()

    def spawn_append(self, cx: Any, wid: str, path: Path) -> _DroppedClient:
        from test_workload_acceptance import send_and_drop

        send_and_drop(self.world.port, wid, json.loads(Path(path).read_text()))
        return _DroppedClient()

    def __call__(self, cmd: list[str], *, env: dict[str, str] | None = None,
                 cwd: Path | None = None, stdin: str | None = None,
                 timeout: float | None = None) -> Any:
        if cmd[:4] == ["uv", "run", "--no-sync", "lab"]:
            return self.lab(tuple(cmd[4:]), timeout)
        if cmd[:3] == ["kubectl", "config", "view"]:
            return self.st.Result(0, f"https://api.{CONTEXT}.invalid:6443\t{NAMESPACE}\t{USER}")
        if cmd[:1] == ["kubectl"]:
            assert cmd[1:5] == ["--context", CONTEXT, "-n", NAMESPACE], cmd
            return self.kubectl(tuple(cmd[5:]), stdin)
        if cmd[:2] == ["git", "-C"]:
            return self.st.Result(0, HEAD + "\n" if "rev-parse" in cmd else "")
        raise AssertionError(f"the runner ran {cmd}")

    def lab(self, argv: tuple[str, ...], timeout: float | None) -> Any:
        from typer.testing import CliRunner

        Result = self.st.Result
        self.lab_calls.append((argv, timeout))
        if argv[:3] == ("openshift", "window", "show"):
            return Result(0, json.dumps({"open_now": True, "schedule": {
                "windows": ["00:00-24:00"], "grace_s": 600, "gpu_caps": {}}}))
        if argv[:3] == ("openshift", "window", "set"):
            return Result(0, "{}")
        assert argv[0] == "workload", argv
        if argv[1] == "results" and self.results_fail:
            return Result(1, json.dumps({"error": "the tunnel dropped"}), "the tunnel dropped\n")
        self._argv = argv
        r = CliRunner().invoke(self.cli.app, list(argv))
        if r.exception is not None and not isinstance(r.exception, SystemExit):
            self.errors.append(f"{argv[:2]}: {r.exception!r}")
        if argv[1] == "create" and r.exit_code == 0:
            self.wid = json.loads(r.stdout)["workload_id"]
        return Result(r.exit_code, r.stdout, r.stderr)

    def kubectl(self, args: tuple[str, ...], stdin: str | None) -> Any:
        Result = self.st.Result
        if args[0] == "exec":
            rest = list(args[args.index("--") + 1:])
            if rest[:2] == ["python", "-c"]:
                return Result(0, json.dumps(self.exec_py(rest[2])) + "\n")
            assert rest[0] == "cat", rest
            path = self.world.root / rest[1].removeprefix("/lab-data/")
            return Result(0, path.read_text()) if path.is_file() else Result(1, "", "no file")
        if args[:2] == ("get", "pods,jobs"):
            return Result(0, json.dumps({"items": self.objects()}))
        if args[:2] == ("delete", "pod"):
            return self.kill(args[args.index("-l") + 1].split("=", 1)[1])
        if args[:3] == ("get", "configmap", "lab-schedule"):
            return Result(0, json.dumps(self.configmap))
        if args[:3] == ("replace", "-f", "-"):
            self.configmap = json.loads(stdin or "{}")
            return Result(0, "configmap/lab-schedule replaced\n")
        raise AssertionError(f"the runner ran kubectl {args}")

    def exec_py(self, code: str) -> dict[str, Any]:
        import lab

        st = self.st
        if code == st.CLOCK_PY:
            return {"t": time.time()}
        if code == st.RECORDS_PY:
            return {"jobs_root": True, "volume_proven": True, "records": [], "unreadable": []}
        if code == st.RECORD_PY:
            return {"found": 1, "digest": DIGEST}
        if code == st.HEALTH_PY:
            return {"status": 200, "body": {"ok": True, "lab_version": lab.__version__,
                                            "peak_rss_bytes": 64 << 20}}
        raise AssertionError(f"exec of an unknown snippet: {code[:60]!r}")

    def objects(self) -> list[dict[str, Any]]:
        kube = self.world.kube
        out: list[dict[str, Any]] = []
        with kube._lock:
            for name, job in kube.jobs.items():
                done = job.phase in ("succeeded", "failed")
                out.append({"kind": "Job", "metadata": {"name": name, "labels": job.labels},
                            "status": {"conditions": [{
                                "type": "Complete" if job.phase == "succeeded" else "Failed",
                                "status": "True"}] if done else []}})
                out += [{"kind": "Pod", "metadata": {"name": p.name, "labels": job.labels},
                         "spec": {"containers": []}, "status": {"phase": p.phase.capitalize()}}
                        for p in kube.pods.get(name, [])]
        return out

    def kill(self, w: str) -> Any:
        """``kubectl delete pod -l lab-job-id=W --force``: the worker's pod goes at once, or
        "No resources found" (exit 0) when it has none."""
        kube, Result = self.world.kube, self.st.Result
        names = [x.name for x in kube.live_workers() if x.job_id == w]
        if not names:
            return Result(0, "", "No resources found\n")
        kube.kill_worker(w)
        return Result(0, "".join(f"pod/{n}-x7k2p\n" for n in names),
                      "Warning: Immediate deletion does not wait for confirmation\n")


def _scratch_project(out: Path, mod: ModuleType) -> Path:
    """DIR/project as ensure_project leaves it (so nothing is built): a committed git project
    with the fixture, a uv.lock and the build's meta file."""
    from core_fixtures import git

    p = out / "project"
    (p / "experiments").mkdir(parents=True)
    (p / "experiments" / mod.FIXTURE.name).write_bytes(mod.FIXTURE.read_bytes())
    (p / "uv.lock").write_text("lock\n")
    (p / ".gitignore").write_text(f"runs/\n.venv/\n{mod.st.PROJECT_META}\n")
    git(p, "init", "-q")
    git(p, "config", "user.email", "t@t")
    git(p, "config", "user.name", "t")
    git(p, "add", "-A")
    git(p, "commit", "-qm", "scratch project")
    (p / mod.st.PROJECT_META).write_text(json.dumps({
        "wheel": "laboratory-0.0.0-py3-none-any.whl", "wheel_sha256": "0" * 64,
        "record_digest": DIGEST, "repo_head": HEAD, "repo_dirty": False, "torch": False}))
    return p


def _criteria(out: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    acc = json.loads((out / "acceptance.json").read_text())
    return acc, {c["id"]: c for c in acc["criteria"]}


def test_the_runner_end_to_end_on_a_world(tmp_path: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """M8: the whole live runner -- ``main`` at 200 groups with ``--manage-schedule`` --
    against the real controller and real worker processes (:class:`WorkloadWorld`), every
    ``lab workload`` call through the real CLI. Then ``--judge`` on the same workload twice:
    once resuming a download with files missing, once with every results page failing."""
    from fakes.workload_world import WorkloadWorld

    mod = _runner()
    monkeypatch.setattr(mod.st, "POD_EVERY_S", 0.5)  # more pod samples in a short run
    monkeypatch.setattr(mod, "HOLD_S", 60.0)  # a kill that missed fails within the budget
    out = tmp_path / "out"
    _scratch_project(out, mod)
    world = WorkloadWorld(tmp_path / "lab-data", lease_ttl_s=10.0, tick_s=0.5,
                          claim_wait_s=30.0, worker_env={"LAB_FIXTURE_ITEM_SLEEP_S": "0.002"})
    ops = WorldOps(mod, world, out / "project", monkeypatch)
    base = ["--context", CONTEXT, "--out", str(out)]

    def fast(s: float) -> None:
        time.sleep(min(s, 0.05))

    try:
        world.start()
        rc = mod.main([*base, "--groups", str(WORLD_GROUPS), "--max-workers", "2",
                       "--budget-min", "3", "--manage-schedule"], run=ops, sleep=fast)
        acc, crit = _criteria(out)
        failed = {k: c["measured"] for k, c in crit.items() if not c["pass"]}
        assert rc == 0 and not failed and not ops.errors, (rc, failed, ops.errors,
                                                            world.diagnose(ops.wid))
        wid = acc["workload_id"]
        n = len(mod.expected(WORLD_GROUPS, 1))
        for cid in ("appends_mid_run", "duplicate_append_replayed", "lost_ack_append",
                    "workers_killed", "client_restart", "receipts", "lease_losses_as_planned",
                    "kill_targets_recovered",
                    "die_after_commit_kept", "die_mid_recovered", "fence_challenged",
                    "requests_applied_once", "worker_pods_within_cap", "results_downloaded",
                    "every_item_succeeded", "missing", "unexpected", "wrong_values",
                    "duplicate_accepts", "limit_violations", "same_group_overlaps",
                    "schedule_restored"):  # M5: the restore's check is in the team's file
            assert cid in crit, cid
        # I1: the appends began while an item was running.
        assert crit["appends_mid_run"]["measured"]["running"] >= 1
        # I2: the pointer was moved aside, nothing after the restart went through it, and it
        # is back in place at the end.
        assert crit["client_restart"]["measured"]["pointer_moved_aside"] is True
        assert ops.via_pointer, "the pointer was never used: the test cannot tell"
        late = [a for a in ops.via_pointer if a[1] in ("wait", "seal", "manifest", "results")
                or any("final" in x for x in a)]
        assert not late, late
        assert mod.pointer_path(SimpleNamespace(project=out / "project"), wid).is_file()
        # I3: the kill was aimed at a kill target, counted from what was deleted, and cost
        # exactly that target's lease; the target was run again.
        (k,) = crit["workers_killed"]["measured"]
        assert k["key"] == mod.kill_targets(WORLD_GROUPS, 1)[0], k
        assert crit["lease_losses_as_planned"]["measured"]["kills_that_cost_no_lease"] == []
        assert crit["kill_targets_recovered"]["measured"][k["key"]]["lost_by"] == "lease_expired"
        # M3: the in-process definitions.
        assert set(acc["counts"]) == {"missing", "unexpected", "wrong_values",
                                      "duplicate_accepts", "limit_violations",
                                      "same_group_overlaps"}
        # C1: pages, each with its own timeout; the download measured on its own.
        dl = acc["download"]
        assert dl["results"] == n and dl["pages"] == -(-n // mod.RESULTS_PAGE)
        assert dl["files_downloaded"] == n and dl["error"] is None
        pages = [t for a, t in ops.lab_calls if a[:2] == ("workload", "results")]
        assert pages and set(pages) == {mod.page_timeout(mod.RESULTS_PAGE)}
        assert acc["items_per_s"] == round(n / acc["run_s"], 3)
        # M6: recovery from the kill.
        (rec,) = acc["recoveries"]
        assert rec["what"] == "worker pod force-deleted" and rec["recovered_after_s"] > 0
        assert rec["retried_after_s"] is not None and rec["retried_after_s"] > 0
        # M2: the sampled pods, M7: the build, M9: nothing was deployed.
        assert crit["worker_pods_within_cap"]["measured"]["samples"] > 0
        assert acc["lab"] == {"wheel": "laboratory-0.0.0-py3-none-any.whl", "repo_head": HEAD,
                              "repo_dirty": False, "project_reused": True}
        summary = json.loads((out / "workload-acceptance" / "summary.json").read_text())
        assert summary["notes"]["controller"]["deployed"] is False
        assert "Results download" in (out / "report.md").read_text()

        # --judge resumes the download: only the missing files are fetched.
        results = out / "workloads" / wid / "results"
        gone = sorted(results.glob("g00[0-4]*/p1/value.json"))
        for f in gone:
            f.unlink()
        calls = len(ops.lab_calls)
        assert mod.main([*base, "--judge", wid], run=ops, sleep=fast) == 0
        acc, crit = _criteria(out)
        assert acc["download"]["files_downloaded"] == len(gone) > 0
        assert acc["download"]["files_present"] == n - len(gone)
        assert crit["client_restart"]["pass"]  # the run's own checks, from run.json
        assert not [a for a, _ in ops.lab_calls[calls:] if a[1] == "cancel"]

        # A download that cannot finish is a failed check; every ledger verdict is still there.
        ops.results_fail = True
        shutil.rmtree(results)
        assert mod.main([*base, "--judge", wid], run=ops, sleep=fast) == 1
        acc, crit = _criteria(out)
        assert "aborted" not in acc
        assert not crit["results_downloaded"]["pass"]
        assert "the tunnel dropped" in crit["results_downloaded"]["measured"]["error"]
        for cid in ("same_group_overlaps", "duplicate_accepts", "limit_violations",
                    "fence_challenged", "lease_losses_as_planned", "die_after_commit_kept"):
            assert crit[cid]["pass"], (cid, crit[cid])
        assert acc["counts"]["wrong_values"] == n  # the values could not be read
        assert not [a for a, _ in ops.lab_calls[calls:] if a[1] == "cancel"]
    finally:
        world.stop()


def test_judge_refuses_an_unfinished_workload_and_writes_nothing(tmp_path: Path) -> None:
    """``--judge`` reads a finished workload only; refused, it leaves an earlier verdict in
    ``--out`` as it was."""
    cx = FakeCx(tmp_path, {("workload", "status"): (0, {"phase": "open"})}, judge=WID)
    mod = cx.mod
    _scratch_project(cx.out, mod)
    (cx.out / "acceptance.json").write_text("{}")
    cx.run = lambda cmd, **kw: mod.st.Result(0, HEAD + "\n" if "rev-parse" in cmd else "")  # type: ignore[attr-defined]
    with pytest.raises(mod.st.Refused, match="not finished"):
        mod.scenario(cx)
    assert (cx.out / "acceptance.json").read_text() == "{}"
