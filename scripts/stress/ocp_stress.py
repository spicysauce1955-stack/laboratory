#!/usr/bin/env python3
"""Live stress runner for the OpenShift GPU-window backend: Tier 2 (the sandbox) and Tier 3 (the
H100 drill) of docs/superpowers/plans/2026-12-03-openshift-stress-testing.md.

    uv run python scripts/stress/ocp_stress.py --context CTX --out DIR [--manage-schedule] SCENARIO

``preflight``; the sandbox's ``s1-queue-scale``, ``s2-open-storm``, ``s3-chaos-soak`` and
``s4-laptop-concurrency`` (each needs ``--manage-schedule``); the drill's ``h1-ckpt``,
``h2-cold-start``, ``h3-close-drill``, ``h4-ddp`` and ``h5-uncooperative`` (never
``--manage-schedule``: the researcher's windows are the schedule); and ``report``. Each scenario
writes ``DIR/<scenario>/samples.jsonl`` and ``DIR/<scenario>/summary.json`` (``{"criteria":
[{"id", "pass", "measured", "threshold"}], ...}``); ``report`` renders every summary into
``DIR/report.md`` (and stdout). Exit codes:

* 0 every criterion passed; 1 one did not (or the cluster failed us); 2 usage;
* 3 refused: a precondition did not hold -- checked before the scenario submits or changes
  anything, except a schedule found empty mid-drill. A refusal once a scenario has passed its busy
  check still writes its summary, failing, with the reason; one before that writes nothing;
* 4 something we changed on the cluster was not confirmed put back -- the schedule, or the
  controller's replicas (H5) -- which outranks every other code;
* 130 interrupted (Ctrl-C, SIGTERM, SIGHUP), after the cleanup and the restores.

Safety, in the order it applies:

* **The target is pinned.** ``--context`` is required; every kubectl call passes it and the
  context's own namespace, every lab call gets ``LAB_OCP_CONTEXT``/``LAB_OCP_NAMESPACE``. The
  kubeconfig's current-context is never read. Context, API host and namespace are printed first
  (stderr) and never written to a file: samples, summaries and the report are scrubbed of them,
  of the kubeconfig user, and of anything shaped like a URL, an IP or a host name.
* **A busy namespace is refused.** A non-terminal job record on the volume, a lab segment Job or
  a lab pod that is not this runner's -- or one of this runner's still live -- stops a scenario
  before it touches anything. A namespace that cannot be read counts as busy.
* **The schedule is touched only with --manage-schedule**: backed up first, restored exactly
  (``kubectl replace`` of the saved object, or a delete if there was none) on every exit, Ctrl-C
  included, after this run's jobs are cancelled -- never before, or the restored windows could
  start them. A restore (of the schedule, or of H5's controller replicas) is never cut short: a
  Ctrl-C, SIGTERM or SIGHUP meanwhile is held, its outcome is recorded, and then the run ends on
  it. kubectl runs in its own session, out of reach of the terminal's signals, with short
  timeouts while a restore holds them (a few minutes at worst). Until a restore is confirmed a
  marker stays under DIR (``<scenario>/schedule-restore.pending``,
  ``controller-scaled-down.pending``), and later runs refuse while one exists.
* **Samples are stamped on the cluster's clock**: each scenario first measures this machine's
  clock against the cluster's, from the controller's pod (preflight reports it too), records the
  skew and applies it -- a laptop off by more than P1's 10 s at-close window cannot fail P1. A
  skew it cannot measure to within that window is a refusal. Actions (waiting for a window's open
  or close, a drill's target, the chaos plan) are timed on the cluster's clock too, and a skew
  over ``MAX_SKEW_S`` is a refusal: fix the clock (NTP), the runner does not work around it.
* **No Secret or token is read, printed or written.** The controller is asked only for
  ``/healthz`` (no token) and for its volume's job records, both from inside its pod
  (``kubectl exec``); ``lab`` reads its own token as it always does.
* **The jobs run HEAD.** Lab runs from a scratch project, ``DIR/project`` (``lab init``-ed),
  locked to a wheel built from this checkout; ``preflight`` checks the controller runs the same.

Stdlib only. torch appears only in ``fixtures/gpu_train.py``, inside the scratch project's jobs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import re
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
import traceback
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, TypeVar
from urllib.parse import urlsplit

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SANDBOX = ("s1-queue-scale", "s2-open-storm", "s3-chaos-soak", "s4-laptop-concurrency")
DRILLS = ("h1-ckpt", "h2-cold-start", "h3-close-drill", "h4-ddp", "h5-uncooperative")
SCENARIOS = ("preflight", *SANDBOX, *DRILLS, "report")
OK, FAILED, USAGE, REFUSED, NOT_RESTORED, INTERRUPTED = 0, 1, 2, 3, 4, 130

SELECTOR = "app.kubernetes.io/managed-by=laboratory"
CONTROLLER = "deploy/lab-controller"
SCHEDULE_CM = "lab-schedule"
GPU = "nvidia.com/gpu"
TERMINAL = frozenset({"succeeded", "failed", "cancelled", "timed_out", "preempted"})
RECORDS_SETTLE_S = 90.0  # three controller ticks: `lab cancel` reaches the records on the next tick.
RECORDS_SETTLE_POLL_S = 5.0
JOB_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}")
HEALTH_FIELDS = ("last_tick_duration_s", "max_tick_duration_s", "peak_rss_bytes")
# S-5: additive; an older controller lacks them, so they are sampled but never required.
BUDGET_FIELDS = ("last_tick_workspace_s", "last_tick_release_wait_s")
NET_MAX_FIELD = "max_tick_net_s"
SANDBOX_CAPS = "H100=1"  # `window set` needs a cap; the sandbox's CPU jobs are uncapped
PROJECT_META = ".stress-project.json"

#: Sampling (the plan's cadences): pods/Jobs every 10 s, every 2 s from close - grace - 60 s to
#: close + 60 s; /healthz every 30 s. "At the close" is the first sample starting within 10 s of it
#: -- on the cluster's clock, which every sample is stamped with (:func:`apply_skew`).
POD_EVERY_S, DENSE_EVERY_S, HEALTH_EVERY_S = 10.0, 2.0, 30.0
DENSE_BEFORE_S, DENSE_AFTER_S, AT_CLOSE_WITHIN_S = 60.0, 60.0, 10.0
#: Pass thresholds (plan, "What it must prove"). P5/P6 are planning calls: a miss is a finding.
P1_LATENESS_S = 30.0 + 20.0  # a tick, plus a tick's shared release waits
P5_P95_S, P5_MAX_S, P5_RSS_BYTES = 10.0, 30.0, 256 << 20
P6_STATUS_S, P6_LIST_S, P6_WAIT_S = 5.0, 5.0, 60.0
#: Task 4's planning latencies (tests/fakes/ocp_sim.py), which S1 calibrates.
PLANNING_FILE_OP_S, PLANNING_API_CALL_S = 0.003, 0.03
SUBMIT_TIMEOUT_S, CLEANUP_WAIT_S = 900.0, 900.0
#: How long a deleted controller pod is taken to be down (its replacement installs the lab first).
CONTROLLER_RESTART_ALLOWANCE = timedelta(minutes=5)

# Run inside the controller's pod (stdlib python, its own volume and port): no token involved.
HEALTH_PY = """import json, urllib.error, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    r = opener.open("http://127.0.0.1:8080/healthz", timeout=20)
    status, raw = r.status, r.read()
except urllib.error.HTTPError as e:
    status, raw = e.code, e.read()
try:
    body = json.loads(raw)
except ValueError:
    body = None
print(json.dumps({"status": status, "body": body}))
"""
#: The controller's job records, read off its volume. Fail-closed for the busy check: a missing
#: ``jobs/`` is "empty" only on a volume proven mounted (a mount point holding the controller's
#: ``tools/``), and a job directory that cannot be read -- or has ``spec.json`` without
#: ``state.json`` (a submit in flight) -- is listed under ``unreadable``. A directory holding only a
#: code bundle is not a job yet (the controller's own rule) and is skipped.
RECORDS_PY = """import json, os, re
root, jobs = "/lab-data", "/lab-data/jobs"
out = {"jobs_root": os.path.isdir(jobs),
       "volume_proven": os.path.ismount(root) and os.path.isdir(os.path.join(root, "tools")),
       "records": [], "unreadable": []}
for name in sorted(os.listdir(jobs)) if out["jobs_root"] else []:
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", name):
        continue
    d = os.path.join(jobs, name)
    try:
        here = set(os.listdir(d))
        if "state.json" not in here:
            if "spec.json" in here:
                out["unreadable"].append({"job_id": name, "why": "spec.json without state.json"})
            continue
        with open(os.path.join(d, "state.json")) as f:
            r = json.load(f)
        out["records"].append({
            "job_id": r.get("job_id") or name, "state": r.get("state"),
            "segments": r.get("segments") or 0, "end_reason": r.get("end_reason"),
            "gpu_release": [{"segment": g.get("segment"), "outcome": g.get("outcome")}
                            for g in r.get("gpu_release") or []]})
    except (OSError, ValueError, AttributeError, TypeError) as e:
        out["unreadable"].append({"job_id": name, "why": type(e).__name__})
print(json.dumps(out))
"""
#: The cluster's clock, read in the controller's pod (stdlib; no token involved).
CLOCK_PY = 'import json, time\nprint(json.dumps({"t": time.time()}))\n'
#: Reads of the cluster's clock per measurement; the one with the shortest round trip is kept.
SKEW_TRIES = 3
#: The installed lab's file hashes, digested exactly as :func:`record_digest` digests the wheel's.
RECORD_PY = """import glob, hashlib, json
paths = sorted(glob.glob("/lab-data/tools/envs/*/lib/python*/site-packages/laboratory-*.dist-info/RECORD"))
out = {"found": len(paths)}
if len(paths) == 1:
    lines = open(paths[0]).read().splitlines()
    keep = sorted(",".join(x.split(",")[:2]) for x in lines
                  if x.startswith("lab/") and "__pycache__" not in x)
    out["digest"] = hashlib.sha256("\\n".join(keep).encode()).hexdigest()
print(json.dumps(out))
"""
PYPROJECT = """[project]
name = "ocp-stress"
version = "0.0.0"
requires-python = ">=3.12"
dependencies = ["laboratory"]

[dependency-groups]
# The laptop's lab CLI needs the openshift extra; job pods sync with --no-default-groups.
dev = ["laboratory[openshift]"]

[tool.uv.sources]
laboratory = {{ path = "wheels/{wheel}" }}
"""

# ---------------------------------------------------------------- process seam


@dataclass(frozen=True)
class Result:
    rc: int
    out: str = ""
    err: str = ""


class Run(Protocol):
    def __call__(self, cmd: list[str], *, env: dict[str, str] | None = None,
                 cwd: Path | None = None, stdin: str | None = None,
                 timeout: float | None = None) -> Result: ...


def real_run(cmd: list[str], *, env: dict[str, str] | None = None, cwd: Path | None = None,
             stdin: str | None = None, timeout: float | None = None) -> Result:
    """``lab``, ``uv`` and ``git`` run in our process group: a terminal's Ctrl-C ends them too
    (an in-flight submit dies with the run). kubectl runs in its own session: the terminal's
    Ctrl-C or hang-up must not cut a restore's replace or scale short -- the runner's own
    handler decides when to stop, and every kubectl call has a timeout."""
    try:
        p = subprocess.run(cmd, env=env, cwd=cwd, input=stdin if stdin is not None else "",
                           capture_output=True, text=True, timeout=timeout, check=False,
                           start_new_session=cmd[:1] == ["kubectl"])
    except subprocess.TimeoutExpired:
        return Result(124, "", f"{cmd[0]} timed out after {timeout or 0:.0f}s")
    except OSError as e:
        return Result(127, "", f"{cmd[0]}: {e.strerror or e}")
    return Result(p.returncode, p.stdout, p.stderr)


class Refused(Exception):
    """A precondition does not hold (exit 3): raised before the scenario submits or changes
    anything (a schedule found empty mid-drill aside). Raised once a scenario has passed its busy
    check, its summary is still written, failing, with the reason."""


class ClusterError(Exception):
    """The cluster or lab did not answer as needed (exit 1)."""


def first_line(text: str) -> str:
    lines = [x for x in (text or "").strip().splitlines() if x.strip()]
    return lines[-1][:300] if lines else "(no output)"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


T = TypeVar("T")
R = TypeVar("R")


def pmap(fn: Callable[[T], R], items: Sequence[T], parallel: int) -> list[R]:
    """``fn`` over ``items`` on ``parallel`` threads. Interrupted, nothing new starts and the
    calls in flight are waited for: a submit that lands after cleanup would be an orphan."""
    ex = ThreadPoolExecutor(max_workers=max(1, parallel))
    try:
        return list(ex.map(fn, items))
    finally:
        ex.shutdown(wait=True, cancel_futures=True)


# ---------------------------------------------------------------- target and scrubbing


@dataclass(frozen=True)
class Target:
    context: str
    namespace: str
    host: str
    user: str


def resolve_target(run: Run, context: str) -> Target:
    """Context -> (namespace, API host, user) from the local kubeconfig (no API call). Only these
    three fields are read: ``config view`` redacts credentials, and none is asked for."""
    tpl = ('{.clusters[0].cluster.server}{"\\t"}{.contexts[0].context.namespace}{"\\t"}'
           '{.contexts[0].context.user}')
    r = run(["kubectl", "config", "view", "--minify", "--context", context, "-o",
             f"jsonpath={tpl}"], timeout=30)
    if r.rc != 0:
        raise Refused(f"kubeconfig context {context!r} is not usable: {first_line(r.err)}")
    server, namespace, user = ([p.strip() for p in r.out.strip("\n").split("\t")] + ["", ""])[:3]
    if not server:
        raise Refused(f"context {context!r} names no API server")
    if not namespace:
        raise Refused(f"context {context!r} names no namespace: pin one "
                      f"(kubectl config set-context {context} --namespace NS)")
    return Target(context, namespace, urlsplit(server).netloc or server, user)


def private_terms(t: Target) -> list[str]:
    """Strings no file may carry, longest first: the context, namespace, user and API host whole,
    whatever their length (a namespace ``ml`` is a name too), and the parts of the context and
    the user of 3+ characters -- never an all-digit part, which is a port (``443`` would turn a
    measured ``0.443`` into ``0.<redacted>``; the host it belongs to is redacted whole)."""
    whole = {t.context, t.namespace, t.host, t.host.rsplit(":", 1)[0], t.user}
    parts = {p for s in (t.context, t.user) for p in re.split(r"[/:@]", s)
             if len(p) >= 3 and not p.isdigit()}
    return sorted((x for x in whole | parts if x.strip()), key=len, reverse=True)


_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s\"'|)>,]+", re.I)
_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_HOST = re.compile(r"\b[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+"
                   r"\.(?!(?:whl|py|json|jsonl|csv|txt|md|toml|lock|gz|tar|pt|bin|log|ya?ml)\b)"
                   r"[a-z]{2,63}(?::\d+)?\b", re.I)  # three labels or more; not a file name


def scrub(text: str, terms: Sequence[str], *, lab_names: bool = False) -> str:
    """Every term (standing alone: not inside a longer word), URL, IP and host name redacted.
    ``lab_names``: a term glued into a snake_case name by ``_`` is part of that name -- lab's own
    (``ocp_controller``, a doctor check, when the context is called ``ocp``) -- and is kept."""
    edge = "A-Za-z0-9_" if lab_names else "A-Za-z0-9"
    for term in terms:
        text = re.sub(rf"(?<![{edge}]){re.escape(term)}(?![{edge}])", "<redacted>", text,
                      flags=re.I)
    return _HOST.sub("<host>", _IP.sub("<ip>", _URL.sub("<url>", text)))


def clean(obj: Any, terms: Sequence[str]) -> Any:
    """``obj`` with every string scrubbed; a dict key keeps lab's own names (``lab_names``)."""
    if isinstance(obj, str):
        return scrub(obj, terms)
    if isinstance(obj, dict):
        return {scrub(str(k), terms, lab_names=True): clean(v, terms) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v, terms) for v in obj]
    return obj


class Sink:
    """One scenario's samples.jsonl: every line scrubbed, and kept in memory for evaluation."""

    def __init__(self, path: Path, terms: Sequence[str], now: Callable[[], datetime],
                 prepare: Callable[[], None] = lambda: None) -> None:
        self.path, self.terms, self.now, self.prepare = path, terms, now, prepare
        self.lines: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def write(self, kind: str, **fields: Any) -> None:
        line = clean({"kind": kind, "t": self.now().isoformat(), **fields}, self.terms)
        with self._lock:
            self.lines.append(line)
            self.prepare()
            with self.path.open("a") as f:
                f.write(json.dumps(line, sort_keys=True) + "\n")

    def of(self, kind: str, since: datetime | None = None,
           until: datetime | None = None) -> list[dict[str, Any]]:
        with self._lock:
            rows = [x for x in self.lines if x["kind"] == kind]
        return [x for x in rows if (since is None or _at(x) >= since)
                and (until is None or _at(x) <= until)]


def _at(line: dict[str, Any]) -> datetime:
    return _dt(line.get("t")) or datetime.min.replace(tzinfo=UTC)


