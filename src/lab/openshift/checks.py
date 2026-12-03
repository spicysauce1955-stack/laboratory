"""``lab doctor --cloud openshift``: what would stop an OpenShift job before it is uploaded.

Every function has the doctor signature ``(res, ctx) -> CheckResult`` (see :mod:`lab.doctor`) and
obeys its two rules: only a *definitive* negative is ``fail``; a check that cannot answer is
``skip``. Every kubernetes call lives behind a small helper in :mod:`lab.openshift.client`, so this
module imports no ``kubernetes`` and tests stub the helpers. Nothing here ever puts the controller
token in a detail or a fix.

The connection is built once and shared through ``ctx`` (``ocp_conn``, ``ocp_controller``).
``ocp_login`` also publishes ``ctx["project"] = "<context>/<namespace>"``, which the doctor folds
into every later cache key -- two clusters (or namespaces) must not share a cached verdict.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

import lab
from lab.core import LabError
from lab.doctor import CheckResult, _fail, _ok, _skip, _warn
from lab.models import ResourceRequest
from lab.openshift import client as ocp
from lab.openshift import gpus
from lab.openshift.admin import SCHEDULE_CONFIGMAP
from lab.openshift.objects import k8s_memory, default_resources, parse_mount
from lab.openshift.schedule import Schedule, schedule_from_configmap, usable_within

_LOW_FREE_FRACTION = 0.10
_GPU_QUOTA_KEYS = ("requests.nvidia.com/gpu", "limits.nvidia.com/gpu")
_CPU_QUOTA_KEYS = ("requests.cpu", "cpu")
_MEM_QUOTA_KEYS = ("requests.memory", "memory")
#: Object-count quotas a segment uses one of each of: (key, what it counts).
_SLOT_QUOTA_KEYS = (("count/jobs.batch", "Job"), ("count/pods", "pod"), ("pods", "pod"))

_UNITS = {"": 1.0, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15,
          "Ki": 2.0**10, "Mi": 2.0**20, "Gi": 2.0**30, "Ti": 2.0**40, "Pi": 2.0**50}


def parse_quantity(text: str) -> float:
    """A Kubernetes quantity (``500m``, ``32Gi``, ``4``) as a float. Raises ``ValueError``."""
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*([A-Za-z]*)\s*", text)
    if not m or m.group(2) not in _UNITS:
        raise ValueError(f"unreadable quantity {text!r}")
    return float(m.group(1)) * _UNITS[m.group(2)]


def _conn(ctx: dict[str, Any]) -> ocp.Conn:
    conn = ctx.get("ocp_conn")
    if conn is None:
        conn = ctx["ocp_conn"] = ocp.connect()
    return conn


def _controller(ctx: dict[str, Any]) -> Any:
    """The shared controller client. A *failed* connection is remembered too, so the three
    controller checks do not each retry (and each wait out) the same dead tunnel."""
    c = ctx.get("ocp_controller")
    if c is None:
        try:
            c = ctx["ocp_controller"] = ocp.controller_for(_conn(ctx))
        except LabError as e:
            ctx["ocp_controller"] = e
            raise
    if isinstance(c, BaseException):
        raise c
    return c


def _not_logged_in(name: str) -> CheckResult:
    return _skip(name, "not logged in to the cluster (see ocp_login)")


def _accelerators(res: ResourceRequest) -> str | None:
    return (res.accelerators or "").strip() or None


def check_ocp_login(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    try:
        conn = _conn(ctx)
    except ocp.OcpAuthError as e:  # no kubeconfig / context: not logged in
        return _fail("ocp_login", f"the cluster does not accept your login: {e}",
                     "log in again: oc login")
    except LabError as e:  # e.g. no namespace selected: not a verdict on the login
        return _skip("ocp_login", f"cannot tell whether you are logged in ({e})")
    # Known as soon as the namespace is: every later cache key must carry it, whatever happens next.
    ctx["project"] = f"{conn.context or '-'}/{conn.namespace}"
    host = ocp.host_only(conn.host)  # never a scheme, path, query or credential
    where = f"context {conn.context or '(current)'}, API server {host or '(unknown)'}"
    try:
        user = ocp.self_subject_review(conn)
    except ocp.OcpAuthError as e:  # only a 401 is raised as this: the login is bad
        return _fail("ocp_login", f"the cluster does not accept your login: {e} ({where})",
                     "log in again: oc login")
    except LabError as e:  # 403 (custom RBAC), 404 (cluster < 1.27), unreachable: unanswered
        return _skip("ocp_login", f"the login could not be verified ({e}; {where})")
    return _ok("ocp_login", f"logged in as {user} to namespace {conn.namespace} ({where})")


def check_ocp_rights(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    # What the laptop needs under the transport it will actually use.
    needs: list[tuple[str, str, str, str]] = [  # verb, resource, group, subresource
        ("get", "secrets", "", ""),
        ("patch", "configmaps", "", ""),
        ("create", "configmaps", "", ""),  # a cancel creates lab-cancel when it is missing
        ("list", "jobs", "batch", ""),  # a cancel finds the job's segment Jobs; reconcile too
        ("delete", "jobs", "batch", ""),
        ("list", "pods", "", ""),
    ]
    if ocp.transport_kind() == "proxy":
        needs += [("get", "services", "", "proxy"), ("create", "services", "", "proxy")]
    else:
        needs.append(("create", "pods", "", "portforward"))
    try:
        conn = _conn(ctx)
    except ocp.OcpAuthError:
        return _not_logged_in("ocp_rights")
    denied: list[str] = []
    unknown = 0
    for verb, resource, group, sub in needs:
        label = f"{verb} {resource}{'/' + sub if sub else ''}"
        try:
            allowed = ocp.access_review(conn, verb, resource, group=group, subresource=sub)
        except LabError:
            unknown += 1
            continue
        if not allowed:
            denied.append(label)
    if denied:
        return _fail("ocp_rights", f"the cluster denies you: {', '.join(denied)} in "
                     f"{conn.namespace}",
                     f"ask a namespace admin to grant {', '.join(denied)} in {conn.namespace}")
    if unknown:
        return _skip("ocp_rights", f"{unknown} of {len(needs)} permission reviews could not be "
                     "answered")
    return _ok("ocp_rights", f"all {len(needs)} permissions the laptop needs are granted")


#: ``ocp_controller`` warns when the controller's last completed tick is older than this many
#: ticks: its tick loop has stalled (``/healthz`` itself turns 503 only after ten).
STALE_TICKS_WARN = 3


_STALLED_FIX = ("oc logs deploy/lab-controller  (it restarts itself after ~10 ticks; "
                "`oc rollout restart deploy/lab-controller` sooner)")


def _stale_since(reply: Any) -> str | None:
    """From a 503 ``/healthz`` body: since when the controller has not ticked (``"it started"``
    before its first tick); ``None`` when the body is not a stalled tick's."""
    if not isinstance(reply, dict) or reply.get("reason") != "tick stale":
        return None
    at = reply.get("last_tick_at")
    return str(at) if isinstance(at, str) and at else "it started"


