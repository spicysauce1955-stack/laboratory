"""GPU rental providers behind the fleet loop: Vast, RunPod and SaladCloud.

``base`` holds the provider-neutral types; each adapter module implements :class:`Provider`.
Nothing here imports ``requests``/``vastai_sdk``/``boto3`` at module level, so the package
imports without the ``fleet`` extra.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from lab.fleet.providers.base import Provider

PROVIDER_NAMES = ("vast", "runpod", "salad")

ProviderSet = dict[str, Provider]

#: How each provider is spelled in a sentence (decisions, logs).
_TITLES = {"vast": "Vast", "runpod": "RunPod", "salad": "Salad"}


def provider_title(name: str) -> str:
    """``"vast"`` → ``"Vast"``: a provider's name as a decision or a log line spells it."""
    return _TITLES.get(name, name)


def _vast(*, salad_priority: str) -> Provider:
    """The loop's Vast client (:func:`lab.fleet.loop.loop_vast_fleet`): one attempt per request
    and every call bounded. Never a bare ``VastFleet()``: the SDK's default client retries each
    request 3 times with a 120 s timeout, and a retried create that succeeded is answered
    "offer gone" -- which reads as a refusal while the first attempt's rental bills. Built
    here, eagerly: no key or no ``vastai-sdk`` raises now, not at the first call."""
    from lab.fleet import loop

    return loop.loop_vast_fleet()


def _runpod(*, salad_priority: str) -> Provider:
    """RunPod for the loop: a ``requests`` session with every call bounded
    (:data:`~lab.fleet.providers.runpod.CALL_BOUND_S`), the key from ``RUNPOD_API_KEY`` or
    ``RUNPOD_API_KEY_FILE`` (missing: raises now)."""
    from lab.backends.fleet import BoundedClient
    from lab.fleet.providers import runpod

    return runpod.RunPodProvider(
        BoundedClient(runpod._new_session(), runpod.CALL_BOUND_S, what="RunPod"))


def _salad(*, salad_priority: str) -> Provider:
    """Salad for the loop: a ``requests`` session with every call bounded
    (:data:`~lab.fleet.providers.salad.CALL_BOUND_S`), at the run's ``salad_priority``, the key
    from ``SALAD_API_KEY`` or ``SALAD_API_KEY_FILE`` and the org and project from
    ``SALAD_ORG``/``SALAD_PROJECT`` (any missing: raises now)."""
    from lab.backends.fleet import BoundedClient
    from lab.fleet.providers import salad

    return salad.SaladProvider(
        BoundedClient(salad._new_session(), salad.CALL_BOUND_S, what="Salad"),
        priority=salad_priority)


#: The provider each name builds by default, given ``salad_priority`` (the loop's clients; the
#: backend's read-path destroy rounds build their own, under the round's deadline).
_FACTORIES: dict[str, Callable[..., Provider]] = {
    "vast": _vast, "runpod": _runpod, "salad": _salad}


def build_providers(
    names: Sequence[str],
    *,
    salad_priority: str,
    overrides: Mapping[str, Callable[[], Provider]] | None = None,
) -> ProviderSet:
    """One provider per name in ``names`` (in that order; a repeat is built once).
    ``overrides``: a name's own builder, used instead of its default (tests' fakes). A name
    that is known but has no adapter yet, or one that is not a provider at all, is a
    :class:`ValueError`: a run must never start on fewer providers than its spec names."""
    out: ProviderSet = {}
    for name in names:
        if name in out:
            continue
        own = (overrides or {}).get(name)
        if own is not None:
            out[name] = own()
            continue
        factory = _FACTORIES.get(name)
        if factory is None:
            if name in PROVIDER_NAMES:
                raise ValueError(f"provider {name!r} is not available yet")
            raise ValueError(f"unknown provider {name!r} (known: {', '.join(PROVIDER_NAMES)})")
        out[name] = factory(salad_priority=salad_priority)
    return out
