"""Render the Kubernetes objects the OpenShift backend applies, as plain dicts. Pure.

Two families: :func:`segment_job` (one ``batch/v1`` Job per run segment) and
:func:`namespace_objects` (the namespace's one-time setup). No ``kubernetes`` import, no I/O.

Secrets never reach a manifest: ``--secret-env`` names render as ``envFrom`` secretRefs, the
controller token only via ``secretKeyRef``, and the token *value* appears solely in the Secret
object's ``stringData``. No ``runAsUser`` anywhere -- OpenShift's restricted-v2 assigns the UID.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, field_validator, model_validator

import lab
from lab.backends.skypilot import cluster_name_for, project_slug
from lab.openshift.gpus import GpuChoice, cap_key
from lab.openshift.workload.model import check_workload_id

MANAGED_BY = {"app.kubernetes.io/managed-by": "laboratory"}
DATA_MOUNT = "/lab-data"
WRAPPER_MOUNT = "/lab-wrapper"
#: Every segment pod mounts a memory-backed ``emptyDir`` here: the runtime's default is 64 MiB,
#: which kills torch DDP (NCCL's shared-memory segments) and any ``DataLoader(num_workers>0)``
#: with real batches ("bus error"). Its pages count against the container's memory limit.
SHM_MOUNT = "/dev/shm"
#: The job and controller image, pinned to the digest the sandbox pulled (M9): a moving tag would
#: change every job's environment under it. Override with ``LAB_OCP_IMAGE`` (e.g. a mirror).
DEFAULT_IMAGE = (
    "ghcr.io/astral-sh/uv:python3.12-bookworm@"
    "sha256:85d4cb1afa769a7338e095b927bee941cf5ec92266c7424b3f6c0f2748567248"
)
JOB_NAME_MAX = 63
CONTROLLER_PORT = 8080
_GPU = "nvidia.com/gpu"
#: Rendered beside ``HTTPS_PROXY`` (``LAB_OCP_HTTPS_PROXY``) into the controller and every segment
#: pod. ``kubernetes.default.svc`` / ``kubernetes.default`` are the API server's names in the pod
#: (F14). Its service *IP* -- what ``$KUBERNETES_SERVICE_HOST`` holds, and what in-cluster clients
#: dial -- matches no entry here: the controller's client bypasses the proxy on its own
#: (:func:`lab.openshift.kube.api_client`); anything else in a pod that calls the API by that IP
#: needs it added to ``NO_PROXY`` itself.
NO_PROXY = "localhost,127.0.0.1,.svc,.cluster.local,kubernetes.default.svc,kubernetes.default"
#: What a workload's worker job is given beyond the contract's names -- by the controller only:
#: a spec carrying them must be a worker's (``workload_id`` set), and the jobs API refuses those.
WORKER_ENV = frozenset({"LAB_WORKLOAD_ID", "LAB_WORKER_ID", "LAB_CONTROLLER_URL",
                        "LAB_WORKER_TOKEN_FILE"})
#: The only ``LAB_*`` names a spec may add to the entrypoint's env: the experiment contract's own
#: (every backend sets them), and a worker's (:data:`WORKER_ENV`). Every other ``LAB_*`` name is
#: the wrapper's, and is refused.
SPEC_ENV_LAB = frozenset({"LAB_SEED", "LAB_RUN_ID"}) | WORKER_ENV
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def default_lab_spec() -> str:
    return (
        "laboratory[openshift] @ "
        f"git+https://github.com/spicysauce1955-stack/laboratory@v{lab.__version__}"
    )


class OcpJobSpec(BaseModel):
    """The laptop -> controller contract, stored as ``jobs/<id>/spec.json``."""

    job_id: str
    project: str | None = None
    runs_dir_hash: str
    command: str
    gpu: GpuChoice
    cpus: int | None = None
    memory: str | None = None
    timeout_s: int | None = None
    expires_at: datetime
    mounts: list[str] = []
    secret_env: list[str] = []
    submitted_at: datetime
    lab_version: str
    # Extra env for the entrypoint: LAB_SEED / LAB_RUN_ID, which the experiment contract promises
    # on every backend. Rendered into the segment container; never secrets (those are secret_env).
    env: dict[str, str] = {}
    #: Set only on a workload's worker job, which only the controller creates (the jobs API
    #: refuses a spec that carries it): such a job never resumes, and its env adds WORKER_ENV.
    workload_id: str | None = None

    @field_validator("env")
    @classmethod
    def _env_names(cls, env: dict[str, str]) -> dict[str, str]:
        for name in env:
            # Worker names pass here; the model validator below refuses them off a worker spec.
            check_spec_env_name(name, worker=True)
        return env

    @field_validator("workload_id")
    @classmethod
    def _workload_id(cls, value: str | None) -> str | None:
        return None if value is None else check_workload_id(value)  # a label and a path part

    @model_validator(mode="after")
    def _worker_env_only_on_workers(self) -> OcpJobSpec:
        stray = sorted(WORKER_ENV & set(self.env))
        if stray and self.workload_id is None:
            raise ValueError(f"spec env {', '.join(stray)} is set only on a workload's worker "
                             "job, by the controller")
        return self


def check_spec_env_name(name: str, *, worker: bool) -> None:
    """Refuse an env name a spec may not set: not a shell name, or a ``LAB_*`` name the pod
    wrapper owns (it would override the wrapper's own LAB_JOB_ID/LAB_WINDOW_CLOSE_AT/...).
    :data:`WORKER_ENV` names pass only for a worker's spec (``worker``: ``workload_id`` set)."""
    if not _ENV_NAME.fullmatch(name):
        raise ValueError(f"spec env name {name!r} is not a valid environment variable name")
    allowed = SPEC_ENV_LAB if worker else SPEC_ENV_LAB - WORKER_ENV
    if name.startswith("LAB_") and name not in allowed:
        raise ValueError(
            f"spec env {name!r} would override the lab's own variables; only "
            f"{', '.join(sorted(allowed))} may be set"
        )


#: Every :class:`OcpSettings` field read from the environment, and its variable. ``lab openshift
#: setup`` reads them on the laptop and renders each one it has into the controller's Deployment
#: (:func:`namespace_objects`), so the controller -- which builds every segment Job from
#: :meth:`OcpSettings.from_env` in its own pod -- uses the image, index and proxy setup was given
#: (F17: it used to read none of them there, and every job pod got the public defaults).
SETTINGS_ENV: dict[str, str] = {
    "image": "LAB_OCP_IMAGE",
    "lab_spec": "LAB_OCP_LAB_SPEC",
    "storage_class": "LAB_OCP_STORAGE_CLASS",
    "index_url": "LAB_OCP_INDEX_URL",
    "https_proxy": "LAB_OCP_HTTPS_PROXY",
    "checkpoint_ttl_days": "LAB_OCP_CHECKPOINT_TTL_DAYS",
    "pod_overrides": "LAB_OCP_POD_OVERRIDES",
    "ca_bundle_configmap": "LAB_OCP_CA_BUNDLE_CONFIGMAP",
}


class OcpSettings(BaseModel):
    namespace: str
    image: str = DEFAULT_IMAGE
    lab_spec: str = ""
    storage_class: str | None = None
    volume_size: str = "200Gi"
    index_url: str | None = None
    https_proxy: str | None = None
    grace_s: int = 600
    #: ``LAB_OCP_CHECKPOINT_TTL_DAYS`` as given (``None``: the controller's default). Kept as text:
    #: setup refuses one :func:`parse_checkpoint_ttl_days` refuses, the controller parses it.
    checkpoint_ttl_days: str | None = None
    #: ``LAB_OCP_POD_OVERRIDES`` as given (JSON text, ``None``: none): what every segment Job and
    #: pod gets on top of the lab's own (:func:`parse_pod_overrides`). Setup refuses one that
    #: does not parse; the controller logs such a one and uses none.
    pod_overrides: str | None = None
    #: ``LAB_OCP_CA_BUNDLE_CONFIGMAP``: a ConfigMap in the namespace whose ``ca-bundle.crt`` is the
    #: full trust bundle (a TLS-intercepting proxy's CA included), mounted into the controller and
    #: every segment pod and named by the env TLS clients read (:func:`ca_bundle_parts`).
    ca_bundle_configmap: str | None = None

    @classmethod
    def from_env(cls, namespace: str, environ: Mapping[str, str] | None = None) -> OcpSettings:
        """The settings in ``environ`` (default: the process's), by :data:`SETTINGS_ENV`; a blank
        value is unset. The laptop's at ``setup``; in the controller, what setup rendered."""
        env = os.environ if environ is None else environ
        values: dict[str, str] = {}
        for field, var in SETTINGS_ENV.items():
            value = (env.get(var) or "").strip()
            if value:
                values[field] = value
        values.setdefault("lab_spec", default_lab_spec())
        return cls.model_validate({"namespace": namespace, **values})


#: The longest checkpoint TTL the controller accepts (ten years). Far below what ``timedelta``
#: can hold (999,999,999 days): an unbounded value such as ``1e9`` ("keep forever") made the
#: controller raise ``OverflowError`` at start, and crash-loop for every project in the namespace.
MAX_CHECKPOINT_TTL_DAYS = 3650.0


def parse_checkpoint_ttl_days(raw: str | None) -> float | None:
    """``LAB_OCP_CHECKPOINT_TTL_DAYS`` in days; ``None`` when unset. ``ValueError`` unless it is
    a finite number from 0 to :data:`MAX_CHECKPOINT_TTL_DAYS`."""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        days = float(text)
    except ValueError:
        days = -1.0
    if not (math.isfinite(days) and days >= 0):
        raise ValueError(f"LAB_OCP_CHECKPOINT_TTL_DAYS={raw!r} is not a number of days >= 0")
    if days > MAX_CHECKPOINT_TTL_DAYS:
        raise ValueError(f"LAB_OCP_CHECKPOINT_TTL_DAYS={raw!r} is more than "
                         f"{MAX_CHECKPOINT_TTL_DAYS:g} days (ten years), the most the controller "
                         "accepts")
    return days


def runs_dir_hash(runs_dir: Path) -> str:
    return hashlib.sha256(str(runs_dir.resolve()).encode()).hexdigest()[:16]


def segment_job_name(job_id: str, segment: int, project: str | None) -> str:
    """``lab-<slug>-<job_id>-s<N>``, or ``lab-<job_id>-s<N>`` without a project.

    Derived from its arguments alone: ``None`` is passed on as an explicit empty project, never
    as "ask ``current_project()``", which in the controller pod would be its own directory. A
    name too long for a Job drops the slug; the job id is never truncated (``ValueError``).
    """
    suffix = f"-s{segment}"
    name = f"{cluster_name_for(job_id, project=project or '')}{suffix}"
    if len(name) > JOB_NAME_MAX:
        name = f"{cluster_name_for(job_id, project='')}{suffix}"
    if len(name) > JOB_NAME_MAX or not name[: -len(suffix)].endswith(job_id.lower()):
        raise ValueError(
            f"segment job name for {job_id!r} cannot fit {JOB_NAME_MAX} characters whole"
        )
    return name


#: Used with ``fullmatch``: ``match`` with a ``$`` anchor accepts a trailing newline.
_DNS1123 = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")


def parse_mount(text: str) -> tuple[str, str, bool]:
    """Parse ``pvc:/abs/path[:ro]`` into ``(pvc, path, read_only)``."""
    parts = text.split(":")
    read_only = False
    if len(parts) == 3 and parts[2] == "ro":
        read_only = True
        parts = parts[:2]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f"bad mount {text!r}: expected PVC:/abs/path[:ro]")
    pvc, path = parts
    if len(pvc) > 253 or not _DNS1123.fullmatch(pvc):
        raise ValueError(f"bad mount {text!r}: {pvc!r} is not a valid PVC name (DNS-1123)")
    if not path.startswith("/"):
        raise ValueError(f"mount path must be absolute: {text!r}")
    # normpath keeps a leading "//" on POSIX, which the runtime resolves to "/": collapse first.
    norm = os.path.normpath("/" + path.lstrip("/"))
    if norm == "/":
        raise ValueError(f"cannot mount over the root: {text!r}")
    for reserved in (DATA_MOUNT, WRAPPER_MOUNT, SHM_MOUNT, CA_MOUNT):
        if norm == reserved or norm.startswith(reserved + "/"):
            raise ValueError(f"mount path {path!r} is reserved by the lab")
    return pvc, norm, read_only


