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


def kube_config_module() -> Any:
    """``kubernetes.config.kube_config``, imported if the ``openshift`` extra is installed (else
    ``None``). It fixes its default kubeconfig path (``KUBE_CONFIG_DEFAULT_LOCATION``) from
    ``KUBECONFIG`` when first imported, so it must be imported *before* anything points that
    somewhere for a while: then the patch of it has a value to undo back to."""
    try:
        import kubernetes.config.kube_config as kube_config
    except ImportError:
        return None
    return kube_config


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
    # Imported now (normally already, by the session), under the pointer at nothing: imported
    # later inside the live test it would fix the *real* kubeconfig as its default for the rest
    # of the run, with nothing to undo it. The patch below is undone with ``mp``.
    kube_config = kube_config_module()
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
    if kube_config is not None:
        mp.setattr(kube_config, "KUBE_CONFIG_DEFAULT_LOCATION",
                   kubeconfig or _DEFAULT_KUBECONFIG)
    return True
