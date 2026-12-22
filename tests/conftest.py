"""Test-wide defaults. The event ledger defaults to ~/.lab/events, so without this every test
run would write into the developer's real ledger — and `_load_env` opens a call that only
`main()` closes, so those records would be permanently dangling `running-or-died` rows.

The same "`_load_env` opens, only `main()` closes" fact also means any test that drives a CLI
command straight through `CliRunner.invoke(app, ...)` — bypassing `main()` — leaves
`lab.events`'s current-call `ContextVar` pointing at that test's now-torn-down `Call` forever
after: a plain module-level `ContextVar` shares its value across every test in one pytest
process unless something resets it. Left alone, that dangling reference is invisible to a test
that never inspects `events.current()`, but it corrupts one that does (or that opens its own
call and expects to find nothing "current" beforehand) — a cross-test pollution bug, not
anything wrong with the polluted test itself. Reset it here so every test starts clean.
"""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import live_settings
import pytest

# `lab.events.__init__` re-exports the `record` *function* under the name `record`, shadowing
# the `lab.events.record` submodule as a package attribute — `from lab.events import record`
# would bind to the function, not the module. Go through `sys.modules` (via `importlib`) to
# reach the module itself, the same workaround `test_events_record.py` already documents.
_record_module = importlib.import_module("lab.events.record")


@pytest.fixture(autouse=True)
def _isolate_event_ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("LAB_EVENTS_DIR", str(tmp_path / "lab-events"))
    # Same isolation for the machine-wide job index: a test must never claim a job in the
    # real `~/.lab/jobs`, nor read another project's real claims.
    monkeypatch.setenv("LAB_JOBS_INDEX_DIR", str(tmp_path / "lab-jobs"))
    # And for SkyPilot workdir snapshots, a copy of the submitting tree per job.
    monkeypatch.setenv("LAB_WORKDIRS_DIR", str(tmp_path / "lab-workdirs"))
    # The fleet's cross-run rate memo (`lab.fleet.priors`) is off by default, the way the
    # developer's `.env` is (`LAB_DOTENV=0`): a fleet loop test must neither read this machine's
    # `~/.lab/fleet/rates.jsonl` -- it would steer the opening -- nor write its simulated runs
    # into it. A test of the memo turns it on with its own `tmp_path` file.
    monkeypatch.setenv("LAB_FLEET_PRIORS", "0")
    monkeypatch.setenv("LAB_FLEET_PRIORS_FILE", str(tmp_path / "lab-fleet-rates.jsonl"))
    # Likewise the fleet's cross-run host memo (`lab.fleet.hostmemo`): off, and never the real
    # `~/.lab/fleet/host_memo.json`. A test of it passes its own memo (`host_memo=`).
    monkeypatch.setenv("LAB_FLEET_HOST_MEMO", "0")
    monkeypatch.setenv("LAB_FLEET_HOST_MEMO_FILE", str(tmp_path / "lab-fleet-host-memo.json"))
    # And the loop's machine-wide Vast pace file (`lab.fleet.vast.PaceFile`): never the real
    # `~/.lab/fleet/vast_pace.lock`, whose last-call time would make tests wait on live loops.
    monkeypatch.setenv("LAB_FLEET_VAST_PACE_FILE", str(tmp_path / "lab-fleet-vast-pace.lock"))
    _record_module._current.set(None)
    yield
    _record_module._current.set(None)


# Cloud settings a developer's shell or `.env` can carry. None of them may reach a test: with
# them set, `r2_enabled()` is true and code under test uploads to the real bucket.
_CLOUD_ENV = (
    "LAB_R2_ENDPOINT",
    "LAB_R2_BUCKET",
    "DIGITALOCEAN_TOKEN",
    "DIGITALOCEAN_ACCESS_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT",
    # OpenShift: with these a kubeconfig-loading client would reach the developer's cluster.
    # (`KUBECONFIG` is not unset but pointed at nothing: see `_point_kubeconfig_nowhere`.)
    "LAB_OCP_CONTEXT",
    "LAB_OCP_NAMESPACE",
    # The fleet's RunPod key (multi-provider fleet): with it a provider built without a fake
    # session would authenticate against the developer's account.
    "RUNPOD_API_KEY",
    "RUNPOD_API_KEY_FILE",
    # ...and its Salad key and scope (Task 8): the same, against the developer's Salad org.
    "SALAD_API_KEY",
    "SALAD_API_KEY_FILE",
    "SALAD_ORG",
    "SALAD_PROJECT",
)