def k8s_memory(text: str) -> str:
    """``"32GB"``/``"32G"``/``"32"``/``"32Gi"`` -> ``"32Gi"``; ``Mi`` passes; others raise."""
    t = text.strip()
    m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(?:[Gg][Bb]?|[Gg][Ii][Bb]?)?", t)
    if m:
        return f"{m.group(1)}Gi"
    if re.fullmatch(r"[0-9]+Mi", t):
        return t
    raise ValueError(f"unrecognised memory {text!r}: use a number of GB, e.g. 32GB or 32Gi")


#: A GPU segment's CPUs and memory per GPU when the job names none (I7): 1 CPU / 2 GiB starved a
#: GPU (data loading; the CUDA context alone takes GiBs). A CPU-only job gets the second pair.
GPU_CPUS_PER_GPU = 4
GPU_MEMORY_GI_PER_GPU = 16
CPU_ONLY_CPUS = 1
CPU_ONLY_MEMORY = "2Gi"


def default_resources(gpu_count: int) -> tuple[int, str]:
    """``(cpus, memory)`` a segment pod requests (= limits) when the job does not say."""
    if gpu_count > 0:
        return GPU_CPUS_PER_GPU * gpu_count, f"{GPU_MEMORY_GI_PER_GPU * gpu_count}Gi"
    return CPU_ONLY_CPUS, CPU_ONLY_MEMORY