# ---------------------------------------------------------------- sampling (pure)


#: lab.openshift.gpus.FAMILY_PRODUCTS, copied (the runner is stdlib only; a test pins that they
#: agree): a GPU pod's model is the family whose ``nvidia.com/gpu.product`` values it may run on.
FAMILY_PRODUCTS: dict[str, tuple[str, ...]] = {
    "H100": ("NVIDIA-H100-80GB-HBM3", "NVIDIA-H100-PCIe", "NVIDIA-H100-SXM5-80GB"),
    "H100-NVL": ("NVIDIA-H100-NVL",),
    "H200": ("NVIDIA-H200", "NVIDIA-H200-141GB"),
    "A100": ("NVIDIA-A100-SXM4-40GB", "NVIDIA-A100-PCIE-40GB"),
    "A100-80GB": ("NVIDIA-A100-SXM4-80GB", "NVIDIA-A100-80GB-PCIe"),
    "L40S": ("NVIDIA-L40S",),
    "L4": ("NVIDIA-L4",),
    "A10": ("NVIDIA-A10", "NVIDIA-A10G"),
    "T4": ("Tesla-T4", "NVIDIA-T4"),
}
PRODUCT_LABEL = "nvidia.com/gpu.product"
#: The model of a lab GPU pod whose spec says nothing readable about it.
UNKNOWN_MODEL = "?"


def pod_products(pod: dict[str, Any]) -> frozenset[str]:
    """The ``nvidia.com/gpu.product`` values a pod may run on: its nodeSelector's, and the
    ``In`` values of its required node affinity (the controller's, or an override's)."""
    spec = pod.get("spec") or {}
    out: set[str] = set()
    sel = (spec.get("nodeSelector") or {}).get(PRODUCT_LABEL)
    if isinstance(sel, str) and sel:
        out.add(sel)
    aff = (((spec.get("affinity") or {}).get("nodeAffinity") or {})
           .get("requiredDuringSchedulingIgnoredDuringExecution") or {})
    for term in aff.get("nodeSelectorTerms") or []:
        for e in (term or {}).get("matchExpressions") or []:
            if e.get("key") == PRODUCT_LABEL and e.get("operator") == "In":
                out.update(str(v) for v in e.get("values") or [])
    return frozenset(out)


def model_of(products: frozenset[str], learned: Mapping[frozenset[str], str]) -> str:
    """A GPU pod's cap key from its products, as tests/fakes/ocp_sim.py's ``_gpu_of`` reads it:
    the model one of this runner's own pods with the same products has (``learned``: covers an
    override's own values), else the family whose products they are, else a single raw label
    upper-cased (``--gpus`` keys a raw label's cap so), else unknown."""
    if products in learned:
        return learned[products]
    for family, ps in FAMILY_PRODUCTS.items():
        if products == frozenset(ps):
            return family
    if len(products) == 1:
        return next(iter(products)).strip().upper()
    return UNKNOWN_MODEL


def _gpus(pod: dict[str, Any]) -> int:
    n = 0
    for c in (pod.get("spec") or {}).get("containers") or []:
        res = c.get("resources") or {}
        q = (res.get("requests") or {}).get(GPU) or (res.get("limits") or {}).get(GPU) or 0
        try:
            n += int(str(q))
        except ValueError:
            n += 1  # unreadable: count it as holding one, never as free
    return n


def _delete_requested(meta: dict[str, Any]) -> str | None:
    """When the delete was asked for: deletionTimestamp minus the grace it was given."""
    at = _dt(meta.get("deletionTimestamp"))
    if at is None:
        return None
    return (at - timedelta(seconds=int(meta.get("deletionGracePeriodSeconds") or 0))).isoformat()


def reduce_objects(items: list[dict[str, Any]], models: dict[str, str]) -> dict[str, Any]:
    """A ``kubectl get pods,jobs -l <lab>`` listing, reduced to what the criteria need -- no
    names, nodes, IPs or namespaces. ``models`` maps this runner's GPU jobs to their cap key;
    every other GPU pod's model is read from its spec (:func:`model_of`), ``?`` only when it
    cannot be."""
    pods: list[dict[str, Any]] = []
    jobs: list[dict[str, Any]] = []
    ctrl: list[dict[str, Any]] = []
    learned: dict[frozenset[str], str] = {}
    for it in items:
        jid = ((it.get("metadata") or {}).get("labels") or {}).get("lab-job-id")
        if it.get("kind") == "Pod" and jid in models and (prods := pod_products(it)):
            learned[prods] = models[jid]
    for it in items:
        meta = it.get("metadata") or {}
        labels = meta.get("labels") or {}
        status = it.get("status") or {}
        jid, seg = labels.get("lab-job-id"), labels.get("lab-segment")
        if it.get("kind") == "Pod" and labels.get("app") == "lab-controller":
            cs = status.get("containerStatuses") or []
            ctrl.append({"uid": meta.get("uid"), "phase": status.get("phase"),
                         "restarts": sum(int(c.get("restartCount") or 0) for c in cs),
                         "ready": bool(cs) and all(c.get("ready") for c in cs),
                         "deleting": bool(meta.get("deletionTimestamp"))})
        elif it.get("kind") == "Pod":
            g = _gpus(it)
            pods.append({"job": jid, "seg": seg, "phase": status.get("phase"), "gpus": g,
                         "model": (models.get(jid or "") or model_of(pod_products(it), learned))
                         if g else None,
                         "deleting": bool(meta.get("deletionTimestamp"))})
        elif it.get("kind") == "Job":
            done = any(c.get("type") in ("Complete", "Failed") and c.get("status") == "True"
                       for c in status.get("conditions") or [])
            jobs.append({"job": jid, "seg": seg, "finished": done,
                         "delete_at": _delete_requested(meta)})
    return {"pods": pods, "jobs": jobs, "controller": ctrl}


def cadence(now: datetime, closes: Sequence[tuple[datetime, int]]) -> float:
    """Seconds to the next pods sample: 2 inside a close's dense span, else 10 (or less, to
    start the next dense span on time)."""
    wait = POD_EVERY_S
    for close, grace in closes:
        start = close - timedelta(seconds=grace + DENSE_BEFORE_S)
        if start <= now <= close + timedelta(seconds=DENSE_AFTER_S):
            return DENSE_EVERY_S
        if now < start:
            wait = min(wait, max(0.5, (start - now).total_seconds()))
    return wait


def busy_findings(records: list[dict[str, Any]], items: list[dict[str, Any]],
                  ours: set[str], unreadable: Sequence[dict[str, Any]] = ()) -> list[str]:
    """Live lab work in the namespace: any non-terminal job record; any job entry on the volume
    that could not be read (it may be a queued job an opened window would start); any segment
    Job or pod of a job not ours (finished or not, as tests/live/test_openshift_live.py
    refuses); ours only while live."""
    out = [f"{'this runner' if r.get('job_id') in ours else 'a foreign'} job "
           f"{r.get('job_id')} is {r.get('state')}"
           for r in records if r.get("state") not in TERMINAL]
    out += [f"job entry {u.get('job_id')} on the volume is unreadable ({u.get('why')})"
            for u in unreadable]
    for it in items:
        labels = (it.get("metadata") or {}).get("labels") or {}
        jid, kind = labels.get("lab-job-id"), it.get("kind")
        if labels.get("app") == "lab-controller":
            continue
        view = reduce_objects([it], {})
        if kind == "Pod" and (jid not in ours or view["pods"][0]["phase"] not in
                              ("Succeeded", "Failed")):
            out.append(f"a lab pod of job {jid} ({view['pods'][0]['phase']})")
        elif kind == "Job" and (jid not in ours or not view["jobs"][0]["finished"]):
            out.append(f"a lab segment Job of job {jid}")
    return out


# ---------------------------------------------------------------- criteria (pure)


def criterion(cid: str, ok: bool, measured: Any, threshold: Any) -> dict[str, Any]:
    return {"id": cid, "pass": bool(ok), "measured": measured, "threshold": threshold}


def _holding(pod: dict[str, Any]) -> bool:
    return pod.get("phase") not in ("Succeeded", "Failed")


def delete_lateness(
    samples: list[dict[str, Any]], cutoff: datetime
) -> tuple[dict[str, float | None], dict[str, float]]:
    """Per segment Job live (present, unfinished, not being deleted) at the last sample before
    ``cutoff`` (close - grace): ``(lateness, ended_on_own)``.

    ``lateness`` maps each such segment to the seconds from ``cutoff`` to its delete -- the
    request time when a sample saw it, else the first sample it was gone from (an upper bound);
    ``None``: never seen deleted.

    ``ended_on_own`` maps the segments whose Job a later sample first showed as finished with no
    pod of it holding (same ``job`` and ``seg``, phase not Succeeded/Failed), before any sample
    showed it deleted or gone, to the seconds from ``cutoff`` to that sample. Such a Job ended
    by its own deadline and holds nothing; the controller keeps a finished Job whose record is
    not yet readable for RECORD_GRACE_S (its pod log is the record's fallback), so its delete
    is late by design and the caller must not judge it. A finished Job whose pod still holds
    (saving after DeadlineExceeded) is not in it."""
    before = [s for s in samples if _at(s) <= cutoff]
    if not before:
        return {}, {}
    live = {(j["job"], j["seg"]) for j in before[-1].get("jobs") or []
            if not j.get("finished") and not j.get("delete_at")}
    out: dict[str, float | None] = {}
    own: dict[str, float] = {}
    for job, seg in sorted(live, key=str):
        when: datetime | None = None
        for s in (s for s in samples if _at(s) > cutoff):
            hit = [j for j in s.get("jobs") or [] if (j["job"], j["seg"]) == (job, seg)]
            if not hit or hit[0].get("delete_at"):
                when = _dt(hit[0]["delete_at"]) if hit else _at(s)
                break
            if (hit[0].get("finished") and f"{job}/s{seg}" not in own
                    and not any((p.get("job"), p.get("seg")) == (job, seg) and _holding(p)
                                for p in s.get("pods") or [])):
                own[f"{job}/s{seg}"] = round((_at(s) - cutoff).total_seconds(), 1)
        out[f"{job}/s{seg}"] = round((when - cutoff).total_seconds(), 1) if when else None
    return out, own


def p1_criterion(samples: list[dict[str, Any]], closes: Sequence[tuple[datetime, int]], *,
                 lateness: bool = True,
                 excused: Sequence[tuple[datetime, datetime]] = ()) -> dict[str, Any]:
    """P1: no lab pod holding anything at each close (the first sample starting within
    AT_CLOSE_WITHIN_S of it, and every sample in the minute after), and the controller's delete
    of every segment live at close - grace within P1_LATENESS_S of it -- unless close - grace
    fell in an ``excused`` span (a controller outage we caused: its documented bound assumes a
    running controller; the pods-at-close half still holds).

    A segment whose Job ended on its own (finished, nothing of it holding, before any delete) is
    not judged on its delete: the controller keeps such a Job for RECORD_GRACE_S so its pod log
    can serve as the record's fallback, and nothing was held meanwhile. Each row's
    ``lateness_s`` still lists every segment; ``ended_on_own`` names those, with seconds from
    close - grace to the sample that showed them finished; ``max_lateness_s`` covers the judged
    ones only."""
    pods = sorted((s for s in samples if s.get("kind") == "pods"), key=_at)
    rows: list[dict[str, Any]] = []
    ok, worst, unjudged = bool(closes), None, None
    for close, grace in closes:
        after = [s for s in pods if close <= _at(s) <= close + timedelta(seconds=DENSE_AFTER_S)]
        first = after[0] if after and _at(after[0]) <= close + timedelta(
            seconds=AT_CLOSE_WITHIN_S) else None
        counts = [sum(1 for p in s.get("pods") or [] if _holding(p)) for s in after]
        row: dict[str, Any] = {
            "close": close.isoformat(), "pods_at_close": counts[0] if first else None,
            "sample_offset_s": round((_at(first) - close).total_seconds(), 1) if first else None,
            "max_pods_in_minute_after": max(counts, default=None)}
        good = first is not None and max(counts) == 0
        if lateness:
            cutoff = close - timedelta(seconds=grace)
            all_late, own = delete_lateness(pods, cutoff)
            row["lateness_s"] = all_late
            row["ended_on_own"] = own
            late = {k: v for k, v in all_late.items() if k not in own}
            seen = [v for v in late.values() if v is not None]
            judged = not any(a <= cutoff <= b for a, b in excused)
            row["lateness_judged"] = judged
            if judged:
                good = (good and None not in late.values()
                        and all(v <= P1_LATENESS_S for v in seen))
                worst = max([*([worst] if worst is not None else []), *seen], default=None)
            else:  # measured, not judged (R14): close - grace fell in an outage we caused
                row["lateness_excused"] = True
                unjudged = max([*([unjudged] if unjudged is not None else []), *seen],
                               default=None)
        ok = ok and good
        rows.append(row)
    return criterion("P1", ok, {"closes": rows, "max_lateness_s": worst,
                                "max_lateness_s_unjudged": unjudged},
                     {"pods_at_close": 0, "max_lateness_s": P1_LATENESS_S if lateness else None})


def p2_criterion(samples: list[dict[str, Any]], caps: dict[str, int], *,
                 require_gpu: bool = False) -> dict[str, Any]:
    """P2: the GPUs of live lab pods, per model, never above the model's cap in any sample (a
    model with no cap has 0); no samples is no pass. A GPU pod whose model cannot be read from
    its spec (``?``: someone else's job, with an override this runner cannot see) is reported
    as unknown, not counted as a breach -- a teammate's submit mid-drill must not fail a release
    blocker. ``require_gpu`` (the drills): no sample with a known GPU in use is "not exercised",
    a FAIL -- a GPU count read as 0 must not pass a release blocker."""
    caps_u = {k.upper(): int(v) for k, v in caps.items()}
    pods = [s for s in samples if s.get("kind") == "pods"]
    peak: dict[str, int] = {}
    bad, first, used, unknown_max, unknown_samples = 0, None, 0, 0, 0
    for s in pods:
        use: dict[str, int] = {}
        unknown = 0
        for p in s.get("pods") or []:
            if _holding(p) and p.get("gpus"):
                m = str(p.get("model") or UNKNOWN_MODEL).upper()
                if m == UNKNOWN_MODEL:
                    unknown += int(p["gpus"])
                else:
                    use[m] = use.get(m, 0) + int(p["gpus"])
        for m, n in use.items():
            peak[m] = max(peak.get(m, 0), n)
        used += bool(use)
        unknown_max, unknown_samples = max(unknown_max, unknown), unknown_samples + bool(unknown)
        if any(n > caps_u.get(m, 0) for m, n in use.items()):
            bad += 1
            first = first or {"t": s.get("t"), "in_use": use}
    exercised = used > 0 or not require_gpu
    return criterion("P2", bool(pods) and bad == 0 and exercised,
                     {"samples": len(pods), "samples_with_gpus": used, "max_in_use": peak,
                      "violations": bad, "first_violation": first,
                      "unknown_model_gpus_max": unknown_max,
                      "samples_with_unknown_model": unknown_samples,
                      **({} if exercised else {"not_exercised": "no sample saw a GPU in use"})},
                     {"caps": caps_u, "gpus_seen": require_gpu})


