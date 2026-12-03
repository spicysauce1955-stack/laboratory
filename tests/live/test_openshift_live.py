"""Live OpenShift test: drives the real CLI against `LAB_OCP_CONTEXT`'s namespace.

Skipped unless `LAB_TEST_LIVE=1` and `LAB_OCP_CONTEXT` is set **in the environment** (`.env` is
not read; `LAB_OCP_NAMESPACE` and `KUBECONFIG` are taken from there too). The test session scrubs
those settings before any test module is imported; `tests/live_settings.py` keeps them for
`live_cloud` tests only, so the skip reads them from there. Needs `lab openshift setup` to have
been run there. CPU-only by default; `LAB_TEST_OCP_ACCELERATORS=H100:1` runs the GPU variant.

**It submits from a throwaway project, never from this checkout** (whose untracked files would
ride in the bundle): a fresh git repo in a temp directory that depends on `laboratory` through a
wheel built from this checkout, with `experiments/example_checkpoint.py` copied in. Every `lab`
command still runs this checkout's `lab` (`uv run --project <checkout> lab ...`), with that
project as its working directory, so `runs/` is the project's.

**It takes over the namespace's schedule.** It rewrites the namespace-wide `lab-schedule`
ConfigMap to a short window with a cap of 1 for one GPU model (every other model gets cap 0), which
closes the window for any other job in the namespace. So it REFUSES TO START (fails before touching
anything) when the controller lists any non-terminal job it did not create, or any lab segment Job
or lab pod exists. The schedule is restored exactly afterwards (the ConfigMap is replaced whole, or
deleted if it did not exist) in a `finally`; the jobs it submitted are cancelled and the
controller's replicas restored. It touches no job, pod or object it did not create.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import live_settings
import pytest

from lab._util import parse_duration
from lab.openshift.schedule import Schedule
from lab.store import TERMINAL_STATES

pytestmark = [
    pytest.mark.live_cloud,
    pytest.mark.skipif(
        not live_settings.live_requested() or not live_settings.saved("LAB_OCP_CONTEXT"),
        reason="live OpenShift test: opt in with LAB_TEST_LIVE=1 and LAB_OCP_CONTEXT",
    ),
]

REPO = Path(__file__).resolve().parents[2]
EXPERIMENT = "experiments/example_checkpoint.py"
GRACE = "60s"
#: The shortest slice of a window the controller starts a segment in (grace + 10 min): a window
#: that closes sooner than this after the submit never starts anything (F8a: both tests waited
#: 600 s for a pod in 9- and 7-minute windows with a 60 s grace, i.e. an 11-minute minimum).
MIN_SLICE = timedelta(seconds=Schedule(
    tz="UTC", ranges=[], gpu_caps={}, grace_s=int(parse_duration(GRACE) or 0)).min_slice_s)
#: Each test's window from now: the minimum slice plus room for the submit (bundle, upload) and a
#: controller tick -- test 1 also runs long enough to be seen running before the close.
WINDOW_1 = MIN_SLICE + timedelta(minutes=3)  # >= 14 min with the 60 s grace
WINDOW_2 = MIN_SLICE + timedelta(minutes=1)  # >= 12 min
SCHEDULE = "lab-schedule"
ACCEL = os.environ.get("LAB_TEST_OCP_ACCELERATORS") or None
MODEL = (ACCEL or "H100:1").split(":")[0]
#: The throwaway project every `lab` command runs in (set by the `project` fixture).
_project: list[Path] = []
#: Every job this module submitted, for the project fixture's cleanup (F9).
_submitted: list[str] = []


def run(cmd: list[str], cwd: Path, timeout: int = 600) -> None:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise AssertionError(f"{' '.join(cmd)} -> {proc.returncode}\n{proc.stderr[-2000:]}")


def lab(*args: str, check: bool = True, timeout: int = 300) -> Any:
    """This checkout's `lab`, run in the throwaway project."""
    assert _project, "the `project` fixture has not built the throwaway project"
    env = {k: v for k, v in os.environ.items() if k != "LAB_REPO_DIR"}  # the cwd decides
    proc = subprocess.run(["uv", "run", "--project", str(REPO), "lab", *args], cwd=_project[0],
                          env=env, capture_output=True, text=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise AssertionError(f"lab {' '.join(args)} -> {proc.returncode}\n{proc.stderr}")
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return {"_raw": proc.stdout, "_rc": proc.returncode}


@pytest.fixture(scope="module")
def ns(live_module: None) -> str:
    from lab.openshift.client import ocp_context, ocp_namespace

    return ocp_namespace(ocp_context())


@pytest.fixture(scope="module")
def ops(ns: str, live_module: None) -> Any:
    from lab.openshift.client import ocp_context
    from lab.openshift.kube import admin_ops

    return admin_ops(ns, context=ocp_context())


@pytest.fixture(scope="module")
def apis(live_module: None) -> tuple[Any, Any]:
    from kubernetes import client as k

    from lab.openshift.client import ocp_context
    from lab.openshift.kube import api_client

    api = api_client(context=ocp_context())
    return k.CoreV1Api(api), k.AppsV1Api(api)


# The job store's own terminal set (it includes `preempted`): one definition, never a copy.
TERMINAL = frozenset(s.value for s in TERMINAL_STATES)


@pytest.fixture(scope="module", autouse=True)
def own_the_namespace(ns: str, ops: Any, apis: tuple[Any, Any],
                      live_module: None) -> Iterator[None]:
    """Refuse to start in a busy namespace; restore the schedule exactly on the way out."""
    from lab.openshift.client import ocp_context, controller_client
    from lab.openshift.kube import api_client, real_kube_ops_from

    core, _ = apis
    api = api_client(context=ocp_context())
    client = controller_client(api, ns)
    # The plain listing (no sizes): sizing walks every job directory on the volume (F6).
    busy = [j["job_id"] for j in client.list_jobs(sizes=False)
            if j.get("state") not in TERMINAL]
    # Any lab segment Job, finished or not: one whose pod is gone still belongs to someone's job.
    seg_jobs = [k.name for k in real_kube_ops_from(api, ns).list_lab_jobs()]
    pods = lab_pods(core, ns)
    if busy or seg_jobs or pods:
        pytest.fail(f"refusing to run: namespace {ns} has live lab work (jobs {busy}, segment "
                    f"Jobs {seg_jobs}, pods {pods}); this test takes over lab-schedule and would "
                    "pause it")
    before = ops.read_configmap(SCHEDULE)
    try:
        yield
    finally:
        if before is None:
            ops.delete_configmap(SCHEDULE)
        else:
            ops.replace({"apiVersion": "v1", "kind": "ConfigMap",
                         "metadata": {"name": SCHEDULE}, "data": before})


@pytest.fixture(scope="module", autouse=True)
def project(own_the_namespace: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A fresh git project (after the namespace check: nothing is built for a busy namespace)
    that depends on `laboratory` through a wheel built from this checkout -- the code a submit
    bundles is exactly what is committed here, never this checkout's untracked files."""
    root = tmp_path_factory.mktemp("ocp-live-project")
    wheels = root / "wheels"
    run(["uv", "build", "--wheel", "--out-dir", str(wheels), str(REPO)], cwd=REPO)
    [wheel] = sorted(wheels.glob("laboratory-*.whl"))
    # uv writes `wheels/.gitignore` containing `*`: left in place, `git add -A` never commits the
    # wheel and the submit bundle (committed files only) ships without it (live run 4).
    (wheels / ".gitignore").unlink(missing_ok=True)
    (root / "pyproject.toml").write_text(
        "[project]\n"
        'name = "ocp-live-probe"\n'
        'version = "0.0.0"\n'
        'requires-python = ">=3.12"\n'
        'dependencies = ["laboratory"]\n'
        "\n"
        "[tool.uv.sources]\n"
        f'laboratory = {{ path = "wheels/{wheel.name}" }}\n'
    )
    (root / ".python-version").write_text("3.12\n")
    (root / ".gitignore").write_text("runs/\n.venv/\n")
    (root / EXPERIMENT).parent.mkdir(parents=True)
    shutil.copy2(REPO / EXPERIMENT, root / EXPERIMENT)
    run(["uv", "lock"], cwd=root)
    run(["git", "init", "-q"], cwd=root)
    run(["git", "add", "-A"], cwd=root)
    run(["git", "-c", "user.email=lab-live@example.invalid", "-c", "user.name=lab live test",
         "commit", "-qm", "throwaway project for the live OpenShift test"], cwd=root)
    tracked = subprocess.run(["git", "ls-files", "wheels/"], cwd=root, capture_output=True,
                             text=True, check=True).stdout.split()
    assert f"wheels/{wheel.name}" in tracked, f"the wheel is not committed: {tracked}"
    _project[:] = [root]
    try:
        yield root
    finally:
        # F9: gc deletes only jobs provably this project's (runs-dir hash) whose outputs were
        # fetched, and this project's runs dir is a pytest tmp dir -- once it is gone no project
        # can ever clean these jobs off the shared volume. So fetch them and gc from here --
        # once the controller reads them terminal (F20: a job cancelled a moment ago is still
        # `running` there while its pod is in its grace, and gc then skips it as not finished).
        try:
            states = wait_terminal(_submitted, CLEANUP_WAIT_S)
            for j in _submitted:
                lab("fetch", j, check=False, timeout=600)
            out = lab("openshift", "gc", "--yes", check=False, timeout=900)
            problems = cleanup_problems(out, _submitted, states)
            if problems:
                print(f"[live] cleanup did not remove this run's jobs: {problems}")
        finally:
            _submitted.clear()
            _project.clear()


#: How long cleanup waits, for all of this run's jobs together, for the controller to read them
#: terminal before it fetches and gcs (F20).
CLEANUP_WAIT_S = 120.0


def wait_terminal(job_ids: list[str], within_s: float, *, read: Any = None,
                  clock: Any = time.monotonic, sleep: Any = time.sleep,
                  every: float = 5.0) -> dict[str, Any]:
    """Each job's state once the controller reads it terminal, or the last one read when
    ``within_s`` (one bound for all of them) runs out first."""
    read = read or (lambda j: state(j).get("state"))
    end = clock() + within_s
    out: dict[str, Any] = {}
    for j in job_ids:
        while True:
            out[j] = read(j)
            if out[j] in TERMINAL or clock() >= end:
                break
            sleep(every)
    return out


def cleanup_problems(out: Any, job_ids: list[str], states: dict[str, Any]) -> dict[str, Any]:
    """What gc left of *this run's* jobs, by gc's own key -- never another project's (a shared
    namespace's other jobs are not this test's to report). A job of ours gc neither deleted nor
    listed (not terminal on the controller yet) is ``not_deleted``, with its last state."""
    if not isinstance(out, dict) or "deleted" not in out:
        return {"gc": out}
    mine = set(job_ids)
    problems: dict[str, Any] = {}
    named: set[str] = set(out.get("deleted") or [])
    for key in ("unfetched", "failed", "other_projects", "unattributed"):
        rows = [r for r in out.get(key) or [] if isinstance(r, dict) and r.get("job_id") in mine]
        named |= {str(r["job_id"]) for r in rows}
        if rows:
            problems[key] = rows
    left = [{"job_id": j, "state": states.get(j)} for j in job_ids if j not in named]
    if left:
        problems["not_deleted"] = left
    return problems


def set_window(start: datetime, end: datetime | None) -> None:
    ranges = "00:00-24:00" if end is None else f"{start:%H:%M}-{end:%H:%M}"
    lab("openshift", "window", "set", ranges, "--tz", "UTC", "--gpus", f"{MODEL}=1",
        "--grace", GRACE)


def minute(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


def pods_of(core: Any, ns: str, job_id: str) -> list[str]:
    ps = core.list_namespaced_pod(ns, label_selector=f"lab-job-id={job_id}")
    return [p.metadata.name for p in ps.items]


def lab_pods(core: Any, ns: str) -> list[str]:
    """Every lab segment pod in the namespace (the controller's own pod excluded)."""
    ps = core.list_namespaced_pod(ns, label_selector="app.kubernetes.io/managed-by=laboratory")
    return [p.metadata.name for p in ps.items
            if (p.metadata.labels or {}).get("app") != "lab-controller"]


def wait_for(pred: Any, what: str, timeout_s: float, every: float = 10.0) -> Any:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        got = pred()
        if got:
            return got
        time.sleep(every)
    raise AssertionError(f"timed out after {timeout_s:.0f}s waiting for {what}")


def wait_state(job_id: str, wanted: frozenset[str], what: str, timeout_s: float,
               every: float = 10.0) -> dict[str, Any]:
    """Wait for the job to read one of `wanted`; fail at once, with the reason and the log tail,
    when it reaches a terminal state that is not wanted (instead of waiting out the timeout)."""
    seen: dict[str, Any] = {}

    def reached() -> Any:
        seen.clear()
        seen.update(state(job_id))
        st = seen.get("state")
        if st in wanted:
            return seen
        if st in TERMINAL:
            logs = lab("logs", job_id, check=False)
            raw = logs.get("_raw") if "_raw" in logs else json.dumps(logs, indent=1)
            tail = "\n".join(str(raw).splitlines()[-30:])
            raise AssertionError(
                f"job {job_id} reached {st!r} while waiting for {what}: "
                f"end_reason={seen.get('end_reason')!r} "
                f"last_log_line={seen.get('last_log_line')!r}\n--- lab logs (tail) ---\n{tail}")
        return None

    return dict(wait_for(reached, what, timeout_s))


def submit(extra: str) -> str:
    args = ["submit", "--backend", "openshift", "--timeout", "1h", "--expires", "1d",
            "-c", f"uv run python {EXPERIMENT} {extra}"]
    if ACCEL:
        args += ["--accelerators", ACCEL]
    return str(lab(*args)["job_id"])


def state(job_id: str) -> dict[str, Any]:
    return lab("status", job_id, check=False)


@pytest.fixture
def jobs() -> Iterator[list[str]]:
    made: list[str] = []
    yield made
    for j in made:
        lab("cancel", j, check=False)
    _submitted.extend(made)


def test_pause_at_close_resume_then_succeed(ns: str, apis: tuple[Any, Any], project: Path,
                                            jobs: list[str]) -> None:
    core, _ = apis
    now = datetime.now(UTC)
    close = minute(now + WINDOW_1 + timedelta(minutes=1))  # rounding down keeps >= WINDOW_1
    set_window(minute(now - timedelta(minutes=1)), close)
    job = submit("n=1800 resume_extra=5")
    jobs.append(job)

    wait_state(job, frozenset({"running"}), "running", 600)
    paused = wait_state(job, frozenset({"paused"}), "paused",
                        (close - datetime.now(UTC)).total_seconds() + 180)
    assert paused["openshift"]["paused_reason"] == "window_closed"
    assert datetime.now(UTC) < close + timedelta(minutes=2)
    assert lab_pods(core, ns) == [], "a lab pod outlived the window close"

    set_window(minute(datetime.now(UTC)), None)  # reopen
    def second_segment() -> Any:
        st = state(job)
        seg = (st.get("openshift") or {}).get("segments")
        if st.get("state") in TERMINAL and st.get("state") != "succeeded":
            wait_state(job, frozenset({"succeeded"}), "segment 2", 1)  # raises with the detail
        return st if (st.get("state") == "running" or st.get("state") in TERMINAL) and seg == 2 \
            else None

    assert second_segment() or wait_for(second_segment, "segment 2", 300)
    done = wait_state(job, frozenset({"succeeded"}), "a final state", 900)
    assert done["state"] == "succeeded", done.get("end_reason")
    assert done["openshift"]["segments"] == 2
    assert done["openshift"]["gpu_release_problems"] == []
    assert "count" in json.dumps(lab("metrics", job))
    # Step 3: segment 2 resumed from the saved value, not from zero.
    lab("fetch", job)
    row = (project / "runs" / job / "output" / "results.csv").read_text().splitlines()[1]
    assert int(row.split(",")[2]) > 0, f"segment 2 started from 0: {row}"


def test_pods_gone_by_close_with_the_controller_down(ns: str, apis: tuple[Any, Any],
                                                     jobs: list[str]) -> None:
    core, apps = apis
    dep = apps.read_namespaced_deployment("lab-controller", ns)
    replicas = dep.spec.replicas  # restored exactly, whatever it was (including 0)
    now = datetime.now(UTC)
    close = minute(now + WINDOW_2 + timedelta(minutes=1))  # rounding down keeps >= WINDOW_2
    set_window(minute(now - timedelta(minutes=1)), close)
    job = submit("n=1800")
    jobs.append(job)
    try:
        wait_state(job, frozenset({"running"}), "running", 600)
        # Running is not started: the entrypoint must have logged a step, or closing the window
        # with the controller down proves nothing about a segment that never began.
        wait_for(lambda: "count" in json.dumps(lab("metrics", job, check=False)),
                 "the entrypoint's first step", 300)
        assert pods_of(core, ns, job), "running job has no segment pod"
        apps.patch_namespaced_deployment_scale(
            "lab-controller", ns, {"spec": {"replicas": 0}})
        wait_for(lambda: close <= datetime.now(UTC), "the window close", 900, every=5)
        time.sleep(15)
        assert lab_pods(core, ns) == [], "pods outlived the close with no controller"
    finally:
        apps.patch_namespaced_deployment_scale(
            "lab-controller", ns, {"spec": {"replicas": replicas}})
    # The wrapper saved at the close with no controller running: the job reads paused, not failed.
    paused = wait_state(job, frozenset({"paused"}), "paused after the close", 300)
    assert paused["state"] != "failed"
