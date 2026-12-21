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


def _vast(*, vast_interruptible: bool = False, vast_unverified: bool = False,
          **_: object) -> Provider:
    """The loop's Vast client (:func:`lab.fleet.loop.loop_vast_fleet`): one attempt per request
    and every call bounded. Never a bare ``VastFleet()``: the SDK's default client retries each
    request 3 times with a 120 s timeout, and a retried create that succeeded is answered
    "offer gone" -- which reads as a refusal while the first attempt's rental bills. Built
    here, eagerly: no key or no ``vastai-sdk`` raises now, not at the first call.
    ``vast_interruptible``: the run bids on interruptible offers; ``vast_unverified``: it
    searches unverified hosts too (both ``FleetSpec``)."""
    from lab.fleet import loop

    return loop.loop_vast_fleet(interruptible=vast_interruptible, unverified=vast_unverified)


def _runpod(**_: object) -> Provider:
    """RunPod for the loop: a ``requests`` session with every call bounded
    (:data:`~lab.fleet.providers.runpod.CALL_BOUND_S`), the key from ``RUNPOD_API_KEY`` or
    ``RUNPOD_API_KEY_FILE`` (missing: raises now)."""
    from lab.backends.fleet import BoundedClient
    from lab.fleet.providers import runpod

    return runpod.RunPodProvider(
        BoundedClient(runpod._new_session(), runpod.CALL_BOUND_S, what="RunPod"))


def _salad(
    *, salad_priority: str, salad_org: str | None = None, salad_project: str | None = None,
    **_: object,
) -> Provider:
    """Salad for the loop: a ``requests`` session with every call bounded
    (:data:`~lab.fleet.providers.salad.CALL_BOUND_S`), at the run's ``salad_priority``, the key
    from ``SALAD_API_KEY`` or ``SALAD_API_KEY_FILE``. The org and project are the run's pinned
    ``salad_org``/``salad_project`` when given -- checked first against ``SALAD_ORG``/
    ``SALAD_PROJECT`` (R19, :func:`~lab.fleet.providers.salad.scope_refusal`: a conflict raises,
    nothing built) -- else ``SALAD_ORG``/``SALAD_PROJECT`` themselves (any missing: raises
    now)."""
    from lab.backends.fleet import BoundedClient
    from lab.fleet.providers import salad

    if salad_org is not None or salad_project is not None:
        why = salad.scope_refusal(salad_org, salad_project)
        if why is not None:
            raise RuntimeError(why)
    return salad.SaladProvider(
        BoundedClient(salad._new_session(), salad.CALL_BOUND_S, what="Salad"),
        priority=salad_priority, org=salad_org, project=salad_project)


#: The provider each name builds by default, given the run's Salad settings (the loop's
#: clients; the backend's read-path destroy rounds build their own, under the round's deadline).
_FACTORIES: dict[str, Callable[..., Provider]] = {
    "vast": _vast, "runpod": _runpod, "salad": _salad}


def build_providers(
    names: Sequence[str],
    *,
    salad_priority: str,
    salad_org: str | None = None,
    salad_project: str | None = None,
    overrides: Mapping[str, Callable[[], Provider]] | None = None,
    vast_interruptible: bool = False,
    vast_unverified: bool = False,
) -> ProviderSet:
    """One provider per name in ``names`` (in that order; a repeat is built once).
    ``salad_priority``/``salad_org``/``salad_project``: the run's Salad settings (its spec's;
    a run's loop passes its pinned pair, R19 -- without them Salad's org and project come from
    ``SALAD_ORG``/``SALAD_PROJECT``, the fleet watcher's scope). ``vast_interruptible``: Vast
    bids on interruptible offers (the run's spec's ``vast_interruptible``), and searches
    unverified hosts too with ``vast_unverified``. ``overrides``: a name's own
    builder, used instead of its default (tests' fakes). A name that is known but has no
    adapter yet, or one that is not a provider at all, is a :class:`ValueError`: a run must
    never start on fewer providers than its spec names."""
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
        out[name] = factory(salad_priority=salad_priority, salad_org=salad_org,
                            salad_project=salad_project, vast_interruptible=vast_interruptible,
                            vast_unverified=vast_unverified)
    return out
