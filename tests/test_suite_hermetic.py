"""The suite must never reach the developer's real cloud settings (incident 2026-11-19).

`lab.cli`'s callback loads `<repo>/.env`; before the conftest guard, the first in-process CLI test
put this checkout's real R2 endpoint into `os.environ` and later tests uploaded to the real bucket.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from lab.cli import app
from lab.storage import R2Store


def test_a_cli_call_does_not_load_a_dotenv_into_the_test_process(tmp_path: Path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "runs").mkdir(parents=True)
    (repo / ".env").write_text("LAB_R2_ENDPOINT=https://real.example\nLAB_R2_BUCKET=real\n")
    monkeypatch.setenv("LAB_REPO_DIR", str(repo))
    CliRunner().invoke(app, ["list"])
    assert "LAB_R2_ENDPOINT" not in os.environ
    assert "LAB_R2_BUCKET" not in os.environ


def test_a_real_r2_client_cannot_be_built_in_a_test():
    with pytest.raises(AssertionError, match="real R2"):
        R2Store("https://real.example", "real")


def test_a_fake_client_is_still_allowed():
    fake = object()
    assert R2Store("https://x", "b", client=fake)._s3 is fake


def test_an_undone_monkeypatch_still_lands_in_isolated_dirs(monkeypatch):
    """`monkeypatch.undo()` reverts conftest's per-test isolation; the session layer must hold.

    That includes the Kubernetes client's default kubeconfig path, which it fixes from
    `KUBECONFIG` when first imported: imported in the middle of a test (as here) it used to keep
    that test's pointer -- or, in a live test, the real kubeconfig -- for the rest of the run,
    since nothing had patched it to undo. The session imports it before pointing it at nothing."""
    try:
        import kubernetes.config.incluster_config as incluster_config
        import kubernetes.config.kube_config as kube_config
    except ImportError:  # the `openshift` extra is not installed: nothing to point anywhere
        incluster_config = kube_config = None
    real = Path.home() / ".lab"
    monkeypatch.undo()
    for name in ("LAB_EVENTS_DIR", "LAB_JOBS_INDEX_DIR", "LAB_NOTES_DIR"):
        assert not Path(os.environ[name]).resolve().is_relative_to(real.resolve())
    assert os.environ["LAB_DOTENV"] == "0"
    assert "LAB_R2_ENDPOINT" not in os.environ
    with pytest.raises(AssertionError, match="real"):
        R2Store("https://real.example", "real")
    kubeconfig = os.environ["KUBECONFIG"]  # the session's pointer at nothing
    assert not Path(kubeconfig).expanduser().exists()
    if kube_config is not None:
        assert kube_config.KUBE_CONFIG_DEFAULT_LOCATION == kubeconfig
    # ... and no in-cluster client either (a runner that is itself a pod: task 24 review m2)
    assert not {"KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT"} & set(os.environ)
    if incluster_config is not None:
        assert not Path(incluster_config.SERVICE_TOKEN_FILENAME).exists()
        assert not Path(incluster_config.SERVICE_CERT_FILENAME).exists()


def _fake_runner_pod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A CI runner that is itself a pod, as the kubelet makes it: the service env and a mounted
    ServiceAccount (fakes; a TEST-NET address nothing answers)."""
    from kubernetes.config import incluster_config

    sa = tmp_path / "runner-serviceaccount"
    sa.mkdir()
    (sa / "token").write_text("not-a-token")
    (sa / "ca.crt").write_text("not a certificate: never loaded, nothing connects\n")
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "192.0.2.1")
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "443")
    monkeypatch.setattr(incluster_config, "SERVICE_TOKEN_FILENAME", str(sa / "token"))
    monkeypatch.setattr(incluster_config, "SERVICE_CERT_FILENAME", str(sa / "ca.crt"))


def test_no_test_can_build_an_in_cluster_client_on_a_runner_that_is_a_pod(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_kube_factories: None) -> None:
    """Task 24 review m2. Even with the real factories back (``real_kube_factories``), a test
    starts with no service env and the ServiceAccount files pointed nowhere, so the in-cluster
    client cannot be built; on a runner pod it otherwise would be, authenticated, to that
    runner's own cluster."""
    pytest.importorskip("kubernetes")
    from kubernetes.config.config_exception import ConfigException

    import conftest  # the suite's own (tests/ is on sys.path): its per-test isolation step
    from lab.openshift import kube

    assert not {"KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT"} & set(os.environ)
    with pytest.raises(ConfigException):
        kube.api_client(in_cluster=True)

    _fake_runner_pod(tmp_path, monkeypatch)
    # Control: on such a runner the real factory does build a client to the cluster.
    assert kube.api_client(in_cluster=True).configuration.host == "https://192.0.2.1:443"
    conftest._point_in_cluster_config_nowhere(tmp_path / "nowhere", monkeypatch)
    with pytest.raises(ConfigException):
        kube.api_client(in_cluster=True)