# ---------------------------------------------------------------- LAB_OCP_CA_BUNDLE_CONFIGMAP

CA_MOUNT = "/lab-ca"
#: The key OpenShift's trusted-CA injection writes (a ConfigMap labelled
#: ``config.openshift.io/inject-trusted-cabundle=true``): the cluster's whole trust bundle.
CA_BUNDLE_KEY = "ca-bundle.crt"
#: The variables that point TLS clients at a bundle file: Python's ``ssl`` (and so urllib, the
#: egress probe), uv (``UV_NATIVE_TLS`` reads the system store, which honours ``SSL_CERT_FILE``),
#: ``requests``, and git's libcurl (a ``git+https`` dependency).
CA_ENV_FILE = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "GIT_SSL_CAINFO")


def check_ca_bundle_name(name: str | None) -> None:
    """Refuse a ``LAB_OCP_CA_BUNDLE_CONFIGMAP`` that cannot be a ConfigMap's name."""
    if name is not None and (len(name) > 253 or not _DNS_SUBDOMAIN.fullmatch(name)):
        raise ValueError(f"LAB_OCP_CA_BUNDLE_CONFIGMAP={name!r} is not a ConfigMap name "
                         "(DNS-1123)")


def ca_bundle_parts(settings: OcpSettings) -> tuple[list[dict[str, Any]], dict[str, Any] | None,
                                                    dict[str, Any] | None]:
    """``(env, volume mount, volume)`` that give a container the CA bundle setup was given, or
    ``([], None, None)`` without one. The same for the controller and every segment pod."""
    name = settings.ca_bundle_configmap
    if not name:
        return [], None, None
    path = f"{CA_MOUNT}/{CA_BUNDLE_KEY}"
    env = [{"name": var, "value": path} for var in CA_ENV_FILE]
    env.append({"name": "UV_NATIVE_TLS", "value": "true"})
    mount = {"name": "lab-ca", "mountPath": CA_MOUNT, "readOnly": True}
    # optional (m-5): a ConfigMap deleted after setup must not leave every new pod -- holding its
    # GPUs -- in ContainerCreating until its deadline. Without it the bundle file is absent, TLS
    # fails loudly (the job fails with a reason), and the controller says why (``/healthz``'s
    # ``ca_bundle_missing``, a waiting segment's ``waiting_reason``).
    volume = {"name": "lab-ca", "configMap": {
        "name": name, "items": [{"key": CA_BUNDLE_KEY, "path": CA_BUNDLE_KEY}],
        "optional": True}}
    return env, mount, volume


# ---------------------------------------------------------------- LAB_OCP_POD_OVERRIDES

#: What ``LAB_OCP_POD_OVERRIDES`` may set -- an allow-list: labels and annotations (on the Job and
#: its pods; merged, the lab's own keys win), ``nodeSelector`` (merged), ``tolerations`` and
#: ``imagePullSecrets`` (appended), three pod-spec names, and the GPU node affinity (per model,
#: ``gpuProductLabelValues``, or ``nodeAffinity`` wholesale). Never what bounds a segment by the
#: close or what the pod runs: deadlines, grace, restart policy, backoff, containers, command,
#: resources, env, volumes, security context, service account.
POD_OVERRIDE_KEYS = ("labels", "annotations", "nodeSelector", "tolerations", "priorityClassName",
                     "runtimeClassName", "schedulerName", "imagePullSecrets",
                     "gpuProductLabelValues", "nodeAffinity")
_NEVER_OVERRIDDEN = ("activeDeadlineSeconds, terminationGracePeriodSeconds, restartPolicy, "
                     "backoffLimit, containers, command, resources, env, volumes, "
                     "securityContext, serviceAccount")
_LABEL_NAME = re.compile(r"[A-Za-z0-9]([-A-Za-z0-9_.]*[A-Za-z0-9])?")
_DNS_SUBDOMAIN = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*")
_TOLERATION_KEYS = frozenset({"key", "operator", "value", "effect", "tolerationSeconds"})
_AFFINITY_KEYS = frozenset({"requiredDuringSchedulingIgnoredDuringExecution",
                            "preferredDuringSchedulingIgnoredDuringExecution"})