def _point_kubeconfig_nowhere(path: Path, monkeypatch: pytest.MonkeyPatch | None = None) -> None:
    """Point the Kubernetes client at a kubeconfig that does not exist.

    *Unsetting* `KUBECONFIG` is not isolation: the client then falls back to the developer's
    `~/.kube/config`, so a test that reads the kubeconfig (`ocp_namespace`, `current_context`)
    saw whatever cluster and namespace this machine is logged in to. The client also fixes its
    default path when it is first imported, so that module global is pointed nowhere too."""
    target = str(path)
    kube_config = sys.modules.get("kubernetes.config.kube_config")
    if monkeypatch is None:
        os.environ["KUBECONFIG"] = target
        if kube_config is not None:
            kube_config.KUBE_CONFIG_DEFAULT_LOCATION = target  # type: ignore[attr-defined]
        return
    monkeypatch.setenv("KUBECONFIG", target)
    if kube_config is not None:
        monkeypatch.setattr(kube_config, "KUBE_CONFIG_DEFAULT_LOCATION", target)


#: What an in-cluster Kubernetes client is built from: the service env the kubelet injects into
#: every pod (``KUBERNETES_SERVICE_HOST``/``_PORT``) and the mounted ServiceAccount files.
_IN_CLUSTER_ENV = ("KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT")


def _point_in_cluster_config_nowhere(path: Path,
                                     monkeypatch: pytest.MonkeyPatch | None = None) -> None:
    """Take away what an in-cluster Kubernetes client is built from (task 24 review m2).

    On a CI runner that is itself a pod (actions-runner-controller, an OpenShift dev workspace)
    the kubelet injects the service env and mounts a real ServiceAccount token, and
    ``load_incluster_config()`` -- under ``kube.api_client(in_cluster=True)``, which the
    ``real_kube_factories`` fixture gives back -- builds an authenticated client to *that*
    cluster from them. Unset the env and point the client's ServiceAccount file names at a
    directory that does not exist; a test that fakes a pod (``test_openshift_kube_proxy``'s
    ``pod``) sets its own afterwards (autouse fixtures run first)."""
    try:
        from kubernetes.config import incluster_config
    except ImportError:  # no `openshift` extra: there is no client to build
        incluster_config = None
    token, cert = str(path / "token"), str(path / "ca.crt")
    if monkeypatch is None:
        for name in _IN_CLUSTER_ENV:
            os.environ.pop(name, None)
        if incluster_config is not None:
            incluster_config.SERVICE_TOKEN_FILENAME = token  # type: ignore[attr-defined]
            incluster_config.SERVICE_CERT_FILENAME = cert  # type: ignore[attr-defined]
        return
    for name in _IN_CLUSTER_ENV:
        monkeypatch.delenv(name, raising=False)
    if incluster_config is not None:
        monkeypatch.setattr(incluster_config, "SERVICE_TOKEN_FILENAME", token)
        monkeypatch.setattr(incluster_config, "SERVICE_CERT_FILENAME", cert)


#: The real functions the guards below replace, for the one kind of test that must call one: a
#: wiring test that stubs every cluster-touching helper the function calls (fixture
#: ``real_ocp_default_client``). Nothing else reads this; the guards stay on for every test.
_UNGUARDED: dict[str, Any] = {}


