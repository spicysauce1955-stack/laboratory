"""OpenShift backend: jobs run on a cluster's GPUs only inside the researcher's daily windows.

The laptop never creates a Kubernetes object that runs code. ``submit`` uploads a code bundle and
an :class:`~lab.openshift.objects.OcpJobSpec` to the in-cluster controller, which starts one
segment Job per window and pauses/resumes the job across windows; everything else here reads the
controller's record, logs, metrics and files back through :mod:`lab.openshift.client`.

**State comes from the controller's record** (it already maps the entrypoint's exit code to
``succeeded``/``failed``/``timed_out``). Each status read copies the record's runtime facts into
``manifest.openshift``. On a terminal record the outputs are fetched into ``runs/<id>/output/``
**before** the terminal status is written, so the store's succeeded-transition audit
(``effective_config.json``) and the success-sentinel check see the files; a fetch that fails
leaves the job non-terminal for the next read to retry, never a terminal state on missing
evidence.

**Nothing is billed.** ``CostInfo`` is a real zero (``hourly_basis`` says why), there is no
machine to tear down (``teardown_status`` stays ``None``, and :func:`lab.core.has_paid_teardown`
is false), and GPU release is reported per segment in ``manifest.openshift.gpu_release``.

**A job's commands go to the cluster it was submitted to** (I3). ``submit`` records the
kubeconfig context and API host it used (``manifest.openshift.context``/``api_host``); every
job-scoped call after that (status, logs, metrics, fetch, cancel) builds its client from them
(:func:`lab.openshift.client.client_for_job`), and is refused when the kubeconfig no longer
reaches that cluster -- never sent to whatever the current context points at now. A manifest
from before these fields uses the current context, as it always did.

``client_factory`` (the current context: submit, legacy jobs) defaults to
:func:`lab.openshift.client.default_client` and ``job_client_factory`` to
:func:`lab.openshift.client.client_for_job`, both looked up **at call time**, so
``tests/conftest.py``'s refusal of them holds for every backend a test builds.
"""

from __future__ import annotations

import math
import os
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

import lab
from lab._util import atomic_write_text, infer_artifact_type, now, parse_duration
from lab.backends.local import tail_lines
from lab.core import LabError
from lab.manifest import git_work_tree, sha256_file
from lab.metrics import METRICS_FILE, read_points
from lab.models import (
    ArtifactRecord,
    CostInfo,
    GpuRelease,
    JobManifest,
    JobState,
    OpenShiftRequest,
    OpenShiftRuntime,
)
from lab.openshift import client as ocp_client
from lab.openshift.client import (
    CancelResult,
    ControllerClient,
    ControllerError,
    ControllerUnavailable,
    JobTarget,
    OcpAuthError,
    OcpContextError,
    without_login_hint,
)
from lab.store import TERMINAL_STATES, JobStore

HOURLY_BASIS = "openshift internal (not billed)"
DEFAULT_EXPIRES = "7d"
#: ``lab fetch --include-checkpoints`` warns above this: every byte crosses the API proxy.
CHECKPOINT_WARN_BYTES = 5 << 30
#: A repeated complaint about one job (controller unavailable, outputs not fetched) is said at
#: most this often per backend.
_WARN_EVERY_S = 600.0
#: ``lab status``'s ``last_log_line`` of a running job: the last non-blank of this many lines of
#: the controller's log tail, cut like the local reader's (it reads at most 1 KiB).
_LAST_LINE_TAIL = 5
_LAST_LINE_MAX = 1024
#: ...and asked with this timeout (s): a decoration must not cost `lab status` a full request's.
_LAST_LINE_TIMEOUT_S = 5.0
#: A late cancel's read of the controller's record (s): best effort, so a controller that is down
#: must not hold `lab cancel` of a job already finished here for a full request's timeout.
_LIVE_RECORD_TIMEOUT_S = 10.0
#: ``submit`` warns above this bundle size: it crosses the cluster tunnel slowly (live: 150 MB
#: took 255 s through the port-forward).
BUNDLE_WARN_BYTES = 50 << 20
_SAFE_ENV_SUFFIXES = (".example", ".sample", ".template")
#: GPU-release outcomes a terminal job's status read refreshes from the controller (I4).
_UNSETTLED = frozenset({"in_progress", "unknown"})
#: A cancel's ``in_progress`` release allowance: the schedule's grace (this when it cannot be
#: read) plus the slack the controller gives its own (``RELEASE_SLACK_S``).
_DEFAULT_GRACE_S = 600.0
_RELEASE_SLACK_S = 60.0
#: After a release refresh the controller could not answer, this backend asks again only this
#: much later (s): each ask may wait out a short timeout, and a wait may cover many jobs.
_REFRESH_QUIET_S = 60.0
#: A status read re-fetches a finished job's outputs (F11) only up to this much new or changed
#: data; more is left to `lab fetch` (live: 150 MB took 255 s through the port-forward, and an
#: agent's `status` must not look hung for minutes).
REFETCH_MAX_BYTES = 200 << 20
#: A finished job's controller record (its unsettled releases, its outputs not yet marked
#: fetched: F11) is asked about again at most this often (s), recorded in its manifest
#: (``releases_checked_at``) so separate `lab status` calls share it: while a release is still
#: inside its allowance, then otherwise (Task 18 #5; :func:`_recheck_due`).
_RECHECK_PENDING_S = 60.0
_RECHECK_SETTLED_S = 600.0

_TERMINAL = TERMINAL_STATES


def is_secret_file(name: str) -> bool:
    """``.env`` and ``.env.*`` (but not a placeholder ``.env.example``) at any depth: FR-J1 says
    a secret never reaches a bundle, and the cluster is someone else's machine."""
    base = PurePosixPath(name).name
    if base == ".env":
        return True
    return base.startswith(".env.") and not base.endswith(_SAFE_ENV_SUFFIXES)


def expires_at(text: str | None, *, start: datetime) -> datetime:
    """``--expires``: a duration from ``start`` (``7d``, ``+36h``) or an ISO instant (UTC if it
    names no zone). Raises ``ValueError``."""
    raw = (text or DEFAULT_EXPIRES).strip()
    rel = raw[1:] if raw.startswith("+") else raw
    try:
        secs = parse_duration(rel)
    except ValueError:
        secs = None
    if secs is not None:
        return start + timedelta(seconds=secs)
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(
            f"bad --expires {text!r}: use a duration (7d, +36h) or an ISO time"
        ) from None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    if when <= start:
        raise ValueError(f"--expires {text!r} is already in the past")
    return when


def _copy_bundle(src: Path, out: Path, *, sub: str) -> None:
    """Copy bundle ``src`` to ``out`` without secret files, keeping only ``sub``'s members
    re-rooted at ``.`` when ``sub`` is a subdirectory (``"."`` keeps everything)."""
    prefix = f"./{sub}"
    with tarfile.open(src, "r:gz") as tin, tarfile.open(out, "w:gz") as tout:
        for member in tin:
            if sub != ".":
                if member.name == prefix:
                    member.name = "."
                elif member.name.startswith(prefix + "/"):
                    member.name = "./" + member.name[len(prefix) + 1:]
                else:
                    continue
            if is_secret_file(member.name):
                continue
            tout.addfile(member, tin.extractfile(member) if member.isfile() else None)