_OVERRIDES = "LAB_OCP_POD_OVERRIDES"


def _label_key(key: str, where: str) -> str:
    prefix, sep, name = key.rpartition("/")
    ok = (bool(name) and len(name) <= 63 and _LABEL_NAME.fullmatch(name) is not None
          and (not sep or (0 < len(prefix) <= 253 and _DNS_SUBDOMAIN.fullmatch(prefix) is not None)))
    if not ok:
        raise ValueError(f"{_OVERRIDES}: {where} key {key!r} is not a valid label/annotation key")
    return key


def _label_value(value: Any, where: str) -> str:
    if not isinstance(value, str) or len(value) > 63 or (
            value and _LABEL_NAME.fullmatch(value) is None):
        raise ValueError(f"{_OVERRIDES}: {where} value {value!r} is not a valid label value")
    return value


#: Label/annotation keys Kubernetes owns (m-1): ``job-name``/``controller-uid`` (the Job
#: controller's; a pod template carrying another value is refused by the API server, so every
#: segment Job would be) and the reserved ``kubernetes.io``/``k8s.io`` prefixes and their
#: subdomains (``batch.kubernetes.io/job-name``...). Plus ``lab-*``: the lab's own, which it
#: relies on even where it does not render one.
_OWNED_KEYS = frozenset({"job-name", "controller-uid"})
_OWNED_DOMAINS = ("kubernetes.io", "k8s.io")
#: Subdomains of those meant for users and tools: the recommended app labels, and the
#: autoscaler's pod annotations (``cluster-autoscaler.kubernetes.io/safe-to-evict``).
_USER_DOMAINS = frozenset({"app.kubernetes.io", "cluster-autoscaler.kubernetes.io"})


def _owned_key(key: str) -> bool:
    prefix, sep, name = key.rpartition("/")
    if not sep:
        return name in _OWNED_KEYS or name.startswith("lab-")
    if prefix in _USER_DOMAINS:
        return False
    return any(prefix == d or prefix.endswith("." + d) for d in _OWNED_DOMAINS)


def _string_map(data: Any, where: str, *, labels: bool) -> dict[str, str]:
    if not isinstance(data, dict):
        raise ValueError(f"{_OVERRIDES}: {where} must be an object of strings")
    out: dict[str, str] = {}
    for k, v in data.items():
        _label_key(str(k), where)
        if where in ("labels", "annotations") and _owned_key(str(k)):
            raise ValueError(
                f"{_OVERRIDES}: {where} key {k!r} is not ours to set: Kubernetes owns "
                "job-name, controller-uid and the kubernetes.io/ and k8s.io/ prefixes (a Job "
                "whose pod carries one can be refused -- every segment's would be), and lab-* "
                "is the lab's. Use your own prefix (e.g. example.com/team); "
                f"{', '.join(sorted(_USER_DOMAINS))} and kueue.x-k8s.io/queue-name are fine")
        if labels:
            out[k] = _label_value(v, where)
        elif isinstance(v, str):
            out[k] = v
        else:
            raise ValueError(f"{_OVERRIDES}: {where}[{k!r}] must be a string")
    return out


def _name(value: Any, where: str) -> str:
    if not isinstance(value, str) or len(value) > 253 or not _DNS_SUBDOMAIN.fullmatch(value):
        raise ValueError(f"{_OVERRIDES}: {where} must be a DNS-1123 name, not {value!r}")
    return value


def _toleration(t: Any) -> dict[str, Any]:
    if not isinstance(t, dict) or not set(t) <= _TOLERATION_KEYS:
        raise ValueError(f"{_OVERRIDES}: each toleration is an object of "
                         f"{', '.join(sorted(_TOLERATION_KEYS))}")
    if t.get("operator", "Equal") not in ("Equal", "Exists"):
        raise ValueError(f"{_OVERRIDES}: a toleration's operator is Equal or Exists")
    if t.get("effect", "") not in ("", "NoSchedule", "PreferNoSchedule", "NoExecute"):
        raise ValueError(f"{_OVERRIDES}: a toleration's effect is NoSchedule, PreferNoSchedule "
                         "or NoExecute")
    for k in ("key", "value"):
        if k in t and not isinstance(t[k], str):
            raise ValueError(f"{_OVERRIDES}: a toleration's {k} must be a string")
    seconds = t.get("tolerationSeconds")
    if seconds is not None and (type(seconds) is not int or seconds < 0):
        raise ValueError(f"{_OVERRIDES}: a toleration's tolerationSeconds is a whole number")
    return dict(t)


