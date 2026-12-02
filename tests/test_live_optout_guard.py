"""The `live_cloud` opt-out from the real-Kubernetes-client refusal is narrow: an unmarked test
still cannot reach a real client, and a marked one gets exactly the real functions back."""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import live_settings
import pytest

from lab.openshift import client, kube


def test_unmarked_test_cannot_build_a_real_kube_client() -> None:
    for fn in (kube.real_kube_ops, kube.api_client, kube.admin_ops, client.default_client,
               client.cancel_via_api, client.cancel_via_api_detailed, client.client_for_job):
        with pytest.raises(AssertionError, match="real"):
            fn("ns")  # type: ignore[call-arg]


@pytest.mark.live_cloud
def test_live_marked_test_gets_the_real_functions_back() -> None:
    # Identity only -- nothing is called, so no cluster is reached.
    assert kube.api_client.__module__ == "lab.openshift.kube"
    assert kube.real_kube_ops.__module__ == "lab.openshift.kube"
    assert kube.admin_ops.__module__ == "lab.openshift.kube"
    assert client.default_client.__module__ == "lab.openshift.client"
    assert client.cancel_via_api.__module__ == "lab.openshift.client"


# ------------------------------------------------------------------ F5: the live settings


@pytest.mark.live_cloud
@pytest.mark.skipif(live_settings.live_requested(),
                    reason="checks a run that did not opt in (LAB_TEST_LIVE unset)")
def test_a_live_test_of_a_run_that_did_not_opt_in_gets_no_real_settings() -> None:
    """Without LAB_TEST_LIVE=1 nothing is saved, so a `live_cloud` test gets the real client
    *functions* back (above) but none of the developer's settings: no context, no namespace,
    no bucket, and a kubeconfig that does not exist -- never ~/.kube/config."""
    assert live_settings.SAVED == {}
    for name in ("LAB_OCP_CONTEXT", "LAB_OCP_NAMESPACE", "LAB_R2_ENDPOINT", "LAB_R2_BUCKET",
                 "GOOGLE_APPLICATION_CREDENTIALS", "DIGITALOCEAN_TOKEN"):
        assert name not in os.environ, name
    kubeconfig = os.environ.get("KUBECONFIG")
    assert kubeconfig and not Path(kubeconfig).expanduser().exists()
    kube_config = sys.modules.get("kubernetes.config.kube_config")
    if kube_config is not None:
        location = str(kube_config.KUBE_CONFIG_DEFAULT_LOCATION)
        assert not Path(location).expanduser().exists(), location


class _Node:
    def __init__(self, *markers: str) -> None:
        self._markers = markers

    def get_closest_marker(self, name: str) -> object | None:
        return object() if name in self._markers else None