def _size(n: int) -> str:
    for unit, shift in (("GiB", 30), ("MiB", 20), ("KiB", 10)):
        if n >= 1 << shift:
            return f"{n / (1 << shift):.1f} {unit}"
    return f"{n} B"


def _files(n: int) -> str:
    return f"{n} file" if n == 1 else f"{n} files"


def _largest(bundle: Path, k: int) -> list[tuple[str, int]]:
    """The ``k`` largest files in the tar.gz ``bundle``: ``(path, bytes)``, largest first."""
    with tarfile.open(bundle, "r:gz") as tar:
        files = [(m.name.removeprefix("./"), m.size) for m in tar if m.isfile()]
    return sorted(files, key=lambda f: (-f[1], f[0]))[:k]


def _dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _opt_str(value: Any, limit: int = 300) -> str | None:
    """A non-empty string from the controller's record, capped; anything else is ``None``."""
    return value[:limit] if isinstance(value, str) and value.strip() else None


def _controller_problem(rec: dict[str, Any]) -> str | None:
    """The controller's last tick error when its record says its ticks keep failing (F16),
    re-masked here before it reaches a manifest (:func:`lab.openshift.client.failing_ticks`):
    the laptop does not rely on the sender having done it."""
    failing = ocp_client.failing_ticks(rec.get("controller_consecutive_failed_ticks"),
                                       rec.get("controller_last_tick_error"))
    return None if failing is None else _opt_str(failing[1])


class _Pull(NamedTuple):
    """One file to download: its path on the controller, where it lands, its listed sha256 and
    size, and whether it is new here (else it differs from the copy already here)."""

    remote: str
    dest: Path
    sha256: str
    bytes: int
    new: bool


def _recheck_due(o: OpenShiftRuntime, t: datetime) -> bool:
    """Whether a terminal job's controller record may be asked about again (its unsettled GPU
    releases, or its outputs not yet marked fetched): never asked; an ``in_progress`` release's
    allowance (``expected_by``) ran out since the last ask (the verdict may have changed, and it
    is about to count as a problem); asked longer ago than :data:`_RECHECK_PENDING_S` while a
    release is still inside its allowance (it should confirm any moment), else
    :data:`_RECHECK_SETTLED_S` (the controller retries; a status read must not pay a port-forward
    each time to hear the same answer)."""
    if o.releases_checked_at is None:
        return True
    checked = o.releases_checked_at
    checked = checked if checked.tzinfo is not None else checked.replace(tzinfo=UTC)
    pending = False
    for g in o.gpu_release:
        if g.outcome == "in_progress":
            due = g.expected_by or g.at + timedelta(seconds=_DEFAULT_GRACE_S + _RELEASE_SLACK_S)
            due = due if due.tzinfo is not None else due.replace(tzinfo=UTC)
            if checked < due <= t:
                return True  # its allowance ran out since the last ask: the verdict may differ
            pending = pending or t < due
    wait = _RECHECK_PENDING_S if pending else _RECHECK_SETTLED_S
    return (t - checked).total_seconds() >= wait or t < checked


def _released(rec: dict[str, Any]) -> bool:
    """The controller's record holds no segment: every pod of the job is confirmed gone."""
    return not rec.get("active_job")


def _releases(raw: Any) -> list[GpuRelease]:
    out: list[GpuRelease] = []
    for item in raw or []:
        try:
            out.append(GpuRelease.model_validate(item))
        except ValueError:
            continue  # an entry we cannot read is not evidence of anything
    return out


def _proves_unchanged(m: JobManifest, row: Any) -> bool:
    """Whether the controller's listing row for ``m`` (``GET /v1/jobs``: its state and, while it
    holds a segment, ``active_close_at`` -- a summary, not the record) proves that reading its
    record (:meth:`OpenShiftBackend.status`) would change nothing ``lab wait`` reports: its state
    and its segments' GPU releases (S-4). Anything the row cannot vouch for is ``False``, and the
    job is read in full as before:

    * no row, a state this version does not know, a terminal one (outputs first, then the
      terminal status), or one other than ``m``'s: the job moved on;
    * a release here that is not ``confirmed``: the controller may upgrade it in place, with no
      state change (a retry's 404 confirms a refused delete);
    * a ``running`` job whose row shows no segment held (a controller older than
      ``active_close_at``, or an adopted segment without its close): unproven;
    * a ``queued``/``paused`` job whose row still shows a segment held (its release is pending),
      or whose last segment's release is not on record here yet (the controller records it
      after the pause, a tick or so later).
    """
    o = m.openshift
    if o is None or not isinstance(row, dict):
        return False
    try:
        state = JobState(row.get("state"))
    except ValueError:
        return False
    if state in _TERMINAL or state is not m.status:
        return False
    if any(g.outcome != "confirmed" for g in o.gpu_release):
        return False
    holds = bool(row.get("active_close_at"))
    if state is JobState.running:
        return holds
    return not holds and (o.segments == 0 or any(g.segment == o.segments for g in o.gpu_release))


