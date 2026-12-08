"""``lab reconcile``'s OpenShift pass: find segment Jobs that still hold GPUs they should not.

A leak here is not billed to us; it is **other people's GPU time**. The pass is built on the rule
the 2026-08-20 incident taught (CLAUDE.md, "Ownership is proved, never assumed"): the cluster is
shared and the job store is per-project, so "not running in *my* runs/" is no evidence of
anything. A segment Job is destroyable only when it is provably *this job store's*:

* its ``lab-runs-dir`` label is our :func:`runs_dir_hash`, **and**
* its job id is in this ``runs/``, or the user-global index names this runs_dir for it.

A label alone is not proof (a copied label can lie, and two clones share neither path nor hash),
so a label match without store proof is ``openshift_unattributed``. A different ``lab-runs-dir`` is
``openshift_other_projects``; missing labels are unattributed. Neither is ever touched.

A workload's **worker** Job (I7) has a controller-made job id that no store or index knows; what
proves it ours is its ``lab-workload`` label naming a workload *this* store owns -- the pointer
``lab workload create`` wrote (``<runs>/workloads/<id>.json``), or the user-global index entry
for the workload id naming this runs_dir -- on top of our ``lab-runs-dir``. It is listed under
``openshift_workload_workers`` and never destroyed: workers are the controller's to start and
stop (its record of them is the truth), and this pass cannot see whether their workload is still
open. A worker of a workload not provably ours stays unattributed (or another project's).

An orphan is provably ours, **terminal** locally, and still has a Job with a Pending or Running pod
(or pods that cannot be listed), or a Job that has not finished (it can still make a pod): it may
hold GPUs. A *finished* Job whose pods are all gone or finished (Succeeded/Failed) holds none -- a
Job awaiting its TTL -- and is a *leftover*
(``openshift_leftovers``): cleaned up on ``apply`` the same way, but no alarm (M11). A
provably-ours Job whose manifest is not terminal belongs to the controller and is left alone.

**A destroy tells the controller first** (live finding F3). The controller's record of an orphan's
job can still be live (the local verdict is this machine's, e.g. a cancel the cluster never saw):
deleting its Job alone left that record ``paused``, started again at the next window -- and found
again by the next reconcile, a loop that holds GPUs every window. So the job id goes into the
``lab-cancel`` ConfigMap (:meth:`~lab.openshift.kube.KubeOps.mark_cancelled`) before the Job is
deleted. If the mark fails the Job is still deleted -- the GPUs come first -- but the destroy is
reported ``unknown`` (``failed`` if the delete was refused too): the controller may restart it.

Listing errors RAISE (:class:`LabError`): a leak-detection pass that swallows an error claims
coverage it does not have. A 401/403 raises :class:`~lab.openshift.client.OcpAuthError`, whose
message names ``oc login``: that is how an expired login shows up. A *destroy* never raises; it reports ``confirmed|failed|unknown``
through :func:`lab.openshift.controller.release`'s semantics.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lab.attribution import attribute_jobs
from lab.core import LabError
from lab.openshift.controller import release_detailed
from lab.openshift.client import OcpAuthError
from lab.openshift.kube import KJob, KubeError, KubeOps
from lab.openshift.objects import runs_dir_hash
from lab.openshift.workload.model import check_workload_id
from lab.store import TERMINAL_STATES, JobStore

PASS = "openshift_orphans"
LEFTOVERS = "openshift_leftovers"
WORKERS = "openshift_workload_workers"
_TERMINAL = TERMINAL_STATES


def _resolved(path: Path) -> Path:
    try:
        return Path(path).expanduser().resolve()
    except (OSError, RuntimeError):
        return Path(path)


def empty_report(why: str) -> dict[str, Any]:
    return {
        "openshift_pass": f"skipped: {why}",
        "openshift_orphans": [],
        "openshift_leftovers": [],
        "openshift_destroyed": [],
        "openshift_other_projects": [],
        "openshift_unattributed": [],
        WORKERS: [],
        "destroy_outcomes": [],
    }


def openshift_pass(
    kube: KubeOps | None,
    store: JobStore,
    runs_dir: Path,
    *,
    apply: bool,
    approved: Callable[[dict[str, Any]], bool] | None = None,
    skip_reason: str = "no OpenShift cluster configured",
    wait_s: float = 60.0,
    approved_leftover: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """Run the pass. ``kube=None`` -> skipped. ``approved`` / ``approved_leftover`` filter which
    orphans / leftovers ``apply`` may destroy (the operator's confirmed set); ``None`` means
    everything found."""
    if kube is None:
        return empty_report(skip_reason)
    try:
        jobs = kube.list_lab_jobs()
    except KubeError as exc:
        # An expired `oc login` surfaces here, not when the client is built: the token is just a
        # string in the kubeconfig until the API server reads it. Say what fixes it.
        if exc.status == 401:
            raise OcpAuthError(f"could not list OpenShift segment Jobs: {exc} -- your login is "
                               "missing or has expired") from exc
        if exc.status == 403:
            raise OcpAuthError(f"could not list OpenShift segment Jobs: {exc} -- you need list "
                               "on jobs in this namespace") from exc
        raise LabError(f"could not list OpenShift segment Jobs: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 — any answer we cannot read is a blind pass
        raise LabError(f"could not list OpenShift segment Jobs: {exc}") from exc

    mine = runs_dir_hash(runs_dir)
    my_runs = _resolved(runs_dir)
    local_ids = set(store.list_job_ids())
    foreign = [j for j in jobs if j.labels.get("lab-runs-dir") == mine and j.job_id not in local_ids]
    attributions = attribute_jobs({j.job_id for j in foreign}) if foreign else {}
    workloads = {w for j in foreign if (w := _workload_of(j)) is not None}
    owned_workloads = _owned_workloads(workloads, runs_dir, my_runs)

    report = empty_report("")
    report["openshift_pass"] = "ran"
    orphans: list[dict[str, Any]] = report["openshift_orphans"]

    local_state: dict[str, str] = {}  # orphan name -> its job's local (terminal) state

    def _ours(job: KJob) -> bool:
        if job.job_id in local_ids:
            return True
        att = attributions.get(job.job_id)
        return bool(att and att.runs_dir is not None and _resolved(att.runs_dir) == my_runs)

    for job in sorted(jobs, key=lambda j: j.name):
        label = job.labels.get("lab-runs-dir")
        if not label:
            report["openshift_unattributed"].append(job.name)
        elif label != mine:
            report["openshift_other_projects"].append(
                {
                    "pass": PASS,
                    "resource": job.name,
                    "project": job.labels.get("lab-project") or "unknown",
                    "runs_dir_hash": label,
                }
            )
        elif job.job_id not in local_ids and _workload_of(job) in owned_workloads:
            # I7: our workload's worker -- the controller's to stop, never ours to destroy
            report[WORKERS].append({"name": job.name, "job_id": job.job_id,
                                    "workload_id": _workload_of(job)})
        elif not _ours(job):
            report["openshift_unattributed"].append(job.name)  # label only: never proof
        else:
            try:
                status = store.read_manifest(job.job_id).status
            except Exception:  # noqa: BLE001 — cannot tell terminal from live: do not touch
                report["openshift_unattributed"].append(job.name)
                continue
            if status in _TERMINAL:
                local_state[job.name] = status.value
                item: dict[str, Any] = {"name": job.name, "job_id": job.job_id,
                                        "segment": job.segment, "phase": job.phase}
                (orphans if _may_hold_gpus(kube, job) else report[LEFTOVERS]).append(item)

    if apply:
        doomed = [(PASS, o, approved) for o in orphans]
        doomed += [(LEFTOVERS, o, approved_leftover) for o in report[LEFTOVERS]]
        for field, item, ok in doomed:
            if ok is not None and not ok(item):
                continue
            name = item["name"]
            untold = _mark_cancelled(kube, item["job_id"],
                                     f"reconcile: local manifest is {local_state[name]}")
            res = release_detailed(kube, name, wait_s=wait_s)
            if res.outcome == "confirmed" and untold is None:
                report["openshift_destroyed"].append(name)
                continue
            details, errors = [], [res.detail]
            if untold is not None:
                details.append(UNTOLD)
                errors.insert(0, f"cancel mark: {untold}")
            if res.outcome != "confirmed":
                details.append("the Job may still hold GPUs — verify with `oc get pods`")
            outcome = "failed" if res.outcome == "failed" else "unknown"
            report["destroy_outcomes"].append(
                {
                    "pass": field,
                    "resource": name,
                    "outcome": outcome,
                    "detail": "; ".join(details),
                    "error": "; ".join(errors),
                }
            )
            print(f"[lab] reconcile {field} {name}: {outcome} — {'; '.join([*details, *errors])}",
                  file=sys.stderr)
    return report


def _workload_of(job: KJob) -> str | None:
    """The workload a worker Job's ``lab-workload`` label names; ``None`` when it has none or
    it is not a workload id (a label is data: it never becomes a path unchecked)."""
    wid = job.labels.get("lab-workload")
    if not wid:
        return None
    try:
        return check_workload_id(wid)
    except ValueError:
        return None


def _owned_workloads(wids: set[str], runs_dir: Path, my_runs: Path) -> set[str]:
    """The workloads in ``wids`` this store proves it owns: the pointer ``lab workload create``
    wrote here, or the user-global index naming this runs_dir for the workload id."""
    owned = {w for w in wids if (Path(runs_dir) / "workloads" / f"{w}.json").is_file()}
    rest = wids - owned
    for wid, att in (attribute_jobs(rest) if rest else {}).items():
        if att.runs_dir is not None and _resolved(att.runs_dir) == my_runs:
            owned.add(wid)
    return owned


#: A segment Job in these phases has ended: it makes no new pod.
_FINISHED_JOB: frozenset[str] = frozenset({"succeeded", "failed", "deadline_exceeded"})


def _may_hold_gpus(kube: KubeOps, job: KJob) -> bool:
    """Whether a segment Job may hold GPUs, now or before its deadline: a Pending or Running pod
    (a pod in an unknown phase reads as running), pods that cannot be listed, or a Job that has
    not finished -- one still active with no pod yet (its pod create refused and retried) can
    still make one. Only a finished Job whose pods are gone or finished is a leftover."""
    if job.phase not in _FINISHED_JOB:
        return True
    try:
        pods = kube.pods_for(job.name)
    except Exception:  # noqa: BLE001 — cannot tell: treat it as holding them
        return True
    return any(p.phase in ("pending", "running") for p in pods)


#: A destroy whose job could not be marked cancelled: its Job is gone, but not for good.
UNTOLD = "controller not told; it may restart the job"


def _mark_cancelled(kube: KubeOps, job_id: str, reason: str) -> str | None:
    """Put ``job_id`` on the controller's cancel list; ``None`` when done, else why not. Never
    raises: a failed mark must not stop the delete that frees the GPUs."""
    try:
        kube.mark_cancelled(job_id, reason)
    except Exception as exc:  # noqa: BLE001 — reported as the destroy's outcome
        return str(exc) if isinstance(exc, KubeError) else f"{type(exc).__name__}: {exc}"
    return None
