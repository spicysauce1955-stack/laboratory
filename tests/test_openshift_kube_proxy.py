"""F14: the controller's API client never sends the API server through the egress proxy.

``LAB_OCP_HTTPS_PROXY`` renders ``HTTPS_PROXY`` (and ``NO_PROXY``) into the controller's pod, and
the ``kubernetes`` client (36 and 37) reads both from the environment. In-cluster its host is the
API server's service *IP*, which no ``NO_PROXY`` entry (``.svc``, ``.cluster.local``) matches, so
the stock in-cluster client sends every call to the proxy -- which typically cannot reach a
cluster-internal address: every call "no answer", no job ever started.

These build the clients the lab builds, with the REAL installed ``kubernetes`` client, in a faked
pod (the service env, ServiceAccount files) or against a faked kubeconfig, and look at the
connection pool each would send through. Nothing is sent: building a client opens no connection,
and every host is ``.invalid`` or a TEST-NET address. The real factories come back only through
the ``real_kube_factories`` fixture (``tests/conftest.py`` refuses them everywhere else).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

kubernetes = pytest.importorskip("kubernetes")

import urllib3  # noqa: E402
from kubernetes import client as k8s  # noqa: E402
from kubernetes.client import rest  # noqa: E402
from kubernetes.config import incluster_config, kube_config  # noqa: E402

from lab.openshift import kube  # noqa: E402
from lab.openshift.objects import NO_PROXY  # noqa: E402

PROXY = "http://proxy.invalid:3128"
#: Stands in for the cluster's ``kubernetes`` service IP (OpenShift's is typically 172.30.0.1):
#: a TEST-NET-1 address, which nothing answers.
SERVICE_IP = "192.0.2.1"
API = "https://api.sentinel.invalid:6443"


def _proxy_env(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    """Exactly ``env`` as the process's proxy settings: every ``*_proxy`` variable (any case)
    the developer's shell may carry is removed first."""
    for name in list(os.environ):
        if name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    for name, value in env.items():
        monkeypatch.setenv(name, value)


def proxied_via(pool: Any) -> str | None:
    """The proxy a client's connection pool sends through; ``None`` when it connects directly."""
    if isinstance(pool, urllib3.ProxyManager):
        return str(pool.proxy.url)
    assert type(pool) is urllib3.PoolManager, type(pool)
    return None


@pytest.fixture
def pod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the controller's container sees: the service env the kubelet injects, the mounted
    ServiceAccount token and CA (fakes), and the lab's ``HTTPS_PROXY`` -- with ``NO_PROXY``
    unset."""
    sa = tmp_path / "serviceaccount"
    sa.mkdir()
    (sa / "token").write_text("not-a-token")
    (sa / "ca.crt").write_text("not a certificate: never loaded, nothing connects\n")
    monkeypatch.setattr(incluster_config, "SERVICE_TOKEN_FILENAME", str(sa / "token"))
    monkeypatch.setattr(incluster_config, "SERVICE_CERT_FILENAME", str(sa / "ca.crt"))
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", SERVICE_IP)
    monkeypatch.setenv("KUBERNETES_SERVICE_PORT", "443")
    _proxy_env(monkeypatch, HTTPS_PROXY=PROXY)


def test_the_stock_in_cluster_client_sends_the_api_server_to_the_proxy(
    pod: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The bug, on the installed client as it comes (what the controller built before F14) --
    and the lab's own ``NO_PROXY`` does not help, because it names no IP: the fix has to be the
    client's."""
    cfg = k8s.Configuration()
    incluster_config.load_incluster_config(client_configuration=cfg)
    assert cfg.host == f"https://{SERVICE_IP}:443"
    if proxied_via(k8s.ApiClient(cfg).rest_client.pool_manager) is None:
        pytest.skip("this kubernetes client does not read HTTPS_PROXY from the environment")
    assert proxied_via(k8s.ApiClient(cfg).rest_client.pool_manager) == PROXY
    _proxy_env(monkeypatch, HTTPS_PROXY=PROXY, NO_PROXY=NO_PROXY)
    cfg = k8s.Configuration()
    incluster_config.load_incluster_config(client_configuration=cfg)
    assert proxied_via(k8s.ApiClient(cfg).rest_client.pool_manager) == PROXY


