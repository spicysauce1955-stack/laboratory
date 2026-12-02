"""The real settings a live test needs, kept away from every other test.

``tests/conftest.py``'s ``pytest_configure`` scrubs the developer's cloud settings
(``LAB_OCP_CONTEXT``, ``LAB_R2_*``, ...) and points ``KUBECONFIG`` at nothing, session-wide, before
any test module is imported. When the run opted in to live tests (``LAB_TEST_LIVE=1``) it first
saves what it scrubs into :data:`SAVED`; :func:`open_live` gives exactly those values back --
and the real OpenShift client functions the session refuses -- to a ``live_cloud``-marked node
only, through a ``MonkeyPatch`` that undoes it. A live module decides whether it can run from
:data:`SAVED` (:func:`saved`), never from ``os.environ`` at import time, which no longer holds
them by then.
"""

from __future__ import annotations

import os
import sys
from typing import Any

import pytest

#: The settings ``pytest_configure`` scrubs, and ``KUBECONFIG`` (which it re-points).
SCRUBBED_EXTRA = ("KUBECONFIG",)
#: Their values before the scrub; filled only when ``LAB_TEST_LIVE=1``. A name that was unset is
#: absent (for ``KUBECONFIG``: the client's own default, ``~/.kube/config``).
SAVED: dict[str, str] = {}
_DEFAULT_KUBECONFIG = "~/.kube/config"


def live_requested() -> bool:
    return os.environ.get("LAB_TEST_LIVE") == "1"


def save(names: tuple[str, ...]) -> None:
    """Called by ``pytest_configure`` before it scrubs ``names``: keep their values, only when
    the run opted in to live tests."""
    if not live_requested():
        return
    for name in (*names, *SCRUBBED_EXTRA):
        value = os.environ.get(name)
        if value:
            SAVED[name] = value


def saved(name: str) -> str | None:
    """A saved setting (``None`` when the run did not opt in, or it was unset)."""
    return SAVED.get(name)


def open_live(mp: pytest.MonkeyPatch, node: Any, real: dict[str, Any]) -> bool:
    """For a ``live_cloud``-marked ``node`` only: the saved settings back in the environment
    (``KUBECONFIG`` and the Kubernetes client's default path at the real kubeconfig), and the
    real functions in ``real`` (``"module.attr" -> function``) back in place, all through
    ``mp``. Returns whether it did; anything else is left exactly as it is."""
    if node.get_closest_marker("live_cloud") is None:
        return False
    for key, fn in real.items():
        if "." in key:
            mp.setattr(key, fn)
    if not SAVED:
        return True  # nothing to give back: the run did not opt in
    for name, value in SAVED.items():
        mp.setenv(name, value)
    kubeconfig = SAVED.get("KUBECONFIG")
    if kubeconfig is None:
        mp.delenv("KUBECONFIG", raising=False)
    kube_config = sys.modules.get("kubernetes.config.kube_config")
    if kube_config is not None:
        mp.setattr(kube_config, "KUBE_CONFIG_DEFAULT_LOCATION",
                   kubeconfig or _DEFAULT_KUBECONFIG)
    return True
