"""Preflight — "will this launch work?", asked before it costs a provision.

LAB-BUGS §8 closed with "a `lab doctor` readout would also pre-empt it." It was never built, and
the live GCP bring-up paid for that: APIs disabled, then six missing IAM roles, then the ADC daemon
gotcha — each discovered by a failed command, in series, each costing a provisioning round trip.

Every check here maps to a failure this project actually hit. Two rules keep the cure from being
worse than the disease:

* **Fail-open on error.** A check that cannot answer — a 5xx, a timeout, a missing library, an API
  that is itself disabled — is ``skip``, and ``skip`` never blocks a launch. A preflight that
  refused a job because the *preflight* broke would be strictly worse than no preflight.
* **Fail-closed only on a definitive negative.** Only a check that positively established "this
  cannot work" (quota is zero, a required API is off, a permission is absent) blocks.

That distinction is not theoretical. On the first live run the billing check got a 403 saying the
*Cloud Billing API* was disabled — which says nothing about whether billing is enabled, on a
project that was demonstrably billing fine. Under a naive reading that is a hard failure; under
these rules it is a ``skip``.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from lab import events
from lab._util import atomic_write_text, file_lock
from lab.models import ResourceRequest
from pydantic import BaseModel

Status = Literal["ok", "warn", "fail", "skip"]

# Per-check cache lifetimes. Credentials and grants change rarely; quota moves when a VM starts,
# so it gets a short one. The cache exists so the auto-preflight costs nothing on the common path.
_TTL_S: dict[str, float] = {
    "adc": 3600.0,
    "sky_daemon": 3600.0,
    "project": 3600.0,
    "billing": 86400.0,
    "apis": 86400.0,
    "iam": 86400.0,
    "quota_cpu": 3600.0,
    "quota_gpu": 3600.0,
    "quota_disk": 3600.0,
    # A verdict on the OpenShift controller's tick loop (stalled or not) is about right now.
    "ocp_controller": 60.0,
}
_DEFAULT_TTL_S = 3600.0

# Checks cheap and decisive enough to run automatically before every remote launch. `sky_daemon`
# is excluded: it shells out to `sky check`, which takes seconds, and its finding is a warning.
QUICK_CHECKS = (
    "adc", "project", "apis", "iam", "quota_cpu", "quota_gpu", "quota_disk", "catalog",
    # OpenShift: everything but the rights reviews (a round trip each). The egress probe is in:
    # a job whose uv.lock downloads from a host the cluster cannot reach fails its setup hours
    # later, in a window (E1); its passing verdict is cached per uv.lock (_LOCK_DEPENDENT).
    "ocp_login", "ocp_controller", "ocp_schedule", "ocp_quota", "ocp_storage", "ocp_gpu",
    "ocp_mounts", "ocp_secrets", "ocp_egress",
    # Fleet runs: the Vast checks are local presence checks only (no API call, no secret read).
    # RunPod's and Salad's keys and the fleet watcher's heartbeat are each a few read-only
    # calls bounded at PROBE_TIMEOUT_S, and run only when the run names their provider.
    "fleet_extra", "vast_key", "r2", "runpod_key", "salad_key", "fleet_watcher",
)

# Checks that are never served from cache. Two reasons, both load-bearing:
#   * they publish into ``ctx`` (credentials, the project, the resolved instance type) that later
#     checks read — a cached verdict carries the answer but not the side effect, which silently
#     left every downstream check credential-less;
#   * they are local anyway (a file read and a catalog lookup), so caching buys nothing.
#   * the OpenShift schedule and quota change minute to minute (a window edit, a job finishing),
#     and ``ocp_login`` publishes the namespace that keys every later OpenShift verdict.
#   * ``ocp_secrets`` is one GET per Secret, and a Secret deleted after an ``ok`` must not ride
#     a cached verdict to a pod that holds its GPUs and never starts.
#   * a fleet provider's key (a scope removed, a key rotated) and the fleet watcher's heartbeat
#     (it goes stale in 5 min) are about right now, like ``vast_key``.
_NEVER_CACHE = frozenset(
    {"adc", "project", "catalog", "local", "ocp_login", "ocp_schedule", "ocp_quota",
     "ocp_secrets", "fleet_extra", "vast_key", "r2", "runpod_key", "salad_key",
     "fleet_watcher"}
)

#: The ``"fleet"`` checks that belong to providers: each runs only when the run names one of
#: its providers (``preflight("fleet", ..., providers=...)``). A check not named here
#: (``fleet_extra``, ``r2``) runs for every fleet run. The watcher is the Salad gate's
#: requirement and RunPod's backstop; a Vast-only run does not ask about it.
_FLEET_CHECK_PROVIDERS: dict[str, frozenset[str]] = {
    "vast_key": frozenset({"vast"}),
    "balance": frozenset({"vast"}),
    "runpod_key": frozenset({"runpod"}),
    "salad_key": frozenset({"salad"}),
    "fleet_watcher": frozenset({"runpod", "salad"}),
}

#: Each read-only call a fleet check makes is given up after this many seconds (``requests``'
#: own timeout, and the call as a whole): a doctor that hangs on a provider is worse than none.
PROBE_TIMEOUT_S = 10.0

# Checks whose verdict depends on the *shape* being launched, not just the account. Their cache
# key carries a fingerprint of that shape; without it a `--cpus 4` run's disk verdict was served
# to a later `--gpu T4:1` run, which asks about a different size in different regions.
_SHAPE_DEPENDENT = frozenset(
    {"quota_cpu", "quota_gpu", "quota_disk", "ocp_schedule", "ocp_quota", "ocp_gpu", "ocp_mounts"}
)


# The ``ctx`` key under which a check lists itself (a set of names) when this verdict must not
# be cached although its status is cacheable.
NO_CACHE_CTX = "no_cache"


# Checks whose verdict depends on the project's ``uv.lock`` (the hosts it downloads from): their
# cache key carries the lock's sha256, so a re-lock against another index is asked afresh.
_LOCK_DEPENDENT = frozenset({"ocp_egress"})


def _lock_key(repo: Path | None) -> str:
    if repo is None:
        return "-"
    from lab.manifest import uv_lock_sha256

    try:
        return uv_lock_sha256(Path(repo) / "uv.lock")
    except OSError:
        return "no-lock"


def _shape_key(res: ResourceRequest) -> str:
    """Fingerprint of everything that can change a shape-dependent verdict.

    ``max_hourly_usd`` belongs here even though no check reads it directly: it changes which
    regions are *candidates*, and the quota checks ask about the cheapest candidates. Caught live —
    a `--price-cap 0.001` run left no candidates at all, fell back to checking us-central1, and
    cached that under the key an uncapped run of the same size would look up.

    ``memory`` (and ``gpus``) belong for the same reason: they change the instance type the
    catalog resolves, hence its vCPU count, hence the ``quota_cpu`` verdict.
    """
    return (
        f"{res.cpus}/{res.memory}/{res.gpus}/{res.disk_size}/{res.accelerators}/{res.region}"
        f"/{res.zone}/{res.use_spot}/{res.spot_fallback}/{res.max_hourly_usd}"
        f"/{res.openshift.mounts if res.openshift else ''}"
    )


# Only verdicts that let a launch proceed are cached. A ``fail`` is the one verdict the user is
# about to act on — it carries a fix — so serving it from cache for 24h (apis/iam) or 1h (quota)
# kept preflight refusing every submit after the fix had been applied. A ``skip`` means "could not
# answer", which is not a finding worth remembering.
_CACHEABLE: frozenset[Status] = frozenset({"ok", "warn"})


# Project-level permissions SkyPilot needs on GCP. Verified against the live project: GCP's
# projects.testIamPermissions accepts all of these and returns the subset the caller holds.
# Permissions, not roles, so a custom role granting the same access does not read as broken.
GCP_REQUIRED_PERMISSIONS = (
    "compute.instances.create",
    "compute.instances.delete",
    "compute.instances.list",
    "compute.disks.create",
    "compute.disks.delete",
    "iam.serviceAccounts.actAs",
    "serviceusage.services.use",
    "resourcemanager.projects.getIamPolicy",
    "storage.buckets.create",
    "storage.buckets.delete",
)

GCP_REQUIRED_APIS = ("compute.googleapis.com", "cloudresourcemanager.googleapis.com")

# How many of the cheapest candidate regions to check regional quota in. Quota is per-region and
# the optimizer may pick any of ~40, so checking one proves little and checking all is far too
# slow; a handful establishes whether the project has quota *somewhere* it would plausibly land.
# A handful is evidence, not proof: "none of them has quota" blocks only when they are every
# candidate (see _quota_regions), and is a warning otherwise.
_QUOTA_REGIONS_TO_CHECK = 3


class CheckResult(BaseModel):
    """One preflight finding. ``fix`` is the command or console action that resolves it."""

    name: str
    status: Status
    detail: str
    fix: str | None = None

    @property
    def blocking(self) -> bool:
        return self.status == "fail"


def _ok(name: str, detail: str) -> CheckResult:
    return CheckResult(name=name, status="ok", detail=detail)


def _fail(name: str, detail: str, fix: str) -> CheckResult:
    return CheckResult(name=name, status="fail", detail=detail, fix=fix)


def _warn(name: str, detail: str, fix: str | None = None) -> CheckResult:
    return CheckResult(name=name, status="warn", detail=detail, fix=fix)


def _skip(name: str, detail: str) -> CheckResult:
    return CheckResult(name=name, status="skip", detail=detail)


# --------------------------------------------------------------------------------------------
# Result cache
# --------------------------------------------------------------------------------------------


class CheckCache:
    """Per-(cloud, project, check) results with per-check TTLs. Best-effort; never raises.

    Without this the auto-preflight would add half a dozen API round trips to every submit, which
    is exactly the kind of tax that gets a safety feature switched off.
    """

    FILENAME = "doctor_cache.json"

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @classmethod
    def for_home(cls, home: Path) -> CheckCache:
        return cls(Path(home) / cls.FILENAME)

    def _load(self) -> dict[str, Any]:
        try:
            raw = json.loads(self.path.read_text())
            return raw if isinstance(raw, dict) else {}
        except Exception:  # noqa: BLE001 — absent/corrupt means "nothing cached"
            return {}

    def get(self, key: str, *, now_s: float | None = None) -> CheckResult | None:
        now_s = time.time() if now_s is None else now_s
        entry = self._load().get(key)
        if not isinstance(entry, dict):
            return None
        try:
            name = str(entry["result"]["name"])
            if now_s - float(entry["at"]) >= _TTL_S.get(name, _DEFAULT_TTL_S):
                return None
            result = CheckResult.model_validate(entry["result"])
        except Exception:  # noqa: BLE001
            return None
        # An older version cached `fail` verdicts; never serve one (see _CACHEABLE).
        return result if result.status in _CACHEABLE else None

    def put(self, key: str, result: CheckResult, *, now_s: float | None = None) -> None:
        now_s = time.time() if now_s is None else now_s
        try:
            # Locked load-modify-save: concurrent preflights (a sweep's shards) otherwise drop
            # each other's entries.
            with file_lock(self.path):
                data = self._load()
                data[key] = {"at": now_s, "result": result.model_dump()}
                atomic_write_text(self.path, json.dumps(data, sort_keys=True))
        except Exception:  # noqa: BLE001 — a cache write must never fail a submit
            pass


# --------------------------------------------------------------------------------------------
# GCP checks
# --------------------------------------------------------------------------------------------


def _gcp_clients() -> tuple[Any, str]:
    """(credentials, project). Raises GcpNotConfigured when GCP isn't set up here."""
    from lab.backends.skypilot import _gcp_default_credentials

    creds, project = _gcp_default_credentials()
    if not project:
        from lab.backends.skypilot import GcpNotConfigured

        raise GcpNotConfigured("no GCP project selected")
    return creds, str(project)