@pytest.mark.parametrize("no_proxy", [None, NO_PROXY], ids=["no-NO_PROXY", "lab-NO_PROXY"])
def test_the_controllers_client_never_proxies_the_api_server(
    pod: None, real_kube_factories: None, monkeypatch: pytest.MonkeyPatch, no_proxy: str | None,
) -> None:
    """What the controller runs on (``lab openshift controller`` -> ``real_kube_ops(ns,
    in_cluster=True)``) connects to the API server directly, whatever the proxy env says."""
    if no_proxy is not None:
        monkeypatch.setenv("NO_PROXY", no_proxy)
    before = k8s.Configuration.get_default_copy().host
    api = kube.real_kube_ops("lab-ns", in_cluster=True).api  # type: ignore[attr-defined]
    cfg = api.configuration
    assert cfg.host == f"https://{SERVICE_IP}:443"
    assert cfg.proxy is None
    assert proxied_via(api.rest_client.pool_manager) is None
    # Every authenticated call runs the token refresh, which sets the host again (kubernetes 37
    # re-reads the proxy from the environment then, unless it was set explicitly): still direct,
    # and so is a pool built from this configuration afterwards.
    assert cfg.auth_settings()["BearerToken"]["value"] == "bearer not-a-token"
    assert cfg.host == f"https://{SERVICE_IP}:443" and cfg.proxy is None
    assert proxied_via(rest.RESTClientObject(cfg).pool_manager) is None
    # Built for itself: the process-wide default configuration is left as it was.
    assert k8s.Configuration.get_default_copy().host == before


def _kubeconfig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *,
                proxy_url: str | None = None) -> None:
    """A kubeconfig with one context, ``lab-test``, at a host that does not resolve; the
    client's default kubeconfig path points at it."""
    cluster: dict[str, Any] = {"server": API}
    if proxy_url is not None:
        cluster["proxy-url"] = proxy_url
    doc = {
        "apiVersion": "v1", "kind": "Config", "current-context": "lab-test",
        "clusters": [{"name": "c", "cluster": cluster}],
        "users": [{"name": "u", "user": {"token": "not-a-token"}}],
        "contexts": [{"name": "lab-test",
                      "context": {"cluster": "c", "user": "u", "namespace": "lab-ns"}}],
    }
    path = tmp_path / "kubeconfig"
    path.write_text(json.dumps(doc))  # JSON is YAML
    monkeypatch.setattr(kube_config, "KUBE_CONFIG_DEFAULT_LOCATION", str(path))


def test_the_laptops_client_still_honours_the_env_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_kube_factories: None,
) -> None:
    """The laptop's calls (a kubeconfig context) keep going through a proxy its environment
    names: only the in-cluster client bypasses it."""
    _kubeconfig(tmp_path, monkeypatch)
    _proxy_env(monkeypatch, HTTPS_PROXY=PROXY)
    api = kube.api_client(context="lab-test")
    assert api.configuration.host == API
    if proxied_via(api.rest_client.pool_manager) is None:
        pytest.skip("this kubernetes client does not read HTTPS_PROXY from the environment")
    assert proxied_via(api.rest_client.pool_manager) == PROXY


def test_the_laptops_client_still_honours_the_kubeconfigs_proxy_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_kube_factories: None,
) -> None:
    """A context's ``proxy-url`` keeps applying to the laptop's calls (kubernetes >= 37 reads
    it; older clients ignore it)."""
    if int(kubernetes.__version__.split(".")[0]) < 37:
        pytest.skip("kubernetes < 37 does not read a kubeconfig's proxy-url")
    via = "http://kubeconfig-proxy.invalid:8080"
    _kubeconfig(tmp_path, monkeypatch, proxy_url=via)
    _proxy_env(monkeypatch)
    api = kube.api_client(context="lab-test")
    assert api.configuration.host == API
    assert proxied_via(api.rest_client.pool_manager) == via