def pytest_configure(config: pytest.Config) -> None:
    """Session-wide isolation underneath the per-test fixtures.

    A test that calls `monkeypatch.undo()` reverts every autouse fixture's patches too, and used to
    fall straight through to the developer's real `~/.lab` — 105 job-index entries and their ledger
    records on 2026-11-19 — with the cloud-client guards gone as well. These session values are what
    an undo falls back to, so the worst it can reach is a throwaway directory.
    """
    import tempfile

    root = Path(tempfile.mkdtemp(prefix="lab-tests-"))
    for name, sub in (
        ("LAB_EVENTS_DIR", "events"),
        ("LAB_JOBS_INDEX_DIR", "jobs"),
        ("LAB_NOTES_DIR", "notes"),
        ("LAB_WORKDIRS_DIR", "workdirs"),
    ):
        os.environ[name] = str(root / sub)
    os.environ["LAB_DOTENV"] = "0"
    os.environ["LAB_FLEET_PRIORS"] = "0"  # the fleet's rate memo: off unless a test opts in
    os.environ["LAB_FLEET_PRIORS_FILE"] = str(root / "fleet" / "rates.jsonl")
    os.environ["LAB_FLEET_HOST_MEMO"] = "0"  # the fleet's host memo: off unless a test opts in
    os.environ["LAB_FLEET_HOST_MEMO_FILE"] = str(root / "fleet" / "host_memo.json")
    os.environ["LAB_FLEET_VAST_PACE_FILE"] = str(root / "fleet" / "vast_pace.lock")
    # A run that opted in to live tests keeps what it scrubs, for `live_cloud` tests only (F5:
    # the scrub used to run before the live module read LAB_OCP_CONTEXT, so it always skipped).
    live_settings.save(_CLOUD_ENV)
    for name in _CLOUD_ENV:
        os.environ.pop(name, None)
    # The Kubernetes client fixes its default kubeconfig path when first imported. Imported here,
    # before the pointer below, every run order has it pointing at nothing -- and every test's
    # patch of it (`_point_kubeconfig_nowhere`, `live_settings.open_live`) has it to undo back to.
    # Left to a test to import first, it kept that test's pointer, or a live test's real
    # kubeconfig, for the rest of the run.
    live_settings.kube_config_module()
    _point_kubeconfig_nowhere(root / "no-kubeconfig")
    _point_in_cluster_config_nowhere(root / "no-serviceaccount")

    from lab.backends import skypilot as _sp
    from lab.storage import R2Store as _R2Store

    def _no_real_client(*a: object, **k: object) -> object:
        raise AssertionError("a test built a real cloud client after its fixtures were undone")

    _sp._get_do_client = _no_real_client  # type: ignore[assignment]
    _sp._get_vast_client = _no_real_client  # type: ignore[assignment]
    from lab.fleet.providers import runpod as _runpod

    _UNGUARDED.setdefault("lab.fleet.providers.runpod._new_session", _runpod._new_session)
    _runpod._new_session = _no_real_client  # type: ignore[assignment]
    from lab.fleet.providers import salad as _salad

    _UNGUARDED.setdefault("lab.fleet.providers.salad._new_session", _salad._new_session)
    _salad._new_session = _no_real_client  # type: ignore[assignment]
    from lab.openshift import client as _ocp_client
    from lab.openshift import kube as _kube

    for _mod, _names in ((_kube, ("real_kube_ops", "api_client", "admin_ops")),
                         (_ocp_client, ("default_client", "cancel_via_api",
                                        "cancel_via_api_detailed", "client_for_job"))):
        for _n in _names:
            _UNGUARDED.setdefault(f"{_mod.__name__}.{_n}", getattr(_mod, _n))
    _kube.real_kube_ops = _no_real_client  # type: ignore[assignment]
    _kube.api_client = _no_real_client  # type: ignore[assignment]
    _kube.admin_ops = _no_real_client  # type: ignore[assignment]
    _UNGUARDED.setdefault("ocp_default_client", _ocp_client.default_client)
    _ocp_client.default_client = _no_real_client  # type: ignore[assignment]
    _ocp_client.cancel_via_api = _no_real_client  # type: ignore[assignment]
    _ocp_client.cancel_via_api_detailed = _no_real_client  # type: ignore[assignment]
    _ocp_client.client_for_job = _no_real_client  # type: ignore[assignment]
    _real_r2_init = _R2Store.__init__

    def _r2_fakes_only(self, endpoint, bucket="lab-artifacts", client=None, **kw):  # type: ignore[no-untyped-def]
        if client is None:
            _no_real_client()
        _real_r2_init(self, endpoint, bucket, client, **kw)

    _R2Store.__init__ = _r2_fakes_only  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def _no_developer_dotenv(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
                         tmp_path: Path) -> None:
    """No test may pick up the developer's `.env` or cloud settings (incident 2026-11-19).

    `lab.cli`'s callback runs `load_lab_env(repo_root())`, so the first in-process CLI test used
    to load this checkout's real `.env` into `os.environ` for the rest of the session, and every
    later test that mirrors to R2 wrote to the real bucket. `LAB_DOTENV=0` is inherited by the
    subprocess CLI tests too. `test_env` tests the loader itself and manages its own variables.
    """
    if live_settings.open_live(monkeypatch, request.node, {}):
        return  # a `live_cloud` test: the real settings, when the run opted in (LAB_TEST_LIVE=1)
    for name in _CLOUD_ENV:
        monkeypatch.delenv(name, raising=False)
    _point_kubeconfig_nowhere(tmp_path / "no-kubeconfig", monkeypatch)
    _point_in_cluster_config_nowhere(tmp_path / "no-serviceaccount", monkeypatch)
    if request.node.module.__name__ == "test_env":
        monkeypatch.delenv("LAB_DOTENV", raising=False)  # the loader's own tests need it on
    else:
        monkeypatch.setenv("LAB_DOTENV", "0")

    from lab.storage import R2Store

    real_init = R2Store.__init__

    def _fake_clients_only(self, endpoint, bucket="lab-artifacts", client=None, **kw):  # type: ignore[no-untyped-def]
        if client is None:
            raise AssertionError(
                "a test tried to build a real R2 (boto3) client — pass a fake `client=` to "
                "R2Store or monkeypatch the store factory in this test"
            )
        real_init(self, endpoint, bucket, client, **kw)

    monkeypatch.setattr(R2Store, "__init__", _fake_clients_only)