def test_only_a_live_test_gets_the_saved_settings_back(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    """A run that opted in (simulated: settings saved) gives them to `live_cloud` tests only. A
    test that is not live -- this one -- gets none of them, and its clients stay refused; a
    live one gets exactly them back, undone with it."""
    real_kubeconfig = tmp_path / "kubeconfig"
    real_kubeconfig.write_text("apiVersion: v1\n")
    monkeypatch.setattr(live_settings, "SAVED", {
        "LAB_OCP_CONTEXT": "real-ctx", "LAB_OCP_NAMESPACE": "real-ns",
        "KUBECONFIG": str(real_kubeconfig)})
    monkeypatch.setattr(live_settings, "SCRUBBED",
                        ("LAB_OCP_CONTEXT", "LAB_OCP_NAMESPACE", "LAB_R2_BUCKET"))
    monkeypatch.setenv("LAB_R2_BUCKET", "leaked-by-another-test")
    real_fns = {"lab.openshift.kube.api_client": lambda *a, **k: "REAL"}
    before = dict(os.environ)

    for node in (request.node, _Node(), _Node("packaging")):
        with pytest.MonkeyPatch.context() as mp:
            assert live_settings.open_live(mp, node, real_fns) is False
            assert dict(os.environ) == before
            assert "LAB_OCP_CONTEXT" not in os.environ
            assert os.environ["KUBECONFIG"] != str(real_kubeconfig)
            with pytest.raises(AssertionError, match="real"):
                kube.api_client("ns")  # type: ignore[call-arg]

    with pytest.MonkeyPatch.context() as mp:
        assert live_settings.open_live(mp, _Node("live_cloud"), real_fns) is True
        assert os.environ["LAB_OCP_CONTEXT"] == "real-ctx"
        assert os.environ["LAB_OCP_NAMESPACE"] == "real-ns"
        assert os.environ["KUBECONFIG"] == str(real_kubeconfig)
        assert "LAB_R2_BUCKET" not in os.environ  # not saved: a leaked value never reaches it
        assert kube.api_client() == "REAL"  # type: ignore[call-arg]
    assert dict(os.environ) == before  # undone with it
    with pytest.raises(AssertionError, match="real"):
        kube.api_client("ns")  # type: ignore[call-arg]


def test_a_live_test_with_no_saved_kubeconfig_uses_the_clients_default(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """KUBECONFIG was unset when the run started: a live test gets it unset again (the client
    then reads ~/.kube/config), not the session's pointer at nothing."""
    monkeypatch.setattr(live_settings, "SAVED", {"LAB_OCP_CONTEXT": "real-ctx"})
    assert os.environ.get("KUBECONFIG")  # the session's pointer at nothing
    with pytest.MonkeyPatch.context() as mp:
        live_settings.open_live(mp, _Node("live_cloud"), {})
        assert "KUBECONFIG" not in os.environ
    assert os.environ.get("KUBECONFIG")


def test_a_live_test_puts_the_kube_clients_default_path_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The Kubernetes client's default kubeconfig path is pointed at the real kubeconfig for a
    live test and put back after it -- the module is imported (``kube_config_module``) before it
    is patched, never only looked up: imported later inside the live test, it would have fixed
    the real path as its default for every test after."""
    fake = types.SimpleNamespace(KUBE_CONFIG_DEFAULT_LOCATION="/nowhere/kubeconfig")
    monkeypatch.setattr(live_settings, "kube_config_module", lambda: fake)
    real_kubeconfig = tmp_path / "kubeconfig"
    monkeypatch.setattr(live_settings, "SAVED", {"LAB_OCP_CONTEXT": "real-ctx",
                                                 "KUBECONFIG": str(real_kubeconfig)})
    with pytest.MonkeyPatch.context() as mp:
        live_settings.open_live(mp, _Node("live_cloud"), {})
        assert fake.KUBE_CONFIG_DEFAULT_LOCATION == str(real_kubeconfig)
    assert fake.KUBE_CONFIG_DEFAULT_LOCATION == "/nowhere/kubeconfig"


def test_a_live_test_of_a_run_that_did_not_opt_in_never_sees_a_leaked_setting(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """A test that writes os.environ directly (the .env loader's own tests do) leaks into the
    session; an ordinary test's scrub hides it, and so does a live test's."""
    monkeypatch.setattr(live_settings, "SAVED", {})
    monkeypatch.setattr(live_settings, "SCRUBBED", ("LAB_R2_BUCKET", "LAB_OCP_CONTEXT"))
    monkeypatch.setenv("LAB_R2_BUCKET", "leaked-by-another-test")
    with pytest.MonkeyPatch.context() as mp:
        assert live_settings.open_live(mp, _Node("live_cloud"), {}) is True
        assert "LAB_R2_BUCKET" not in os.environ
    assert os.environ["LAB_R2_BUCKET"] == "leaked-by-another-test"  # restored as it was


def test_settings_are_saved_only_when_the_run_opts_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_settings, "SAVED", {})
    monkeypatch.setattr(live_settings, "SCRUBBED", ())
    monkeypatch.setenv("LAB_OCP_CONTEXT", "ctx")
    monkeypatch.setenv("KUBECONFIG", "/somewhere/kubeconfig")
    monkeypatch.delenv("LAB_OCP_NAMESPACE", raising=False)
    monkeypatch.delenv("LAB_TEST_LIVE", raising=False)
    live_settings.save(("LAB_OCP_CONTEXT", "LAB_OCP_NAMESPACE"))
    assert live_settings.SAVED == {}
    monkeypatch.setenv("LAB_TEST_LIVE", "1")
    live_settings.save(("LAB_OCP_CONTEXT", "LAB_OCP_NAMESPACE"))
    assert live_settings.SAVED == {"LAB_OCP_CONTEXT": "ctx", "KUBECONFIG": "/somewhere/kubeconfig"}
    assert live_settings.SCRUBBED == ("LAB_OCP_CONTEXT", "LAB_OCP_NAMESPACE")


def test_the_session_recorded_what_it_scrubs() -> None:
    assert {"LAB_OCP_CONTEXT", "LAB_OCP_NAMESPACE", "LAB_R2_BUCKET"} <= set(
        live_settings.SCRUBBED)

