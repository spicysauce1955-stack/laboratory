"""GPU rental providers behind the fleet loop: Vast, RunPod and SaladCloud.

``base`` holds the provider-neutral types; each adapter module implements :class:`Provider`.
Nothing here imports ``requests``/``vastai_sdk``/``boto3`` at module level, so the package
imports without the ``fleet`` extra.
"""

from __future__ import annotations

from lab.fleet.providers.base import Provider

PROVIDER_NAMES = ("vast", "runpod", "salad")

ProviderSet = dict[str, Provider]
