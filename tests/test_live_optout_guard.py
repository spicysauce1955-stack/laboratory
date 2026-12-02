"""The `live_cloud` opt-out from the real-Kubernetes-client refusal is narrow: an unmarked test
still cannot reach a real client, and a marked one gets exactly the real functions back."""

from __future__ import annotations

import pytest

from lab.openshift import client, kube


def test_unmarked_test_cannot_build_a_real_kube_client() -> None:
    for fn in (kube.real_kube_ops, kube.api_client, kube.admin_ops, client.default_client,
               client.cancel_via_api, client.cancel_via_api_detailed):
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