@pytest.fixture(autouse=True)
def _no_real_cloud_clients(monkeypatch, request: pytest.FixtureRequest):
    """No test may reach a real provider API by *omission*.

    This dev box has doctl configured, so an unpatched DO call in a test does not fail — it
    quietly enumerates the live account, and the code under test here is teardown code whose job
    is to destroy things. A test that forgets to stub the client should break loudly rather than
    reach production; tests that legitimately need a client monkeypatch it themselves, and their
    patch (applied later) wins over this one.
    """

    def _refuse(*a, **k):
        raise AssertionError(
            "a test tried to build a real DigitalOcean client — monkeypatch "
            "lab.backends.skypilot._get_do_client in this test"
        )

    monkeypatch.setattr("lab.backends.skypilot._get_do_client", _refuse)

    def _refuse_vast(*a, **k):
        # Three tests used to build a real VastAI() here and list the live account's rentals
        # (seen as a `show_instances()` deprecation warning in a developer run, 2026-11-19).
        raise AssertionError(
            "a test tried to build a real Vast.ai client — monkeypatch "
            "lab.backends.skypilot._get_vast_client in this test"
        )

    monkeypatch.setattr("lab.backends.skypilot._get_vast_client", _refuse_vast)

    def _refuse_kube(*a, **k):
        # The controller's code deletes Jobs and pods; a test must never point it at the
        # developer's logged-in cluster. Tests use tests/fakes/fake_kube.py.
        raise AssertionError(
            "a test tried to build a real Kubernetes client — use tests/fakes/fake_kube.FakeKube"
        )

    def _refuse_runpod(*a, **k):
        # R10 (multi-provider fleet): the fleet's RunPod adapter talks plain HTTP through a
        # `requests` session; a provider a test builds without a fake session must not reach
        # the developer's RunPod account. Tests use tests/fakes/fake_runpod.FakeRunPod.
        raise AssertionError(
            "a test tried to build a real RunPod HTTP session — pass a FakeRunPod as the "
            "session, or monkeypatch lab.fleet.providers.runpod._new_session in this test"
        )

    def _refuse_salad(*a, **k):
        # R10 (multi-provider fleet, Task 8): the same for the fleet's Salad adapter. Tests use
        # tests/fakes/fake_salad.FakeSalad.
        raise AssertionError(
            "a test tried to build a real Salad HTTP session — pass a FakeSalad as the "
            "session, or monkeypatch lab.fleet.providers.salad._new_session in this test"
        )

    if request.node.get_closest_marker("live_cloud"):
        # The one narrow opt-out: a `live_cloud` test (skipped unless LAB_TEST_LIVE=1) drives a
        # real cluster or account, so it gets the real OpenShift clients and the real RunPod
        # and Salad sessions back -- and only those. The DO and Vast refusals above stay on, and an
        # unmarked test never gets here.
        for _key, _real in _UNGUARDED.items():
            if "." in _key:
                monkeypatch.setattr(_key, _real)
        return
    monkeypatch.setattr("lab.fleet.providers.runpod._new_session", _refuse_runpod)
    monkeypatch.setattr("lab.fleet.providers.salad._new_session", _refuse_salad)
    monkeypatch.setattr("lab.openshift.kube.real_kube_ops", _refuse_kube)
    monkeypatch.setattr("lab.openshift.kube.api_client", _refuse_kube)
    monkeypatch.setattr("lab.openshift.kube.admin_ops", _refuse_kube)

    def _refuse_controller(*a, **k):
        # The laptop's controller client and its Kubernetes-API cancel: a backend a test builds
        # without a `client_factory` must not reach the developer's logged-in cluster.
        raise AssertionError(
            "a test tried to reach a real OpenShift controller — pass a FakeControllerClient "
            "as client_factory, or monkeypatch lab.openshift.client.default_client"
        )

    monkeypatch.setattr("lab.openshift.client.default_client", _refuse_controller)
    monkeypatch.setattr("lab.openshift.client.cancel_via_api", _refuse_controller)
    monkeypatch.setattr("lab.openshift.client.cancel_via_api_detailed", _refuse_controller)
    monkeypatch.setattr("lab.openshift.client.client_for_job", _refuse_controller)