def parse_pod_overrides(text: str | None) -> dict[str, Any]:
    """``LAB_OCP_POD_OVERRIDES`` (a JSON object) checked against :data:`POD_OVERRIDE_KEYS` and
    each value's shape, normalised (``imagePullSecrets`` names as ``{"name": ...}``,
    ``gpuProductLabelValues`` keyed by cap key). ``{}`` for none. Raises ``ValueError`` naming
    the problem -- for a key outside the allow-list, listing the allowed ones."""
    if text is None or not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"{_OVERRIDES} is not JSON: {e}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{_OVERRIDES} must be a JSON object")
    refused = [k for k in data if k not in POD_OVERRIDE_KEYS]
    if refused:
        raise ValueError(
            f"{_OVERRIDES} cannot set {', '.join(map(repr, refused))}: the allowed keys are "
            f"{', '.join(POD_OVERRIDE_KEYS)} (never {_NEVER_OVERRIDDEN}: they bound a segment "
            "by the window's close, or are what the pod runs)")
    out: dict[str, Any] = {}
    for key in ("labels", "annotations", "nodeSelector"):
        if key in data:
            out[key] = _string_map(data[key], key, labels=key != "annotations")
    for key in ("tolerations", "imagePullSecrets"):
        if key in data and not isinstance(data[key], list):
            raise ValueError(f"{_OVERRIDES}: {key} must be a list")
    if "tolerations" in data:
        out["tolerations"] = [_toleration(t) for t in data["tolerations"]]
    if "imagePullSecrets" in data:
        out["imagePullSecrets"] = [
            {"name": _name(e.get("name") if isinstance(e, dict) and set(e) == {"name"} else e,
                           "an imagePullSecrets entry")} for e in data["imagePullSecrets"]]
    for key in ("priorityClassName", "runtimeClassName", "schedulerName"):
        if key in data:
            out[key] = _name(data[key], key)
    if "gpuProductLabelValues" in data and "nodeAffinity" in data:
        raise ValueError(f"{_OVERRIDES}: give gpuProductLabelValues or nodeAffinity, not both")
    if "gpuProductLabelValues" in data:
        table = data["gpuProductLabelValues"]
        if not isinstance(table, dict) or not all(
                isinstance(v, list) and v and all(isinstance(x, str) for x in v)
                for v in table.values()):
            raise ValueError(f"{_OVERRIDES}: gpuProductLabelValues maps a GPU model (as in "
                             "--accelerators) to a non-empty list of nvidia.com/gpu.product "
                             "values")
        out["gpuProductLabelValues"] = {
            cap_key(str(model)): [_label_value(x, "gpuProductLabelValues") for x in values]
            for model, values in table.items()}
    if "nodeAffinity" in data:
        aff = data["nodeAffinity"]
        if not isinstance(aff, dict) or not aff or not set(aff) <= _AFFINITY_KEYS:
            raise ValueError(f"{_OVERRIDES}: nodeAffinity is a Kubernetes NodeAffinity object "
                             f"({' and/or '.join(sorted(_AFFINITY_KEYS))})")
        out["nodeAffinity"] = aff
    return out


def _apply_overrides(job: dict[str, Any], gpu: GpuChoice, ov: Mapping[str, Any]) -> None:
    """Merge the allow-listed ``ov`` into the segment Job ``job`` (in place). The lab's own
    labels win over the overrides'; nothing that bounds the segment is touched."""
    if not ov:
        return
    pod_meta = job["spec"]["template"]["metadata"]
    pod = job["spec"]["template"]["spec"]
    for meta in (job["metadata"], pod_meta):
        if ov.get("labels"):
            meta["labels"] = {**ov["labels"], **meta.get("labels", {})}
        if ov.get("annotations"):
            meta["annotations"] = {**ov["annotations"], **meta.get("annotations", {})}
    if ov.get("nodeSelector"):
        pod["nodeSelector"] = {**pod.get("nodeSelector", {}), **ov["nodeSelector"]}
    if ov.get("tolerations"):
        pod["tolerations"] = [*pod.get("tolerations", []), *ov["tolerations"]]
    if ov.get("imagePullSecrets"):
        pod["imagePullSecrets"] = [*pod.get("imagePullSecrets", []), *ov["imagePullSecrets"]]
    for key in ("priorityClassName", "runtimeClassName", "schedulerName"):
        if key in ov:
            pod[key] = ov[key]
    if gpu.count > 0:
        if "nodeAffinity" in ov:
            pod["affinity"] = {"nodeAffinity": ov["nodeAffinity"]}
        elif gpu.cap_key in ov.get("gpuProductLabelValues", {}):
            pod["affinity"] = _gpu_affinity(ov["gpuProductLabelValues"][gpu.cap_key])


def _gpu_affinity(products: Any) -> dict[str, Any]:
    return {
        "nodeAffinity": {
            "requiredDuringSchedulingIgnoredDuringExecution": {
                "nodeSelectorTerms": [
                    {
                        "matchExpressions": [
                            {
                                "key": "nvidia.com/gpu.product",
                                "operator": "In",
                                "values": list(products),
                            }
                        ]
                    }
                ]
            }
        }
    }


def _security_context() -> dict[str, Any]:
    return {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "runAsNonRoot": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }


def _job_labels(spec: OcpJobSpec, segment: int) -> dict[str, str]:
    labels = {
        **MANAGED_BY,
        "lab-job-id": spec.job_id,
        "lab-runs-dir": spec.runs_dir_hash,
        "lab-segment": str(segment),
    }
    if spec.project:
        labels["lab-project"] = project_slug(spec.project)
    if spec.workload_id is not None:
        labels["lab-workload"] = spec.workload_id  # whose worker it is (reconcile's proof)
    return labels


