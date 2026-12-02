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

#: Besides the settings ``pytest_configure`` scrubs: ``KUBECONFIG``, which it re-points.
SCRUBBED_EXTRA = ("KUBECONFIG",)
#: The names ``pytest_configure`` scrubs (recorded by :func:`save`, opted in or not).
SCRUBBED: tuple[str, ...] = ()
#: Their values before the scrub; filled only when ``LAB_TEST_LIVE=1``. A name that was unset is
#: absent (for ``KUBECONFIG``: the client's own default, ``~/.kube/config``).
SAVED: dict[str, str] = {}
_DEFAULT_KUBECONFIG = "~/.kube/config"


def live_requested() -> bool:
    return os.environ.get("LAB_TEST_LIVE") == "1"


def save(names: tuple[str, ...]) -> None:
    """Called by ``pytest_configure`` before it scrubs ``names``: keep their values, only when
    the run opted in to live tests."""
    global SCRUBBED
    SCRUBBED = tuple(names)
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
    """For a ``live_cloud``-marked ``node`` only: exactly the saved settings in the environment
    -- a scrubbed name that was not saved is removed, so a value another test leaked into
    ``os.environ`` never reaches a live test -- with ``KUBECONFIG`` (and the Kubernetes client's
    default path) at the real kubeconfig, and the real functions in ``real``
    (``"module.attr" -> function``) back in place, all through ``mp``. Returns whether it did;
    for any other node nothing is touched."""
    if node.get_closest_marker("live_cloud") is None:
        return False
    for key, fn in real.items():
        if "." in key:
            mp.setattr(key, fn)
    for name in SCRUBBED:
        if name in SAVED:
            mp.setenv(name, SAVED[name])
        else:
            mp.delenv(name, raising=False)
    if not SAVED:
        return True  # the run did not opt in: KUBECONFIG stays the session's (pointing nowhere)
    kubeconfig = SAVED.get("KUBECONFIG")
    if kubeconfig is None:
        mp.delenv("KUBECONFIG", raising=False)
    else:
        mp.setenv("KUBECONFIG", kubeconfig)
    kube_config = sys.modules.get("kubernetes.config.kube_config")
    if kube_config is not None:
        mp.setattr(kube_config, "KUBE_CONFIG_DEFAULT_LOCATION",
                   kubeconfig or _DEFAULT_KUBECONFIG)
    return True