class OpenShiftBackend:
    name = "openshift"

    def __init__(
        self,
        home: Path,
        repo: Path | None = None,
        *,
        client_factory: Callable[[], ControllerClient] | None = None,
        job_client_factory: Callable[[str, JobTarget], ControllerClient] | None = None,
    ) -> None:
        self.store = JobStore(Path(home))
        self.repo = Path(repo) if repo else Path.cwd()
        self._factory = client_factory
        self._job_factory = job_client_factory
        self._client: ControllerClient | None = None
        self._pin: str | None = None
        self._pin_resolved = False
        self._job_clients: dict[JobTarget, ControllerClient] = {}
        self._said_defaults = False  # the GPU pod defaults are named once per backend (a sweep)
        self._refresh_quiet_until = 0.0  # monotonic: no release refresh before (_REFRESH_QUIET_S)
        self._warned: dict[tuple[str, str], float] = {}
        # Per cluster: how many refreshes have read one of its listed-unchanged jobs in full
        # anyway (listed_unchanged): whose turn is next.
        self._turns: dict[JobTarget | None, int] = {}
        # Per job: the segment close its last listing row showed (listed_unchanged): a different
        # one means a different segment, whatever the state says.
        self._listed_close: dict[str, Any] = {}
        # Jobs whose latest status read found the controller unavailable: `lab status` does not
        # ask it again for the decoration (remote_last_log_line) in the same call.
        self._unavailable: set[str] = set()

    # ------------------------------------------------------------ the client

    def context_pin(self) -> str | None:
        """The kubeconfig context this backend's submits go to (``LAB_OCP_CONTEXT``, else the
        current one), resolved once and then kept: the submit's preflight is given the same
        (:meth:`lab.core.Lab.preflight`), so a machine-global context switch in between cannot
        check cluster A and submit to cluster B (final2 M9, R29). ``None`` when the kubeconfig
        cannot be read (each then resolves for itself, and reports why)."""
        if not self._pin_resolved:
            self._pin = ocp_client.ocp_context() or ocp_client.current_context()
            self._pin_resolved = True
        return self._pin

    def _ctl(self) -> ControllerClient:
        if self._client is None:
            pin = self.context_pin() if self._factory is None else None
            if self._factory is not None:
                self._client = self._factory()
            elif pin is None:
                self._client = ocp_client.default_client()  # it resolves (and reports) itself
            else:
                self._client = ocp_client.default_client(pin)
        return self._client

    @staticmethod
    def _target(m: JobManifest) -> JobTarget | None:
        """The cluster ``m`` was submitted to; ``None`` for a manifest that predates recording
        it (the current context is used, as it always was)."""
        o = m.openshift
        if o is None or not o.context:
            return None
        return JobTarget(o.context, o.namespace, o.api_host or None)

    def _job_ctl(self, job_id: str) -> ControllerClient:
        target = self._target(self.store.read_manifest(job_id))
        if target is None:
            return self._ctl()
        client = self._job_clients.get(target)
        if client is None:
            factory = self._job_factory or ocp_client.client_for_job
            client = self._job_clients[target] = factory(job_id, target)
        return client

    def _with_client(self, call: Callable[[ControllerClient], Any],
                     job_id: str | None = None) -> Any:
        """``call(client)``: the client of the cluster ``job_id`` was submitted to, or the
        current one (submit; a job with none recorded). An auth error drops the clients (and the
        cached controller tokens), so the next call re-reads the kubeconfig: a fresh ``oc login``
        mid-wait is picked up."""
        try:
            return call(self._ctl() if job_id is None else self._job_ctl(job_id))
        except OcpAuthError:
            self._client = None
            self._job_clients.clear()
            ocp_client.forget_token()
            raise

    def _cancel_on_cluster(self, job_id: str, target: JobTarget | None) -> CancelResult:
        if target is None:
            return ocp_client.cancel_via_api_detailed(job_id)
        return ocp_client.cancel_via_api_detailed(job_id, target=target)

    # ------------------------------------------------------------ submit

    def submit(self, manifest: JobManifest) -> str:
        """Bundle the code, upload it, then the spec. Any failure after the manifest exists
        leaves it ``failed`` with the reason, never stuck ``queued``."""
        job_id = manifest.job_id
        try:
            spec = self._spec(manifest)
            self._say_defaults(spec)
            data = self._bundle(manifest)
            ctl = self._ctl()
            ctl.upload_bundle(job_id, data)
            self._put_spec(ctl, spec)
        except BaseException as exc:
            if isinstance(exc, OcpAuthError):
                self._client = None
                ocp_client.forget_token()
            reason = f"openshift submit failed before the controller accepted the job: {exc}"
            self.store.update_manifest(
                job_id, only_if_active=True, status=JobState.failed, ended_at=now(),
                end_reason=reason[:300],
            )
            if isinstance(exc, Exception):
                raise LabError(f"job {job_id}: {reason}") from exc
            raise  # KeyboardInterrupt and friends: recorded above, then on their way
        self.store.update_manifest(
            job_id,
            # Where it went: every later command of this job goes back there (I3).
            openshift=OpenShiftRuntime(namespace=ctl.namespace,
                                       context=getattr(ctl, "context", None) or None,
                                       api_host=getattr(ctl, "api_host", None) or None),
            cost=CostInfo(hourly_usd=0.0, compute_hourly_usd=0.0, hourly_basis=HOURLY_BASIS),
        )
        return job_id

    def _say_defaults(self, spec: Any) -> None:
        """One stderr note when a GPU job names no ``--cpus``/``--memory``: its pods get the GPU
        defaults (:func:`lab.openshift.objects.default_resources`), which a quota may not fit."""
        from lab.openshift.objects import default_resources

        if self._said_defaults or spec.gpu.count <= 0 or (spec.cpus and spec.memory):
            return
        self._said_defaults = True
        cpus, mem = default_resources(spec.gpu.count)
        got = " and ".join(x for x in (None if spec.cpus else f"{cpus} CPUs",
                                       None if spec.memory else f"{mem} of memory") if x)
        print(f"[lab] {spec.job_id}: a GPU job with no --cpus/--memory gets {got} per pod (4 "
              "CPUs and 16Gi per GPU, requests = limits); pass --cpus/--memory to change it",
              file=sys.stderr)

    def _put_spec(self, ctl: ControllerClient, spec: Any) -> None:
        """PUT the spec. A reply that never came back (the spec may have landed) is settled by
        reading the job back: present means accepted. Failing it here instead would leave a job
        on the cluster that nothing on this machine tracks — so when the read-back cannot answer
        either, the job is also marked cancelled on the cluster (best effort) before it is
        recorded as failed here, and can then never start."""
        try:
            ctl.put_spec(spec)
        except ControllerError:
            raise  # a definitive refusal (400/409/412): not accepted
        except ControllerUnavailable as lost:
            try:
                ctl.record(spec.job_id)
            except ControllerError as absent:
                if absent.status == 404:
                    raise lost from None  # definitively not accepted
                raise ControllerUnavailable(f"{lost}; {self._cancel_in_doubt(ctl, spec.job_id)}"
                                            ) from None
            except Exception:  # noqa: BLE001 — unreadable: the spec may or may not have landed
                raise ControllerUnavailable(f"{lost}; {self._cancel_in_doubt(ctl, spec.job_id)}"
                                            ) from None

    def _cancel_in_doubt(self, ctl: ControllerClient, job_id: str) -> str:
        context = getattr(ctl, "context", None)
        target = (JobTarget(context, ctl.namespace, getattr(ctl, "api_host", None) or None)
                  if context else None)  # where the spec went, not wherever the context is now
        try:
            outcome = self._cancel_on_cluster(job_id, target).outcome
        except Exception as exc:  # noqa: BLE001 — best effort; said, never raised
            return (f"the spec may have reached the controller and the job could not be marked "
                    f"cancelled ({type(exc).__name__}: {exc}); `lab reconcile` lists it if it runs")
        return f"the spec may have reached the controller, so the job was marked cancelled there " \
               f"(release {outcome})"

    def _spec(self, manifest: JobManifest) -> Any:
        from lab.backends.skypilot import current_project
        from lab.openshift.gpus import resolve
        from lab.openshift.objects import OcpJobSpec, runs_dir_hash

        res = manifest.resources
        req = res.openshift or OpenShiftRequest()
        timeout = parse_duration(res.timeout)
        return OcpJobSpec(
            job_id=manifest.job_id,
            project=current_project() or "",  # R24: always set, "" when unknowable
            runs_dir_hash=runs_dir_hash(self.store.home),
            command=manifest.run.entrypoint_command,
            gpu=resolve(res.accelerators),
            cpus=res.cpus,
            memory=res.memory,
            timeout_s=None if timeout is None else int(math.ceil(timeout)),
            expires_at=expires_at(req.expires, start=manifest.created_at),
            mounts=list(req.mounts),
            secret_env=list(req.secret_env),
            submitted_at=manifest.created_at,
            lab_version=lab.__version__,
            # The experiment contract's env, which every other backend sets too.
            env={"LAB_SEED": str(int(manifest.run.seed)), "LAB_RUN_ID": manifest.job_id},
        )

    def _bundle(self, manifest: JobManifest) -> bytes:
        """The code as a tar.gz, with every ``.env`` file left out (FR-J1).

        Only what git would hand over is ever shipped: ``create_bundle`` over the work tree that
        contains ``self.repo`` (the committed tree, plus the dirty diff and untracked, non-ignored
        files when the manifest recorded a dirty tree), re-rooted at ``self.repo`` when that is a
        subdirectory (``LAB_REPO_DIR`` pointing into a monorepo), and the commit must still be the
        one the manifest pinned. The one exception is the lab's own code snapshot under
        ``<home>/_code_ref/`` (a pinned ``code_ref`` runs from it): an extracted *committed* tree,
        tarred as a directory. Any other directory is refused — a raw tar of it would carry its
        git-ignored files (credentials, ``.venv``, ``runs/``) to someone else's cluster.
        """
        from lab.scheduler.bundle import create_bundle

        repo = self.repo.resolve()
        snapshots = (self.store.home / "_code_ref").resolve()
        with tempfile.TemporaryDirectory(prefix="lab-ocp-bundle-") as td:
            out = Path(td) / "bundle.tar.gz"
            if repo != snapshots and repo.is_relative_to(snapshots):
                with tarfile.open(out, "w:gz") as tout:
                    tout.add(repo, arcname=".",
                             filter=lambda ti: None if is_secret_file(ti.name) else ti)
            else:
                root = git_work_tree(repo)
                if root is None:
                    raise LabError(
                        f"{repo} is neither in a git work tree nor a lab code snapshot; refusing "
                        "to upload it as a raw directory (it could carry git-ignored secrets)"
                    )
                src, code = create_bundle(root, Path(td) / "src",
                                          include_dirty=manifest.code.git_dirty)
                if code.git_commit != manifest.code.git_commit:
                    raise LabError(
                        f"HEAD moved during submit ({manifest.code.git_commit[:12]} -> "
                        f"{code.git_commit[:12]}); retry"
                    )
                _copy_bundle(src, out, sub=repo.relative_to(root.resolve()).as_posix())
            size = out.stat().st_size
            if size > ocp_client.MAX_BUNDLE_BYTES:
                raise LabError(
                    f"the code bundle is {size / (1 << 20):.0f} MiB; the controller accepts at "
                    f"most {ocp_client.MAX_BUNDLE_BYTES >> 20} MiB — keep data out of the repo "
                    "(git-ignore it, or read it from a --mount)"
                )
            if size > BUNDLE_WARN_BYTES:
                # Naming the largest files re-reads the bundle: a warning never fails the submit,
                # so anything going wrong there leaves the size alone.
                try:
                    biggest = "; largest files: " + ", ".join(
                        f"{name} ({_size(n)})" for name, n in _largest(out, 3))
                except Exception:  # noqa: BLE001 — decoration only
                    biggest = ""
                print(f"[lab] {manifest.job_id}: the code bundle is {_size(size)} (compressed) "
                      f"and crosses the cluster tunnel slowly{biggest} — git-ignore data (or "
                      "read it from a --mount)", file=sys.stderr)
            return out.read_bytes()

    # ------------------------------------------------------------ status

    def _say(self, job_id: str, kind: str, text: str) -> None:
        """One stderr line, at most once per 10 minutes per (job, kind) for this backend: a long
        ``lab wait`` polls every few seconds, and the same complaint every poll is noise."""
        self._say_line((job_id, kind), f"[lab] {job_id}: {text}")

    def _say_line(self, key: tuple[str, str], line: str) -> None:
        t = time.monotonic()
        last = self._warned.get(key)
        if last is not None and t - last < _WARN_EVERY_S:
            return
        self._warned[key] = t
        print(line, file=sys.stderr)  # stdout carries only JSON

    def _runtime(self, m: JobManifest, rec: dict[str, Any]) -> OpenShiftRuntime:
        base = m.openshift or OpenShiftRuntime(namespace=self._namespace_hint())
        return base.model_copy(update={
            "segments": _opt_int(rec.get("segments")) or 0,
            "run_seconds": _num(rec.get("run_seconds")),
            "gpu_seconds": _num(rec.get("gpu_seconds")),
            "paused_reason": rec.get("paused_reason") or None,
            "next_window_at": _dt(rec.get("next_window_at")),
            "checkpoint_bytes": _opt_int(rec.get("last_checkpoint_bytes")),
            "volume_free_bytes": _opt_int(rec.get("volume_free_bytes")),
            "gpu_release": _releases(rec.get("gpu_release")),
            "waiting_reason": _opt_str(rec.get("waiting_reason")),
            "controller_last_tick_at": _dt(rec.get("controller_last_tick_at")),
            "controller_problem": _controller_problem(rec),
        })

    def _namespace_hint(self) -> str:
        if self._client is not None:
            return self._client.namespace
        return (os.environ.get("LAB_OCP_NAMESPACE") or "").strip()

    def status(self, job_id: str) -> JobState:
        m = self.store.read_manifest(job_id)
        self._unavailable.discard(job_id)
        if m.status in _TERMINAL:
            self._settle_terminal(m)
            return m.status
        try:
            rec: dict[str, Any] = self._with_client(lambda c: c.record(job_id), job_id)
        except ControllerUnavailable as exc:
            self._unavailable.add(job_id)
            self._say(job_id, "unavailable", f"the OpenShift controller is unavailable ({exc}); "
                      f"showing the last recorded state ({m.status.value})")
            return m.status
        except ControllerError as exc:
            if exc.status != 404:
                raise
            # No news, not an error: a `lab wait` must not die on it. Said, because it usually
            # means a different namespace than at submit (LAB_OCP_NAMESPACE) or a wiped volume.
            self._say(job_id, "missing", f"the OpenShift controller has no record of this job "
                      f"({exc}) — a different namespace than at submit, or a wiped volume?; "
                      f"showing the last recorded state ({m.status.value})")
            return m.status
        runtime = self._runtime(m, rec)
        started = m.started_at or _dt(rec.get("started_at"))
        try:
            state: JobState | None = JobState(rec.get("state"))
        except ValueError:
            state = None  # a newer controller's state: keep ours, which is non-terminal
        if state is None or state not in _TERMINAL:
            failing = ocp_client.failing_ticks(rec.get("controller_consecutive_failed_ticks"),
                                               rec.get("controller_last_tick_error"))
            if failing is not None:  # F16: it ticks, and every tick fails
                n, error = failing
                self._say(job_id, "ticks", f"the OpenShift controller's last {n} ticks failed: "
                          f"{error} ({ocp_client.tick_failure_hint(error)})")
            update: dict[str, Any] = {"openshift": runtime, "started_at": started}
            if state is not None:
                update["status"] = state
            # Only while still active: a cancel that landed during the round trip above has
            # recorded `cancelled` plus its GPU release, and this stale runtime must not erase it.
            return self.store.update_manifest(job_id, only_if_active=True, **update).status
        # Finished: the controller's trouble is no longer this job's news.
        return self._finish(m, rec, state, runtime.model_copy(update={"controller_problem": None}),
                            started)

    def listed_unchanged(self, manifests: Sequence[JobManifest]) -> set[str]:
        """S-4: the jobs among ``manifests`` whose state one ``list_jobs`` per cluster proves
        unchanged (:func:`_proves_unchanged`), so ``lab wait`` skips this refresh's :meth:`status`
        read of them -- a refresh over N jobs was N record reads, one port-forward each (252 s at
        300 jobs). Jobs are grouped by the cluster they were submitted to (I3) and each group is
        listed through that cluster's client.

        * A job whose row shows a different segment close (``active_close_at``) than the row
          this backend listed for it last is read in full: it is on another segment -- it paused
          and resumed between two refreshes (a laptop asleep), and the old segment's release is
          news -- whatever its state says.
        * A cluster with a single job to read is not listed: one request either way.
        * When the listing proves *every* job of a cluster unchanged, one of them is read in full
          anyway, in turn: the controller's own trouble (F16, failing ticks) still reaches the
          wait's stderr, and the runtime facts (``segments``, ``waiting_reason``, ...) of jobs
          that never change are still refreshed, one a refresh.
        * A listing that fails proves nothing: that cluster's jobs are all read as before. An
          auth or kubeconfig error is left to those reads to report (once per job, as before);
          any other failure is said once per 10 minutes, since each refresh then costs a request
          per job.

        Never raises, and writes nothing: a job it names keeps its manifest as it is."""
        groups: dict[JobTarget | None, list[JobManifest]] = {}
        for m in manifests:
            if m.openshift is not None and m.status not in _TERMINAL:
                groups.setdefault(self._target(m), []).append(m)
        proven: set[str] = set()
        for target, ms in groups.items():
            if len(ms) < 2:
                continue
            rows = self._listing(target, ms[0].job_id)
            if rows is None:
                continue
            ok: list[str] = []
            for m in sorted(ms, key=lambda m: m.job_id):
                row = rows.get(m.job_id)
                if row is None:
                    continue
                close = row.get("active_close_at")
                moved = m.job_id in self._listed_close and self._listed_close[m.job_id] != close
                self._listed_close[m.job_id] = close
                if not moved and _proves_unchanged(m, row):
                    ok.append(m.job_id)
            if ok and len(ok) == len(ms):  # nothing of this cluster is read anyway: one in turn
                turn = self._turns.get(target, 0)
                self._turns[target] = turn + 1
                del ok[turn % len(ok)]
            proven.update(ok)
        return proven

    def _listing(self, target: JobTarget | None,
                 job_id: str) -> dict[str, dict[str, Any]] | None:
        """``{job_id: row}`` of the controller ``job_id`` was submitted to (``target``), or
        ``None`` when it could not list its jobs (see :meth:`listed_unchanged`)."""
        try:
            raw: Any = self._with_client(lambda c: c.list_jobs(), job_id)
            if not isinstance(raw, list):
                raise ControllerError(None, "listing the volume's jobs: the reply is not a list")
        except (OcpAuthError, OcpContextError):
            return None  # each job's own read says it, as it always did
        except Exception as exc:  # noqa: BLE001 — no proof: every job is read on its own
            where = f" of context {target.context!r}" if target is not None else ""
            reason = str(exc) if isinstance(exc, LabError) else f"{type(exc).__name__}: {exc}"
            self._say_line(("<listing>", repr(target)),
                           f"[lab] the OpenShift controller{where} could not list its jobs "
                           f"({reason}); reading each job on its own, one request per job")
            return None
        return {r["job_id"]: r for r in raw
                if isinstance(r, dict) and isinstance(r.get("job_id"), str)}

    def _finish(
        self,
        m: JobManifest,
        rec: dict[str, Any],
        state: JobState,
        runtime: OpenShiftRuntime,
        started: datetime | None,
    ) -> JobState:
        """Outputs first, then the terminal status (see the module docstring)."""
        from lab.backends.skypilot import confirm_success, promote_timeout

        job_id = m.job_id
        try:
            self.collect_artifacts(job_id, str(self.store.job_dir(job_id)))
        except OcpAuthError:
            raise
        except Exception as exc:  # noqa: BLE001 — not terminal until the evidence is here
            self._say(job_id, "fetch", f"finished on the cluster as {state.value}, but its "
                      f"outputs could not be fetched yet ({type(exc).__name__}: {exc}); the "
                      "next status read retries")
            return self.store.update_manifest(job_id, only_if_active=True, openshift=runtime,
                                              started_at=started).status
        out = self.store.output_dir(job_id)
        final = confirm_success(promote_timeout(state, out), out)
        end_reason = rec.get("end_reason") or None
        if state is JobState.succeeded and final is JobState.failed:
            end_reason = (
                "the controller reported success, but the run's success sentinel (.lab_success) "
                "was not among its outputs"
            )
        run_s = _num(rec.get("run_seconds"))
        if not _released(rec):
            runtime = self._with_pending_release(job_id, runtime, rec)
        # only_if_active: a cancel that landed while the outputs were fetched keeps its verdict and
        # its GPU-release record (the fetched files stay, and `lab fetch` lists them).
        return self.store.update_manifest(
            job_id,
            only_if_active=True,
            status=final,
            ended_at=_dt(rec.get("ended_at")) or now(),
            exit_code=_opt_int(rec.get("exit_code")),
            end_reason=end_reason,
            started_at=started,
            # Fetched with the controller's record terminal and its pods confirmed gone (read
            # before the download): gc may now delete the volume's copy. A record still holding a
            # segment (``active_job``) may have a pod saving into run/ -- `lab fetch` marks it later.
            openshift=(runtime.model_copy(update={"outputs_fetched_at": now()})
                       if _released(rec) else runtime),
            cost=CostInfo(
                duration_seconds=run_s, hourly_usd=0.0, compute_hourly_usd=0.0,
                hourly_basis=HOURLY_BASIS, estimated_usd=0.0, actual_usd=0.0,
            ),
        ).status

    def _with_pending_release(self, job_id: str, runtime: OpenShiftRuntime,
                              rec: dict[str, Any]) -> OpenShiftRuntime:
        """F11: the terminal record still holds its segment (``active_job``): the controller
        saves the terminal state *before* it deletes the Job and saves the release (crash
        safety), and a read can land between the two saves -- or the pod is still inside its
        grace. Unless the record already carries a release for that segment, it is recorded
        ``in_progress`` (expected by now + the schedule's grace + 60 s), which a later status
        read settles from the controller (:meth:`_settle_terminal`)."""
        segment = _opt_int(rec.get("segments")) or runtime.segments
        if any(g.segment == segment for g in runtime.gpu_release):
            return runtime
        at = now()
        pending = GpuRelease(
            segment=segment, at=at, outcome="in_progress",
            expected_by=at + timedelta(seconds=self._release_allowance_s(job_id)),
            detail=(f"the controller's record was terminal with segment {segment}'s Job "
                    f"({str(rec.get('active_job'))[:80]}) not yet released"))
        return runtime.model_copy(update={"gpu_release": [*runtime.gpu_release, pending]})

    def _settle_terminal(self, m: JobManifest) -> None:
        """What a status read of a job that is terminal *here* still owes it, asked of the
        controller's record best effort, briefly, and at most once per quiet window
        (:func:`_recheck_due`, recorded in the manifest):

        * a GPU release that is ``in_progress`` or ``unknown`` here (a cancel whose pod was in
          its grace; a terminal read between the controller's two saves, F11): the controller's
          own entry for that segment, when it has one, is the verdict; else a record that is
          terminal, holds no segment (``active_job``) and has no unconfirmed release confirms it
          (I4);
        * outputs never marked fetched (``outputs_fetched_at``): when that same record -- read
          before any download -- is terminal and released, the outputs are downloaded again (the
          pod may have written more since the first copy) and marked; a failure is said once on
          stderr and leaves the mark unset (F11).

        Never raises, never changes the job's state."""
        o = m.openshift
        if o is None:
            return
        unsettled = any(g.outcome in _UNSETTLED for g in o.gpu_release)
        unfetched = o.outputs_fetched_at is None
        if not (unsettled or unfetched) or o.controller_record_gone_at is not None:
            return  # nothing owed, or nothing left to ask (the controller has no record of it)
        if time.monotonic() < self._refresh_quiet_until:
            return  # the controller just could not answer: a `wait` over many jobs asks once
        if not _recheck_due(o, now()):
            return  # asked lately (recorded in the manifest): a status read stays local
        job_id = m.job_id
        try:
            rec: dict[str, Any] = self._with_client(
                lambda c: c.record(job_id, timeout=_LIVE_RECORD_TIMEOUT_S), job_id)
            ended = JobState(rec.get("state")) in _TERMINAL
        except Exception as exc:  # noqa: BLE001 — no news; asked again after the quiet window
            gone = isinstance(exc, ControllerError) and exc.status == 404
            if not gone:
                self._refresh_quiet_until = time.monotonic() + _REFRESH_QUIET_S
            # A record the controller no longer has (a wiped volume; removed by hand) will
            # never answer: recorded, so it is not asked again on every later read.
            self._releases_checked(job_id, o, gone=gone)
            return
        theirs = {g.segment: g for g in _releases(rec.get("gpu_release"))}
        idle = ended and not rec.get("active_job") and all(
            g.outcome == "confirmed" for g in theirs.values())
        when = now()

        def settled(g: GpuRelease) -> GpuRelease:
            if g.outcome not in _UNSETTLED:
                return g
            verdict = theirs.get(g.segment)
            if verdict is not None and verdict.outcome != g.outcome:
                return GpuRelease(
                    segment=g.segment, at=when, outcome=verdict.outcome,
                    detail=(f"the controller's release: {verdict.detail or verdict.outcome}; "
                            f"was {g.outcome}: {g.detail or ''}")[:1000])
            if verdict is None and idle:
                return GpuRelease(
                    segment=g.segment, at=when, outcome="confirmed",
                    detail=(f"the controller's record holds no segment and no unconfirmed "
                            f"release; was {g.outcome}: {g.detail or ''}")[:1000])
            return g

        latest = self.store.read_manifest(job_id)
        runtime = latest.openshift or o
        new = [settled(g) for g in runtime.gpu_release]
        self.store.update_manifest(job_id, openshift=runtime.model_copy(
            update={"gpu_release": new, "releases_checked_at": when}))
        if unfetched and ended and _released(rec):
            self._refetch(job_id)

    def _refetch(self, job_id: str) -> None:
        """Download a finished job's outputs again and mark them fetched (the caller read the
        controller's record as terminal and released *before* this). Only what is new or changed
        since the first copy is pulled; when that is anything, one stderr line says how much
        first (a status read that downloads must not look hung), and above
        :data:`REFETCH_MAX_BYTES` nothing is pulled: it says to run `lab fetch` instead. Best
        effort: a failure is said on stderr (once per quiet window: the caller is bounded by it)
        and leaves the mark unset, so gc keeps the volume's copy."""
        try:
            listing: list[dict[str, Any]] = self._with_client(
                lambda c: c.files(job_id, False), job_id)
            plan = self._plan(job_id, listing)
            size = sum(item.bytes for item in plan)
            if size > REFETCH_MAX_BYTES:
                self._say(job_id, "refetch", f"its final outputs on the cluster have "
                          f"{_files(len(plan))} new or changed ({_size(size)}), more than a status "
                          f"read fetches: run `lab fetch {job_id}`")
                return
            if plan:
                added = sum(1 for item in plan if item.new)
                print(f"[lab] {job_id}: fetching {_files(len(plan))} ({_size(size)}) of its "
                      f"final outputs from the cluster, {added} added and {len(plan) - added} "
                      f"changed since the first copy -- ^C is safe; `lab fetch {job_id}` "
                      "resumes", file=sys.stderr)
            self._pull(job_id, plan)
            self._pull_logs(job_id)
            self._record_artifacts(job_id)
            self._say_late_sentinel(job_id, plan)
        except Exception as exc:  # noqa: BLE001 — never fails the status read it rides on
            reason = (without_login_hint(str(exc)) if isinstance(exc, LabError)
                      else f"{type(exc).__name__}: {exc}")
            self._say(job_id, "refetch", f"its final outputs could not be fetched again "
                      f"({reason}); `lab openshift gc` keeps the volume's copy -- run "
                      f"`lab fetch {job_id}` (it is retried on a later status read)")
            return
        self._mark_fetched(job_id)

    def _say_late_sentinel(self, job_id: str, plan: list[_Pull]) -> None:
        """The first copy of the outputs lacked ``.lab_success`` -- an NFS-like volume can hide
        a just-written file -- so the job was recorded failed for it, and this re-fetch brought
        it. The recorded outcome is never changed behind the user's back: it is said instead."""
        m = self.store.read_manifest(job_id)
        sentinel = self.store.output_dir(job_id) / ".lab_success"
        if (m.status is JobState.failed and ".lab_success" in (m.end_reason or "")
                and sentinel.is_file()
                and any(item.dest == sentinel for item in plan)):
            print(f"[lab] {job_id}: this re-fetch brought its success sentinel (.lab_success), "
                  "which the first copy of its outputs lacked; the job is still recorded failed "
                  "for that -- check its outputs (the run itself likely succeeded) and re-run it "
                  "if you need the verdict", file=sys.stderr)

    def _releases_checked(self, job_id: str, fallback: OpenShiftRuntime, *,
                          gone: bool = False) -> None:
        """Record that the controller was asked about this finished job just now -- and, with
        ``gone``, that it has no record of it any more (never asked again)."""
        latest = self.store.read_manifest(job_id)
        runtime = latest.openshift or fallback
        t = now()
        update: dict[str, Any] = {"releases_checked_at": t}
        if gone:
            update["controller_record_gone_at"] = t
        self.store.update_manifest(job_id, openshift=runtime.model_copy(update=update))

    def _release_allowance_s(self, job_id: str) -> float:
        """How long a cancelled segment's pod may take to go: the schedule's grace (from the
        controller, asked briefly) + 60 s; 660 s when it cannot say."""
        try:
            out: dict[str, Any] = self._with_client(
                lambda c: c.schedule(timeout=_LIVE_RECORD_TIMEOUT_S), job_id)
            grace = (out.get("schedule") or {}).get("grace_s")
            if isinstance(grace, int) and not isinstance(grace, bool) and grace >= 0:
                return float(grace) + _RELEASE_SLACK_S
        except Exception:  # noqa: BLE001 — the default allowance
            pass
        return _DEFAULT_GRACE_S + _RELEASE_SLACK_S

    def _cancel_release(self, job_id: str, segment: int, result: CancelResult,
                        detail: str) -> GpuRelease:
        """The :class:`GpuRelease` a cancel records; an ``in_progress`` one carries when it is
        expected done (cancel time + grace + 60 s)."""
        at = now()
        expected = None
        if result.outcome == "in_progress":
            expected = at + timedelta(seconds=self._release_allowance_s(job_id))
        # The segment the cancel really released, not the one the manifest last saw: a refresh
        # matches the controller's verdict by it (a stale number would match an older release).
        released = getattr(result, "segments", ()) or ()
        return GpuRelease(segment=max(released) if released else segment, at=at,
                          outcome=result.outcome, detail=detail[:1000], expected_by=expected)

    # ------------------------------------------------------------ logs / metrics

    def remote_last_log_line(self, job_id: str) -> str | None:
        """The newest non-blank line of a job's log on the controller's volume, for ``lab
        status`` while the job runs (a finished job's log is local once its outputs are
        fetched). Best effort: any error -- the controller unreachable, an expired login -- is
        ``None``, and never fails the status read it decorates. It is not asked at all when this
        backend's status read of the job just found the controller unavailable, and it is asked
        with a short timeout: ``lab status`` must not pay a dead controller's timeout twice."""
        if job_id in self._unavailable:
            return None
        try:
            lines: list[str] = self._with_client(
                lambda c: c.logs(job_id, _LAST_LINE_TAIL, timeout=_LAST_LINE_TIMEOUT_S), job_id)
        except Exception:  # noqa: BLE001 — decoration only; `status` already said what matters
            return None
        for line in reversed(lines):
            if isinstance(line, str) and line.strip():
                return line.strip()[:_LAST_LINE_MAX]
        return None

    def tail_logs(
        self, job_id: str, tail: int | None = None, follow: bool = False
    ) -> Iterable[str]:
        if tail is not None and tail <= 0:
            return []
        m = self.store.read_manifest(job_id)
        local = self.store.logs_path(job_id)
        if m.status in _TERMINAL and local.exists() and local.stat().st_size > 0:
            return tail_lines(local, tail)
        lines: list[str] = self._with_client(lambda c: c.logs(job_id, tail), job_id)
        return lines

    def read_metrics(
        self, job_id: str, names: Iterable[str] | None = None, since_step: int | None = None
    ) -> list[dict[str, Any]]:
        m = self.store.read_manifest(job_id)
        local = self.store.output_dir(job_id) / METRICS_FILE
        if m.status in _TERMINAL and local.exists():
            return read_points(local, names=names, since_step=since_step)
        wanted = list(names) if names is not None else None
        points: list[dict[str, Any]] = self._with_client(
            lambda c: c.metrics(job_id, wanted, since_step), job_id
        )
        return points

    # ------------------------------------------------------------ cancel

    def cancel(self, job_id: str) -> JobState:
        """Mark the job cancelled on the cluster and free its GPUs through the Kubernetes API
        (works with the controller down), then record ``cancelled`` plus a :class:`GpuRelease`
        for the segment that was live. If the cluster refuses the cancel, the job is left as it
        was and the error propagates.

        A job already terminal *here* keeps its verdict, but the controller is still asked about
        it (best effort, :meth:`_cancel_live_record`): its own record may be live."""
        m = self.store.read_manifest(job_id)
        if m.status in _TERMINAL:
            self._cancel_live_record(m)
            return m.status
        result = self._cancel_on_cluster(job_id, self._target(m))
        # Re-read after the (up to a minute) round trip, so a status write in the meantime is
        # built on, not overwritten.
        cur = self.store.read_manifest(job_id)
        live = cur.openshift or m.openshift
        release = self._cancel_release(job_id, live.segments if live else 0, result,
                                       f"cancel: {result.detail}")

        def with_release(latest: JobManifest) -> OpenShiftRuntime:
            runtime = latest.openshift or OpenShiftRuntime(namespace=self._namespace_hint())
            return runtime.model_copy(update={"gpu_release": [*runtime.gpu_release, release]})

        done = self.store.update_manifest(
            job_id, only_if_active=True, status=JobState.cancelled, ended_at=now(),
            end_reason="cancelled by user", openshift=with_release(cur),
        )
        if done.openshift is not None and release in done.openshift.gpu_release:
            return done.status
        # It finished on its own meanwhile: keep that verdict, but keep the release record too.
        return self.store.update_manifest(
            job_id, openshift=with_release(self.store.read_manifest(job_id))
        ).status

    def _cancel_live_record(self, m: JobManifest) -> None:
        """Live finding F3: a job terminal here can still be live on the controller (a local
        verdict the cluster never saw; a ``paused`` record whose Job ``lab reconcile`` deleted),
        and the controller would start it again at the next window. Ask for its record; if that
        is not terminal, send the cancel (the mark, then the Job delete) and say so on stderr,
        keeping the release next to the job's others. Best effort throughout: a controller that
        cannot answer (asked with a short timeout), or a cancel the cluster refuses, is said on
        stderr, never raised, and the local verdict never changes. Only a 404 -- no record there
        at all -- is silent: there is nothing to cancel."""
        job_id = m.job_id
        try:
            rec: dict[str, Any] = self._with_client(
                lambda c: c.record(job_id, timeout=_LIVE_RECORD_TIMEOUT_S), job_id)
        except Exception as exc:  # noqa: BLE001 — best effort: said, never raised
            if not (isinstance(exc, ControllerError) and exc.status == 404):
                reason = (without_login_hint(str(exc)) if isinstance(exc, LabError)
                          else f"{type(exc).__name__}: {exc}")
                print(f"[lab] could not ask the controller whether {job_id} is still live "
                      f"({reason}) — if it restarts, cancel again after `oc login`",
                      file=sys.stderr)
            return
        raw = rec.get("state")
        try:
            if JobState(raw) in _TERMINAL:
                return
        except ValueError:
            pass  # a state this lab does not know: cancel -- what the user asked for
        theirs = str(raw)[:40]
        try:
            result = self._cancel_on_cluster(job_id, self._target(m))
        except Exception as exc:  # noqa: BLE001 — said; the local verdict stands either way
            print(f"[lab] {job_id}: already {m.status.value} here, but the controller's record "
                  f"is {theirs} and could not be cancelled ({type(exc).__name__}: {exc}); it may "
                  "start again in the next window — retry `lab cancel`", file=sys.stderr)
            return
        print(f"[lab] {job_id}: already {m.status.value} here, but the controller's record was "
              f"{theirs}; cancelled it on the cluster (GPU release {result.outcome})",
              file=sys.stderr)
        latest = self.store.read_manifest(job_id)
        runtime = latest.openshift or OpenShiftRuntime(namespace=self._namespace_hint())
        release = self._cancel_release(
            job_id, _opt_int(rec.get("segments")) or runtime.segments, result,
            f"cancel of a controller record still {theirs}: {result.detail}")
        self.store.update_manifest(job_id, openshift=runtime.model_copy(
            update={"gpu_release": [*runtime.gpu_release, release]}))

    # ------------------------------------------------------------ artifacts

    def collect_artifacts(
        self, job_id: str, dest: str, *, include_checkpoints: bool = False
    ) -> list[ArtifactRecord]:
        """Download ``run/`` into ``runs/<id>/output/`` (and, opted in, ``checkpoint/`` into
        ``runs/<id>/checkpoint/``) plus the log, verify each file's sha256, and record the
        artifacts.

        A terminal job whose outputs were fetched after the controller ended it
        (``openshift.outputs_fetched_at``: its terminal status read does that) is answered from
        the local copy without a round trip, unless checkpoints are asked for. Otherwise the
        files are fetched -- one already here with the listed sha256 is not downloaded again --
        and, for a job terminal here (a cancel), the fetch is recorded as complete only when the
        controller's own record is terminal too: until then its pod may still be saving into
        ``run/`` (best effort; a record that cannot be read leaves it unrecorded).
        """
        m = self.store.read_manifest(job_id)
        fetched = m.openshift is not None and m.openshift.outputs_fetched_at is not None
        if m.status in _TERMINAL and fetched and not include_checkpoints:
            return self._record_artifacts(job_id)
        # Asked *before* the download: only a record that was already over and released then
        # proves nothing was written into run/ after these files came down.
        done = m.status in _TERMINAL and not fetched and self._ended_and_released(job_id)
        self._download_all(job_id, include_checkpoints=include_checkpoints)
        records = self._record_artifacts(job_id)
        if done:
            self._mark_fetched(job_id)
        return records

    def _ended_and_released(self, job_id: str) -> bool:
        """Whether the controller's record of ``job_id`` is terminal with its GPU release
        confirmed (no ``active_job``: no pod of it left to write). ``False`` when it cannot be
        read -- then gc keeps the volume's copy."""
        try:
            rec: dict[str, Any] = self._with_client(
                lambda c: c.record(job_id, timeout=_LIVE_RECORD_TIMEOUT_S), job_id)
            return JobState(rec.get("state")) in _TERMINAL and _released(rec)
        except Exception:  # noqa: BLE001 — unread: not recorded
            return False

    def _mark_fetched(self, job_id: str) -> None:
        """Set ``outputs_fetched_at``: this machine holds the job's final outputs."""
        latest = self.store.read_manifest(job_id)
        runtime = latest.openshift or OpenShiftRuntime(namespace=self._namespace_hint())
        self.store.update_manifest(
            job_id, openshift=runtime.model_copy(update={"outputs_fetched_at": now()}))

    def _download_all(self, job_id: str, *, include_checkpoints: bool) -> None:
        listing: list[dict[str, Any]] = self._with_client(
            lambda c: c.files(job_id, include_checkpoints), job_id
        )
        ckpt_bytes = sum(int(f.get("bytes") or 0) for f in listing
                         if str(f.get("path", "")).startswith("checkpoint/"))
        if include_checkpoints and ckpt_bytes > CHECKPOINT_WARN_BYTES:
            print(
                f"[lab] {job_id}: fetching {ckpt_bytes / (1 << 30):.1f} GiB of checkpoint files "
                "through the Kubernetes API proxy — this can take a long time",
                file=sys.stderr,
            )
        self._pull(job_id, self._plan(job_id, listing))
        self._pull_logs(job_id)

    def _plan(self, job_id: str, listing: list[dict[str, Any]]) -> list[_Pull]:
        """The listed files that are not already here with the listed sha256."""
        job_dir = self.store.job_dir(job_id)
        plan: list[_Pull] = []
        for entry in listing:
            dest = self._local_path(job_dir, str(entry.get("path", "")))
            if dest is None:
                continue
            want = str(entry.get("sha256") or "")
            here = dest.is_file()
            if here and want and sha256_file(dest) == want:
                continue
            plan.append(_Pull(str(entry["path"]), dest, want, _opt_int(entry.get("bytes")) or 0,
                              not here))
        return plan

    def _pull(self, job_id: str, plan: list[_Pull]) -> None:
        for item in plan:
            self._download_one(job_id, item.remote, item.dest, item.sha256)

    def _pull_logs(self, job_id: str) -> None:
        lines: list[str] = self._with_client(lambda c: c.logs(job_id, None), job_id)
        if lines:
            atomic_write_text(self.store.logs_path(job_id), "\n".join(lines) + "\n")

    @staticmethod
    def _local_path(job_dir: Path, remote: str) -> Path | None:
        """``run/x`` -> ``output/x``; ``checkpoint/x`` -> ``checkpoint/x``; anything else, or a
        path that would leave its directory, is skipped."""
        parts = PurePosixPath(remote).parts
        if len(parts) < 2 or any(p in ("", ".", "..") for p in parts) or remote.startswith("/"):
            return None
        top = {"run": "output", "checkpoint": "checkpoint"}.get(parts[0])
        if top is None:
            return None
        return job_dir.joinpath(top, *parts[1:])

    def _download_one(self, job_id: str, remote: str, dest: Path, want: str) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        for _attempt in (1, 2):
            fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.",
                                            suffix=".part")
            os.close(fd)
            tmp = Path(tmp_name)
            try:
                self._with_client(lambda c: c.download(job_id, remote, tmp), job_id)
                got = sha256_file(tmp)
                if not want or got == want:
                    os.replace(tmp, dest)
                    return
            finally:
                if tmp.exists():
                    tmp.unlink()
        raise LabError(
            f"{job_id}: {remote} arrived with a different sha256 than the controller listed, "
            "twice; not kept (run `lab fetch` again)"
        )

    def _record_artifacts(self, job_id: str) -> list[ArtifactRecord]:
        job_dir = self.store.job_dir(job_id)
        records: list[ArtifactRecord] = []
        for base, prefix in ((self.store.output_dir(job_id), ""),
                             (job_dir / "checkpoint", "checkpoint/")):
            if not base.is_dir():
                continue
            for f in sorted(base.rglob("*")):
                if not f.is_file() or f.name.startswith("."):  # sentinels, partial downloads
                    continue
                rel = prefix + f.relative_to(base).as_posix()
                kind = "checkpoint" if prefix else infer_artifact_type(rel)
                records.append(ArtifactRecord(
                    name=rel, type=kind,  # type: ignore[arg-type]
                    path=str(f), sha256=sha256_file(f), bytes=f.stat().st_size,
                ))
        self.store.update_manifest(job_id, artifacts=records)
        return records