def percentile(values: Sequence[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[max(0, math.ceil(q / 100 * len(s)) - 1)]


def unplanned_restarts(samples: list[dict[str, Any]], planned: int) -> dict[str, int]:
    """Controller pods replaced beyond the deletions we caused, plus container restarts."""
    uids: list[str] = []
    first: dict[str, int] = {}
    last: dict[str, int] = {}
    for s in sorted((s for s in samples if s.get("kind") == "pods"), key=_at):
        for c in s.get("controller") or []:
            u = str(c.get("uid"))
            if u not in first:
                uids.append(u)
                first[u] = int(c.get("restarts") or 0)
            last[u] = int(c.get("restarts") or 0)
    replaced = max(0, len(uids) - 1)
    container = sum(last[u] - first[u] for u in uids)
    return {"pods_seen": len(uids), "replaced": replaced, "planned": planned,
            "container_restarts": container,
            "unplanned": max(0, replaced - planned) + container}


def _budget_s(h: dict[str, Any]) -> float:
    """What a sample's last tick spent in the two bounded budgets (workspace removal, first-
    release waits); a missing field counts 0, so an older controller is judged gross."""
    return sum(float(h[k]) for k in BUDGET_FIELDS if isinstance(h.get(k), (int, float)))


def _number(h: dict[str, Any], key: str) -> bool:
    return isinstance(h.get(key), (int, float))


def p5_criterion(health: list[dict[str, Any]], pods: list[dict[str, Any]],
                 planned: int) -> dict[str, Any]:
    """P5: tick p95/max over the health samples taken, each net of the bounded workspace and
    release-wait budgets (S-5), peak RSS, restarts we did not cause. The controller's own max
    (it resets on a restart) counts when it moved inside the span: its ``max_tick_net_s`` when it
    reports one, else -- an older controller -- its gross ``max_tick_duration_s``, as before.
    A key present as ``None`` is as absent."""
    rows = [h for h in health if _number(h, "last_tick_duration_s")]
    gross = [float(h["last_tick_duration_s"]) for h in rows]
    durs = [max(0.0, float(h["last_tick_duration_s"]) - _budget_s(h)) for h in rows]
    gmaxes = [(h, float(h["max_tick_duration_s"])) for h in health
              if _number(h, "max_tick_duration_s")]
    nmaxes = [float(h[NET_MAX_FIELD]) for h in health if _number(h, NET_MAX_FIELD)]
    # a sample from a controller that reports a net max is judged on that, never on the gross
    moved_gross = [m for (_, prev), (h, m) in zip(gmaxes, gmaxes[1:])
                   if m != prev and not _number(h, NET_MAX_FIELD)]
    moved_net = [m for prev, m in zip(nmaxes, nmaxes[1:]) if m != prev]
    rss = [int(h["peak_rss_bytes"]) for h in health if _number(h, "peak_rss_bytes")]
    p95 = percentile(durs, 95)
    top = max(durs + moved_net + moved_gross, default=None)
    restarts = unplanned_restarts(pods, planned)
    ok = (p95 is not None and p95 <= P5_P95_S and top is not None and top <= P5_MAX_S
          and bool(rss) and max(rss) <= P5_RSS_BYTES and restarts["unplanned"] == 0)
    return criterion("P5", ok, {
        "health_samples": len(health), "tick_p95_s": p95, "tick_max_s": top,
        "tick_gross_p95_s": percentile(gross, 95), "tick_gross_max_s": max(gross, default=None),
        "controller_max_tick_net_s": max(nmaxes, default=None),
        "controller_max_tick_gross_s": max((m for _, m in gmaxes), default=None),
        "peak_rss_mib": round(max(rss) / 2**20, 1) if rss else None, "restarts": restarts},
        {"tick_p95_s": P5_P95_S, "tick_max_s": P5_MAX_S,
         "tick_basis": "net of the bounded workspace and release-wait budgets",
         "peak_rss_mib": P5_RSS_BYTES >> 20, "unplanned_restarts": 0})


def p6_criterion(lat: dict[str, list[tuple[float, bool]]], jobs: int) -> dict[str, Any]:
    """P6 over ``(seconds, answered)`` samples: a call that did not answer as its contract says
    (status/list: rc 0 and JSON; wait: rc 0 or 1 and a parsed summary) fails P6 however fast."""
    limits = {"status": P6_STATUS_S, "list": P6_LIST_S, "wait": P6_WAIT_S}
    ok = all(lat.get(op) and all(good for _, good in lat[op])
             and max(t for t, _ in lat[op]) <= limit for op, limit in limits.items())

    def view(rows: list[tuple[float, bool]]) -> dict[str, Any]:
        xs = [t for t, _ in rows]
        return {"n": len(xs), "failed": sum(1 for _, good in rows if not good),
                "median_s": round(statistics.median(xs), 2) if xs else None,
                "max_s": round(max(xs), 2) if xs else None}

    st, ls, wt = lat.get("status") or [], lat.get("list") or [], lat.get("wait") or []

    return criterion("P6", ok, {"jobs": jobs, "status": view(st), "list": view(ls),
                                "wait_refresh": view(wt)},
                     {"status_max_s": P6_STATUS_S, "list_max_s": P6_LIST_S,
                      "wait_refresh_s": P6_WAIT_S})


_START = re.compile(r"(?:start at i=|gpu_train start step=)(\d+) resume=(True|False)")
_SAVED = re.compile(r"(?:stop requested at i=|gpu_train saved step=)(\d+)")


def resume_points(text: str) -> list[dict[str, Any]]:
    """Segments as the entrypoint logged them (counter.py and gpu_train.py): where each started
    and the last step it said it saved."""
    segs: list[dict[str, Any]] = []
    for line in text.splitlines():
        if m := _START.search(line):
            segs.append({"start": int(m[1]), "resume": m[2] == "True", "saved": None})
        elif (m := _SAVED.search(line)) and segs:
            segs[-1]["saved"] = max(segs[-1]["saved"] or 0, int(m[1]))
    return segs


def resume_ok(segs: list[dict[str, Any]], need: int) -> tuple[bool, str | None]:
    """Every logged segment starts at >= what the one before saved (else, its start), and at
    least ``need`` starts are logged. A segment whose pod never reached the entrypoint (a quota,
    never scheduled) logs none, so the record's segment count is not the bar."""
    if len(segs) < need:
        return False, f"the log shows {len(segs)} segment start(s), expected >= {need}"
    for prev, cur in zip(segs, segs[1:]):
        floor = prev["saved"] if prev["saved"] is not None else prev["start"]
        if cur["start"] < floor:
            return False, f"a segment started at {cur['start']}, below the saved {floor}"
    return True, None


def outcome_ok(o: dict[str, Any]) -> bool:
    if o["state"] not in o["expected"]:
        return False
    if o.get("reason_has") and o["reason_has"].lower() not in (o.get("end_reason") or "").lower():
        return False
    return o.get("resume") is None or bool(o["resume"]["ok"])


def submits_criterion(cid: str, results: Sequence[Submitted], want: int) -> dict[str, Any]:
    """Every submit of the scenario's workload accepted (m-5.2): a storm of 10 jobs out of 60 is
    not the storm the scenario is judged as."""
    accepted = sum(1 for x in results if x.job)
    errors = sorted({x.error or f"rc {x.rc}" for x in results if not x.job})
    return criterion(cid, len(results) == want and accepted == want,
                     {"accepted": accepted, "failed": len(results) - accepted,
                      "errors": errors[:5]},
                     f"all {want} submits accepted: the workload judged is the one planned")


def p3_criterion(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    bad = [o for o in outcomes if not outcome_ok(o)]
    return criterion("P3", bool(outcomes) and not bad, {"jobs": len(outcomes), "bad": bad[:20]},
                     "every job in its expected terminal state; every resume >= the saved step")


def p4_criterion(records: dict[str, dict[str, Any]], ids: Sequence[str]) -> dict[str, Any]:
    """P4: exactly one release per ended segment, ``confirmed`` (no scenario injects a fault)."""
    problems: list[dict[str, Any]] = []
    checked = 0
    for j in ids:
        r = records.get(j)
        if r is None or r.get("state") not in TERMINAL:
            problems.append({"job": j, "problem": f"not terminal ({(r or {}).get('state')})"})
            continue
        segs, rel = int(r.get("segments") or 0), r.get("gpu_release") or []
        for n in range(1, segs + 1):
            mine = [g for g in rel if g.get("segment") == n]
            checked += 1
            if len(mine) != 1 or mine[0].get("outcome") != "confirmed":
                problems.append({"job": j, "segment": n,
                                 "outcomes": [g.get("outcome") for g in mine]})
        if any(not 1 <= int(g.get("segment") or 0) <= segs for g in rel):
            problems.append({"job": j, "problem": "a release for a segment that never ran"})
    return criterion("P4", checked > 0 and not problems,
                     {"segments_checked": checked, "problems": problems[:20]},
                     "one confirmed release per ended segment")


def expected_exit(summary: Any) -> int:
    """`lab wait`'s documented exit code for its own summary (3 > 6 > 4 > 1 > 0)."""
    if not isinstance(summary, dict):
        return -1
    if summary.get("teardown_leaks"):
        return 3
    if summary.get("teardown_unknown"):
        return 6
    if summary.get("failed_fast"):
        return 4
    return 0 if summary.get("all_terminal") else 1


def chaos_times(start: datetime, end: datetime, cutoffs: Sequence[datetime],
                rng: random.Random, hits: int = 2) -> list[datetime]:
    """Controller-pod deletions every 45 +- 15 min (every gap, the first from ``start``
    included, in [30, 60] min), ``hits`` of them 20 s before a close - grace (the plan: at least
    twice within 60 s of one). Until then each step lands on a cutoff in reach, or steps so that
    the next cutoff is in reach of the step after."""
    targets = sorted(c - timedelta(seconds=20) for c in cutoffs)
    times: list[datetime] = []
    t, got = start, 0
    while True:
        lo, hi = t + timedelta(minutes=30), t + timedelta(minutes=60)
        near = [x for x in targets if lo <= x <= hi] if got < hits else []
        ahead = [x for x in targets if x > hi] if got < hits else []
        if near:
            nxt, got = near[0], got + 1
        elif ahead:
            nxt = min(hi, max(lo, ahead[0] - timedelta(minutes=rng.uniform(30, 60))))
        else:
            nxt = t + timedelta(minutes=rng.uniform(30, 60))
        if nxt >= end:
            return times
        times.append(nxt)
        t = nxt


def calibrate(health: list[dict[str, Any]], queued: int) -> dict[str, Any]:
    """Fit Task 4's ``file_op_s`` from the measured tick at ``queued`` waiting jobs: Task 4 counts
    3 file ops per job plus a listing and ~3 API calls a tick (CPU neglected: an upper bound)."""
    durs = [float(h["last_tick_duration_s"]) for h in health
            if isinstance(h.get("last_tick_duration_s"), (int, float))]
    ops, api = 3 * queued + 1, 3
    tick = statistics.median(durs) if durs else None
    fit = None if tick is None else max(0.0, tick - api * PLANNING_API_CALL_S) / ops
    return {"queued": queued, "tick_s_median": tick, "file_ops_modeled": ops,
            "api_calls_modeled": api, "file_op_s_fit": None if fit is None else round(fit, 6),
            "file_op_s_planning": PLANNING_FILE_OP_S}


# ---------------------------------------------------------------- report (pure)


def _cell(v: Any, limit: int = 400) -> str:
    text = v if isinstance(v, str) else json.dumps(v, sort_keys=True, separators=(",", ":"))
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render_report(out: Path, terms: Sequence[str]) -> str:
    """Every DIR/<scenario>/summary.json as one markdown table (+ each scenario's notes). Reads
    summaries only -- never samples -- and scrubs the whole text once more on the way out (keeping
    lab's own names, as the summaries' keys do: their values were scrubbed strictly already)."""
    order = {s: i for i, s in enumerate(SCENARIOS)}
    summaries = []
    for path in sorted(out.glob("*/summary.json"), key=lambda p: order.get(p.parent.name, 99)):
        if path.parent.name not in order:
            continue  # an earlier run kept aside (<scenario>.prev-<time>)
        try:
            summaries.append((path.parent.name, json.loads(path.read_text())))
        except (OSError, ValueError):
            summaries.append((path.parent.name, {"criteria": [], "notes": "unreadable summary"}))
    lines = ["# OpenShift stress results", "",
             "| Scenario | Criterion | Pass | Measured | Threshold |", "|---|---|---|---|---|"]
    for name, s in summaries:
        for c in s.get("criteria") or []:
            lines.append(f"| {name} | {_cell(c.get('id'))} | "
                         f"{'PASS' if c.get('pass') is True else 'FAIL'} | "
                         f"{_cell(c.get('measured'))} | {_cell(c.get('threshold'))} |")
    for name, s in summaries:
        notes = s.get("notes")
        if notes:
            lines += ["", f"## {name}", ""]
            items = notes.items() if isinstance(notes, dict) else [("note", notes)]
            lines += [f"- {k}: {_cell(v, 1000)}" for k, v in items]
    return scrub("\n".join(lines) + "\n", terms, lab_names=True)


# ---------------------------------------------------------------- the runner's context


@dataclass(frozen=True)
class Sub:
    kind: str
    command: str
    accelerators: str | None = None
    cpus: int | None = None
    memory: str | None = None
    timeout: str = "2h"
    expires: str = "1d"


@dataclass(frozen=True)
class Submitted:
    job: str | None
    rc: int
    error: str | None
    seconds: float


@dataclass(frozen=True)
class Window:
    open_now: bool
    next_open: datetime | None
    next_close: datetime | None
    grace_s: int
    caps: dict[str, int]


class Ctx:
    def __init__(self, args: argparse.Namespace, target: Target, run: Run,
                 now: Callable[[], datetime], sleep: Callable[[float], None]) -> None:
        self.args, self.target, self.run, self.now, self.sleep = args, target, run, now, sleep
        self.out = Path(args.out).resolve()
        self.name: str = args.scenario
        self.dir = self.out / self.name
        self.project = self.out / "project"
        self.terms = private_terms(target)
        #: The cluster's clock minus this machine's (:func:`apply_skew`); 0 until measured.
        self.skew_s = 0.0
        self.sink = Sink(self.dir / "samples.jsonl", self.terms, self.cluster_now,
                         self.prepare_dir)
        self.jobs: dict[str, dict[str, Any]] = {}  # this run's, in submit order
        self.closes: list[tuple[datetime, int]] = []
        self.planned_restarts = 0
        self.final_states: dict[str, str] = {}
        self.final_records: dict[str, dict[str, Any]] = {}
        self.notes: dict[str, Any] = {}
        self.meta: dict[str, Any] = {}
        #: Set once a scenario has passed its busy check: from then on a summary is always
        #: written -- an aborted or refused run's carries the error and fails (exit 1, 3 or 130;
        #: 4 if a restore failed). Refused before this, a run writes nothing.
        self.acted = False
        #: This run's jobs not terminal when the cleanup read their records, so it cancelled
        #: them; None while unknown (not cleaned up yet, or the records were unreadable).
        self.unfinished: list[str] | None = None
        #: Drills: the caps P2 is judged against (an aborted drill is still judged on them).
        self.caps: dict[str, int] | None = None
        self.p1_lateness = True
        #: What we changed on the cluster and must have put back (schedule, controller replicas):
        #: criteria added to every summary; one that failed makes the exit code 4.
        self.safety: dict[str, dict[str, Any]] = {}
        self.guard: ScheduleGuard | None = None
        self.started = now()
        self.started_wall = time.time()
        self._lock = threading.Lock()
        self._prepared = False

    def cluster_now(self) -> datetime:
        """The cluster's clock as far as it is known: this machine's plus the measured skew.
        Samples are stamped with it -- windows close, and the API server stamps deletions, on
        that clock."""
        return self.now() + timedelta(seconds=self.skew_s)

    def prepare_dir(self) -> None:
        """Before this run's first file: an earlier run's DIR/<scenario> is kept beside it as
        ``<scenario>.prev-<UTC time>`` (its samples would otherwise mix with these), with a
        ``-<n>`` suffix when a run of the same second already took that name."""
        if self._prepared:
            return
        if self.dir.exists():
            stamp = datetime.fromtimestamp(self.started_wall, UTC).strftime("%Y%m%dT%H%M%SZ")
            keep, n = self.dir.with_name(f"{self.name}.prev-{stamp}"), 1
            while keep.exists():
                n += 1
                keep = self.dir.with_name(f"{self.name}.prev-{stamp}-{n}")
            self.dir.rename(keep)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._prepared = True  # only now: a failed rename must not leave us writing into it

    # -- commands
    def kubectl(self, *args: str, stdin: str | None = None, timeout: float = 120.0) -> Result:
        t = self.target
        return self.run(["kubectl", "--context", t.context, "-n", t.namespace, *args],
                        stdin=stdin, timeout=timeout)

    def exec_py(self, code: str, timeout: float = 120.0) -> Any:
        r = self.kubectl("exec", CONTROLLER, "--", "python", "-c", code, timeout=timeout)
        if r.rc != 0:
            raise ClusterError(f"kubectl exec in the controller failed: {first_line(r.err)}")
        return json.loads(r.out.strip().splitlines()[-1])

    def env(self) -> dict[str, str]:
        """The caller's env, pinned to the target, without this checkout's venv or repo."""
        env = {k: v for k, v in os.environ.items() if k not in ("LAB_REPO_DIR", "VIRTUAL_ENV")}
        env.update(LAB_OCP_CONTEXT=self.target.context, LAB_OCP_NAMESPACE=self.target.namespace)
        return env

    def lab(self, *args: str, timeout: float = 600.0) -> tuple[Result, Any]:
        r = self.run(["uv", "run", "--no-sync", "lab", *args], env=self.env(), cwd=self.project,
                     timeout=timeout)
        try:
            data = json.loads(r.out) if r.out.strip() else None
        except ValueError:
            data = None
        return r, data

    # -- reads
    def our_ids(self) -> set[str]:
        runs = self.project / "runs"
        found = {p.name for p in runs.iterdir() if JOB_ID.fullmatch(p.name)} if runs.is_dir() \
            else set()
        return found | set(self.jobs)

    def created_since_start(self) -> set[str]:
        """This project's job ids created since this run began (a submit interrupted after the
        controller took it is in runs/ but not in ``self.jobs``)."""
        runs = self.project / "runs"
        if not runs.is_dir():
            return set()
        out = set()
        for d in runs.iterdir():
            try:
                if JOB_ID.fullmatch(d.name) and d.stat().st_mtime >= self.started_wall - 5:
                    out.add(d.name)
            except OSError:
                continue
        return out

    def listing(self) -> dict[str, Any]:
        """RECORDS_PY's answer; a ``jobs/`` that is missing on a volume not proven mounted is
        unreadable, never "no jobs"."""
        out = self.exec_py(RECORDS_PY)
        if not isinstance(out, dict) or not isinstance(out.get("records"), list):
            raise ClusterError("the controller's job records came back in an unknown shape")
        if not out.get("jobs_root") and not out.get("volume_proven"):
            raise ClusterError("the volume has no jobs/ and is not proven mounted (no mount "
                               "point holding the controller's tools/)")
        return out

    def records(self) -> dict[str, dict[str, Any]]:
        return {str(r.get("job_id")): r for r in self.listing()["records"]}

    def objects(self) -> list[dict[str, Any]]:
        r = self.kubectl("get", "pods,jobs", "-l", SELECTOR, "-o", "json", timeout=60)
        if r.rc != 0:
            raise ClusterError(f"cannot list lab pods and Jobs: {first_line(r.err)}")
        items: list[dict[str, Any]] = json.loads(r.out).get("items") or []
        return items

    def models(self) -> dict[str, str]:
        with self._lock:
            return {j: m["model"] for j, m in self.jobs.items() if m.get("model")}

    def add_job(self, job: str, sub: Sub) -> None:
        model = (sub.accelerators or "").partition(":")[0].strip().upper() or None
        with self._lock:
            self.jobs[job] = {"kind": sub.kind, "model": model, "order": len(self.jobs)}

    # -- samplers
    def sample_pods(self) -> None:
        t = self.cluster_now()
        r = self.kubectl("get", "pods,jobs", "-l", SELECTOR, "-o", "json", timeout=60)
        if r.rc != 0:
            self.sink.write("sample_error", what="pods", error=first_line(r.err))
            return
        view = reduce_objects(json.loads(r.out).get("items") or [], self.models())
        self.sink.write("pods", t=t.isoformat(), **view)

    def sample_health(self) -> None:
        t = self.cluster_now()
        try:
            h = self.exec_py(HEALTH_PY, timeout=60)
        except (ClusterError, ValueError, IndexError) as e:
            self.sink.write("health", t=t.isoformat(), status=None, error=str(e)[:300])
            return
        body = h.get("body") if isinstance(h.get("body"), dict) else {}
        self.sink.write("health", t=t.isoformat(), status=h.get("status"), ok=body.get("ok"),
                        lab_version=body.get("lab_version"),
                        consecutive_failed_ticks=body.get("consecutive_failed_ticks"),
                        **{k: body.get(k) for k in HEALTH_FIELDS + BUDGET_FIELDS + (NET_MAX_FIELD,)})

    # -- output
    def outages(self) -> list[tuple[datetime, datetime]]:
        """The controller outages we caused (S3's deletions), for P1's lateness waiver."""
        return [(t, t + CONTROLLER_RESTART_ALLOWANCE) for t in
                (_at(x) for x in self.sink.of("chaos")
                 if x.get("action") == "delete_controller_pod" and x.get("rc") == 0)]

    def partial(self) -> list[dict[str, Any]]:
        """What an aborted run can still be judged on from its samples: P1 at every close it
        saw through, and (drills) P2."""
        out: list[dict[str, Any]] = []
        seen = [c for c in self.closes
                if c[0] + timedelta(seconds=DENSE_AFTER_S) <= self.cluster_now()]
        if seen:
            out.append(p1_criterion(self.sink.lines, seen, lateness=self.p1_lateness,
                                    excused=self.outages()))
        if self.caps is not None:
            out.append(p2_criterion(self.sink.lines, self.caps, require_gpu=True))
        return out

    def safety_failed(self) -> bool:
        return any(not c["pass"] for c in self.safety.values())

    def finish(self, criteria: list[dict[str, Any]]) -> int:
        """Write summary.json: the scenario's criteria plus the safety ones. Exit 4 when we
        left something changed on the cluster, else 0 only if every criterion passed."""
        criteria = [*criteria, *self.safety.values()]
        summary = {"scenario": self.name, "started_at": self.started.isoformat(),
                   "ended_at": self.now().isoformat(), "jobs": len(self.jobs),
                   "lab": {k: self.meta.get(k) for k in ("wheel", "repo_head", "repo_dirty")},
                   "criteria": criteria, "notes": self.notes}
        self.prepare_dir()
        (self.dir / "summary.json").write_text(json.dumps(clean(summary, self.terms), indent=1,
                                                          sort_keys=True) + "\n")
        for c in criteria:
            say(f"{self.name} {c['id']}: {'PASS' if c['pass'] else 'FAIL'}")
        if self.safety_failed():
            return NOT_RESTORED
        return OK if criteria and all(c["pass"] for c in criteria) else FAILED

    def abort(self, error: BaseException) -> None:
        """The summary of a run that did not reach its end: what it can still be judged on, and
        a failing ``completed`` criterion carrying the error."""
        what = f"{type(error).__name__}: {error}" if str(error) else type(error).__name__
        self.finish([*self.partial(), criterion("completed", False, what,
                                                "the scenario ran to its end")])


def say(text: str) -> None:
    try:
        print(f"[ocp_stress] {text}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass  # the terminal is gone (SIGHUP): a message must never abort a restore


class Every(threading.Thread):
    """Calls ``fn`` every ``interval()`` seconds until stopped; an error is a sample, not a stop."""

    def __init__(self, cx: Ctx, what: str, fn: Callable[[], None],
                 interval: Callable[[], float]) -> None:
        super().__init__(name=f"ocp-stress-{what}", daemon=True)
        self.cx, self.what, self.fn, self.interval = cx, what, fn, interval
        self.halt = threading.Event()

    def run(self) -> None:
        while not self.halt.is_set():
            t0 = time.monotonic()
            try:
                self.fn()
            except Exception as e:  # noqa: BLE001 -- the next sample may well work
                self.cx.sink.write("sample_error", what=self.what, error=str(e)[:300])
            self.halt.wait(max(0.2, self.interval() - (time.monotonic() - t0)))

    def stop(self) -> None:
        self.halt.set()
        if self.is_alive():
            self.join(timeout=120)


#: Signals that would cut a restore (of the schedule, of the controller's replicas) short.
_MASKED = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
#: The timeout of each kubectl call made while signals are held: a restore that keeps failing
#: then holds them for RESTORE_ATTEMPTS x (at most 3 calls) x this + the backoffs, under five
#: minutes -- not the half hour that invites a ``kill -9``.
MASKED_KUBECTL_TIMEOUT_S = 15.0


class _Held:
    """The handler of a masked region: it only notes the signal, for a re-raise at its end."""

    def __init__(self) -> None:
        self.got: list[int] = []

    def __call__(self, signum: int, frame: Any) -> None:
        self.got.append(signum)


@contextmanager
def _signals_masked() -> Iterator[None]:
    """Ctrl-C, SIGTERM and SIGHUP are held while something we changed is put back: a signal
    arriving meanwhile is only noted, and once the block is done -- its outcome recorded inside
    it -- the first one is raised again, to the handler in force before, so the run stops
    promptly after the restore and never in the middle of it. kubectl is out of the terminal's
    reach (:func:`real_run`). The block must not raise: a held signal would be lost with it."""
    main = threading.current_thread() is threading.main_thread()
    held = _Held()
    old = {sig: signal.signal(sig, held) for sig in _MASKED} if main else {}
    try:
        yield
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)
    if held.got:
        say(f"{signal.Signals(held.got[0]).name} arrived while a restore ran: it is done, so "
            "the run stops now")
        signal.raise_signal(held.got[0])


def _note(cx: Ctx, kind: str, **fields: Any) -> None:
    """A sample line that must not undo what was recorded before it (a full disk, say)."""
    try:
        cx.sink.write(kind, **fields)
    except Exception as e:  # noqa: BLE001 -- the outcome is in cx.safety already
        say(f"could not write the {kind} sample line ({type(e).__name__}: {e})")


def exact_configmap(cm: dict[str, Any]) -> dict[str, Any]:
    """What a ConfigMap restore puts back: its name, labels, annotations and contents -- not its
    server-set fields (a replace without a resourceVersion is unconditional)."""
    meta = cm.get("metadata") or {}
    keep: dict[str, Any] = {"name": meta.get("name") or SCHEDULE_CM}
    for k in ("labels", "annotations"):
        if meta.get(k):
            keep[k] = meta[k]
    out: dict[str, Any] = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": keep}
    for k in ("data", "binaryData", "immutable"):
        if k in cm:
            out[k] = cm[k]
    return out


#: Beside a scenario's schedule-backup.json while its restore is not confirmed: a later run
#: refuses to back up (and so to clobber that file) until someone has dealt with it.
PENDING = "schedule-restore.pending"
RESTORE_ATTEMPTS, RESTORE_BACKOFF_S = 5, 5.0


class ScheduleGuard:
    """Backs up ``lab-schedule`` and puts it back exactly: replaced whole, or deleted if absent;
    retried, verified by reading it back, and recorded as the ``schedule_restored`` criterion."""

    def __init__(self, cx: Ctx) -> None:
        self.cx = cx
        self.saved: dict[str, Any] | None = None
        self.taken = False
        self.attempted = False  # a restore began (masked): an interrupt cannot have cut it short
        self.confirmed = False

    def read(self, timeout: float = 120.0) -> dict[str, Any] | None:
        r = self.cx.kubectl("get", "configmap", SCHEDULE_CM, "-o", "json", timeout=timeout)
        if r.rc != 0 and "NotFound" in r.err:
            return None
        if r.rc != 0:
            raise ClusterError(f"cannot read {SCHEDULE_CM}: {first_line(r.err)}")
        return exact_configmap(json.loads(r.out))

    def backup(self) -> None:
        refuse_if_unrestored(self.cx.out)
        try:
            saved = self.read()
        except (ClusterError, ValueError) as e:
            raise Refused(f"cannot back up the schedule: {e}") from None
        self.cx.prepare_dir()
        (self.cx.dir / "schedule-backup.json").write_text(
            json.dumps(saved or {"absent": True}, indent=1) + "\n")
        (self.cx.dir / PENDING).write_text(
            "the schedule was changed by this scenario and its restore is not confirmed: compare "
            "lab-schedule with schedule-backup.json beside this file, put it back by hand if "
            "needed (kubectl replace -f it, or delete lab-schedule if it says absent), then "
            "delete this file\n")
        self.saved, self.taken, self.cx.guard = saved, True, self

    def _once(self) -> tuple[bool, str]:
        t = MASKED_KUBECTL_TIMEOUT_S
        if self.saved is None:
            r = self.cx.kubectl("delete", "configmap", SCHEDULE_CM, "--ignore-not-found",
                                timeout=t)
        else:
            body = json.dumps(self.saved)
            r = self.cx.kubectl("replace", "-f", "-", stdin=body, timeout=t)
            if r.rc != 0 and "NotFound" in r.err:
                r = self.cx.kubectl("create", "-f", "-", stdin=body, timeout=t)
        if r.rc != 0:
            return False, first_line(r.err)
        try:
            back = self.read(timeout=t)
        except (ClusterError, ValueError) as e:
            return False, f"read-back failed: {e}"
        return (True, "") if back == self.saved else (False, "read-back differs from the backup")

    def restore(self) -> bool:
        """Idempotent: once confirmed, a later call is a no-op. Its outcome -- the criterion, the
        marker, the loud message -- is recorded before the mask lifts: a held signal re-raised
        then (KeyboardInterrupt out of here), or a sample line that fails, cannot lose it."""
        if not self.taken or self.confirmed:
            return True
        ok, why, tried = False, "", 0
        with _signals_masked():
            self.attempted = True
            for tried in range(1, RESTORE_ATTEMPTS + 1):
                try:
                    ok, why = self._once()
                except Exception as e:  # noqa: BLE001 -- a restore attempt must never escape
                    ok, why = False, f"{type(e).__name__}: {e}"
                if ok:
                    break
                say(f"schedule restore attempt {tried}/{RESTORE_ATTEMPTS} failed: {why}")
                if tried < RESTORE_ATTEMPTS:
                    self.cx.sleep(RESTORE_BACKOFF_S * tried)
            self.confirmed = ok
            self.cx.safety["schedule_restored"] = criterion(
                "schedule_restored", ok, {"attempts": tried, "error": why or None},
                "lab-schedule put back exactly (replace, or delete if it was absent) and read back")
            if ok:
                try:
                    (self.cx.dir / PENDING).unlink(missing_ok=True)
                except OSError as e:  # it stays: a later run refuses, the safe way to be wrong
                    say(f"could not remove {self.cx.dir / PENDING}: {e}")
                say("schedule restored exactly")
            else:
                say(f"SCHEDULE NOT RESTORED after {tried} attempts ({why}): put back "
                    f"{self.cx.dir / 'schedule-backup.json'} by hand (kubectl replace -f, or "
                    f"delete {SCHEDULE_CM} if the backup says absent), then delete "
                    f"{self.cx.dir / PENDING}")
            _note(self.cx, "schedule_restored", ok=ok, attempts=tried)
        return ok


def refuse_if_unrestored(out: Path) -> None:
    left = sorted(out.glob(f"*/{PENDING}"))
    if left:
        raise Refused("an earlier run's schedule restore was never confirmed ("
                      + ", ".join(str(p.parent) for p in left) + "): see the "
                      f"{PENDING} file there before running anything that backs up the schedule")


# ---------------------------------------------------------------- the scratch project


def record_digest(wheel: Path) -> str:
    """The wheel's lab/ file hashes, digested as RECORD_PY digests the installed copy."""
    with zipfile.ZipFile(wheel) as z:
        name = next(n for n in z.namelist() if n.endswith(".dist-info/RECORD"))
        lines = z.read(name).decode().splitlines()
    keep = sorted(",".join(x.split(",")[:2]) for x in lines
                  if x.startswith("lab/") and "__pycache__" not in x)
    return hashlib.sha256("\n".join(keep).encode()).hexdigest()


def _step(cx: Ctx, cmd: list[str], cwd: Path) -> Result:
    r = cx.run(cmd, env=cx.env(), cwd=cwd, timeout=1800)
    if r.rc != 0:
        raise Refused(f"building the scratch project: {' '.join(cmd[:4])} failed: "
                      f"{first_line(r.err)}")
    return r


def _commit(cx: Ctx, message: str) -> None:
    _step(cx, ["git", "add", "-A"], cx.project)
    _step(cx, ["git", "-c", "user.email=lab-stress@example.invalid", "-c",
               "user.name=lab stress runner", "commit", "-qm", message], cx.project)


def ensure_project(cx: Ctx, *, torch: bool,
                   fixtures: Sequence[Path] | None = None) -> dict[str, Any]:
    """DIR/project: a git project depending on a lab wheel built from this checkout, `lab init`-ed,
    with the fixtures in experiments/ (and torch for the GPU drills). Made once, then reused.
    ``fixtures``: the files to copy there (default: every ``fixtures/*.py`` beside this script)."""
    p, meta_path = cx.project, cx.project / PROJECT_META
    if meta_path.exists():
        meta: dict[str, Any] = json.loads(meta_path.read_text())
    else:
        if p.exists() and any(p.iterdir()):
            raise Refused(f"{p} exists but was not made by this runner")
        say(f"building the scratch project in {p} from this checkout")
        wheels = p / "wheels"
        wheels.mkdir(parents=True, exist_ok=True)
        _step(cx, ["uv", "build", "--wheel", "--out-dir", str(wheels), str(REPO)], REPO)
        found = sorted(wheels.glob("laboratory-*.whl"))
        if len(found) != 1:
            raise Refused(f"expected one lab wheel in {wheels}, found {len(found)}")
        wheel = found[0]
        (wheels / ".gitignore").unlink(missing_ok=True)  # uv's `*`: the wheel must be committed
        (p / "pyproject.toml").write_text(PYPROJECT.format(wheel=wheel.name))
        (p / ".python-version").write_text("3.12\n")
        (p / ".gitignore").write_text(f"runs/\n.venv/\n{PROJECT_META}\n")
        (p / "experiments").mkdir(exist_ok=True)
        for f in sorted(FIXTURES.glob("*.py") if fixtures is None else fixtures):
            shutil.copy2(f, p / "experiments" / f.name)
        _step(cx, ["uv", "lock"], p)
        _step(cx, ["uv", "sync"], p)
        _step(cx, ["git", "init", "-q"], p)
        r, _ = cx.lab("init")
        if r.rc != 0:
            raise Refused(f"lab init failed: {first_line(r.err)}")
        _commit(cx, "scratch project for the OpenShift stress runner")
        head = cx.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], timeout=30)
        dirty = cx.run(["git", "-C", str(REPO), "status", "--porcelain", "--", "src",
                        "pyproject.toml"], timeout=30)
        meta = {"wheel": wheel.name,
                "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
                "record_digest": record_digest(wheel), "repo_head": head.out.strip(),
                "repo_dirty": bool(dirty.out.strip()), "torch": False}
    if torch and not meta.get("torch"):
        say("adding torch to the scratch project (the GPU drills' dependency, not lab's)")
        _step(cx, ["uv", "add", "--no-sync", "torch"], p)
        _commit(cx, "torch for the GPU drills")
        meta["torch"] = True
    meta_path.write_text(json.dumps(meta, indent=1) + "\n")
    cx.meta = meta
    return meta


# ---------------------------------------------------------------- building blocks


def measure_skew(cx: Ctx) -> dict[str, float]:
    """The cluster's clock minus this machine's, read in the controller's pod and bracketed by
    the call: the read lies somewhere inside the round trip, so the skew (taken against the
    round trip's middle) is known to within half of it, ``uncertainty_s``. The best of
    SKEW_TRIES reads by round trip."""
    best: dict[str, float] | None = None
    why = "no answer"
    for _ in range(SKEW_TRIES):
        t0 = cx.now()
        try:
            remote = float(cx.exec_py(CLOCK_PY, timeout=60)["t"])
        except (ClusterError, ValueError, IndexError, KeyError, TypeError) as e:
            why = str(e) or type(e).__name__
            continue
        rtt = (cx.now() - t0).total_seconds()
        skew = remote - (t0.timestamp() + rtt / 2)
        if not math.isfinite(skew):
            continue
        m = {"skew_s": round(skew, 3), "rtt_s": round(rtt, 3), "uncertainty_s": round(rtt / 2, 3)}
        if best is None or m["rtt_s"] < best["rtt_s"]:
            best = m
    if best is None:
        raise ClusterError(f"cannot read the cluster's clock ({why})")
    return best


#: A skew beyond this is a refusal: the controller acts on its own clock, and a runner this far off
#: is not worth correcting for -- whichever clock is wrong should be fixed.
MAX_SKEW_S = 30.0


def apply_skew(cx: Ctx) -> dict[str, float]:
    """At the start of every scenario: measure the skew, record it, and stamp every sample on the
    cluster's clock from then on (m-5.5: a laptop more than AT_CLOSE_WITHIN_S fast left P1 no
    sample "at the close"). A skew not known to within that window is a refusal."""
    try:
        m = measure_skew(cx)
    except ClusterError as e:
        raise Refused(f"cannot measure this machine's clock against the cluster's: {e}") from None
    if m["uncertainty_s"] > AT_CLOSE_WITHIN_S:
        raise Refused(f"reading the cluster's clock took {m['rtt_s']:g} s: the skew is not known "
                      f"to within P1's {AT_CLOSE_WITHIN_S:g} s at-close window")
    if abs(m["skew_s"]) > MAX_SKEW_S:
        raise Refused(f"the cluster's clock is {m['skew_s']:+.1f} s from this machine's (more than "
                      f"{MAX_SKEW_S:g} s): fix the laptop's or the cluster's clock (NTP) -- the "
                      "runner does not work around a clock that far off")
    cx.skew_s = m["skew_s"]
    cx.notes["clock_skew"] = {**m, "applied": "samples are stamped on the cluster's clock"}
    say(f"clock: the cluster is {m['skew_s']:+.1f} s from this machine (+-"
        f"{m['uncertainty_s']:.1f} s); samples are stamped on the cluster's clock")
    return m


def refuse_if_busy(cx: Ctx) -> None:
    try:
        listing = cx.listing()
        found = busy_findings(listing["records"], cx.objects(), cx.our_ids(),
                              listing.get("unreadable") or [])
    except (ClusterError, ValueError, IndexError, AttributeError, TypeError) as e:
        raise Refused(f"cannot tell whether the namespace is busy ({e})") from None
    if found:
        raise Refused("the namespace has live lab work: " + "; ".join(found[:10])
                      + (f" (+{len(found) - 10} more)" if len(found) > 10 else ""))


def cancel_all(cx: Ctx, ids: Sequence[str], parallel: int = 8) -> None:
    def one(j: str) -> None:
        r, data = cx.lab("cancel", j, timeout=300)
        cx.sink.write("cancel", job=j, rc=r.rc,
                      state=data.get("state") if isinstance(data, dict) else None)

    pmap(one, list(ids), parallel)


def wait_jobs(cx: Ctx, ids: Sequence[str], timeout_s: float) -> dict[str, str]:
    """``lab wait`` over ``ids`` (the laptop's terminal reads: they also fetch the outputs gc
    needs) -> each job's state."""
    if not ids:
        return {}
    r, data = cx.lab("wait", "--timeout", str(int(timeout_s)), "--interval", "10", *ids,
                     timeout=timeout_s + 900)
    rows = data.get("jobs") if isinstance(data, dict) else None
    cx.sink.write("wait", n=len(ids), rc=r.rc,
                  pending=len(data.get("pending") or []) if isinstance(data, dict) else None)
    return {str(j.get("job_id")): str(j.get("state")) for j in rows or []}


def settle_final_records(cx: Ctx) -> None:
    """Read the controller's records until every job of this run that has one shows a terminal
    state: ``lab cancel`` marks lab's manifest at once, the controller its own record on its next
    tick. Bounded by RECORDS_SETTLE_S of the runner's (laptop) clock; the last good read is kept."""
    t0 = cx.now()
    final: dict[str, dict[str, Any]] = {}
    settled = False
    while True:
        try:
            final = {j: r for j, r in cx.records().items() if j in cx.jobs}
            settled = all(r.get("state") in TERMINAL for r in final.values())
        except (ClusterError, ValueError, IndexError):
            settled = False
        waited = (cx.now() - t0).total_seconds()
        if settled or waited >= RECORDS_SETTLE_S:
            break
        cx.sleep(min(RECORDS_SETTLE_POLL_S, RECORDS_SETTLE_S - waited))
    cx.final_records = final
    cx.notes["final_records_settle"] = {
        "waited_s": round((cx.now() - t0).total_seconds(), 1), "settled": settled}


def cleanup(cx: Ctx, *, quick: bool) -> None:
    """Cancel this run's live jobs; unless interrupted, wait for every job's terminal read, keep
    the controller's final records (P4) once it has settled them (bounded) and gc what was
    fetched."""
    ids = list(cx.jobs)
    orphans = sorted(cx.created_since_start() - set(ids))  # submits we never heard back from
    if not ids and not orphans:
        cx.unfinished = []
        return
    read = True
    try:  # interrupted, one try: the cancels must not wait behind retries
        recs = cx.records() if quick else retrying(cx, "reading the job records", cx.records)
    except (ClusterError, ValueError, IndexError):
        recs, read = {}, False
    live = [j for j in [*ids, *orphans] if (recs.get(j) or {}).get("state") not in TERMINAL]
    cx.unfinished = [j for j in live if j in cx.jobs] if read else None
    if orphans:
        cx.notes["orphan_submits"] = orphans
    cx.notes["cancelled_by_cleanup"] = len(live)
    if live:
        say(f"cancelling {len(live)} job(s) of this run")
        cancel_all(cx, live)
    if quick:
        return
    cx.final_states = wait_jobs(cx, ids, CLEANUP_WAIT_S)
    settle_final_records(cx)
    r, data = cx.lab("openshift", "gc", "--yes", timeout=1800)
    cx.notes["gc"] = ({k: len(data.get(k) or []) for k in
                       ("deleted", "unfetched", "failed", "other_projects", "unattributed")}
                      if isinstance(data, dict) else {"rc": r.rc})


@contextmanager
def session(cx: Ctx, *, manage: bool) -> Iterator[None]:
    """Busy check, then schedule backup (``manage``), then samplers. On the way out, however it
    goes -- an interrupt while the samplers stop or during cleanup included -- the samplers stop,
    this run's jobs are cancelled, and the schedule is restored last, in the outermost
    ``finally``. An interrupt during that shutdown is re-raised after the restore. First of all,
    the clock skew is measured and applied (:func:`apply_skew`)."""
    skew = apply_skew(cx)
    refuse_if_busy(cx)
    guard = ScheduleGuard(cx) if manage else None
    if guard is not None:
        guard.backup()
    cx.acted = True
    cx.sink.write("clock_skew", **skew)
    samplers = [Every(cx, "pods", cx.sample_pods, lambda: cadence(cx.cluster_now(), cx.closes)),
                Every(cx, "health", cx.sample_health, lambda: HEALTH_EVERY_S)]
    interrupted: KeyboardInterrupt | None = None
    quick = True
    try:
        try:
            for s in samplers:
                s.start()
            yield
            quick = False
        finally:
            try:
                for s in samplers:
                    s.halt.set()
                for s in samplers:
                    s.stop()
            except KeyboardInterrupt as e:
                interrupted, quick = e, True
            try:
                cleanup(cx, quick=quick)
            except KeyboardInterrupt as e:
                say(f"cleanup interrupted: cancel this run's jobs by hand (`lab list` in "
                    f"{cx.project})")
                interrupted = e
    finally:
        if guard is not None:
            guard.restore()
    if interrupted is not None:
        raise interrupted


def sleep_until(cx: Ctx, t: datetime, what: str) -> None:
    left = (t - cx.cluster_now()).total_seconds()
    if left > 60:
        say(f"waiting {left / 60:.1f} min for {what} ({t.isoformat(timespec='seconds')})")
    while (left := (t - cx.cluster_now()).total_seconds()) > 0:
        cx.sleep(min(left, 15.0))


def minute_ceil(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0) + timedelta(minutes=1)


def set_window(cx: Ctx, ranges: list[tuple[datetime, datetime]] | None, grace_s: int) -> None:
    """Rewrite the sandbox's schedule (UTC); ``None`` closes it (one hour, 12 h from now)."""
    if not cx.args.manage_schedule:
        raise Refused("the schedule is touched only with --manage-schedule")
    if not ranges:
        t = cx.cluster_now() + timedelta(hours=12)
        ranges = [(t, t + timedelta(hours=1))]
    text = ", ".join(f"{a.astimezone(UTC):%H:%M}-{b.astimezone(UTC):%H:%M}" for a, b in ranges)
    r, _ = cx.lab("openshift", "window", "set", text, "--tz", "UTC", "--gpus", SANDBOX_CAPS,
                  "--grace", f"{grace_s}s", timeout=300)
    if r.rc != 0:
        raise ClusterError(f"lab openshift window set failed: {first_line(r.err)}")
    cx.sink.write("window_set", ranges=text, grace_s=grace_s)


READ_ATTEMPTS, READ_EVERY_S = 5, 15.0


def retrying(cx: Ctx, what: str, fn: Callable[[], T]) -> T:
    """A read that one transient failure must not turn into a lost run: tried READ_ATTEMPTS
    times, READ_EVERY_S apart (a refusal is never retried)."""
    for k in range(1, READ_ATTEMPTS + 1):
        try:
            return fn()
        except (ClusterError, ValueError, IndexError, KeyError, TypeError) as e:
            if k == READ_ATTEMPTS:
                raise ClusterError(f"{what}: {e} (after {k} tries)") from None
            say(f"{what} failed ({e}); retrying")
            cx.sleep(READ_EVERY_S)
    raise AssertionError("unreachable")


def _show_window_once(cx: Ctx) -> Window:
    r, data = cx.lab("openshift", "window", "show", timeout=300)
    if r.rc != 0 or not isinstance(data, dict):
        raise ClusterError(f"lab openshift window show failed: {first_line(r.err)}")
    sched = data.get("schedule") or {}
    if not sched:
        raise Refused("lab-schedule is empty: the drill runs in the researcher's own windows")
    return Window(bool(data.get("open_now")), _dt(data.get("next_open")),
                  _dt(data.get("next_close")), int(sched.get("grace_s") or 600),
                  {str(k).upper(): int(v) for k, v in (sched.get("gpu_caps") or {}).items()})


def show_window(cx: Ctx) -> Window:
    return retrying(cx, "lab openshift window show", lambda: _show_window_once(cx))


def wait_open(cx: Ctx, need: timedelta) -> Window:
    """An open window with at least ``need`` (+ the minimum slice) left, waiting for one."""
    for _ in range(4):
        w = show_window(cx)
        slice_ = need + timedelta(seconds=w.grace_s + 600)
        if w.open_now and w.next_close and w.next_close - cx.cluster_now() >= slice_:
            return w
        if w.next_open is None:
            break
        sleep_until(cx, w.next_open + timedelta(seconds=30), "the next window")
    raise Refused(f"no window with {need} of room after the minimum slice")


def drill_target(cx: Ctx, lead: timedelta) -> tuple[Window, datetime]:
    """The first close at least ``lead`` away, and the time ``lead`` before it."""
    for _ in range(4):
        w = show_window(cx)
        if w.next_close is None:
            break
        if w.next_close - lead >= cx.cluster_now():
            return w, w.next_close - lead
        if w.next_open is None:
            break
        sleep_until(cx, w.next_open + timedelta(seconds=30), "the next window")
    raise Refused(f"no window close at least {lead} away")


def submit(cx: Ctx, sub: Sub) -> Submitted:
    args = ["submit", "--backend", "openshift", "-c", sub.command, "--timeout", sub.timeout,
            "--expires", sub.expires]
    for flag, value in (("--accelerators", sub.accelerators), ("--cpus", sub.cpus),
                        ("--memory", sub.memory)):
        if value:
            args += [flag, str(value)]
    t0 = time.monotonic()
    r, data = cx.lab(*args, timeout=SUBMIT_TIMEOUT_S)
    dt = time.monotonic() - t0
    job = data.get("job_id") if r.rc == 0 and isinstance(data, dict) else None
    job = job if isinstance(job, str) and JOB_ID.fullmatch(job) else None
    error = None if job else (data.get("error") if isinstance(data, dict) else None)
    if job:
        cx.add_job(job, sub)
    cx.sink.write("submit", job=job, fixture=sub.kind, rc=r.rc, s=round(dt, 2),
                  error=error)
    return Submitted(job, r.rc, error if isinstance(error, str) and error else None, dt)


def submit_many(cx: Ctx, subs: Sequence[Sub], parallel: int) -> list[Submitted]:
    return pmap(lambda s: submit(cx, s), list(subs), parallel)


def timed(cx: Ctx, op: str, *args: str) -> tuple[float, bool]:
    """(seconds, answered): status/list must exit 0 with JSON; one `lab wait` refresh exits 0
    or 1 (gave up at --timeout, as asked) with a parsed summary."""
    t0 = time.monotonic()
    r, data = cx.lab(op, *args, timeout=1800)
    dt = time.monotonic() - t0
    good = isinstance(data, dict) and (
        r.rc in (0, 1) and isinstance(data.get("jobs"), list) if op == "wait" else r.rc == 0)
    cx.sink.write("latency", op=op, s=round(dt, 3), rc=r.rc, ok=good)
    return dt, good


def logs(cx: Ctx, job: str) -> str:
    """The job's whole log; "" when three tries could not read it (a check then fails on it)."""
    for k in range(3):
        r, _ = cx.lab("logs", job, "--tail", "100000", timeout=300)
        if r.rc == 0:
            return r.out
        if k < 2:
            cx.sleep(READ_EVERY_S)
    return ""


def resume_check(cx: Ctx, job: str, need: int) -> dict[str, Any]:
    segs = resume_points(logs(cx, job))
    ok, why = resume_ok(segs, need)
    return {"ok": ok, "why": why, "starts": [s["start"] for s in segs],
            "saved": [s["saved"] for s in segs]}


def delete_controller(cx: Ctx) -> tuple[int, int]:
    """Delete the controller's pod(s): (kubectl's rc, the pods it says it deleted)."""
    r = cx.kubectl("delete", "pod", "-l", "app=lab-controller", "--wait=false")
    n = r.out.count(" deleted") if r.rc == 0 else 0
    cx.planned_restarts += n
    cx.sink.write("chaos", action="delete_controller_pod", rc=r.rc, pods=n)
    return r.rc, n


def outcomes(cx: Ctx, expect: Mapping[str, tuple[tuple[str, ...], str | None]],
             resume_kinds: frozenset[str] = frozenset(),
             skip: frozenset[str] | set[str] = frozenset()) -> list[dict[str, Any]]:
    out = []
    for j, info in cx.jobs.items():
        if j in skip:
            continue
        states, reason = expect[info["kind"]]
        rec = cx.final_records.get(j) or {}
        o: dict[str, Any] = {"job": j, "kind": info["kind"],
                             "state": cx.final_states.get(j) or rec.get("state"),
                             "expected": list(states), "reason_has": reason,
                             "end_reason": rec.get("end_reason")}
        segs = int(rec.get("segments") or 0)
        if info["kind"] in resume_kinds and segs >= 2:
            o["resume"] = resume_check(cx, j, 1)
        out.append(o)
    return out


def ended_criteria(cx: Ctx, expect: Mapping[str, tuple[tuple[str, ...], str | None]],
                   resume_kinds: frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """P3 over the jobs that ended on their own, and ``all_jobs_finished`` (R20): FAIL for any
    job still running or queued at the end, which the cleanup cancelled -- a capacity shortfall,
    reported as one, never read as a wrong outcome in P3. Records unreadable at the end: every
    job is judged, and all_jobs_finished FAILs as unknown."""
    left = cx.unfinished
    judged = outcomes(cx, expect, resume_kinds, skip=set(left or ()))
    return [p3_criterion(judged), criterion(
        "all_jobs_finished", left == [],
        {"jobs": len(cx.jobs), "ended": len(judged),
         "unfinished": None if left is None else len(left), "unfinished_ids": (left or [])[:20],
         **({"error": "the job records were unreadable at the end"} if left is None else {})},
        "every job ended on its own by the end (one that did not is a capacity shortfall: "
        "cancelled by the cleanup, left out of P3)")]


def counter_cmd(n: int) -> str:
    return f"COUNT_TO={n} uv run python experiments/counter.py"


def ran_in(samples: list[dict[str, Any]]) -> set[str]:
    return {str(p["job"]) for s in samples for p in s.get("pods") or []
            if p.get("phase") == "Running" and p.get("job")}


# ---------------------------------------------------------------- scenarios


def preflight(cx: Ctx) -> int:
    """Busy check, schedule backup, controller at HEAD, `lab doctor` ok."""
    crit: list[dict[str, Any]] = []
    try:
        refuse_if_busy(cx)
    except Refused as e:
        crit.append(criterion("not_busy", False, str(e), "no live lab work in the namespace"))
        cx.finish(crit)
        raise
    crit.append(criterion("not_busy", True, "no live lab work", "no live lab work"))
    try:  # the original schedule, never over a scenario's unconfirmed restore
        refuse_if_unrestored(cx.out)
        saved = ScheduleGuard(cx).read()
        cx.out.mkdir(parents=True, exist_ok=True)
        (cx.out / "schedule-backup.json").write_text(
            json.dumps(saved or {"absent": True}, indent=1) + "\n")
        crit.append(criterion("schedule_backed_up", True, "absent" if saved is None else "saved",
                              "readable, and no scenario's restore left unconfirmed"))
    except (Refused, ClusterError, ValueError) as e:
        crit.append(criterion("schedule_backed_up", False, str(e),
                              "readable, and no scenario's restore left unconfirmed"))
    meta = ensure_project(cx, torch=False)
    try:
        installed = cx.exec_py(RECORD_PY)
        h = cx.exec_py(HEALTH_PY)
    except (ClusterError, ValueError, IndexError) as e:
        installed, h = {}, {"status": None, "error": str(e)}
    body = h.get("body") if isinstance(h.get("body"), dict) else {}
    fields = [f for f in HEALTH_FIELDS if f in body]
    head = installed.get("digest") == meta.get("record_digest")
    # The project's wheel is HEAD only while this checkout has not moved on since it was built.
    now_head = cx.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"], timeout=30)
    fresh = now_head.rc != 0 or now_head.out.strip() == meta.get("repo_head")
    at_head = (head and fresh and h.get("status") == 200
               and len(fields) == len(HEALTH_FIELDS))
    if not fresh:
        say(f"the scratch project's wheel was built at {meta.get('repo_head')}, this checkout is "
            f"at {now_head.out.strip()}: remove {cx.project} to rebuild it, then re-run setup")
    crit.append(criterion("controller_at_head", at_head, {
        "installed_lab_is_this_wheel": head, "project_wheel_is_checkout_head": fresh,
        "installs_found": installed.get("found"),
        "healthz_status": h.get("status"), "healthz_fields": fields,
        "lab_version": body.get("lab_version"), "repo_head": meta.get("repo_head"),
        "repo_dirty": meta.get("repo_dirty")}, "the controller runs the HEAD wheel; /healthz "
        "carries " + ", ".join(HEALTH_FIELDS)))
    if not at_head:
        say(f"the controller is not at HEAD: from {cx.project} run `LAB_OCP_CONTEXT="
            f"{cx.target.context} uv run --no-sync lab openshift setup --lab-wheel "
            f"wheels/{meta.get('wheel')}` (plus your usual --storage-class), then re-run")
    window = (f"measured to within +-{AT_CLOSE_WITHIN_S:g} s and at most {MAX_SKEW_S:g} s off "
              "(every scenario measures it again and stamps its samples on the cluster's clock)")
    try:
        m = measure_skew(cx)
        crit.append(criterion("clock_skew", m["uncertainty_s"] <= AT_CLOSE_WITHIN_S
                              and abs(m["skew_s"]) <= MAX_SKEW_S, m, window))
    except ClusterError as e:
        crit.append(criterion("clock_skew", False, str(e), window))
    args = ["doctor", "--cloud", "openshift", "--json"]
    if cx.args.gpu_model:
        args += ["--gpu", f"{cx.args.gpu_model}:1"]
    r, data = cx.lab(*args, timeout=900)
    checks = data.get("checks") if isinstance(data, dict) else None
    crit.append(criterion("doctor_ok", r.rc == 0 and isinstance(data, dict) and bool(data.get(
        "ok")), {c.get("name"): c.get("status") for c in checks or []} or {"rc": r.rc},
        "no failing check"))
    return cx.finish(crit)


def s1_queue_scale(cx: Ctx) -> int:
    """S1: window closed, 300 counter jobs from 8 parallel submitters; tick and RSS at 300
    queued, `lab status`/`list` latency x10, one `lab wait` refresh over all; then cancel + gc."""
    ensure_project(cx, torch=False)
    lat: dict[str, list[tuple[float, bool]]] = {"status": [], "list": [], "wait": []}
    ids: list[str] = []
    span: list[datetime] = []
    with session(cx, manage=True):
        set_window(cx, None, 120)
        t0 = time.monotonic()
        res = submit_many(cx, [Sub("counter", counter_cmd(120), cpus=1)] * 300, parallel=8)
        minutes = max((time.monotonic() - t0) / 60, 1e-9)
        ids = [s.job for s in res if s.job]
        cx.notes["submits"] = {"accepted": len(ids), "failed": len(res) - len(ids),
                               "per_minute": round(len(ids) / minutes, 1)}
        span.append(cx.cluster_now())  # the clock the health samples carry
        cx.sleep(90)  # three ticks at a full queue before the reads
        for j in random.Random(cx.args.seed).sample(ids, min(10, len(ids))):
            lat["status"].append(timed(cx, "status", j))
        for _ in range(10):
            lat["list"].append(timed(cx, "list"))
        if ids:
            lat["wait"].append(timed(cx, "wait", "--timeout", "1", "--interval", "1", *ids))
        span.append(cx.cluster_now())
    health = cx.sink.of("health", span[0], span[1]) if len(span) == 2 else []
    cx.notes["calibration"] = calibrate(health, queued=len(ids))
    return cx.finish([p5_criterion(health, cx.sink.of("pods"), cx.planned_restarts),
                      p6_criterion(lat, len(ids))])


S2_JOBS, S2_COUNT_TO, S2_GRACE_S = 60, 1200, 120


def s2_open_storm(cx: Ctx) -> int:
    """S2: 60 uncapped CPU jobs meet a 3-CPU quota at a window's open (20 min, grace 120 s);
    the ones that never got a pod are cancelled before a second window, where the paused ones
    must resume and finish."""
    ensure_project(cx, torch=False)
    with session(cx, manage=True):
        set_window(cx, None, S2_GRACE_S)
        res = submit_many(cx, [Sub("counter", counter_cmd(S2_COUNT_TO))] * S2_JOBS, parallel=8)
        o1 = minute_ceil(cx.cluster_now() + timedelta(minutes=1))
        c1 = o1 + timedelta(minutes=20)
        o2, c2 = c1 + timedelta(minutes=3), c1 + timedelta(minutes=16)
        cx.closes[:] = [(c1, S2_GRACE_S), (c2, S2_GRACE_S)]
        set_window(cx, [(o1, c1), (o2, c2)], S2_GRACE_S)
        sleep_until(cx, c1 + timedelta(seconds=70), "the first close")
        ran = ran_in(cx.sink.of("pods", o1, c1)) & set(cx.jobs)
        never = [j for j in cx.jobs if j not in ran]
        cx.notes["window1"] = {"ran": len(ran), "never_started": len(never)}
        cancel_all(cx, never)
        sleep_until(cx, c2 + timedelta(seconds=70), "the second close")
    expect = {"ran": (("succeeded",), None), "never": (("cancelled",), None)}
    for j in cx.jobs:
        cx.jobs[j]["kind"] = "ran" if j in ran else "never"
    storm = cx.sink.of("health", o1, c1 + timedelta(seconds=60))
    return cx.finish([submits_criterion("S2-submits", res, S2_JOBS),
                      p1_criterion(cx.sink.lines, cx.closes),
                      p5_criterion(storm, cx.sink.of("pods", o1, c1 + timedelta(seconds=60)),
                                   cx.planned_restarts),
                      p3_criterion(outcomes(cx, expect, frozenset({"ran"}))),
                      p4_criterion(cx.final_records, list(cx.jobs))])


#: S3's jobs per 6 h of soak (R20: the count scales with --soak-hours, :func:`s3_kinds`).
S3_JOBS_PER_6H, S3_WINDOW_MIN, S3_EVERY_MIN, S3_GRACE_S = 20, 25, 40, 120
S3_MIX = (("counter", 0.4), ("ckpt_speed", 0.2), ("ignore_term", 0.1), ("oom", 0.1),
          ("many_metrics", 0.1), ("exit1", 0.1))
S3_CMD = {"counter": counter_cmd(1500),
          "ckpt_speed": "CKPT_MB=512 uv run python experiments/ckpt_speed.py",
          "ignore_term": "uv run python experiments/ignore_term.py",
          "oom": "uv run python experiments/oom.py",
          "many_metrics": "uv run python experiments/many_metrics.py 30000",
          "exit1": "uv run python -c 'import sys; sys.exit(1)'"}
#: Each kind's expected end (state, a phrase its end reason carries): ignore_term never saves, so
#: the runaway guard fails it after two windows; oom is read as out of memory, not "pod lost".
S3_EXPECT: dict[str, tuple[tuple[str, ...], str | None]] = {
    "counter": (("succeeded",), None), "ckpt_speed": (("succeeded",), None),
    "many_metrics": (("succeeded",), None), "oom": (("failed",), "out of memory"),
    "exit1": (("failed",), None), "ignore_term": (("failed",), "no checkpoint")}


def s3_kinds(hours: float) -> list[str]:
    """S3's workload for a soak of ``hours``: round(20 x hours / 6) jobs in S3_MIX's proportions,
    every kind at least once (R20). 20 jobs fill 6 h of windows; at 3 h they outran the 3-CPU
    quota's capacity, and the cleanup's cancels at the end read as wrong outcomes."""
    n = round(S3_JOBS_PER_6H * hours / 6)
    return [k for k, share in S3_MIX for _ in range(max(1, round(n * share)))]


def s3_chaos_soak(cx: Ctx) -> int:
    """S3: windows of 25 min every 40 min (grace 120 s) for --soak-hours, a mixed workload, and
    the controller pod deleted every 45 +- 15 min, twice just before a close - grace."""
    ensure_project(cx, torch=False)
    rng = random.Random(cx.args.seed)
    kinds = s3_kinds(cx.args.soak_hours)
    rng.shuffle(kinds)
    with session(cx, manage=True):
        set_window(cx, None, S3_GRACE_S)
        res = submit_many(cx, [Sub(k, S3_CMD[k], timeout="6h") for k in kinds], parallel=8)
        start = minute_ceil(cx.cluster_now() + timedelta(minutes=1))
        n = max(1, int(cx.args.soak_hours * 60 // S3_EVERY_MIN))
        wins = [(start + timedelta(minutes=S3_EVERY_MIN * k),
                 start + timedelta(minutes=S3_EVERY_MIN * k + S3_WINDOW_MIN)) for k in range(n)]
        end = wins[-1][1] + timedelta(minutes=2)
        cx.closes[:] = [(c, S3_GRACE_S) for _, c in wins]
        set_window(cx, wins, S3_GRACE_S)
        plan = chaos_times(start, end, [c - timedelta(seconds=S3_GRACE_S) for _, c in wins], rng)
        cx.notes["chaos_plan"] = [t.isoformat() for t in plan]
        while cx.cluster_now() < end:
            due = [t for t in plan if t <= cx.cluster_now()]
            for t in due:
                plan.remove(t)
                delete_controller(cx)
            try:
                recs = cx.records()
                if cx.jobs and all((recs.get(j) or {}).get("state") in TERMINAL
                                   for j in cx.jobs):
                    break
            except (ClusterError, ValueError, IndexError):
                pass  # the controller may be the pod we just deleted
            cx.sleep(min(60.0, max(1.0, ((plan[0] if plan else end) - cx.cluster_now())
                                   .total_seconds())))
        cx.notes["controller_deletions"] = cx.planned_restarts
    seen = [c for c in cx.closes if c[0] + timedelta(seconds=DENSE_AFTER_S) <= cx.cluster_now()]
    outages = [(t, t + CONTROLLER_RESTART_ALLOWANCE) for t in
               (_at(x) for x in cx.sink.of("chaos") if x.get("rc") == 0)]
    return cx.finish([submits_criterion("S3-submits", res, len(kinds)),
                      p1_criterion(cx.sink.lines, seen, excused=outages),
                      *ended_criteria(cx, S3_EXPECT, frozenset({"counter"})),
                      p4_criterion(cx.final_records, list(cx.jobs)),
                      p5_criterion(cx.sink.of("health"), cx.sink.of("pods"),
                                   cx.planned_restarts)])


S4_JOBS, S4_WAITS = 32, 4


def s4_laptop_concurrency(cx: Ctx) -> int:
    """S4: 32 parallel submits, then 4 concurrent `lab wait`s over all 32; mid-wait the
    controller pod is deleted -- the far end of every open tunnel (lab's port-forward lives in
    the `lab` process itself: there is no separate local tunnel process to kill)."""
    ensure_project(cx, torch=False)
    results: list[tuple[int, Any]] = []
    ids: list[str] = []
    tunnel: dict[str, Any] = {"waits_running_at_delete": 0, "of": S4_WAITS,
                              "controller_pods_deleted": 0}
    with session(cx, manage=True):
        o = cx.cluster_now().replace(second=0, microsecond=0) - timedelta(minutes=1)
        cx.closes[:] = [(o + timedelta(minutes=31), 120)]
        set_window(cx, [(o, o + timedelta(minutes=31))], 120)
        res = submit_many(cx, [Sub("counter", counter_cmd(30))] * S4_JOBS, parallel=S4_JOBS)
        ids = [s.job for s in res if s.job]

        def one_wait(k: int) -> tuple[int, Any]:
            r, data = cx.lab("wait", "--timeout", "1200", "--interval", "5", *ids, timeout=2400)
            return r.rc, data

        ex = ThreadPoolExecutor(max_workers=S4_WAITS)
        try:
            futures = [ex.submit(one_wait, k) for k in range(S4_WAITS)] if ids else []
            cx.sleep(120)
            running = sum(1 for f in futures if not f.done())
            tunnel["waits_running_at_delete"] = running
            if running:
                tunnel["delete_rc"], tunnel["controller_pods_deleted"] = delete_controller(cx)
            cx.notes["tunnels_broken_mid_wait"] = tunnel
            results = [f.result() for f in futures]
        finally:
            ex.shutdown(wait=True, cancel_futures=True)
    views = [{j.get("job_id"): j.get("state") for j in d.get("jobs") or []}
             if isinstance(d, dict) else None for _, d in results]
    accepted = sum(1 for s in res if s.job)
    clear = sum(1 for s in res if not s.job and s.error)
    cover = [v is not None and set(ids) <= set(v) for v in views]
    return cx.finish([
        criterion("S4-submits", accepted + clear == len(res) and accepted > 0,
                  {"accepted": accepted, "refused_clearly": clear,
                   "unclear": len(res) - accepted - clear}, "each accepted or a clear error"),
        criterion("S4-waits-agree", len(views) == S4_WAITS and all(cover) and all(
            v == views[0] for v in views),
                  {"waits": len(views), "accepted": len(ids),
                   "views_missing_jobs": sum(1 for c in cover if not c),
                   "distinct_views": len({json.dumps(v, sort_keys=True) for v in views})},
                  "every wait reports every accepted job, and the same state for each"),
        criterion("S4-tunnels-broken", tunnel["waits_running_at_delete"] == S4_WAITS
                  and tunnel["controller_pods_deleted"] > 0, tunnel,
                  "the controller pod deleted while every wait still ran (else the broken "
                  "tunnel was not exercised)"),
        criterion("S4-exit-codes", bool(results) and all(rc == expected_exit(d)
                                                          for rc, d in results),
                  [{"rc": rc, "expected": expected_exit(d)} for rc, d in results],
                  "exit code per lab wait's contract (3 > 6 > 4 > 1 > 0)")])


def need_gpu(cx: Ctx, *, cap: bool = False) -> str:
    if not cx.args.gpu_model or (cap and not cx.args.cap):
        raise Refused(f"{cx.name} needs --gpu-model" + (" and --cap" if cap else ""))
    return str(cx.args.gpu_model).upper()


#: GPU time a segment holds outside the entrypoint's running time, which is all --timeout counts:
#: the first segment builds the job's venv on the volume, a resumed one reuses it. Planning
#: numbers, used only when neither --setup-min nor H2's measurement (DIR/h2-cold-start) gives
#: them (:func:`setup_minutes`); the budget line says which it used.
SETUP_FIRST_MIN, SETUP_RESUME_MIN = 3.0, 1.0
#: The wrapper's TIMEOUT_KILL_AFTER_S (src/lab/openshift/wrapper.py; a test pins it): once a job's
#: --timeout fires, its process gets this long before the SIGKILL. Once per job.
KILL_AFTER_MIN = 0.5
#: A segment starts only with grace + 10 min of its window left; the submit and a controller tick
#: come first, so a drill submits this much earlier still.
SUBMIT_MARGIN_MIN = 2.0
H3_LEAD_MIN, H3_RESUME_MIN, H3_YOUNGER_MIN = 45.0, 10.0, 10.0
#: H4's running time past the lead. Its second segment still gets more than this: the first one
#: cannot use the lead's submit margin or its own setup (59 GPU-min at grace 600, under 60).
H4_RESUME_MIN = 3.0
#: --expires: this long after the next window opens, so no job of a drill can start a third
#: segment (or, never started, start at all) if the runner dies across the gap.
EXPIRES_AFTER_OPEN = {"h3-close-drill": timedelta(minutes=40), "h4-ddp": timedelta(minutes=25),
                      "h5-uncooperative": timedelta(minutes=30)}


def drill_budget(name: str, grace_s: int, cap: int = 0,
                 setup: tuple[float, float] = (SETUP_FIRST_MIN, SETUP_RESUME_MIN)
                 ) -> dict[str, Any]:
    """R13: a drill's worst case in GPU-minutes if the runner dies right after submitting, and
    its budget -- H3 C x 75 (plan), H4 2 GPUs x 30 min (plan), H5 1 GPU x 30 min (R13). A job's
    GPU time is at most its --timeout (running time), plus the wrapper's kill-after once that
    fires, plus each segment's ``setup`` (first, resumed) minutes; --expires caps it at two
    segments. H3's younger C never run while the runner lives (the cap is full); with it dead,
    each can take a slot an oldest job's timeout frees, for its own timeout."""
    lead = grace_s / 60 + 10 + SUBMIT_MARGIN_MIN
    first, resume = setup
    two_setups = first + resume
    counted = {"setup_min": [first, resume], "kill_after_min": KILL_AFTER_MIN}
    if name == "h3-close-drill":
        oldest = H3_LEAD_MIN + H3_RESUME_MIN
        worst = cap * ((oldest + two_setups + KILL_AFTER_MIN)
                       + (H3_YOUNGER_MIN + first + KILL_AFTER_MIN))
        return {"worst_gpu_min": worst, "budget_gpu_min": 75.0 * cap,
                "budget": f"C x 75 GPU-min (plan), C={cap}", "lead_min": H3_LEAD_MIN,
                "timeout_min": {"oldest": oldest, "younger": H3_YOUNGER_MIN}, **counted}
    if name == "h4-ddp":
        t = lead + H4_RESUME_MIN
        return {"worst_gpu_min": 2 * (t + two_setups + KILL_AFTER_MIN), "budget_gpu_min": 60.0,
                "budget": "2 GPUs x 30 min (plan)", "lead_min": lead, "timeout_min": {"job": t},
                **counted}
    if name == "h5-uncooperative":
        return {"worst_gpu_min": 1 * (lead + two_setups + KILL_AFTER_MIN), "budget_gpu_min": 30.0,
                "budget": "1 GPU x 30 min (R13)", "lead_min": lead, "timeout_min": {"job": lead},
                **counted}
    return {"worst_gpu_min": 0.0, "budget_gpu_min": 0.0, "budget": "CPU pods only"}


def setup_minutes(cx: Ctx) -> tuple[tuple[float, float], str]:
    """The (first, resumed) segment setup minutes a GPU drill's budget counts, and where they
    came from: --setup-min; else H2's measured cold and warm starts (DIR/h2-cold-start, rounded
    up to 0.1 min; a CPU pod's, and from submit, so they include a controller tick; not a cold
    number H2 itself marked ``cache: warm``); else the planning SETUP_FIRST_MIN/SETUP_RESUME_MIN."""
    if cx.args.setup_min is not None:
        first, resume = cx.args.setup_min
        return (float(first), float(resume)), "--setup-min"
    planning = (SETUP_FIRST_MIN, SETUP_RESUME_MIN)
    path, shown = cx.out / "h2-cold-start" / "summary.json", "DIR/h2-cold-start/summary.json"
    if not path.exists():
        return planning, f"planning default: no {shown} yet"
    try:
        crit = {c.get("id"): c for c in json.loads(path.read_text()).get("criteria") or []}
        cold, warm = (float(crit[k]["measured"]["to_first_line_s"])
                      for k in ("H2-cold", "H2-warm"))
        if crit["H2-cold"]["measured"].get("cache") == "warm":
            cold = warm = math.nan  # not a cold start: it would understate every first segment
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        cold = warm = math.nan
    if not (math.isfinite(cold) and math.isfinite(warm) and cold > 0 and warm > 0):
        return planning, f"planning default: {shown} has no usable H2 measurement"
    return (math.ceil(cold / 6) / 10, math.ceil(warm / 6) / 10), f"measured by H2, {shown}"


def budget_gate(cx: Ctx, b: dict[str, Any], grace_s: int | None = None,
                setup_source: str | None = None) -> None:
    """Print the drill's worst case and budget line before it acts; refuse unless the worst case
    is strictly under the budget -- one at exactly the budget leaves no margin for what the
    formula does not count."""
    at = "" if grace_s is None else f" at grace {grace_s}s"
    setup = b.get("setup_min")
    how = "" if not setup else (
        f"; setup assumed {setup[0]:g}+{setup[1]:g} min per job ({setup_source}), plus the "
        f"wrapper's {KILL_AFTER_MIN * 60:g} s kill-after")
    say(f"{cx.name}: worst case {b['worst_gpu_min']:g} GPU-min if this runner dies{at}; "
        f"budget {b['budget_gpu_min']:g} ({b['budget']}){how}")
    cx.notes["gpu_budget"] = {**b, "grace_s": grace_s, "setup_source": setup_source}
    if b["worst_gpu_min"] > 0 and b["worst_gpu_min"] >= b["budget_gpu_min"] - 1e-9:
        raise Refused(f"{cx.name} cannot fit its budget{at}: worst case "
                      f"{b['worst_gpu_min']:g} >= {b['budget_gpu_min']:g} GPU-min (it must be "
                      "under it)")


def need_close(w: Window) -> datetime:
    if w.next_close is None:
        raise ClusterError("no window close ahead")
    return w.next_close


def drill_expires(cx: Ctx, close: datetime) -> str:
    """--expires for a drill's jobs: a while after the window that follows ``close`` opens. The
    drill's window must be open at submit, so the schedule names that next window."""
    w = show_window(cx)
    if not w.open_now or w.next_close != close or w.next_open is None:
        raise Refused("the drill's window must be open when it submits, with a next window "
                      "after it (a window shorter than the drill's lead cannot be used)")
    return (w.next_open + EXPIRES_AFTER_OPEN[cx.name]).isoformat()


def _minutes(m: float) -> str:
    return f"{max(1, math.floor(m))}m"


_CKPT = re.compile(r"wrote (\d+) MiB checkpoint in ([\d.]+) s")


def h1_ckpt(cx: Ctx) -> int:
    """H1 (CPU pod): ckpt_speed.py at the researcher's checkpoint size, 3 runs; pass when the
    median save x 2 fits in the grace."""
    if not cx.args.ckpt_mb:
        raise Refused("h1-ckpt needs --ckpt-mb (the researcher's real checkpoint size)")
    ensure_project(cx, torch=False)
    saves: list[float] = []
    grace = 0
    with session(cx, manage=False):
        budget_gate(cx, drill_budget(cx.name, 0))
        w = wait_open(cx, timedelta(minutes=30))
        grace = w.grace_s
        for _ in range(3):
            s = submit(cx, Sub("ckpt_speed", f"CKPT_MB={cx.args.ckpt_mb} uv run python "
                               "experiments/ckpt_speed.py", memory="4", timeout="1h"))
            if s.job is None:
                break
            wait_jobs(cx, [s.job], 3600)
            if m := _CKPT.search(logs(cx, s.job)):
                saves.append(float(m[2]))
    median = statistics.median(saves) if saves else None
    ok = len(saves) == 3 and median is not None and median * 2 <= grace
    return cx.finish([
        criterion("H1", ok, {"ckpt_mb": cx.args.ckpt_mb, "save_s": saves, "median_save_s": median,
                             "grace_s": grace, "grace_needed_s": None if median is None
                             else math.ceil(median * 2)}, "median save x 2 <= grace"),
        p4_criterion(cx.final_records, list(cx.jobs))])


_BOOT = re.compile(r"gpu_train boot wall=([\d.]+)")
_TORCH = re.compile(r"gpu_train torch imported in ([\d.]+) s")
#: uv's own stderr, which the segment wrapper merges into the job's log (stderr=STDOUT, teed to
#: logs.txt). A fetch of torch into the cache prints ``Downloading torch`` (progress) and/or
#: ``Downloaded torch``; an install from a warm cache prints only ``Installed N package(s)``.
#: ``Prepared N package(s)`` is no evidence either way (R37): the project's own path wheel is
#: rebuilt at each HEAD, so it shows over a warm torch cache too.
_UV_FETCHED = re.compile(r"Download(?:ing|ed) torch\b(?![-_.\w])")
_UV_PREPARED = re.compile(r"Prepared \d+ packages?")
_UV_INSTALLED = re.compile(r"Installed \d+ packages?")
#: H2-cold's threshold: what ``cache`` means and which values pass.
H2_COLD_THRESHOLD = ("reported, and from a cold uv cache (cache is not 'warm'; 'cold' only from "
                     "torch's own fetch lines, 'Downloading torch'/'Downloaded torch'; 'unknown' "
                     "-- a bare 'Prepared N packages', which the project's path wheel rebuilt at "
                     "each HEAD prints too, or no uv lines -- passes)")


def uv_cache_state(text: str) -> str:
    """``cold`` if the log shows uv fetching torch itself into the cache; ``warm`` if it shows an
    install and nothing prepared; else ``unknown`` -- a bare ``Prepared N packages`` (possibly
    only the project's own wheel) or no uv lines."""
    if _UV_FETCHED.search(text):
        return "cold"
    if _UV_PREPARED.search(text):
        return "unknown"
    return "warm" if _UV_INSTALLED.search(text) else "unknown"


def h2_cold_start(cx: Ctx) -> int:
    """H2 (CPU pod): a torch project's first segment (image pull + `uv sync` of torch onto the
    volume) from submit, in an open window, to the entrypoint's first line; then a warm one."""
    ensure_project(cx, torch=True)
    got: dict[str, dict[str, Any]] = {}
    with session(cx, manage=False):
        budget_gate(cx, drill_budget(cx.name, 0))
        wait_open(cx, timedelta(minutes=45))
        for label in ("cold", "warm"):
            s = submit(cx, Sub("gpu_train_cpu", "uv run python experiments/gpu_train.py "
                               "device=cpu steps=1", memory="8", timeout="1h"))
            ref = cx.cluster_now()
            if s.job is None:
                break
            wait_jobs(cx, [s.job], 3600)
            text = logs(cx, s.job)
            boot, imp = _BOOT.search(text), _TORCH.search(text)
            got[label] = {"to_first_line_s": round(float(boot[1]) - ref.timestamp(), 1)
                          if boot else None, "torch_import_s": float(imp[1]) if imp else None,
                          "cache": uv_cache_state(text)}
    if (got.get("cold") or {}).get("cache") == "warm":
        say("H2-cold is not a cold start: uv found torch already in the cache. Clear the lab "
            "volume's uv cache (e.g. `uv cache clean` in the controller pod, whose UV_CACHE_DIR "
            "is the volume's cache), then rerun h2-cold-start")
    cx.notes["reference"] = "submit accepted, window already open (includes a controller tick)"
    return cx.finish([
        criterion("H2-cold", (got.get("cold") or {}).get("to_first_line_s") is not None
                  and (got.get("cold") or {}).get("cache") != "warm", got.get("cold"),
                  H2_COLD_THRESHOLD),
        criterion("H2-warm", (got.get("warm") or {}).get("to_first_line_s") is not None,
                  got.get("warm"), "reported (comes out of every window's useful time)")])


#: Checkpoints every 60 s of training (and at the stop), never per N steps: an H100 does 200 steps
#: of the default model in well under a second, which would stream ~1 TB a job onto the volume.
GPU_TRAIN_CMD = "uv run python experiments/gpu_train.py steps=1000000 ckpt_every_s=60"
#: torchrun turns a worker's exit 75 into its own failure: gpu_train leaves a marker instead.
DDP_CMD = ('rm -f "$LAB_CHECKPOINT_DIR/.paused"; uv run torchrun --standalone --nproc_per_node 2 '
           'experiments/gpu_train.py steps=1000000 ckpt_every_s=60; rc=$?; '
           '[ -f "$LAB_CHECKPOINT_DIR/.paused" ] && exit 75; exit $rc')


def _resumed(cx: Ctx, ids: Sequence[str], within: timedelta) -> dict[str, dict[str, Any]]:
    """Poll until every job in ``ids`` is on segment 2 and has logged a step there."""
    end, out = cx.now() + within, {}
    while cx.now() < end:
        try:
            recs = cx.records()
        except (ClusterError, ValueError, IndexError):
            recs = {}
        for j in ids:
            if j not in out and int((recs.get(j) or {}).get("segments") or 0) >= 2:
                text = logs(cx, j)
                tail = text[text.rfind("gpu_train start step="):] if "resume=True" in text else ""
                if "gpu_train step=" in tail:
                    out[j] = {"resume": resume_check(cx, j, 2), "log": text}
        if len(out) == len(ids):
            break
        cx.sleep(30)
    return out


def h3_oldest_first(samples: list[dict[str, Any]], open2: datetime | None,
                    oldest: Sequence[str], c: int) -> dict[str, Any]:
    """H3-oldest-first: in the next window the first jobs seen holding GPUs are exactly the
    oldest C. Judged only from samples before any oldest job can reach its --timeout: its first
    segment ran at most H3_LEAD_MIN of its H3_LEAD_MIN + H3_RESUME_MIN, so none can time out
    before ``open2`` + H3_RESUME_MIN -- after that, a younger job on a freed GPU is the queue
    working (m-5.8), not a breach."""
    until = open2 + timedelta(minutes=H3_RESUME_MIN) if open2 else None
    order: list[str] = []
    if open2 is not None and until is not None:
        span = sorted((x for x in samples if x.get("kind") == "pods"
                       and open2 <= _at(x) < until), key=_at)
        for x in span:
            for p in x.get("pods") or []:
                if p.get("gpus") and p.get("job") not in order:
                    order.append(str(p.get("job")))
    return criterion("H3-oldest-first", bool(order) and set(order[:c]) == set(oldest)
                     and len(order) == c,
                     {"first_with_gpus": order[: 2 * c],
                      "judged_until": until.isoformat() if until else None},
                     "next window, before any oldest job can time out: only the oldest C get "
                     "GPUs")


LAB_GPU_DEFAULT = "lab default (4 CPUs, 16Gi per GPU)"


def gpu_pod_sizing(cx: Ctx, gpus: int) -> dict[str, Any]:
    """``Sub`` kwargs sizing a GPU drill's pod: the per-GPU --gpu-cpus/--gpu-memory x ``gpus``,
    or None for each flag not given (lab's own default). Records what was asked in the notes."""
    per_cpu, per_mem = cx.args.gpu_cpus, cx.args.gpu_memory
    cx.notes["gpu_pod_resources"] = (
        {"cpus_per_gpu": per_cpu, "memory_gib_per_gpu": per_mem}
        if per_cpu is not None or per_mem is not None else LAB_GPU_DEFAULT)
    return {"cpus": None if per_cpu is None else per_cpu * gpus,
            "memory": None if per_mem is None else str(per_mem * gpus)}


def h3_close_drill(cx: Ctx) -> int:
    """H3: 2C one-GPU gpu_train jobs 45 min before a close. P2 every sample, P1 at the close,
    the oldest C paused with saved progress, and resumed first at >= the saved step next window."""
    model, c = need_gpu(cx, cap=True), int(cx.args.cap)
    ensure_project(cx, torch=True)
    oldest: list[str] = []
    paused: dict[str, Any] = {}
    resumed: dict[str, dict[str, Any]] = {}
    open2: datetime | None = None
    with session(cx, manage=False):
        w = show_window(cx)
        if w.caps.get(model) != c:
            raise Refused(f"the schedule caps {model} at {w.caps.get(model)}, not --cap {c}")
        setup, source = setup_minutes(cx)
        b = drill_budget(cx.name, w.grace_s, c, setup)
        budget_gate(cx, b, w.grace_s, source)
        w, target = drill_target(cx, timedelta(minutes=H3_LEAD_MIN))
        close = need_close(w)
        cx.caps, cx.closes[:] = w.caps, [(close, w.grace_s)]
        sleep_until(cx, target, "45 min before the close")
        expires = drill_expires(cx, close)
        for k in range(2 * c):  # one at a time: submit order is age
            t = b["timeout_min"]["oldest" if k < c else "younger"]
            submit(cx, Sub("gpu_train", GPU_TRAIN_CMD, accelerators=f"{model}:1",
                           timeout=_minutes(t), expires=expires, **gpu_pod_sizing(cx, 1)))
            if k == c - 1 and len(cx.jobs) < c:
                raise ClusterError(f"only {len(cx.jobs)} of the oldest {c} jobs were accepted")
        oldest = list(cx.jobs)[:c]
        sleep_until(cx, close + timedelta(seconds=90), "the close")
        recs = retrying(cx, "reading the job records", cx.records)
        for j in oldest:
            segs = resume_points(logs(cx, j))
            paused[j] = {"state": (recs.get(j) or {}).get("state"),
                         "saved": segs[-1]["saved"] if segs else None}
        open2 = show_window(cx).next_open
        if open2 is None:
            raise ClusterError("no next window to resume in")
        sleep_until(cx, open2, "the next window")
        resumed = _resumed(cx, oldest, timedelta(minutes=30))
    return cx.finish([
        p1_criterion(cx.sink.lines, cx.closes),
        p2_criterion(cx.sink.lines, cx.caps or {}, require_gpu=True),
        criterion("H3-paused", bool(paused) and all(v["state"] == "paused" and v["saved"]
                                                    for v in paused.values()),
                  paused, "the oldest C paused at the close with a saved step"),
        h3_oldest_first(cx.sink.lines, open2, oldest, c),
        criterion("H3-resume", len(resumed) == c and all(v["resume"]["ok"]
                                                         for v in resumed.values()),
                  {j: v["resume"] for j, v in resumed.items()}, "resumed at >= the saved step"),
        p4_criterion(cx.final_records, list(cx.jobs))])


_NCCL_BAD = re.compile(r"bus error|ncclSystemError|ncclUnhandledCudaError|unhandled system "
                       r"error|ChildFailedError", re.I)


def h4_ddp(cx: Ctx) -> int:
    """H4: a 2-GPU torchrun job through one close and resume: P1, P3, and NCCL over /dev/shm
    (no bus error; a step logged after the resume)."""
    model = need_gpu(cx)
    ensure_project(cx, torch=True)
    resumed: dict[str, dict[str, Any]] = {}
    job = None
    with session(cx, manage=False):
        w = show_window(cx)
        if w.caps.get(model, 0) < 2:
            raise Refused(f"the schedule caps {model} at {w.caps.get(model)}: H4 needs 2")
        setup, source = setup_minutes(cx)
        b = drill_budget(cx.name, w.grace_s, setup=setup)
        budget_gate(cx, b, w.grace_s, source)
        w, target = drill_target(cx, timedelta(minutes=b["lead_min"]))
        close = need_close(w)
        cx.caps, cx.closes[:] = w.caps, [(close, w.grace_s)]
        sleep_until(cx, target, "grace + 12 min before the close")
        expires = drill_expires(cx, close)
        job = submit(cx, Sub("gpu_ddp", DDP_CMD, accelerators=f"{model}:2",
                             timeout=_minutes(b["timeout_min"]["job"]), expires=expires,
                             **gpu_pod_sizing(cx, 2))).job
        sleep_until(cx, close + timedelta(seconds=90), "the close")
        open2 = show_window(cx).next_open
        if job and open2:
            sleep_until(cx, open2, "the next window")
            resumed = _resumed(cx, [job], timedelta(minutes=20))
    text = (resumed.get(job or "") or {}).get("log") or (logs(cx, job) if job else "")
    bad = sorted({m[0] for m in _NCCL_BAD.finditer(text)})
    res = (resumed.get(job or "") or {}).get("resume")
    return cx.finish([
        p1_criterion(cx.sink.lines, cx.closes),
        p2_criterion(cx.sink.lines, cx.caps or {}, require_gpu=True),
        criterion("P3", bool(res and res["ok"]), res, "resumed at >= the saved step"),
        criterion("H4-nccl", bool(job) and not bad and bool(resumed), {"errors": bad,
                  "stepped_after_resume": bool(resumed)}, "no bus/NCCL error; steps after resume"),
        p4_criterion(cx.final_records, list(cx.jobs))])


def read_replicas(cx: Ctx, timeout: float = 120.0) -> str | None:
    r = cx.kubectl("get", CONTROLLER, "-o", "jsonpath={.spec.replicas}", timeout=timeout)
    v = r.out.strip()
    return v if r.rc == 0 and v.isdigit() else None


def controller_pods(cx: Ctx) -> int | None:
    r = cx.kubectl("get", "pods", "-l", "app=lab-controller", "-o", "json")
    try:
        return len(json.loads(r.out).get("items") or []) if r.rc == 0 else None
    except (ValueError, AttributeError):
        return None


#: Under DIR from just before H5 scales the controller to 0 until its scale-back is confirmed:
#: every later run, any scenario, refuses while it exists (the controller may still be at 0).
CONTROLLER_PENDING = "controller-scaled-down.pending"


def mark_controller_down(cx: Ctx, replicas: str) -> None:
    """The durable note, written before the scale-down (never naming the target: no file does)."""
    cx.out.mkdir(parents=True, exist_ok=True)
    (cx.out / CONTROLLER_PENDING).write_text(json.dumps({
        "scenario": cx.name, "replicas": replicas, "scaling_down_at": cx.now().isoformat(),
        "remedy": f"kubectl --context <the context {cx.name} ran against> -n <its namespace> "
                  f"scale {CONTROLLER} --replicas={replicas}; read it back; then delete this "
                  "file"}, indent=1) + "\n")


def refuse_if_controller_down(out: Path, target: Target) -> None:
    marker = out / CONTROLLER_PENDING
    if not marker.exists():
        return
    try:
        replicas = str(json.loads(marker.read_text()).get("replicas"))
    except (OSError, ValueError, AttributeError):
        replicas = "1"
    replicas = replicas if replicas.isdigit() else "1"
    raise Refused(f"an earlier h5-uncooperative run scaled the lab controller to 0 and never "
                  f"confirmed it back ({marker}): on the cluster it ran against, run `kubectl "
                  f"--context {target.context} -n {target.namespace} scale {CONTROLLER} "
                  f"--replicas={replicas}` (this run's target: use H5's if it was another), "
                  f"check that it reads back, then delete {marker}")


def scale_back(cx: Ctx, replicas: str) -> None:
    """Put the controller's replicas back: retried, read back, signals held; the outcome is the
    ``controller_restored`` safety criterion (a failure makes the exit code 4), recorded -- with
    the marker removed on success, the loud message on failure -- before the mask lifts."""
    ok, why, tried = False, "", 0
    t = MASKED_KUBECTL_TIMEOUT_S
    with _signals_masked():
        for tried in range(1, RESTORE_ATTEMPTS + 1):
            try:
                r = cx.kubectl("scale", CONTROLLER, f"--replicas={replicas}", timeout=t)
                got = read_replicas(cx, timeout=t) if r.rc == 0 else None
                ok = r.rc == 0 and got == replicas
                why = "" if ok else (first_line(r.err) if r.rc != 0
                                     else f"replicas read back as {got!r}")
            except Exception as e:  # noqa: BLE001 -- an attempt must never escape
                ok, why = False, f"{type(e).__name__}: {e}"
            if ok:
                break
            if tried < RESTORE_ATTEMPTS:
                cx.sleep(RESTORE_BACKOFF_S * tried)
        cx.safety["controller_restored"] = criterion(
            "controller_restored", ok,
            {"replicas": replicas, "attempts": tried, "error": why or None},
            "lab-controller scaled back to its replicas and read back")
        if ok:
            try:
                (cx.out / CONTROLLER_PENDING).unlink(missing_ok=True)
            except OSError as e:  # it stays: a later run refuses, the safe way to be wrong
                say(f"could not remove {cx.out / CONTROLLER_PENDING}: {e}")
        else:
            say(f"THE CONTROLLER IS STILL SCALED DOWN ({why}): kubectl --context "
                f"{cx.target.context} -n {cx.target.namespace} scale {CONTROLLER} "
                f"--replicas={replicas}; then delete {cx.out / CONTROLLER_PENDING}")
        _note(cx, "chaos", action="controller_scaled", replicas=replicas, ok=ok, attempts=tried)


def h5_uncooperative(cx: Ctx) -> int:
    """H5: gpu_train uncooperative=1 holds a GPU and ignores SIGTERM and the stop file; with the
    controller scaled to 0 -- confirmed: replicas 0 and no controller pod -- before close - grace,
    the wrapper and the deadlines alone must have the pod gone by the close; once the controller
    is back the release is confirmed. Its replicas are put back whatever happens."""
    model = need_gpu(cx)
    ensure_project(cx, torch=True)
    cx.p1_lateness = False  # the controller is down by design: its delete is not judged
    down: dict[str, Any] = {}
    with session(cx, manage=False):
        w = show_window(cx)
        setup, source = setup_minutes(cx)
        b = drill_budget(cx.name, w.grace_s, setup=setup)
        budget_gate(cx, b, w.grace_s, source)
        w, target = drill_target(cx, timedelta(minutes=b["lead_min"]))
        close = need_close(w)
        cutoff = close - timedelta(seconds=w.grace_s)
        cx.caps, cx.closes[:] = w.caps, [(close, w.grace_s)]
        sleep_until(cx, target, "grace + 12 min before the close")
        expires = drill_expires(cx, close)
        submit(cx, Sub("gpu_uncooperative", "uv run python experiments/gpu_train.py "
                       "uncooperative=1", accelerators=f"{model}:1",
                       timeout=_minutes(b["timeout_min"]["job"]), expires=expires,
                       **gpu_pod_sizing(cx, 1)))
        sleep_until(cx, cutoff - timedelta(seconds=60), "close - grace - 60 s")

        def replicas_now() -> str:
            v = read_replicas(cx)
            if v is None:
                raise ClusterError("the controller's replicas are unreadable")
            return v

        replicas = retrying(cx, "reading the controller's replicas", replicas_now)
        mark_controller_down(cx, replicas)  # before the change: a dead runner leaves it behind
        say(f"scaling the controller to 0; if this runner dies, restore it with: kubectl "
            f"--context {cx.target.context} -n {cx.target.namespace} scale {CONTROLLER} "
            f"--replicas={replicas}, then delete {cx.out / CONTROLLER_PENDING}")
        try:
            r = cx.kubectl("scale", CONTROLLER, "--replicas=0")
            cx.sink.write("chaos", action="controller_scaled", replicas=0, rc=r.rc)
            down = {"scale_rc": r.rc, "confirmed_down_at": None, "cutoff": cutoff.isoformat()}
            while r.rc == 0 and cx.cluster_now() < cutoff:
                if read_replicas(cx) == "0" and controller_pods(cx) == 0:
                    down["confirmed_down_at"] = cx.cluster_now().isoformat()
                    break
                cx.sleep(5)
            sleep_until(cx, close + timedelta(seconds=DENSE_AFTER_S), "the close")
        finally:
            scale_back(cx, replicas)
        end = cx.now() + timedelta(minutes=10)
        while cx.now() < end:  # back up, and the segment's release on its record
            try:
                if any(r.get("gpu_release") for j, r in cx.records().items() if j in cx.jobs):
                    break
            except (ClusterError, ValueError, IndexError):
                pass
            cx.sleep(15)
    through = cx.sink.of("pods", cutoff, close)
    down["no_controller_pod_from_cutoff_to_close"] = bool(through) and not any(
        s.get("controller") for s in through)
    rel = [g.get("outcome") for r in cx.final_records.values() for g in r.get("gpu_release") or []]
    return cx.finish([
        p1_criterion(cx.sink.lines, cx.closes, lateness=False),
        criterion("H5-controller-down", bool(down.get("confirmed_down_at"))
                  and down["no_controller_pod_from_cutoff_to_close"], down,
                  "replicas 0 and no controller pod before close - grace, and none until the close"),
        criterion("H5-release", rel[:1] == ["confirmed"], rel, "segment 1 release confirmed"),
        p2_criterion(cx.sink.lines, cx.caps or {}, require_gpu=True),
        p4_criterion(cx.final_records, list(cx.jobs))])


def report(cx: Ctx) -> int:
    text = render_report(cx.out, cx.terms)
    (cx.out / "report.md").write_text(text)
    print(text, end="")
    return OK


RUNNERS: dict[str, Callable[[Ctx], int]] = {
    "preflight": preflight, "s1-queue-scale": s1_queue_scale, "s2-open-storm": s2_open_storm,
    "s3-chaos-soak": s3_chaos_soak, "s4-laptop-concurrency": s4_laptop_concurrency,
    "h1-ckpt": h1_ckpt, "h2-cold-start": h2_cold_start, "h3-close-drill": h3_close_drill,
    "h4-ddp": h4_ddp, "h5-uncooperative": h5_uncooperative, "report": report}


# ---------------------------------------------------------------- CLI


def _setup_min(text: str) -> tuple[float, float]:
    try:
        first, resume = (float(x) for x in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("expected FIRST,RESUME minutes, e.g. 3,1") from None
    if not all(math.isfinite(x) and x >= 0 for x in (first, resume)):
        raise argparse.ArgumentTypeError("setup minutes must be finite and >= 0")
    return first, resume


def _positive_int(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"{text!r}: want a plain integer >= 1 (GiB for memory)")
    return n


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="ocp_stress.py", description=__doc__.split("\n\n")[0])
    p.add_argument("--context", required=True, help="kubeconfig context (required; the "
                   "current-context is never used)")
    p.add_argument("--out", required=True, help="output directory (samples, summaries, project)")
    p.add_argument("--manage-schedule", action="store_true", help="sandbox only: let the "
                   "scenario rewrite lab-schedule (backed up first, restored exactly)")
    p.add_argument("--gpu-model", help="drills: the GPU model (cap key), e.g. H100")
    p.add_argument("--cap", type=int, help="h3: the model's cap C in the schedule")
    p.add_argument("--gpu-cpus", type=_positive_int, metavar="N", help="h3-h5 only: CPUs per "
                   "GPU for the drills' pods (default: lab's own, 4 CPUs per GPU)")
    p.add_argument("--gpu-memory", type=_positive_int, metavar="GIB", help="h3-h5 only: memory "
                   "per GPU for the drills' pods, a plain integer number of GiB, e.g. 12 "
                   "(default: lab's own, 16Gi per GPU)")
    p.add_argument("--ckpt-mb", type=int, help="h1: the researcher's checkpoint size in MiB")
    p.add_argument("--setup-min", type=_setup_min, metavar="FIRST,RESUME",
                   help="h3-h5: minutes a job's first and resumed segments hold a GPU before "
                   "the entrypoint runs, for the GPU budget (default: h2-cold-start's measure "
                   f"under --out, else {SETUP_FIRST_MIN:g},{SETUP_RESUME_MIN:g})")
    p.add_argument("--soak-hours", type=float, default=6.0, help="s3: soak length (default 6)")
    p.add_argument("--seed", type=int, default=0, help="seeded choices (job mix, chaos, samples)")
    p.add_argument("scenario", choices=SCENARIOS)
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None, *, run: Run = real_run,
         now: Callable[[], datetime] = _utcnow,
         sleep: Callable[[float], None] = time.sleep) -> int:
    args = parse_args(argv)
    if not args.context.strip():
        say("--context must name a kubeconfig context")
        return USAGE
    if args.scenario in SANDBOX and not args.manage_schedule:
        say(f"{args.scenario} rewrites the sandbox's schedule: pass --manage-schedule (never on "
            "the GPU cluster)")
        return REFUSED
    if args.scenario in DRILLS and args.manage_schedule:
        say(f"{args.scenario} runs in the researcher's own windows and never edits the schedule:"
            " drop --manage-schedule")
        return REFUSED
    try:
        target = resolve_target(run, args.context)
    except Refused as e:
        say(f"refusing: {e}")
        return REFUSED
    say(f"target: context {target.context} ({target.host}), namespace {target.namespace}")
    try:
        refuse_if_controller_down(Path(args.out).resolve(), target)
    except Refused as e:
        say(f"refusing: {e}")
        return REFUSED
    # SIGTERM and SIGHUP (a closed terminal) end a run the way Ctrl-C does: through its cleanup.
    main_thread = threading.current_thread() is threading.main_thread()
    old = ({sig: signal.signal(sig, _as_interrupt) for sig in (signal.SIGTERM, signal.SIGHUP)}
           if main_thread else {})
    cx = Ctx(args, target, run, now, sleep)
    try:
        return RUNNERS[args.scenario](cx)
    except Refused as e:
        say(f"refusing: {e}")
        return _aborted(cx, e, REFUSED)
    except ClusterError as e:
        say(f"failed: {e}")
        return _aborted(cx, e, FAILED)
    except KeyboardInterrupt as e:
        say("interrupted")
        return _aborted(cx, e, INTERRUPTED)
    except Exception as e:  # noqa: BLE001 -- a bug must still leave a summary and a restore
        traceback.print_exc()
        return _aborted(cx, e, FAILED)
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


def _as_interrupt(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt(f"signal {signum}")


def _aborted(cx: Ctx, error: BaseException, rc: int) -> int:
    """A run that did not reach its end: run a schedule restore an interrupt kept from starting
    (one that ran and failed is not repeated: its criterion and the exit code say so), then --
    once the scenario acted -- write its summary (the error, and whatever its samples can still
    be judged on). 4 outranks every other code; a signal held through that restore makes it 130."""
    if cx.guard is not None and not cx.guard.attempted:
        try:
            cx.guard.restore()
        except KeyboardInterrupt:  # held through the restore, re-raised at its end
            rc = INTERRUPTED
    if cx.acted:
        try:
            cx.abort(error)
        except Exception as e:  # noqa: BLE001
            say(f"could not write the summary: {e}")
    return NOT_RESTORED if cx.safety_failed() else rc


if __name__ == "__main__":
    sys.exit(main())
