"""Live OpenShift test: drives the real CLI against `LAB_OCP_CONTEXT`'s namespace.

Skipped unless `LAB_TEST_LIVE=1` (and `LAB_OCP_CONTEXT` is set). Needs `lab openshift setup` to
have been run there. CPU-only by default; `LAB_TEST_OCP_ACCELERATORS=H100:1` runs the GPU variant.

It rewrites the namespace's `lab-schedule` ConfigMap and restores the previous content (or removes
it) afterwards; it cancels the jobs it submitted and scales the controller back. It never touches
a job, pod or object it did not create.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

pytestmark = [
    pytest.mark.live_cloud,
    pytest.mark.skipif(
        os.environ.get("LAB_TEST_LIVE") != "1" or not os.environ.get("LAB_OCP_CONTEXT"),
        reason="live OpenShift test: opt in with LAB_TEST_LIVE=1 and LAB_OCP_CONTEXT",
    ),
]

REPO = Path(__file__).resolve().parents[2]
GRACE = "60s"
SCHEDULE = "lab-schedule"
ACCEL = os.environ.get("LAB_TEST_OCP_ACCELERATORS") or None
MODEL = (ACCEL or "H100:1").split(":")[0]


def lab(*args: str, check: bool = True, timeout: int = 300) -> Any:
    proc = subprocess.run(["uv", "run", "lab", *args], cwd=REPO, capture_output=True, text=True,
                          timeout=timeout)
    if check and proc.returncode != 0:
        raise AssertionError(f"lab {' '.join(args)} -> {proc.returncode}\n{proc.stderr}")
    try:
        return json.loads(proc.stdout)
    except ValueError:
        return {"_raw": proc.stdout, "_rc": proc.returncode}


@pytest.fixture(scope="module")
def ns() -> str:
    from lab.openshift.client import ocp_context, ocp_namespace

    return ocp_namespace(ocp_context())


@pytest.fixture(scope="module")
def ops(ns: str) -> Any:
    from lab.openshift.client import ocp_context
    from lab.openshift.kube import admin_ops

    return admin_ops(ns, context=ocp_context())


@pytest.fixture(scope="module")
def apis() -> tuple[Any, Any]:
    from kubernetes import client as k

    from lab.openshift.client import ocp_context
    from lab.openshift.kube import api_client

    api = api_client(context=ocp_context())
    return k.CoreV1Api(api), k.AppsV1Api(api)


@pytest.fixture(scope="module", autouse=True)
def restore_schedule(ops: Any) -> Iterator[None]:
    before = ops.read_configmap(SCHEDULE)
    yield
    if before is not None:
        ops.apply_configmap(SCHEDULE, before)
    else:
        ops.delete_configmap(SCHEDULE)


def set_window(start: datetime, end: datetime | None) -> None:
    ranges = "00:00-24:00" if end is None else f"{start:%H:%M}-{end:%H:%M}"
    lab("openshift", "window", "set", ranges, "--tz", "UTC", "--gpus", f"{MODEL}=1",
        "--grace", GRACE)


def minute(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


def pods_of(core: Any, ns: str, job_id: str) -> list[str]:
    ps = core.list_namespaced_pod(ns, label_selector=f"lab-job-id={job_id}")
    return [p.metadata.name for p in ps.items]


def wait_for(pred: Any, what: str, timeout_s: float, every: float = 10.0) -> Any:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        got = pred()
        if got:
            return got
        time.sleep(every)
    raise AssertionError(f"timed out after {timeout_s:.0f}s waiting for {what}")


def submit(extra: str) -> str:
    args = ["submit", "--backend", "openshift", "--timeout", "1h", "--expires", "1d",
            "-c", f"uv run python experiments/example_checkpoint.py {extra}"]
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


def test_pause_at_close_resume_then_succeed(ns: str, apis: tuple[Any, Any],
                                            jobs: list[str]) -> None:
    core, _ = apis
    now = datetime.now(UTC)
    close = minute(now + timedelta(minutes=9))
    set_window(minute(now - timedelta(minutes=1)), close)
    job = submit("n=900 resume_extra=5")
    jobs.append(job)

    wait_for(lambda: state(job).get("state") == "running", "running", 600)
    paused = wait_for(lambda: state(job).get("state") == "paused" and state(job), "paused",
                      (close - datetime.now(UTC)).total_seconds() + 180)
    assert paused["openshift"]["paused_reason"] == "window_closed"
    assert datetime.now(UTC) < close + timedelta(minutes=2)
    assert pods_of(core, ns, job) == [], "a lab pod outlived the window close"

    set_window(minute(datetime.now(UTC)), None)  # reopen
    resumed = wait_for(lambda: state(job).get("state") == "running" and state(job),
                       "running again", 300)
    assert resumed["openshift"]["segments"] == 2
    done = wait_for(lambda: state(job).get("state") in ("succeeded", "failed", "timed_out")
                    and state(job), "a final state", 900)
    assert done["state"] == "succeeded", done.get("end_reason")
    assert done["openshift"]["segments"] == 2
    assert done["openshift"]["gpu_release_problems"] == []
    metrics = lab("metrics", job)
    assert "count" in json.dumps(metrics)


def test_pods_gone_by_close_with_the_controller_down(ns: str, apis: tuple[Any, Any],
                                                     jobs: list[str]) -> None:
    core, apps = apis
    dep = apps.read_namespaced_deployment("lab-controller", ns)
    replicas = dep.spec.replicas
    now = datetime.now(UTC)
    close = minute(now + timedelta(minutes=7))
    set_window(minute(now - timedelta(minutes=1)), close)
    job = submit("n=900")
    jobs.append(job)
    try:
        wait_for(lambda: pods_of(core, ns, job), "a segment pod", 600)
        apps.patch_namespaced_deployment_scale(
            "lab-controller", ns, {"spec": {"replicas": 0}})
        wait_for(lambda: close <= datetime.now(UTC), "the window close", 900, every=5)
        time.sleep(15)
        assert pods_of(core, ns, job) == [], "pods outlived the close with no controller"
    finally:
        apps.patch_namespaced_deployment_scale(
            "lab-controller", ns, {"spec": {"replicas": replicas or 1}})