@pytest.fixture(scope="module")
def live_module(request: pytest.FixtureRequest) -> Iterator[None]:
    """For a ``live_cloud`` module's own module-scoped fixtures: they run before the per-test
    autouse fixtures above, so they would see the scrubbed session and the refused clients.
    This gives such a module the saved settings and the real OpenShift clients for its lifetime
    (:func:`live_settings.open_live`); any other module gets nothing."""
    with pytest.MonkeyPatch.context() as mp:
        live_settings.open_live(mp, request.node, _UNGUARDED)
        yield


@pytest.fixture
def real_ocp_cancel_via_api_detailed() -> Any:
    """The real ``lab.openshift.client.cancel_via_api_detailed`` (see
    :func:`real_ocp_default_client`): the test stubs every cluster call it reaches."""
    return _UNGUARDED["lab.openshift.client.cancel_via_api_detailed"]


@pytest.fixture
def real_ocp_default_client() -> Any:
    """The real ``lab.openshift.client.default_client``, which the guards replace in every test.
    A test that takes it bypasses the refusal deliberately and must stub everything it reaches on
    the way to a cluster (``lab.openshift.kube.api_client``, ``read_token``, the kubeconfig)."""
    return _UNGUARDED["ocp_default_client"]


@pytest.fixture
def real_kube_factories(monkeypatch: pytest.MonkeyPatch) -> None:
    """Puts the real ``lab.openshift.kube.api_client`` and ``real_kube_ops`` back for one test
    (see :func:`real_ocp_default_client`): a test of how the client is *built* (its proxy, F14).
    Everything they read already points at nothing for every test -- the in-cluster service env
    and ServiceAccount files, the kubeconfig (``_no_developer_dotenv``) -- so on a runner that is
    itself a pod they cannot build a real in-cluster client; such a test fakes what it needs and
    never sends a request through what they build."""
    for name in ("api_client", "real_kube_ops"):
        monkeypatch.setattr(f"lab.openshift.kube.{name}", _UNGUARDED[f"lab.openshift.kube.{name}"])


@pytest.fixture(autouse=True)
def _restore_tracebacklimit():
    """Undo a leaked ``sys.tracebacklimit`` after every test.

    SkyPilot's ``ux_utils.print_exception_no_traceback`` sets ``sys.tracebacklimit = 0`` and only
    restores it when its body does *not* raise — and raising is its whole purpose. One test that
    makes SkyPilot refuse something (``test_mcp_deferred_params``) therefore stripped the frames
    from every later ``traceback.format_exc()`` in the session, failing a test far away that
    asserts a logged traceback (``test_openshift_server``) only when the whole suite runs.
    """
    had = hasattr(sys, "tracebacklimit")
    old = getattr(sys, "tracebacklimit", None)
    yield
    if had:
        sys.tracebacklimit = old
    elif hasattr(sys, "tracebacklimit"):
        del sys.tracebacklimit


@pytest.fixture(autouse=True)
def _hermetic_sky_versions(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Pin the SkyPilot client/server version check to "compatible" by default.

    `Lab.reconcile(apply=True)` refuses to destroy anything under version skew, because under skew
    the client cannot decode the result of a destroy (incident 2026-08-20). Left unpatched, every
    reconcile test would depend on whether a real API server happens to be running on the
    developer's machine and which version it is -- the suite would pass or fail by accident.
    Tests that exercise the skew behaviour itself override this with their own value.
    """
    if request.node.module.__name__ == "test_skycompat":
        return  # the module under test owns this function; stubbing it would test the stub
    from lab._skycompat import SkyVersions

    monkeypatch.setattr(
        "lab._skycompat.sky_versions",
        lambda **kw: SkyVersions(client="0.12.3", server="0.12.3", compatible=True, detail="ok"),
    )
