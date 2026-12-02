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

An orphan is provably ours, **terminal** locally, and still has a Job. A provably-ours Job whose
manifest is not terminal belongs to the controller and is left alone.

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
from lab.store import TERMINAL_STATES, JobStore

PASS = "openshift_orphans"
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
        "openshift_destroyed": [],
        "openshift_other_projects": [],
        "openshift_unattributed": [],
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
) -> dict[str, Any]:
    """Run the pass. ``kube=None`` -> skipped. ``approved`` filters what ``apply`` may destroy
    (the operator's confirmed set); ``None`` means everything found."""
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

    report = empty_report("")
    report["openshift_pass"] = "ran"
    orphans: list[dict[str, Any]] = report["openshift_orphans"]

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
        elif not _ours(job):
            report["openshift_unattributed"].append(job.name)  # label only: never proof
        else:
            try:
                status = store.read_manifest(job.job_id).status
            except Exception:  # noqa: BLE001 — cannot tell terminal from live: do not touch
                report["openshift_unattributed"].append(job.name)
                continue
            if status in _TERMINAL:
                orphans.append(
                    {"name": job.name, "job_id": job.job_id, "segment": job.segment,
                     "phase": job.phase}
                )

    if apply:
        for item in orphans:
            if approved is not None and not approved(item):
                continue
            res = release_detailed(kube, item["name"], wait_s=wait_s)
            if res.outcome == "confirmed":
                report["openshift_destroyed"].append(item["name"])
                continue
            report["destroy_outcomes"].append(
                {
                    "pass": PASS,
                    "resource": item["name"],
                    "outcome": res.outcome,
                    "detail": "the Job may still hold GPUs — verify with `oc get pods`",
                    "error": res.detail,
                }
            )
            print(f"[lab] reconcile {PASS} {item['name']}: {res.outcome} — {res.detail}",
                  file=sys.stderr)
    return report
