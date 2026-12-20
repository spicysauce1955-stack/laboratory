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
    from lab.fleet.vast import VastFleet

    return VastFleet()  # its SDK client is built on its first call


#: The provider each name builds by default, given ``salad_priority``. Only Vast so far: the
#: RunPod and Salad adapters register here when they land.
_FACTORIES: dict[str, Callable[..., Provider]] = {"vast": _vast}


def build_providers(
    names: Sequence[str],
    *,
    salad_priority: str,
    overrides: Mapping[str, Callable[[], Provider]] | None = None,
) -> ProviderSet:
    """One provider per name in ``names`` (in that order; a repeat is built once).
    ``overrides``: a name's own builder, used instead of its default -- the loop's and the
    backend's bounded Vast clients. A name that is known but has no adapter yet, or one that is
    not a provider at all, is a :class:`ValueError`: a run must never start on fewer providers
    than its spec names."""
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