def _stale_since_any_pod(ctx: dict[str, Any]) -> str | None:
    """Ask ``/healthz`` of a Running controller pod, Ready or not: a stalled one is NotReady
    (its readiness probe is the same 503), so the ordinary client never reaches it."""
    try:
        status, body = ocp.controller_health(_conn(ctx))
    except LabError:
        return None
    return _stale_since(body) if status == 503 else None


def _tick_age_s(health: dict[str, Any]) -> float | None:
    """Seconds since the controller's last completed tick, by this machine's clock; ``None``
    when it has not ticked yet or the time is unreadable."""
    raw = health.get("last_tick_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return (datetime.now(UTC) - at).total_seconds()


def check_ocp_controller(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    from lab.openshift.controller import TICK_S

    fix = "lab openshift setup"
    try:
        health = _controller(ctx).healthz()
    except LabError as e:  # unreachable, no token Secret, not logged in: none is a verdict...
        since = _stale_since(getattr(e, "reply", None))
        if since is None and not isinstance(e, ocp.OcpAuthError):
            since = _stale_since_any_pod(ctx)
        if since is not None:  # ...unless it is up and its tick loop has stalled
            return _warn("ocp_controller",
                         f"the controller is up but has not completed a tick since {since}: "
                         "nothing starts or stops meanwhile (the pod's own deadlines still end "
                         "every segment)", _STALLED_FIX)
        return _skip("ocp_controller", f"the lab controller did not answer ({e}); fix: {fix}")
    remote = health.get("lab_version")
    local = lab.__version__
    age = _tick_age_s(health)
    if age is not None and age > STALE_TICKS_WARN * TICK_S:
        return _warn("ocp_controller",
                     f"the controller answers, but its last tick was {age:.0f}s ago (it ticks "
                     f"every {TICK_S:g}s): it may have stalled -- nothing starts or stops "
                     "meanwhile (the pod's own deadlines still end every segment)",
                     _STALLED_FIX)
    failing = ocp.failing_ticks(health.get("consecutive_failed_ticks"),
                                health.get("last_tick_error"))
    if failing is not None:  # ticks that complete are not ticks that work (F16)
        n, error = failing
        return _warn("ocp_controller",
                     f"the controller answers, but its last {n} ticks failed: {error}",
                     ocp.tick_failure_hint(error))
    if isinstance(remote, str) and remote and remote != local:
        return _warn("ocp_controller",
                     f"controller runs lab {remote}; this client is {local}",
                     "lab openshift setup  (re-run to roll the controller to this version)")
    return _ok("ocp_controller", f"the lab controller answers (lab {remote or 'unknown'})")


def check_ocp_schedule(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """The windows exist and the job's model has a cap that fits it. A CPU-only job needs no cap
    but is windowed like any other (M1): with no hours set it would wait forever too."""
    accel = _accelerators(res)
    choice: gpus.GpuChoice | None = None
    if accel is not None:
        try:
            choice = gpus.resolve(accel)
        except ValueError as e:
            return _skip("ocp_schedule", f"cannot read the request: {e}")
    try:
        data = ocp.read_configmap(_conn(ctx), SCHEDULE_CONFIGMAP)
    except ocp.OcpAuthError:
        return _not_logged_in("ocp_schedule")
    except LabError as e:
        return _skip("ocp_schedule", f"cannot read {SCHEDULE_CONFIGMAP} ({e})")
    try:
        sched = schedule_from_configmap(data or {})
    except ValueError as e:
        return _skip("ocp_schedule", f"{SCHEDULE_CONFIGMAP} is not a readable schedule: {e}")
    if choice is None:
        window = "lab openshift window set <hours> --tz <IANA zone> --gpus <MODEL>=<N>"
        if sched is None:
            return _fail("ocp_schedule", "no hours set: a CPU-only job still waits for a window",
                         f"`{window}`")
        if (short := _no_usable_window(sched)) is not None:
            return _warn("ocp_schedule", short, f"`{window}` with longer hours")
        return _ok("ocp_schedule", "a CPU-only job runs inside the windows (no GPU cap applies)")
    window = f"lab openshift window set <hours> --gpus {choice.cap_key}={choice.count}"
    if sched is None:
        return _fail("ocp_schedule", "no hours set: GPU jobs would wait forever", f"`{window}`")
    cap = sched.gpu_caps.get(choice.cap_key, 0)
    if choice.count > cap:
        return _fail(
            "ocp_schedule",
            f"{choice.cap_key} cap is {cap}; this job asks for {choice.count} -- it could never "
            "start", f"`{window}`")
    if (short := _no_usable_window(sched)) is not None:
        return _warn("ocp_schedule", short, f"`{window}` with longer hours")
    return _ok("ocp_schedule", f"{choice.cap_key} cap is {cap}; this job asks for {choice.count}")


def _no_usable_window(sched: Schedule) -> str | None:
    """Why no job could start in the next 7 days (F8b), or ``None`` when one could."""
    if usable_within(sched, datetime.now(UTC), timedelta(days=7)):
        return None
    return (f"no window in the next 7 days is at least {sched.min_slice_s // 60} min long "
            "(grace + 10 min, the least a segment starts with): no job can start")


# A segment pod is Terminating (it carries a pod-level activeDeadlineSeconds) and NotBestEffort
# (it sets requests). A quota scope that matches is one that applies; one that cannot match is
# ignored; anything else we cannot evaluate from here.
_SCOPE_APPLIES = {"Terminating": True, "NotBestEffort": True,
                  "NotTerminating": False, "BestEffort": False}


def _applies(q: dict[str, Any]) -> bool | None:
    """Does this quota count the job's pods? ``True``/``False``, or ``None`` when it uses a scope
    (PriorityClass, ...) or a selector operator this cannot evaluate."""
    scopes = [str(x) for x in q.get("scopes") or []]
    unsure = False
    for expr in q.get("selector") or []:
        if str(expr.get("operator")) != "Exists":
            unsure = True
        else:
            scopes.append(str(expr.get("scope_name")))
    verdicts = [_SCOPE_APPLIES.get(sc) for sc in scopes]
    if any(v is False for v in verdicts):
        return False
    return None if unsure or any(v is None for v in verdicts) else True


def _limits(q: dict[str, Any], keys: tuple[str, ...]) -> list[tuple[str, float, float]]:
    """``(key, hard, hard - used)`` for every key the quota sets. Raises ``ValueError`` on a bad
    value."""
    out: list[tuple[str, float, float]] = []
    for k in keys:
        if k in q["hard"]:
            hard = parse_quantity(q["hard"][k])
            out.append((k, hard, hard - parse_quantity(q["used"].get(k, "0"))))
    return out


def _amount(label: str, value: float) -> str:
    if label == "memory":
        return f"{value / 2**30:g}Gi"
    return f"{value:g}"


def check_ocp_quota(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    try:
        conn = _conn(ctx)
        quotas = ocp.namespace_quotas(conn)
    except LabError as e:
        return _skip("ocp_quota", f"cannot read the namespace's quotas ({e})")
    if not quotas:
        return _ok("ocp_quota", "the namespace has no ResourceQuota")
    want_gpus = 0
    accel = _accelerators(res)
    if accel is not None:
        try:
            want_gpus = gpus.resolve(accel).count
        except ValueError:
            want_gpus = 0
    # What the segment pod will really request: the job's --cpus/--memory, else the defaults
    # (4 CPUs and 16 GiB per GPU; 1 CPU and 2 GiB for a CPU-only job: I7).
    default_cpu, default_mem = default_resources(want_gpus)
    want_cpu = float(res.cpus) if res.cpus else float(default_cpu)
    try:
        want_mem = parse_quantity(k8s_memory(res.memory) if res.memory else default_mem)
    except ValueError:
        want_mem = 0.0
    ns = conn.namespace
    fails: list[tuple[str, str]] = []
    warns: list[str] = []
    unreadable: list[str] = []
    for q in quotas:
        name = q["name"]
        applies = _applies(q)
        if applies is False:
            continue
        maybe = "" if applies else "; it is scoped in a way that cannot be evaluated here"
        for label, want, keys in (("GPUs", want_gpus, _GPU_QUOTA_KEYS),
                                  ("CPU", want_cpu, _CPU_QUOTA_KEYS),
                                  ("memory", want_mem, _MEM_QUOTA_KEYS)):
            if not want:
                continue
            try:
                limits = _limits(q, keys)
            except ValueError:
                unreadable.append(name)  # one bad value must not hide another quota's verdict
                continue
            for _key, hard, rem in limits:
                if want <= rem:
                    continue
                if label != "GPUs":
                    if want > hard:  # never fits; under it, other jobs may finish
                        given = res.cpus if label == "CPU" else res.memory
                        msg = (f"quota {name} allows at most {_amount(label, hard)} {label}; this "
                               f"job's pod asks for {_amount(label, want)}"
                               + ("" if given else " (the default)"))
                        fix = (f"pass a smaller {'--cpus' if label == 'CPU' else '--memory'}, or "
                               f"ask the cluster admins for a bigger quota in {ns}")
                        if applies:
                            fails.append((msg, fix))
                        else:
                            warns.append(msg + maybe)
                    else:
                        warns.append(f"quota {name} has less {label} left than this job asks for "
                                     "(other jobs may finish)")
                elif want > hard:
                    # Only the hard limit is definitive: no amount of waiting makes it fit.
                    msg = (f"namespace quota allows at most {int(max(hard, 0))} GPUs (quota "
                           f"{name}); this job asks for {int(want)}")
                    if applies:
                        fails.append((msg, f"ask the cluster admins for a GPU quota in {ns}"))
                    else:
                        warns.append(msg + maybe)
                else:
                    # What other jobs use now is transient (R32 revisited): the job waits.
                    warns.append(f"GPUs in use now: quota {name} allows {int(max(rem, 0))} more "
                                 f"GPUs of {int(hard)}; the job will wait for them")
        # Every segment is one Job with one pod: a quota on their count (Task 18 #7).
        for key, noun in _SLOT_QUOTA_KEYS:
            if key not in q["hard"]:
                continue
            try:
                hard = parse_quantity(q["hard"][key])
                used = parse_quantity(q["used"].get(key, "0"))
            except ValueError:
                unreadable.append(name)
                continue
            if hard < 1:
                msg = f"quota {name} allows no {noun} ({key} 0): no segment can ever run"
                if applies:
                    fails.append((msg, f"ask the cluster admins to allow {noun}s in {ns}"))
                else:
                    warns.append(msg + maybe)
            elif used >= hard:
                warns.append(f"quota {name} has every {noun} slot in use ({key} {int(used)}/"
                             f"{int(hard)}); the job will wait for a {noun} slot")
    if fails:
        return _fail("ocp_quota", fails[0][0], fails[0][1])
    if warns:
        return _warn("ocp_quota", "; ".join(dict.fromkeys(warns)),
                     f"wait for running jobs in {ns} to finish, or ask for a bigger quota")
    if unreadable:
        return _skip("ocp_quota", f"quota {', '.join(dict.fromkeys(unreadable))} holds a value "
                     "that cannot be read")
    return _ok("ocp_quota", f"the request fits what is left of {len(quotas)} quota(s) in {ns}")


def check_ocp_storage(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    try:
        st = _controller(ctx).storage()
        free, total = int(st["free_bytes"]), int(st["total_bytes"])
    except (LabError, KeyError, TypeError, ValueError) as e:
        return _skip("ocp_storage", f"cannot read the volume's free space ({e})")
    if total <= 0:
        return _skip("ocp_storage", "the volume reports no size")
    gib = free / 2**30
    if free / total < _LOW_FREE_FRACTION:
        return _warn("ocp_storage", f"only {gib:.1f} GiB free ({free / total:.0%} of the volume)",
                     "lab openshift gc  (remove finished jobs' directories)")
    return _ok("ocp_storage", f"{gib:.1f} GiB free ({free / total:.0%} of the volume)")


def check_ocp_gpu(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    accel = _accelerators(res)
    if accel is None:
        return _ok("ocp_gpu", "a CPU-only job needs no GPU node")
    try:
        nodes = ocp.gpu_nodes(_conn(ctx))
    except LabError:
        return _skip("ocp_gpu", "cannot list nodes; trusting the family table")
    products = {p for p, _ in nodes}
    if not products:
        return _skip("ocp_gpu", "no node advertises nvidia.com/gpu.product; trusting the family "
                     "table")
    try:
        choice = gpus.resolve(accel, products)
    except ValueError as e:
        return _fail("ocp_gpu", str(e), "pick a GPU the cluster has (--accelerators NAME:N)")
    best = max((n for p, n in nodes if p in choice.products), default=0)
    if choice.count > best and any(n == 0 for p, n in nodes if p in choice.products):
        # A node's device plugin restarting reports capacity 0 for a while: no verdict.
        return _skip("ocp_gpu", f"a {choice.cap_key} node reports nvidia.com/gpu capacity 0 "
                     "(its device plugin may be restarting); cannot tell whether "
                     f"{choice.count} GPUs fit on one node")
    if choice.count > best:
        return _fail("ocp_gpu", f"the largest {choice.cap_key} node has {best} GPUs; this job "
                     f"asks for {choice.count} on one node",
                     f"ask for at most {best}: --accelerators {choice.cap_key}:{best}")
    return _ok("ocp_gpu", f"{choice.cap_key}: a node with {best} GPUs exists")


def check_ocp_mounts(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    mounts = res.openshift.mounts if res.openshift else []
    if not mounts:
        return _ok("ocp_mounts", "no --mount requested")
    try:
        conn = _conn(ctx)
    except ocp.OcpAuthError:
        return _not_logged_in("ocp_mounts")
    problems: list[str] = []
    warns: list[str] = []
    unknown: list[str] = []
    for m in mounts:
        try:
            pvc = parse_mount(m)[0]
        except ValueError as e:
            return _skip("ocp_mounts", f"cannot read mount {m!r}: {e}")
        try:
            found = ocp.pvc_phase(conn, pvc)
        except LabError as e:
            return _skip("ocp_mounts", f"cannot read PVC {pvc} ({e})")
        if found is None:
            problems.append(f"PVC {pvc} does not exist in {conn.namespace}")
            continue
        phase, modes = found
        if phase == "Lost":
            problems.append(f"PVC {pvc} is Lost: its volume is gone")
        elif phase == "Pending":  # WaitForFirstConsumer classes stay Pending until a pod uses them
            warns.append(f"PVC {pvc} is Pending -- fine for a WaitForFirstConsumer class, a "
                         "problem if nothing can provision it")
        elif phase != "Bound":
            unknown.append(pvc)
        elif "ReadWriteOnce" in modes:
            warns.append(f"PVC {pvc} is ReadWriteOnce: it can attach to only one node, so the "
                         "job may wait if another pod holds it")
    if problems:
        return _fail("ocp_mounts", "; ".join(problems),
                     "create the PVC or restore its volume, then retry")
    if unknown:
        return _skip("ocp_mounts", f"PVC {', '.join(unknown)} reports no usable phase")
    if warns:
        return _warn("ocp_mounts", "; ".join(warns),
                     "use a ReadWriteMany PVC if several jobs share it")
    return _ok("ocp_mounts", f"{len(mounts)} PVC(s) exist and are Bound")


def check_ocp_secrets(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    """Every ``--secret-env`` Secret exists. A missing one is definitive: the pod would be
    scheduled -- holding its GPUs -- and never start (``CreateContainerConfigError``)."""
    names = res.openshift.secret_env if res.openshift else []
    if not names:
        return _ok("ocp_secrets", "no --secret-env requested")
    try:
        conn = _conn(ctx)
    except ocp.OcpAuthError:
        return _not_logged_in("ocp_secrets")
    except LabError as e:
        return _skip("ocp_secrets", f"cannot reach the namespace ({e})")
    missing: list[str] = []
    for name in names:
        try:
            if not ocp.secret_exists(conn, name):
                missing.append(name)
        except LabError as e:  # 403 or no answer: not a verdict on the Secret
            return _skip("ocp_secrets", f"cannot read Secret {name} ({e})")
    if missing:
        return _fail(
            "ocp_secrets",
            f"Secret {', '.join(missing)} does not exist in {conn.namespace}: the job's pod would "
            "hold its GPUs and never start (CreateContainerConfigError)",
            "fix the --secret-env name, or create it: oc create secret generic NAME "
            "--from-literal=KEY=VALUE",
        )
    return _ok("ocp_secrets", f"{len(names)} Secret(s) exist")


def check_ocp_egress(res: ResourceRequest, ctx: dict[str, Any]) -> CheckResult:
    try:
        out = _controller(ctx).egress()
    except LabError as e:
        return _skip("ocp_egress", f"the egress probe did not answer ({e})")
    detail = str(out.get("detail") or "")
    if out.get("index") is False:
        # The controller probes the index setup rendered into its Deployment (F17), which is
        # also every job pod's: a change takes a re-run of setup.
        return _fail("ocp_egress", f"the controller cannot reach the package index ({detail})",
                     "set LAB_OCP_INDEX_URL to an internal mirror (or LAB_OCP_HTTPS_PROXY to an "
                     "egress proxy) and re-run `lab openshift setup`")
    return _ok("ocp_egress", f"the package index is reachable ({detail})")


OPENSHIFT_CHECKS: tuple[tuple[str, Any], ...] = (
    ("ocp_login", check_ocp_login),
    ("ocp_rights", check_ocp_rights),
    ("ocp_controller", check_ocp_controller),
    ("ocp_schedule", check_ocp_schedule),
    ("ocp_quota", check_ocp_quota),
    ("ocp_storage", check_ocp_storage),
    ("ocp_gpu", check_ocp_gpu),
    ("ocp_mounts", check_ocp_mounts),
    ("ocp_secrets", check_ocp_secrets),
    ("ocp_egress", check_ocp_egress),
)