def segment_job(
    spec: OcpJobSpec,
    segment: int,
    deadline_s: int,
    close_at: datetime,
    timeout_remaining_s: int | None,
    settings: OcpSettings,
    *,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``batch/v1`` Job for one run segment. ``overrides`` (already parsed, the controller's)
    or else ``settings.pod_overrides`` (parsed here; raises ``ValueError`` when it does not
    parse) are merged in last (:func:`_apply_overrides`)."""
    if close_at.tzinfo is None or close_at.utcoffset() is None:
        raise ValueError("close_at must be timezone-aware (the wrapper fails closed without it)")
    gpu = spec.gpu
    if gpu.count > 0 and not gpu.products:
        raise ValueError("GPU job has no acceptable nvidia.com/gpu.product values")
    parsed = [parse_mount(m) for m in spec.mounts]
    seen: set[str] = set()
    for _pvc, mpath, _ro in parsed:
        if mpath in seen:
            raise ValueError(f"two mounts resolve to the same path {mpath!r}")
        seen.add(mpath)
    name = segment_job_name(spec.job_id, segment, spec.project)
    labels = _job_labels(spec, segment)
    env: list[dict[str, Any]] = [
        {"name": "LAB_JOB_ID", "value": spec.job_id},
        {"name": "LAB_SEGMENT", "value": str(segment)},
        {"name": "LAB_DATA", "value": DATA_MOUNT},
        {"name": "LAB_WINDOW_CLOSE_AT", "value": close_at.isoformat()},
        {"name": "LAB_GRACE_S", "value": str(settings.grace_s)},
    ]
    if timeout_remaining_s is not None:
        env.append({"name": "LAB_TIMEOUT_REMAINING_S", "value": str(timeout_remaining_s)})
    env += [
        {"name": "LAB_COMMAND", "value": spec.command},
        {"name": "HOME", "value": "/tmp/home"},
        {"name": "UV_CACHE_DIR", "value": f"{DATA_MOUNT}/uv-cache"},
        # The cache and the job's venv/ share the volume, so the venv hardlinks its packages
        # from the cache (uv copies by itself when a link fails). Live: `copy` made every job's
        # venv a full copy -- 135 MB for a tiny project, GBs a shard for a CUDA stack.
        {"name": "UV_LINK_MODE", "value": "hardlink"},
    ]
    if settings.index_url:
        env.append({"name": "UV_DEFAULT_INDEX", "value": settings.index_url})
    if settings.https_proxy:
        env.append({"name": "HTTPS_PROXY", "value": settings.https_proxy})
        env.append({"name": "NO_PROXY", "value": NO_PROXY})
    ca_env, ca_mount, ca_volume = ca_bundle_parts(settings)
    env += ca_env
    rendered = {e["name"] for e in env}
    for key, value in sorted(spec.env.items()):
        # A spec written around the model's validator (model_copy/model_construct): a worker's
        # names only on a worker's spec, as the model validator holds.
        check_spec_env_name(key, worker=spec.workload_id is not None)
        if key in rendered:
            raise ValueError(f"spec env {key!r} collides with a variable the lab sets itself")
        env.append({"name": key, "value": str(value)})

    default_cpu, default_mem = default_resources(gpu.count)
    cpu = str(spec.cpus) if spec.cpus else str(default_cpu)
    mem = k8s_memory(spec.memory) if spec.memory else default_mem
    # Quantities are strings ("1", "16Gi"), as the API defines them -- typed so, since an int
    # here is refused by kubernetes >= 37 inside the controller, before anything is sent (F13).
    requests: dict[str, str] = {"cpu": cpu, "memory": mem}
    if gpu.count > 0:
        requests[_GPU] = str(gpu.count)
    limits = dict(requests)

    mounts = [
        {"name": "lab-data", "mountPath": DATA_MOUNT},
        {"name": "lab-wrapper", "mountPath": WRAPPER_MOUNT, "readOnly": True},
        {"name": "dshm", "mountPath": SHM_MOUNT},
    ]
    volumes: list[dict[str, Any]] = [
        {"name": "lab-data", "persistentVolumeClaim": {"claimName": "lab-data"}},
        {"name": "lab-wrapper", "configMap": {"name": "lab-wrapper"}},
        # tmpfs, bounded by the pod's memory limit (and counted against it): never more shared
        # memory than the container may use, never the runtime's 64 MiB (final2 I2).
        {"name": "dshm", "emptyDir": {"medium": "Memory", "sizeLimit": mem}},
    ]
    if ca_mount is not None and ca_volume is not None:
        mounts.append(ca_mount)
        volumes.append(ca_volume)
    for i, (pvc, path, ro) in enumerate(parsed):
        vol = f"extra-{i}"
        mounts.append({"name": vol, "mountPath": path, "readOnly": ro})
        volumes.append(
            {"name": vol, "persistentVolumeClaim": {"claimName": pvc, "readOnly": ro}}
        )

    container: dict[str, Any] = {
        "name": "run",
        "image": settings.image,
        "command": ["python", f"{WRAPPER_MOUNT}/wrapper.py"],
        "env": env,
        "resources": {"requests": requests, "limits": limits},
        "volumeMounts": mounts,
        "securityContext": _security_context(),
    }
    if spec.secret_env:
        container["envFrom"] = [{"secretRef": {"name": n}} for n in spec.secret_env]

    pod: dict[str, Any] = {
        "restartPolicy": "Never",
        # The Job's deadline again, on the pod: the kubelet enforces it even if the Job controller
        # lags (a backstop, not a stop by the close). It counts from the pod's own start, so it
        # fires never earlier than the Job's -- later by the pod's scheduling wait. It also puts
        # the pod in the ``Terminating`` quota scope: without it segment pods share
        # ``NotTerminating`` with the controller (R31a), and ``lab doctor``'s ``ocp_quota``
        # evaluates them as Terminating.
        "activeDeadlineSeconds": deadline_s,
        "automountServiceAccountToken": False,
        "terminationGracePeriodSeconds": settings.grace_s,
        "containers": [container],
        "volumes": volumes,
    }
    if gpu.count > 0:
        pod["tolerations"] = [{"key": _GPU, "operator": "Exists", "effect": "NoSchedule"}]
        pod["affinity"] = _gpu_affinity(gpu.products)
    job: dict[str, Any] = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": settings.namespace, "labels": dict(labels)},
        "spec": {
            "activeDeadlineSeconds": deadline_s,
            "backoffLimit": 0,
            "ttlSecondsAfterFinished": 3600,
            "template": {"metadata": {"labels": dict(labels)}, "spec": pod},
        },
    }
    _apply_overrides(job, gpu, parse_pod_overrides(settings.pod_overrides)
                     if overrides is None else overrides)
    return job


def _meta(name: str, ns: str) -> dict[str, Any]:
    return {"name": name, "namespace": ns, "labels": dict(MANAGED_BY)}


#: On the controller's pod template: a digest of the whole template (its wrapper and wheel
#: included), so a pod's annotation names the template it was made from -- which is how ``lab
#: openshift setup`` tells the controller pod it just applied from an older one still on its way
#: out (F18), and what rolls the controller when only the wrapper or the wheel changed.
CONFIG_HASH_ANNOTATION = "laboratory/config-sha256"
#: The controller Deployment's one container.
CONTROLLER_CONTAINER = "controller"
WHEEL_MOUNT = "/lab-wheel"
WHEEL_CONFIGMAP = "lab-wheel"

#: Why a controller that cannot write to its volume stops, and what to do (F18). On OpenShift the
#: pod runs as a random UID with GID 0, which an NFS export owned by someone else refuses: the
#: controller then crash-loops, and ``lab openshift setup`` shows this as its log's last line.
UNWRITABLE_HINT = ("the RWX volume must be writable by the pod's UID/GID 0 — see the guide's "
                   "storage section")


def unwritable_message(path: str, why: str) -> str:
    """``cannot write to <path> (<why>): <hint>`` -- the one line both checks print when the
    volume refuses this UID/GID (``EACCES``/``EPERM``)."""
    return f"cannot write to {path} ({why}): {UNWRITABLE_HINT}"


#: What both checks say for any other error writing the volume (an NFS mount's ``EIO`` or
#: ``ESTALE``, ``EROFS``, ``ENOSPC``): not an ownership problem, so no UID/GID advice (Task 27 M1).
UNUSABLE_HINT = "see the guide's storage section"


def unusable_message(path: str, why: str) -> str:
    """``cannot write to <path>: the volume is not usable (<why>) -- <hint>``."""
    return f"cannot write to {path}: the volume is not usable ({why}) — {UNUSABLE_HINT}"


def write_check(path: str) -> str:
    """A POSIX ``sh`` snippet that exits 1 unless ``path`` is writable, printing the system's own
    error and then one line on stderr: :func:`unwritable_message` (with the pod's uid/gid) when
    the error is ``Permission denied``/``Operation not permitted``, else
    :func:`unusable_message`.

    The controller's command runs it first: ``uv tool install`` writes its cache and tools to the
    volume before the controller's own check (:func:`lab.openshift.admin.require_writable`)
    could run, and would fail with uv's words for it. ``why`` is the error's last ``: ``-part
    (``Permission denied``). ``path`` must need no shell quoting (the mount path is ours).

    It goes into a container ``command``, which Kubernetes expands first: ``$$`` becomes ``$``
    and ``$(NAME)`` an env var's value -- so no ``$$`` here, and every ``$(`` is a command
    substitution whose text is no env var's name."""
    if not re.fullmatch(r"[A-Za-z0-9/._-]+", path):
        raise ValueError(f"not a plain path: {path!r}")
    owned = unwritable_message(path, "${why:-unknown error}")
    other = unusable_message(path, "${why:-unknown error}")
    return (
        f'probe="{path}/.lab-write-probe"; '
        f'if ! err=$( {{ : > "$probe" && rm -f "$probe"; }} 2>&1 ); then '
        "printf '%s\\n' \"$err\" >&2; why=${err##*: }; "
        'case "$why" in "Permission denied"*|"Operation not permitted"*) '
        f'echo "{owned} (uid $(id -u 2>/dev/null), gid $(id -g 2>/dev/null))" >&2;; '
        f'*) echo "{other}" >&2;; esac; exit 1; fi'
    )


def trust_volume_repos() -> str:
    """A POSIX ``sh`` snippet that writes ``$HOME/.gitconfig`` trusting every git repository
    (``safe.directory = *``); the controller's command runs it before ``uv tool install``.

    uv keeps a git dependency's checkout under ``UV_CACHE_DIR``, on the volume -- and the default
    lab spec is a ``git+https`` URL. A volume that shows every file as one fixed owner (an EFS
    access point: uid 1076, while OpenShift runs the pod as its namespace's uid) makes git refuse
    those repositories as "dubious ownership", and the controller crash-looped on it (v0.15.0's
    roll-forward on the sandbox). It has to be a config *file*: git drops ``GIT_CONFIG_COUNT`` and
    ``-c`` settings for the ``git clone --local`` uv runs from its cache. Global, not
    ``GIT_CONFIG_SYSTEM``, which would replace an image's own ``/etc/gitconfig`` (a mirror, a
    proxy). Trusting all is safe here: the volume is this namespace's, written only by its pods.
    The job pods' wrapper does the same before ``uv sync``. Overwrites: a restarted container
    keeps ``/tmp``, and the controller's HOME holds nothing else."""
    return "mkdir -p \"$HOME\" && printf '[safe]\\n\\tdirectory = *\\n' > \"$HOME/.gitconfig\""


def namespace_objects(
    settings: OcpSettings,
    *,
    token: str,
    wrapper_source: str,
    lab_wheel: tuple[str, bytes] | None = None,
) -> list[dict[str, Any]]:
    """The namespace's one-time setup. ``lab-schedule`` is deliberately absent (``window set``).

    ``lab_wheel`` is ``(file name, bytes)`` of a locally built lab wheel: it ships as ConfigMap
    ``lab-wheel`` (``binaryData``) mounted read-only at ``/lab-wheel`` in the controller, which is
    how unreleased code (or a cluster with no GitHub egress) gets the lab. Pointing
    ``settings.lab_spec`` at it is the caller's choice."""
    ns = settings.namespace
    pvc_spec: dict[str, Any] = {
        "accessModes": ["ReadWriteMany"],
        "resources": {"requests": {"storage": settings.volume_size}},
    }
    if settings.storage_class:
        pvc_spec["storageClassName"] = settings.storage_class

    ctrl_env: list[dict[str, Any]] = [
        {"name": "HOME", "value": "/tmp/home"},
        {"name": "UV_CACHE_DIR", "value": f"{DATA_MOUNT}/uv-cache"},
        {"name": "UV_TOOL_DIR", "value": f"{DATA_MOUNT}/tools/envs"},
        {"name": "UV_TOOL_BIN_DIR", "value": f"{DATA_MOUNT}/tools/bin"},
        {
            "name": "LAB_OCP_TOKEN",
            "valueFrom": {"secretKeyRef": {"name": "lab-controller-token", "key": "token"}},
        },
    ]
    # What the controller's own OcpSettings.from_env reads back: the settings every segment Job
    # is built with (the image always -- the resolved one, a mirror included; `lab_spec` is also
    # what the command below installs). Unset ones are left out, so a re-run of setup without
    # one drops it (the Deployment is replaced, never merged).
    for field, var in SETTINGS_ENV.items():
        value = getattr(settings, field)
        if value is not None:
            ctrl_env.append({"name": var, "value": str(value)})
    if settings.index_url:
        ctrl_env.append({"name": "UV_DEFAULT_INDEX", "value": settings.index_url})
    if settings.https_proxy:
        ctrl_env.append({"name": "HTTPS_PROXY", "value": settings.https_proxy})
        ctrl_env.append({"name": "NO_PROXY", "value": NO_PROXY})
    ca_env, ca_mount, ca_volume = ca_bundle_parts(settings)
    ctrl_env += ca_env
    command = (
        f"{write_check(DATA_MOUNT)}; {trust_volume_repos()}; "
        'uv tool install "$LAB_OCP_LAB_SPEC" && '
        f"exec {DATA_MOUNT}/tools/bin/lab openshift controller --namespace {ns}"
    )
    ctrl_labels = {**MANAGED_BY, "app": "lab-controller"}
    mounts: list[dict[str, Any]] = [{"name": "lab-data", "mountPath": DATA_MOUNT}]
    volumes: list[dict[str, Any]] = [
        {"name": "lab-data", "persistentVolumeClaim": {"claimName": "lab-data"}}
    ]
    if ca_mount is not None and ca_volume is not None:
        mounts.append(ca_mount)
        volumes.append(ca_volume)
    wheel_cm: list[dict[str, Any]] = []
    if lab_wheel is not None:
        fname, blob = lab_wheel
        mounts.append({"name": WHEEL_CONFIGMAP, "mountPath": WHEEL_MOUNT, "readOnly": True})
        volumes.append({"name": WHEEL_CONFIGMAP, "configMap": {"name": WHEEL_CONFIGMAP}})
        wheel_cm.append({
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": _meta(WHEEL_CONFIGMAP, ns),
            "binaryData": {fname: base64.b64encode(blob).decode("ascii")},
        })

    pod_spec: dict[str, Any] = {
        "serviceAccountName": "lab-controller",
        "containers": [
            {
                "name": CONTROLLER_CONTAINER,
                "image": settings.image,
                "command": ["sh", "-c", command],
                "env": ctrl_env,
                "ports": [{"containerPort": CONTROLLER_PORT}],
                "readinessProbe": {
                    "httpGet": {"path": "/healthz", "port": CONTROLLER_PORT},
                    "periodSeconds": 10,
                },
                # /healthz is 503 once the tick loop has stalled (I2): restart it, after 5
                # minutes of failures. The startup probe holds this off while `uv tool install`
                # runs (no server yet) -- up to 30 minutes on a slow index.
                "livenessProbe": {
                    "httpGet": {"path": "/healthz", "port": CONTROLLER_PORT},
                    "periodSeconds": 30,
                    "failureThreshold": 10,
                    "timeoutSeconds": 5,
                },
                "startupProbe": {
                    "httpGet": {"path": "/healthz", "port": CONTROLLER_PORT},
                    "periodSeconds": 10,
                    "failureThreshold": 180,
                },
                "resources": {
                    "requests": {"cpu": "100m", "memory": "256Mi"},
                    "limits": {"cpu": "500m", "memory": "512Mi"},
                },
                "volumeMounts": mounts,
                "securityContext": _security_context(),
            }
        ],
        "volumes": volumes,
    }
    # The pod reads its wrapper and wheel only at start: a rebuilt one with the same file name
    # must change the pod template, or nothing rolls the controller. The rest of the template is
    # in the digest too, so the annotation names this exact template (CONFIG_HASH_ANNOTATION).
    digest = hashlib.sha256()
    digest.update(json.dumps({"labels": ctrl_labels, "spec": pod_spec}, sort_keys=True).encode())
    digest.update(b"\0" + wrapper_source.encode())
    if lab_wheel is not None:
        digest.update(b"\0" + lab_wheel[0].encode() + b"\0" + lab_wheel[1])

    return [
        {
            "apiVersion": "v1",
            "kind": "PersistentVolumeClaim",
            "metadata": _meta("lab-data", ns),
            "spec": pvc_spec,
        },
        {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": _meta("lab-controller", ns)},
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "Role",
            "metadata": _meta("lab-controller", ns),
            "rules": [
                {
                    "apiGroups": ["batch"],
                    "resources": ["jobs"],
                    "verbs": ["get", "list", "watch", "create", "delete", "patch"],
                },
                {
                    "apiGroups": [""],
                    "resources": ["pods", "pods/log"],
                    "verbs": ["get", "list", "watch"],
                },
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "verbs": ["get", "list", "watch", "create", "update", "patch"],
                },
                {
                    # create/patch: the controller records LabGpuReleaseUnconfirmed on the Job.
                    "apiGroups": [""],
                    "resources": ["events"],
                    "verbs": ["get", "list", "watch", "create", "patch"],
                },
            ],
        },
        {
            "apiVersion": "rbac.authorization.k8s.io/v1",
            "kind": "RoleBinding",
            "metadata": _meta("lab-controller", ns),
            "roleRef": {
                "apiGroup": "rbac.authorization.k8s.io",
                "kind": "Role",
                "name": "lab-controller",
            },
            "subjects": [{"kind": "ServiceAccount", "name": "lab-controller", "namespace": ns}],
        },
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": _meta("lab-controller-token", ns),
            "type": "Opaque",
            "stringData": {"token": token},
        },
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": _meta("lab-wrapper", ns),
            "data": {"wrapper.py": wrapper_source},
        },
        {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": _meta("lab-cancel", ns),
            "data": {},
        },
        *wheel_cm,
        {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": _meta("lab-controller", ns),
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "selector": {"matchLabels": {"app": "lab-controller"}},
                "template": {
                    "metadata": {
                        "labels": ctrl_labels,
                        "annotations": {CONFIG_HASH_ANNOTATION: digest.hexdigest()},
                    },
                    "spec": pod_spec,
                },
            },
        },
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": _meta("lab-controller", ns),
            "spec": {
                "selector": {"app": "lab-controller"},
                "ports": [{"port": CONTROLLER_PORT, "targetPort": CONTROLLER_PORT}],
            },
        },
    ]