def _build(creds: Any, api: str, version: str) -> Any:
    from googleapiclient import discovery  # type: ignore[import-untyped]

    return discovery.build(api, version, credentials=creds, cache_discovery=False)


@contextmanager
def _quiet_google_http() -> Iterator[None]:
    """Silence googleapiclient's own WARNING for HTTP errors while checks run.

    A check that gets a 403 reports it as a `skip` or a `fail` with a fix — in the user's terms,
    on the right line of the table. The library's raw "Encountered 403 Forbidden with reason
    PERMISSION_DENIED" adds nothing and reads as an alarm above output that is deliberately calm
    about it. Scoped to this block, so nothing else in the process loses the warning.
    """
    logger = logging.getLogger("googleapiclient.http")
    previous = logger.level
    logger.setLevel(logging.ERROR)
    try:
        yield
    finally:
        logger.setLevel(previous)


def _principal(creds: Any) -> str:
    """A human-readable identity for the ADC in use, without ever printing the credential."""
    for attr in ("service_account_email", "signer_email", "quota_project_id"):
        value = getattr(creds, attr, None)
        if value:
            return str(value)
    return type(creds).__name__


def check_adc(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    try:
        creds, project = _gcp_clients()
    except Exception as e:  # noqa: BLE001
        return _fail(
            "adc",
            f"no usable application-default credentials: {e}",
            "gcloud auth application-default login — or set GOOGLE_APPLICATION_CREDENTIALS "
            "in .env to a service-account key path",
        )
    ctx["creds"], ctx["project"] = creds, project
    key_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    where = f" (key {key_path})" if key_path else ""
    return _ok("adc", f"{_principal(creds)}{where}")


def check_project(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    project = ctx.get("project")
    if not project:
        return _fail(
            "project",
            "no GCP project selected",
            "gcloud config set project <id>, or GOOGLE_CLOUD_PROJECT=<id> in .env",
        )
    return _ok("project", str(project))


def check_sky_daemon(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """Ask SkyPilot's own daemon whether GCP works *for it*.

    `.env` configures the lab process; SkyPilot runs a long-lived API server that does not inherit
    it, so the daemon can disagree with everything the checks above just verified. That divergence
    is the documented GCP-CREDS-3 gotcha, and this is the only check that can see it.
    """
    try:
        proc = subprocess.run(
            ["sky", "check", "gcp"], capture_output=True, text=True, timeout=120
        )
    except Exception as e:  # noqa: BLE001 — sky missing or slow: not our verdict to give
        return _skip("sky_daemon", f"could not run `sky check gcp`: {e}")
    out = f"{proc.stdout}\n{proc.stderr}"
    if "GCP: enabled" in out:
        return _ok("sky_daemon", "SkyPilot's API server can use GCP")
    if "GCP: disabled" in out:
        return _fail(
            "sky_daemon",
            "SkyPilot's API server reports GCP disabled even though ADC resolves here — the "
            "daemon does not inherit .env",
            "uv run sky api stop  (the next lab command restarts it with this environment), or "
            "symlink the key to ~/.config/gcloud/application_default_credentials.json",
        )
    return _skip("sky_daemon", "could not parse `sky check gcp` output")


def check_apis(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    creds, project = ctx.get("creds"), ctx.get("project")
    if creds is None or not project:
        return _skip("apis", "no credentials to check with")
    try:
        su = _build(creds, "serviceusage", "v1")
        off = []
        for api in GCP_REQUIRED_APIS:
            state = su.services().get(name=f"projects/{project}/services/{api}").execute()
            if str(state.get("state")) != "ENABLED":
                off.append(api)
    except Exception as e:  # noqa: BLE001 — cannot answer -> do not block
        return _skip("apis", f"could not read service states: {str(e)[:160]}")
    if off:
        return _fail(
            "apis",
            f"disabled: {', '.join(off)}",
            f"gcloud services enable {' '.join(off)} (needs roles/serviceusage.serviceUsageAdmin)",
        )
    return _ok("apis", ", ".join(GCP_REQUIRED_APIS))


def check_billing(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    creds, project = ctx.get("creds"), ctx.get("project")
    if creds is None or not project:
        return _skip("billing", "no credentials to check with")
    try:
        api = _build(creds, "cloudbilling", "v1")
        info = api.projects().getBillingInfo(name=f"projects/{project}").execute()
    except Exception as e:  # noqa: BLE001
        # Seen live: a 403 because the *Cloud Billing API itself* is disabled. That is not
        # evidence about billing — the project was billing fine — so it must not block. Say that
        # in one line rather than pasting the library's URL-laden 403 into the table.
        if "has not been used in project" in str(e) or "SERVICE_DISABLED" in str(e):
            return CheckResult(
                name="billing",
                status="skip",
                detail="not checked — the Cloud Billing API is off, which says nothing about "
                "whether billing itself is enabled",
                fix="gcloud services enable cloudbilling.googleapis.com (optional; only makes "
                "this check possible)",
            )
        return _skip("billing", f"could not read billing info: {str(e)[:160]}")
    if not info.get("billingEnabled"):
        return _fail(
            "billing",
            "the project has no active billing account",
            "attach a billing account in the console; provisioning fails without one",
        )
    return _ok("billing", str(info.get("billingAccountName", "enabled")))


def check_iam(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    creds, project = ctx.get("creds"), ctx.get("project")
    if creds is None or not project:
        return _skip("iam", "no credentials to check with")
    try:
        crm = _build(creds, "cloudresourcemanager", "v1")
        got = crm.projects().testIamPermissions(
            resource=project, body={"permissions": list(GCP_REQUIRED_PERMISSIONS)}
        ).execute()
        have = set(got.get("permissions", []))
    except Exception as e:  # noqa: BLE001
        return _skip("iam", f"could not test permissions: {str(e)[:160]}")
    missing = [p for p in GCP_REQUIRED_PERMISSIONS if p not in have]
    if missing:
        return _fail(
            "iam",
            f"missing {len(missing)}: {', '.join(missing)}",
            "grant roles/compute.admin, roles/iam.serviceAccountUser, "
            "roles/iam.serviceAccountAdmin, roles/serviceusage.serviceUsageAdmin, "
            "roles/iam.securityReviewer, roles/storage.admin",
        )
    return _ok("iam", f"all {len(GCP_REQUIRED_PERMISSIONS)} required permissions present")


def _quota_regions(res: ResourceRequest, ctx: dict[str, Any]) -> tuple[list[str], bool]:
    """``(regions to check, complete)``: the pin, else the cheapest few candidates.

    ``complete`` says whether those are *every* region the launch could use. Only then is "no
    checked region has quota" a definitive negative; otherwise SkyPilot can fail over to a region
    nobody asked about, and blocking on a partial look would refuse a launch that works.
    """
    if res.region:
        return [res.region], True
    if res.zone:
        return [res.zone.rsplit("-", 1)[0]], True
    regions = list(dict.fromkeys(c.region for c in ctx.get("candidates") or []))
    if not regions:
        return ["us-central1"], False  # one region of ~40 proves nothing about the rest
    return regions[:_QUOTA_REGIONS_TO_CHECK], len(regions) <= _QUOTA_REGIONS_TO_CHECK


def _no_quota_verdict(
    name: str,
    found: dict[str, tuple[float, float] | None],
    want: float,
    what: str,
    *,
    complete: bool,
    fix: str,
) -> CheckResult:
    """The verdict when no checked region has ``want`` free — ``fail`` only if that is definitive.

    A metric a region does not report is "cannot tell" (a family metered under another name, or
    not at all), never zero, so any such region makes the whole answer a ``skip``. Definite
    numbers from only *some* of the usable regions are worth saying (``warn``), never blocking.
    """
    seen = ", ".join(
        f"{r}={q[0] - q[1]:.0f} free" if q is not None else f"{r}=not reported"
        for r, q in found.items()
    )
    if any(q is None for q in found.values()):
        return _skip(name, f"quota not reported for {what}, cannot tell ({seen})")
    if not complete:
        return _warn(
            name,
            f"none of the {len(found)} cheapest region(s) checked has {want:.0f} {what} free "
            f"({seen}); the launch may still land in a region not checked",
            fix,
        )
    return _fail(name, f"no region this launch can use has {want:.0f} {what} free ({seen})", fix)


def _region_quotas(compute: Any, project: str, region: str) -> dict[str, tuple[float, float]]:
    data = compute.regions().get(project=project, region=region).execute()
    return {
        str(q["metric"]): (float(q.get("limit", 0)), float(q.get("usage", 0)))
        for q in data.get("quotas", [])
        if "metric" in q
    }


def _gpu_family(accelerators: str | None) -> str | None:
    if not accelerators:
        return None
    return accelerators.partition(":")[0].upper().replace("-", "_")


def _gpu_count(accelerators: str | None) -> int:
    if not accelerators:
        return 0
    _, _, count = accelerators.partition(":")
    try:
        return int(count) if count else 1
    except ValueError:
        return 1


def check_quota_gpu(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """GPU quota, at **both** levels GCP enforces.

    A fresh project has a regional per-family quota *and* a separate global ``GPUS_ALL_REGIONS``
    ceiling, and a launch needs both. Verified live on this project: regional ``NVIDIA_T4_GPUS`` is
    1 in us-central1 and europe-west1 while ``GPUS_ALL_REGIONS`` is 0 — so a check reading only the
    regional number reports "ok" and the launch still fails. Reading only one level is the exact
    shape of bug this command exists to prevent.
    """
    family = _gpu_family(res.accelerators)
    if family is None:
        return _skip("quota_gpu", "no accelerators requested")
    if family.startswith("TPU"):
        # TPUs are metered as TPU_* quotas and do not draw on GPUS_ALL_REGIONS; judging them by
        # NVIDIA_*_GPUS failed every TPU request.
        return _skip("quota_gpu", f"{res.accelerators} is a TPU; GPU quota does not apply")
    creds, project = ctx.get("creds"), ctx.get("project")
    if creds is None or not project:
        return _skip("quota_gpu", "no credentials to check with")
    want = _gpu_count(res.accelerators)
    try:
        compute = _build(creds, "compute", "v1")
        info = compute.projects().get(project=project).execute()
        global_limit = next(
            (
                float(q.get("limit", 0))
                for q in info.get("quotas", [])
                if str(q.get("metric")) == "GPUS_ALL_REGIONS"
            ),
            None,
        )
        regions, complete = _quota_regions(res, ctx)
        metric = f"NVIDIA_{family}_GPUS"
        regional = {r: _region_quotas(compute, project, r).get(metric) for r in regions}
    except Exception as e:  # noqa: BLE001
        return _skip("quota_gpu", f"could not read GPU quota: {str(e)[:160]}")

    if global_limit is not None and global_limit < want:
        return _fail(
            "quota_gpu",
            f"global GPUS_ALL_REGIONS is {global_limit:.0f}, need {want} — this blocks every "
            "region regardless of per-region quota",
            "request an increase for 'GPUs (all regions)' (Global) in IAM & Admin > Quotas; "
            "a fresh project starts at 0 and approval can take up to 48h",
        )
    usable = {r: q for r, q in regional.items() if q is not None and q[0] - q[1] >= want}
    if not usable:
        return _no_quota_verdict(
            "quota_gpu",
            regional,
            want,
            metric,
            complete=complete,
            fix=f"request {metric} quota in a region you intend to use",
        )
    where = ", ".join(f"{r} {q[0] - q[1]:.0f} free" for r, q in usable.items())
    detail = f"{family}x{want}: {where}"
    if global_limit is not None:
        detail += f"; global GPUS_ALL_REGIONS={global_limit:.0f}"
    return _ok("quota_gpu", detail)


def _resolved_vcpus(res: ResourceRequest, ctx: dict[str, Any]) -> int | None:
    """vCPUs of the instance type this spec resolves to, from the catalog. None if unknown."""
    est = ctx.get("estimate")
    instance_type = getattr(est, "instance_type", None)
    if not instance_type:
        return None
    try:
        from sky import catalog

        vcpus, _mem = catalog.get_vcpus_mem_from_instance_type(
            str(instance_type), clouds=res.cloud or "vast"
        )
        return int(vcpus) if vcpus else None
    except Exception:  # noqa: BLE001 — derivation is a bonus, never a failure
        return None


def check_quota_cpu(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """Regional vCPU quota.

    Note what is *not* checked: ``PREEMPTIBLE_CPUS``. It is 0 on this project, and GCP documents
    that where preemptible quota was never granted, Spot VMs consume the standard ``CPUS`` quota
    instead. Failing on it would be a confident false positive.
    """
    # Prefer the vCPU count of the instance type that will actually provision. A `--gpu T4:1` job
    # names no vCPUs but lands on n1-highmem-4 and consumes 4 of them; checking only what the user
    # typed would skip the check on exactly the specs most likely to be quota-blocked.
    want = res.cpus or _resolved_vcpus(res, ctx) or 0
    if not want:
        return _skip("quota_cpu", "no vCPU count requested and none derivable from the catalog")
    creds, project = ctx.get("creds"), ctx.get("project")
    if creds is None or not project:
        return _skip("quota_cpu", "no credentials to check with")
    try:
        compute = _build(creds, "compute", "v1")
        regions, complete = _quota_regions(res, ctx)
        quotas = {r: _region_quotas(compute, project, r).get("CPUS") for r in regions}
    except Exception as e:  # noqa: BLE001
        return _skip("quota_cpu", f"could not read CPU quota: {str(e)[:160]}")
    usable = {r: q for r, q in quotas.items() if q is not None and q[0] - q[1] >= want}
    if not usable:
        return _no_quota_verdict(
            "quota_cpu",
            quotas,
            want,
            "vCPUs (CPUS)",
            complete=complete,
            fix="request a CPUS quota increase for the region you intend to use",
        )
    return _ok("quota_cpu", f"{want} vCPU: {', '.join(usable)} ok")


# The regional quota metric each GCP persistent-disk type draws on. pd-balanced is metered with
# pd-ssd, not with pd-standard. Hyperdisk types have their own quotas and are deliberately absent:
# a type missing here is "cannot tell", never a guess.
_DISK_TYPE_QUOTA_METRIC = {
    "pd-standard": "DISKS_TOTAL_GB",
    "pd-balanced": "SSD_TOTAL_GB",
    "pd-ssd": "SSD_TOTAL_GB",
}


def _gcp_boot_disk_type(instance_type: str | None) -> str | None:
    """The boot-disk type SkyPilot provisions for this instance type, or None if unknowable.

    The lab never sets ``disk_tier``, so SkyPilot uses its default tier (MEDIUM): pd-balanced on
    most series, hyperdisk-balanced on n4/a4/a3-ultragpu. Asked of SkyPilot's own mapping
    (``sky.clouds.GCP._get_disk_type``) so a SkyPilot upgrade that changes it is followed, not
    contradicted; a private API, hence the broad fallback to "unknown".
    """
    if not instance_type:
        return None
    try:
        from sky.clouds import GCP

        return str(GCP._get_disk_type(instance_type, None))
    except Exception:  # noqa: BLE001 — no sky, or its internals moved: cannot tell
        return None


def check_quota_disk(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """Regional disk quota for the boot disk, in the metric its disk *type* draws on.

    This read ``DISKS_TOTAL_GB`` — pd-standard's quota — while SkyPilot provisions pd-balanced
    (``SSD_TOTAL_GB``), so it judged every launch by a quota the launch never touches.
    """
    want = res.disk_size or 0
    if not want:
        return _skip("quota_disk", "no explicit disk size requested")
    creds, project = ctx.get("creds"), ctx.get("project")
    if creds is None or not project:
        return _skip("quota_disk", "no credentials to check with")
    disk_type = _gcp_boot_disk_type(getattr(ctx.get("estimate"), "instance_type", None))
    metric = _DISK_TYPE_QUOTA_METRIC.get(disk_type or "")
    if metric is None:
        return _skip(
            "quota_disk",
            f"boot disk type {disk_type or 'unknown'} has no persistent-disk quota metric to check",
        )
    try:
        compute = _build(creds, "compute", "v1")
        regions, complete = _quota_regions(res, ctx)
        quotas = {r: _region_quotas(compute, project, r).get(metric) for r in regions}
    except Exception as e:  # noqa: BLE001
        return _skip("quota_disk", f"could not read disk quota: {str(e)[:160]}")
    usable = {r: q for r, q in quotas.items() if q is not None and q[0] - q[1] >= want}
    if not usable:
        return _no_quota_verdict(
            "quota_disk",
            quotas,
            want,
            f"GB of {disk_type} ({metric})",
            complete=complete,
            fix=f"request a {metric} increase for the region you intend to use",
        )
    return _ok("quota_disk", f"{want} GB {disk_type} ({metric}): {', '.join(usable)} ok")


def check_catalog(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """What the spec resolves to and what it will cost — the only check needing no credentials."""
    from lab import placement

    try:
        est = placement.estimate(res)
    except Exception as e:  # noqa: BLE001
        return _skip("catalog", f"catalog unavailable: {str(e)[:160]}")
    if est is None:
        return _warn(
            "catalog",
            "SkyPilot's catalog cannot price this spec, so cost guardrails will not apply to it",
            "check --cpus/--memory/--accelerators name a shape this cloud offers",
        )
    ctx["estimate"] = est
    # Reuse the type the estimate already resolved rather than asking the catalog again: this
    # runs on every remote submit, and a 32-shard sweep pays it 32 times.
    ctx["candidates"] = placement.candidates(res, instance_type=est.instance_type)
    detail = (
        f"{est.instance_type}, {est.regions} region(s), "
        f"${est.best_hourly_usd:.4f}-${est.worst_hourly_usd:.4f}/hr incl. "
        f"${est.storage_usd:.4f} disk"
    )
    if est.excluded_zones:
        detail += f" ({est.excluded_zones} zone(s) memoised as exhausted)"
    return _ok("catalog", detail)


def check_vast_balance(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    from lab.backends.skypilot import vast_balance

    try:
        bal = vast_balance()
    except Exception as e:  # noqa: BLE001
        return _skip("balance", f"could not read Vast balance: {str(e)[:160]}")
    if bal is None:
        return _skip("balance", "Vast balance unavailable")
    if bal <= 0:
        return _fail(
            "balance",
            f"Vast account balance is ${bal:.2f}",
            "top up at https://cloud.vast.ai/billing — rentals are rejected at zero",
        )
    return _ok("balance", f"${bal:.2f}")


def _do_credential_paths() -> list[Path]:
    """Where SkyPilot looks for doctl's config — ``POSSIBLE_CREDENTIALS_PATHS`` in
    ``sky/provision/do/utils.py``, replicated (it is computed at SkyPilot's import time) and
    pinned to it by a drift test. Note what is *not* here: ``$DIGITALOCEAN_TOKEN`` (SkyPilot never
    reads it), ``~/.config`` when ``$XDG_CONFIG_HOME`` points elsewhere, and the snap package's
    ``~/snap/doctl/current/.config``."""
    return [
        Path(os.path.expanduser("~/Library/Application Support/doctl/config.yaml")),
        Path(
            os.path.expanduser(
                os.path.join(os.getenv("XDG_CONFIG_HOME", "~/.config/"), "doctl/config.yaml")
            )
        ),
    ]


def check_do_token(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """A doctl config where SkyPilot reads it — the only DO credential SkyPilot uses.

    This used to accept ``$DIGITALOCEAN_TOKEN`` or ``~/.config/doctl/config.yaml``: SkyPilot
    ignores the first, and does not read the second once ``$XDG_CONFIG_HOME`` is set, so the check
    passed launches that then died with "No credentials found" after the submit.
    """
    paths = _do_credential_paths()
    found = next((p for p in paths if p.exists()), None)
    if found is not None:
        return _ok("token", f"doctl config at {found}")
    unread = []
    if os.environ.get("DIGITALOCEAN_TOKEN") or os.environ.get("DIGITALOCEAN_ACCESS_TOKEN"):
        unread.append("DIGITALOCEAN_TOKEN is set, but SkyPilot never reads it")
    snap = Path.home() / "snap" / "doctl" / "current" / ".config" / "doctl" / "config.yaml"
    if snap.exists():
        unread.append(f"the snap doctl config at {snap} exists, but SkyPilot does not read snap")
    stray = Path.home() / ".config" / "doctl" / "config.yaml"
    if stray.exists() and stray not in paths:
        unread.append(f"{stray} exists, but XDG_CONFIG_HOME points SkyPilot elsewhere")
    detail = "no doctl config where SkyPilot reads it (" + ", ".join(map(str, paths)) + ")"
    if unread:
        detail += "; " + "; ".join(unread)
    return _fail(
        "token",
        detail,
        f"doctl auth init (writes {paths[1]}), or copy/symlink an existing doctl config there",
    )


def check_fleet_extra(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """The ``fleet`` extra (vastai-sdk + boto3) is installed: the loop rents through one and
    coordinates through the other. Looked up, not imported."""
    from importlib.util import find_spec

    missing = [m for m in ("vastai_sdk", "boto3") if find_spec(m) is None]
    if missing:
        return _fail(
            "fleet_extra",
            f"not installed: {', '.join(missing)}",
            "install the fleet extra: uv add 'laboratory[fleet]' (or uv sync --extra fleet)",
        )
    return _ok("fleet_extra", "vastai-sdk and boto3 are installed")


def _vast_key_files() -> list[Path]:
    """Where vastai-sdk looks for the API key after ``$VAST_API_KEY``: the XDG config file
    (``$XDG_CONFIG_HOME``, else ``~/.config``) and the legacy ``~/.vast_api_key``."""
    config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return [Path(config) / "vastai" / "vast_api_key", Path.home() / ".vast_api_key"]


def check_vast_key(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """A Vast API key is *present* where vastai-sdk reads it. Presence only: the variable is
    tested for being non-empty and the files for existing — the key itself is never read, and
    never printed (FR-J1)."""
    if os.environ.get("VAST_API_KEY"):
        return _ok("vast_key", "found in $VAST_API_KEY (not read)")
    for path in _vast_key_files():
        if path.is_file():
            return _ok("vast_key", f"found at {path} (not read)")
    return _fail(
        "vast_key",
        "no Vast API key: $VAST_API_KEY is unset and none of "
        + ", ".join(str(p) for p in _vast_key_files())
        + " exists",
        "vastai set api-key <KEY> (writes the config file), or export VAST_API_KEY",
    )


def check_fleet_r2(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """R2 is configured: a fleet's machines get their code, assignments and result slots through
    pre-signed R2 URLs, so without it nothing can be handed out."""
    from lab.storage import r2_enabled

    if r2_enabled():
        return _ok("r2", "R2 is configured (LAB_R2_ENDPOINT + credentials)")
    return _fail(
        "r2",
        "R2 is not configured: a fleet run coordinates its machines through it",
        "set LAB_R2_ENDPOINT (in .env) and R2 credentials (~/.cloudflare/r2.credentials or "
        "AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY)",
    )


def _exposed_key_file(env_var: str) -> str | None:
    """Why the file ``$<env_var>_FILE`` names is exposed -- readable by its group or by others
    -- or ``None``. Only when the key comes from that file (``$<env_var>`` itself unset). Never
    a reason to block: the key still works, and the fix is a ``chmod`` (spec 7.3)."""
    if os.environ.get(env_var, "").strip():
        return None
    raw = os.environ.get(f"{env_var}_FILE", "").strip()
    if not raw:
        return None
    try:
        mode = Path(raw).expanduser().stat().st_mode & 0o777
    except OSError:
        return None  # unreadable files are read_key's finding, not this one's
    who = [w for bit, w in ((0o040, "its group"), (0o004, "others")) if mode & bit]
    if not who:
        return None
    return f"{env_var}_FILE {raw} is readable by {' and '.join(who)} (mode {mode:03o})"


#: The RunPod key scopes ``runpod_key`` proves, each by one read-only GET (path under ``/v2``,
#: query). A 403 is that scope missing. ``pods:write`` has no read-only probe: the first rent
#: shows it (and stops RunPod for the run, ``runpod.FORBIDDEN_POOLS_TO_STOP``).
_RUNPOD_SCOPE_PROBES: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("pods:read", "/pods", {"limit": 1}),
    ("catalog:read", "/catalog/gpus", {"product": "POD", "include": "AVAILABILITY"}),
    ("billing:read", "/billing/balance", None),
)
_RUNPOD_SCOPES_NEEDED = "pods:read, pods:write, catalog:read and billing:read"


def check_runpod_key(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """A RunPod key is set (``RUNPOD_API_KEY``, or the file ``RUNPOD_API_KEY_FILE`` names) and
    holds the scopes a fleet needs, each proved by a read-only GET (:data:`_RUNPOD_SCOPE_PROBES`,
    every call bounded at :data:`PROBE_TIMEOUT_S`). A 401, or a 403 on a probe (the scope it
    lacks named), is a definitive negative; a probe that cannot answer (no answer, a 429, a
    5xx) is ``skip``; a key file readable by others is ``warn``. The key goes only into the
    request's header -- never into a finding (the adapter masks it out of every text)."""
    from lab.fleet.providers.base import KeyFileError, read_key
    from lab.redact import redact

    name = "runpod_key"
    new_key = (f"create a key in RunPod's console (Settings > API Keys) with {_RUNPOD_SCOPES_NEEDED}"
               "; put it in a mode-600 file and set RUNPOD_API_KEY_FILE to it in .env (or set "
               "RUNPOD_API_KEY)")
    try:
        key = read_key("RUNPOD_API_KEY")
    except KeyFileError as e:
        return _fail(name, redact(str(e)), "point RUNPOD_API_KEY_FILE at the file that holds "
                     "the key (or set RUNPOD_API_KEY)")
    if not key:
        return _fail(name, "no RunPod API key: RUNPOD_API_KEY and RUNPOD_API_KEY_FILE are unset",
                     new_key)
    exposed = _exposed_key_file("RUNPOD_API_KEY")

    from lab.backends.fleet import BoundedClient
    from lab.fleet.providers import runpod

    client = runpod.RunPodProvider(
        BoundedClient(runpod._new_session(), PROBE_TIMEOUT_S, what="RunPod"),
        key=key, timeout_s=PROBE_TIMEOUT_S)
    have: list[str] = []
    lacks: list[str] = []
    unanswered: list[str] = []
    for scope, path, params in _RUNPOD_SCOPE_PROBES:
        try:
            status, data = client._request("GET", path, params=params)
        except runpod.RunPodCallError as e:  # its text is already safe
            unanswered.append(f"{scope}: {e}")
            continue
        if status == 200:
            have.append(scope)
        elif status == 401:
            return _fail(name, f"RunPod rejected the key (401 on GET /v2{path}: "
                         f"{client._detail(status, data)})", new_key)
        elif status == 403:
            lacks.append(f"{scope} (403 on GET /v2{path})")
        else:  # a 429, a 5xx, anything else: this probe says nothing about the key
            unanswered.append(f"{scope}: GET /v2{path} answered {status}")
    if lacks:
        missing = [s.split(" ", 1)[0] for s in lacks]
        return _fail(name, "the RunPod key lacks " + ", ".join(lacks),
                     f"add {', '.join(missing)} to the key in RunPod's console (Settings > API "
                     f"Keys): a fleet needs {_RUNPOD_SCOPES_NEEDED}")
    parts = []
    if have:
        parts.append(f"the key has {', '.join(have)}")
    if unanswered:
        parts.append("could not tell " + "; ".join(unanswered))
    if exposed:
        return _warn(name, "; ".join([exposed, *parts]),
                     f"chmod 600 {os.environ.get('RUNPOD_API_KEY_FILE', '').strip()}")
    if unanswered:
        return _skip(name, "; ".join(parts))
    return _ok(name, "; ".join(parts) + " (pods:write has no read-only probe: the first rent "
               "shows it)")


def check_salad_key(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """Salad is set up -- a key (``SALAD_API_KEY``, or the file ``SALAD_API_KEY_FILE`` names),
    ``SALAD_ORG`` and ``SALAD_PROJECT`` -- and works: ``GET /organizations/{org}/quotas`` (the
    replica quota is readable) and ``GET .../projects/{project}/containers``, every call
    bounded at :data:`PROBE_TIMEOUT_S`. A setting that is missing or not a Salad name, a 401,
    a 403 or a 404 (no such org or project) is a definitive negative; a probe that cannot answer
    (or a quota reply with no quota in it) is ``skip``; a key file readable by others, or no
    replica quota left, is ``warn``."""
    from lab.fleet.providers import salad
    from lab.fleet.providers.base import KeyFileError, read_key
    from lab.redact import redact

    name = "salad_key"
    setup = ("set SALAD_API_KEY (or SALAD_API_KEY_FILE to a mode-600 file holding it), SALAD_ORG "
             "and SALAD_PROJECT in .env: the organization and project names the Salad portal "
             "shows")
    try:
        key = read_key("SALAD_API_KEY")
    except KeyFileError as e:
        return _fail(name, redact(str(e)), "point SALAD_API_KEY_FILE at the file that holds the "
                     "key (or set SALAD_API_KEY)")
    org = os.environ.get("SALAD_ORG", "").strip()
    project = os.environ.get("SALAD_PROJECT", "").strip()
    unset = [] if key else ["SALAD_API_KEY (or SALAD_API_KEY_FILE)"]
    unset += [v for v, val in (("SALAD_ORG", org), ("SALAD_PROJECT", project)) if not val]
    if unset:
        return _fail(name, f"Salad is not set up: {', '.join(unset)} unset", setup)
    bad = [v for v, val in (("SALAD_ORG", org), ("SALAD_PROJECT", project))
           if not salad._NAME.fullmatch(val)]
    if bad:
        return _fail(name, f"{' and '.join(bad)} must be a Salad name (lowercase letters, digits "
                     "and hyphens, starting with a letter)", setup)
    exposed = _exposed_key_file("SALAD_API_KEY")

    from lab.backends.fleet import BoundedClient

    client = salad.SaladProvider(
        BoundedClient(salad._new_session(), PROBE_TIMEOUT_S, what="Salad"), priority="batch",
        key=key, org=org, project=project, timeout_s=PROBE_TIMEOUT_S)
    probes = (
        ("quota", f"/organizations/{org}/quotas", f"organization SALAD_ORG={org}"),
        ("containers", client._project_path(), f"project SALAD_PROJECT={project} (in {org})"),
    )
    negatives: list[str] = []
    unanswered: list[str] = []
    quota: tuple[int, int] | None = None  # (left, of)
    for what, path, where in probes:
        try:
            status, data = client._request("GET", path)
        except salad.SaladCallError as e:  # its text is already safe
            unanswered.append(f"{what}: {e}")
            continue
        words = client._detail(status, data) if status != 200 else ""
        if status == 200:
            if what == "quota":
                q = data.get("container_groups_quotas") if isinstance(data, dict) else None
                of = salad._int(q.get("container_replicas_quota")) if isinstance(q, dict) else None
                used = salad._int(q.get("container_replicas_used")) if isinstance(q, dict) else None
                if of is None or used is None:
                    unanswered.append("quota: the reply carries no replica quota")
                else:
                    quota = (max(of - used, 0), of)
        elif status == 401:
            return _fail(name, f"Salad rejected the key (401 on GET {path}: {words})", setup)
        elif status == 403:
            negatives.append(f"the key cannot read the {where} (403 on GET {path}: {words})")
        elif status == 404:
            negatives.append(f"the {where} was not found (404 on GET {path}: {words})")
        else:  # a 429, a 5xx, anything else: this probe says nothing about the setup
            unanswered.append(f"{what}: GET {path} answered {status}")
    if negatives:
        return _fail(name, "; ".join(negatives), setup)
    parts = [f"org {org}, project {project}"]
    if quota is not None:
        parts.append(f"replica quota: {quota[0]} of {quota[1]} left")
    if unanswered:
        parts.append("could not tell " + "; ".join(unanswered))
    if exposed:
        return _warn(name, "; ".join([exposed, *parts]),
                     f"chmod 600 {os.environ.get('SALAD_API_KEY_FILE', '').strip()}")
    if quota is not None and quota[0] == 0:
        return _warn(name, "; ".join(parts) + ": Salad can rent nothing until a group ends",
                     "stop groups this org no longer needs, or ask Salad for more quota")
    if unanswered:
        return _skip(name, "; ".join(parts))
    return _ok(name, "; ".join(parts))


def _watcher_r2() -> Any:
    """The R2 store the fleet watcher's heartbeat is read from -- the bucket this lab's fleet
    runs use (``LAB_R2_ENDPOINT``/``LAB_R2_BUCKET``) -- with one attempt per call, short
    timeouts and every call bounded at :data:`PROBE_TIMEOUT_S`; ``None`` when R2 is not
    configured. The seam tests replace (``tests/conftest.py`` refuses a real R2 client)."""
    from lab import storage

    if not storage.r2_enabled():
        return None
    from botocore.config import Config  # type: ignore[import-untyped]

    from lab.backends.fleet import BoundedClient

    store = storage.R2Store.from_env(config=Config(
        connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1, "mode": "standard"}))
    return None if store is None else BoundedClient(store, PROBE_TIMEOUT_S, what="R2")


def _runpod_coverage(hb: dict[str, Any] | None, *, now: datetime, bucket: str) -> str | None:
    """Why the watcher does not back RunPod's pods up for this bucket, or ``None``: the RunPod
    counterpart of :func:`lab.fleet.providers.salad.watcher_covers` (fresh, this bucket,
    watching RunPod)."""
    from lab.fleet.providers.base import created_time
    from lab.fleet.providers.salad import WATCHER_FRESH_S

    if hb is None:
        return f"no fleet watcher heartbeat in bucket {bucket!r}"
    at = created_time(hb.get("at"), "iso")
    if at is None:
        return "the fleet watcher heartbeat's time is unreadable"
    age = (now - at).total_seconds()
    if age >= WATCHER_FRESH_S:
        return f"the fleet watcher's heartbeat is {age:.0f} s old"
    if -age >= WATCHER_FRESH_S:
        return f"the fleet watcher's heartbeat is dated {-age:.0f} s ahead of now"
    if hb.get("bucket") != bucket:
        return (f"the fleet watcher watches bucket {str(hb.get('bucket'))[:80]!r}, not "
                f"{bucket!r}")
    providers = hb.get("providers")
    if not isinstance(providers, list) or "runpod" not in providers:
        configured = hb.get("configured")
        if isinstance(configured, list) and "runpod" in configured:
            return "the fleet watcher could not list RunPod on its last pass"
        return "the fleet watcher does not watch RunPod"
    return None


def check_fleet_watcher(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """The fleet watcher's heartbeat (``fleet/_watcher/heartbeat.json`` in this lab's bucket):
    its age, and whether it covers this run's providers. For Salad it is the gate
    (:func:`lab.fleet.providers.salad.watcher_covers`: no Salad offer is ranked unless it
    covers this bucket and Salad org and project), so not covered is ``fail``; for RunPod it is
    a backstop behind each pod's own delete and lease, so not covered is ``warn``. A heartbeat
    that cannot be read (no R2, a timeout) is ``skip``."""
    from lab.fleet.coord import WATCHER_HEARTBEAT_KEY
    from lab.fleet.providers.base import created_time
    from lab.fleet.providers.salad import watcher_covers
    from lab.redact import redact

    name = "fleet_watcher"
    wanted = set(ctx.get("providers") or ())
    if not wanted & {"runpod", "salad"}:
        return _skip(name, "the run uses neither RunPod nor Salad")
    try:
        r2 = _watcher_r2()
        if r2 is None:
            return _skip(name, "R2 is not configured, so the watcher's heartbeat cannot be read "
                         "(the r2 check says what to set)")
        bucket = str(r2.bucket)
        text = r2.get_text(WATCHER_HEARTBEAT_KEY)
    except Exception as e:  # noqa: BLE001 — cannot answer -> do not block
        return _skip(name, f"could not read the watcher's heartbeat: {redact(str(e))[:160]}")
    now = datetime.now(timezone.utc)
    hb: dict[str, Any] | None = None
    junk = None
    if text is not None:
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            hb = parsed
        else:
            junk = "the fleet watcher's heartbeat is not a JSON object"
    fails: list[str] = []
    warns: list[str] = []
    skips: list[str] = []
    if "salad" in wanted:
        org = os.environ.get("SALAD_ORG", "").strip()
        project = os.environ.get("SALAD_PROJECT", "").strip()
        if not org or not project:
            skips.append("Salad's coverage cannot be judged without SALAD_ORG and SALAD_PROJECT "
                         "(the salad_key check says so)")
        elif (why := junk or watcher_covers(hb, now=now, bucket=bucket, salad_org=org,
                                            salad_project=project)) is not None:
            fails.append(f"Salad: {why} -- every Salad offer would be left out")
    if "runpod" in wanted and (why := junk or _runpod_coverage(hb, now=now,
                                                               bucket=bucket)) is not None:
        warns.append(f"RunPod: {why} -- a pod's own delete and its lease still end it, but "
                     "nothing backs them up")
    deploy = ("deploy (or redeploy) the fleet watcher for this bucket with the providers' keys: "
              "deploy/fleet-watcher/deploy.sh")
    if fails:
        return _fail(name, "; ".join(fails + warns), deploy + "; or leave salad out of "
                     "--providers")
    if warns:
        return _warn(name, "; ".join(warns), deploy)
    if skips or hb is None:  # (a missing heartbeat is a finding above, for either provider)
        return _skip(name, "; ".join(skips) or "no fleet watcher heartbeat to judge")
    at = created_time(hb.get("at"), "iso")
    age = f"{(now - at).total_seconds():.0f} s old" if at is not None else "of unknown age"
    providers = hb.get("providers")
    watched = ", ".join(str(p) for p in providers) if isinstance(providers, list) else "?"
    return _ok(name, f"heartbeat {age} from {str(hb.get('watcher_id'))[:80]} (lab "
               f"{str(hb.get('lab_version'))[:40]}): watches bucket {bucket}, providers {watched}")


# Ordered: later checks read what earlier ones put in ``ctx`` (credentials, the price estimate
# that tells the quota checks which regions are worth asking about).
_REGISTRY: dict[str, tuple[tuple[str, Any], ...]] = {
    "gcp": (
        ("adc", check_adc),
        ("project", check_project),
        ("catalog", check_catalog),
        ("apis", check_apis),
        ("billing", check_billing),
        ("iam", check_iam),
        ("quota_cpu", check_quota_cpu),
        ("quota_gpu", check_quota_gpu),
        ("quota_disk", check_quota_disk),
        ("sky_daemon", check_sky_daemon),
    ),
    "vast": (("balance", check_vast_balance), ("catalog", check_catalog)),
    "do": (("token", check_do_token), ("catalog", check_catalog)),
    # `lab sweep --embarrassingly-parallel`: direct rentals coordinated through R2. Each
    # provider's checks run only when the run names that provider (_FLEET_CHECK_PROVIDERS); the
    # default, Vast alone, runs what it always ran. The balance check calls the Vast API, so it
    # runs under `lab doctor --cloud fleet` only.
    "fleet": (
        ("fleet_extra", check_fleet_extra),
        ("vast_key", check_vast_key),
        ("runpod_key", check_runpod_key),
        ("salad_key", check_salad_key),
        ("r2", check_fleet_r2),
        ("fleet_watcher", check_fleet_watcher),
        ("balance", check_vast_balance),
    ),
    "local": (("local", lambda _res, _ctx: check_local()),),
}


def _checks_for(key: str) -> tuple[tuple[str, Any], ...] | None:
    """A cloud's ordered checks. OpenShift's are imported on demand: its module needs
    ``lab.core``/``lab.openshift``, which import this one."""
    if key == "openshift":
        from lab.openshift.checks import OPENSHIFT_CHECKS

        return OPENSHIFT_CHECKS
    return _REGISTRY.get(key)


def check_local() -> CheckResult:
    """The whole report for the local backend: there is nothing that could fail."""
    return _ok(
        "local",
        "the local backend runs jobs as subprocesses on this machine: no credentials, "
        "quota or billing to check",
    )


def validate_doctor_cloud(cloud: str | None) -> str | None:
    """The clouds `doctor` answers for: every launchable cloud (``validate_cloud``) plus
    ``openshift`` (the cluster's own checks), ``fleet`` (``lab sweep --embarrassingly-parallel``:
    the extra, a Vast key's presence, R2) and ``local``, the default backend — refusing it as "unknown" sent an agent asking a sensible
    question off to work around an error. Raises ``LabError`` for anything else."""
    if cloud in ("local", "openshift", "fleet"):
        return cloud
    from lab.core import validate_cloud  # lab.core imports this module

    return validate_cloud(cloud)


def validate_doctor_providers(cloud: str | None, providers: str | Sequence[str]) -> list[str]:
    """``doctor --providers``: for ``--cloud fleet``, the providers a fleet run would name --
    their checks are the ones run (:data:`_FLEET_CHECK_PROVIDERS`) -- parsed and checked as
    ``lab sweep --embarrassingly-parallel --providers`` checks them. Any other cloud has no
    providers to choose: anything but the default is refused. Raises ``LabError``."""
    from lab.core import LabError, fleet_providers, split_providers  # lab.core imports us

    if cloud == "fleet":
        return fleet_providers(providers)
    if split_providers(providers) != ["vast"]:
        raise LabError("--providers applies only to --cloud fleet (the providers a `lab sweep "
                       "--embarrassingly-parallel` run rents on)")
    return ["vast"]


def run_checks(
    cloud: str | None,
    resources: ResourceRequest | None = None,
    *,
    home: Path | None = None,
    quick: bool = False,
    use_cache: bool = True,
    repo: Path | None = None,
    ocp_context: str | None = None,
    providers: Sequence[str] | None = None,
) -> list[CheckResult]:
    """Run a cloud's preflight checks in order.

    ``quick`` restricts to :data:`QUICK_CHECKS` — the subset cheap and decisive enough to run on
    the submit path. Passing results are cached per (cloud, project, check) with per-check TTLs so
    the automatic preflight usually costs no API calls at all. ``use_cache=False`` re-asks every
    check but still writes its fresh answers back, so the next cached run reads them. ``repo``
    is the project a job would ship (its ``uv.lock`` is what ``ocp_egress`` checks); ``None``
    leaves those parts out. ``ocp_context`` pins the OpenShift checks' kubeconfig context (the
    one the submit will use: final2 M9); ``None`` resolves it as ``lab doctor`` always has.
    ``providers``: the fleet providers a ``"fleet"`` run names (``None`` or empty: Vast alone);
    a provider's own checks (:data:`_FLEET_CHECK_PROVIDERS`) run only when it is named.
    """
    key = cloud or "vast"
    checks = _checks_for(key)
    if checks is None:
        return [_skip("cloud", f"no checks defined for {key!r}")]
    res = resources or ResourceRequest(cloud=cloud)
    cache = CheckCache.for_home(home) if home is not None else None

    # ``quick`` tells a check it is the submit's preflight: ``ocp_egress`` fails there only on
    # a definitive negative. A check names itself in ``NO_CACHE_CTX`` when this verdict, though
    # ``ok``/``warn``, must not be remembered (an indeterminate probe: the next run re-asks).
    wanted = tuple(dict.fromkeys(providers)) if providers else ("vast",)
    ctx: dict[str, Any] = {"quick": quick, "providers": wanted}
    if repo is not None:
        ctx["repo"] = Path(repo)
    if ocp_context is not None:
        ctx["ocp_context"] = ocp_context
    out: list[CheckResult] = []
    for name, fn in checks:
        if quick and name not in QUICK_CHECKS:
            continue
        owners = _FLEET_CHECK_PROVIDERS.get(name)
        if key == "fleet" and owners is not None and not owners.intersection(wanted):
            continue
        cacheable = cache if name not in _NEVER_CACHE else None
        shape = _shape_key(res) if name in _SHAPE_DEPENDENT else "-"
        if name in _LOCK_DEPENDENT:
            shape += f"/lock:{_lock_key(repo)}"
        cache_key = f"{key}|{ctx.get('project', '-')}|{name}|{shape}"
        cached = cacheable.get(cache_key) if (cacheable is not None and use_cache) else None
        if cached is not None:
            out.append(cached)
            events.note("doctor.check", name=name, status=cached.status, detail=cached.detail)
            continue
        try:
            with _quiet_google_http():
                result = fn(res, ctx)
        except Exception as e:  # noqa: BLE001 — a broken check must never block a launch
            result = _skip(name, f"check errored: {str(e)[:160]}")
        out.append(result)
        events.note("doctor.check", name=name, status=result.status, detail=result.detail)
        if (cacheable is not None and result.status in _CACHEABLE
                and name not in ctx.get(NO_CACHE_CTX, ())):
            cacheable.put(cache_key, result)
    return out


def blocking_failures(results: list[CheckResult]) -> list[CheckResult]:
    """The subset that should stop a launch — definitive negatives only."""
    return [r for r in results if r.blocking]


def preflight(
    cloud: str | None, resources: ResourceRequest, *, home: Path | None = None,
    repo: Path | None = None, ocp_context: str | None = None,
    providers: Sequence[str] = ("vast",),
    warnings: list[CheckResult] | None = None,
) -> list[CheckResult]:
    """The automatic pre-launch pass. Returns the findings that should block; [] means proceed.
    ``providers``: for ``"fleet"``, the providers the run names -- they select the checks (the
    default, Vast alone, is what a fleet run has always been asked). ``warnings``: when given,
    the pass's non-blocking ``warn`` findings are appended to it, for a caller that shows them
    (the fleet sweep: a stale fleet watcher is a RunPod run's warning, spec 7.6)."""
    if (cloud or "vast") == "local":
        return []
    results = run_checks(cloud, resources, home=home, quick=True, repo=repo,
                         ocp_context=ocp_context, providers=providers)
    if warnings is not None:
        warnings.extend(r for r in results if r.status == "warn")
    return blocking_failures(results)


def doctor_view(cloud: str | None, results: list[CheckResult]) -> dict[str, Any]:
    """One structured shape for both shells (FR-F2), so `lab doctor --json` and the MCP tool
    cannot drift apart. ``ok`` is the single field a caller needs to branch on."""
    return {
        "cloud": cloud or "vast",
        "ok": not any(r.status == "fail" for r in results),
        "checks": [r.model_dump() for r in results],
        "blocking": [r.model_dump() for r in results if r.status == "fail"],
    }


def format_report(results: list[CheckResult]) -> str:
    """Human-readable table. Machine consumers use the models directly / ``--json``."""
    if not results:
        return "no checks ran"
    width = max(len(r.name) for r in results)
    icon = {"ok": "ok  ", "warn": "WARN", "fail": "FAIL", "skip": "--  "}
    lines = []
    for r in results:
        lines.append(f"  {r.name.ljust(width)}  {icon[r.status]}  {r.detail}")
        if r.fix and r.status in ("fail", "warn"):
            lines.append(f"  {' ' * width}        fix: {r.fix}")
    return "\n".join(lines)
