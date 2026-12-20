"""Canonical GPU names (Vast's spelling) and how RunPod and Salad spell the same cards.

Vast's ``gpu_name`` is the fleet's model key (``RTX 4090``, ``RTX 4080S``). RunPod ids
(``NVIDIA GeForce RTX 4090``) and Salad class names (``RTX 4090 (24 GB)``) are mapped onto it,
so one model is one model across providers. Pure; no provider imports.
"""

from __future__ import annotations

import re

#: RunPod GPU type ids the fleet can request (``research/19-multi-provider-fleet/runpod.md``).
RUNPOD_IDS = (
    "NVIDIA GeForce RTX 4090",
    "NVIDIA GeForce RTX 5090",
    "NVIDIA GeForce RTX 4080",
    "NVIDIA GeForce RTX 4080 SUPER",
    "NVIDIA GeForce RTX 3090",
    "NVIDIA GeForce RTX 4070 Ti",
    "NVIDIA GeForce RTX 5080",
    "NVIDIA L4",
    "NVIDIA RTX A5000",
)

_VRAM = re.compile(r"\s*\(\s*\d+\s*GB\s*\)\s*$", re.IGNORECASE)
_SMI_GPU = re.compile(r"\s+GPU$", re.IGNORECASE)
_VENDOR = re.compile(r"^NVIDIA\s+(GeForce\s+)?", re.IGNORECASE)
_NOT_CUDA = re.compile(r"\b(AMD|Radeon|RX|Instinct)\b|Compatible", re.IGNORECASE)


def _vast_super(name: str) -> str:
    """Vast writes SUPER as an ``S`` on the model number (``RTX 4080S``, ``RTX 4070S Ti``)."""
    name = re.sub(r"(\d{4})\s+Ti\s+SUPER$", r"\1S Ti", name, flags=re.IGNORECASE)
    return re.sub(r"(\d{4})\s+SUPER$", r"\1S", name, flags=re.IGNORECASE)


def canonical(provider: str, raw: str) -> str:
    """``raw`` (a provider's spelling) as Vast spells the model."""
    name = raw.strip()
    if provider == "vast":
        return name
    name = _VRAM.sub("", name)
    name = _VENDOR.sub("", name).strip()
    name = re.sub(r"\s+", " ", name)
    return _vast_super(name)


def from_nvidia_smi(raw: str) -> str:
    """The name ``nvidia-smi`` gives a card (``NVIDIA GeForce RTX 4080 SUPER``, ``NVIDIA GeForce
    RTX 4090 Laptop GPU``) as the fleet spells the model (``RTX 4080S``, ``RTX 4090 Laptop``).

    A worker reads NVIDIA's spelling on every provider. It is the spelling RunPod's ids use, so
    it maps as :func:`canonical` maps RunPod's and Salad's names -- never as Vast's, whose
    canonical is Vast's own spelling, which ``nvidia-smi`` does not write -- less the ``GPU``
    ``nvidia-smi`` puts after a laptop part."""
    return canonical("runpod", _SMI_GPU.sub("", raw.strip()))


def runpod_id(canonical_name: str) -> str | None:
    """RunPod's GPU type id for a canonical name, ``None`` when RunPod does not offer it."""
    for rid in RUNPOD_IDS:
        if canonical("runpod", rid) == canonical_name:
            return rid
    return None


def is_cuda_gpu(provider: str, raw: str) -> bool:
    """A single-model CUDA card. AMD cards, workload buckets (``Stable Diffusion Compatible``)
    and multi-model classes (``GTX 1070, 1080, 1080Ti``) are not."""
    if _NOT_CUDA.search(raw):
        return False
    if provider == "salad" and ("," in raw or "/" in raw):
        return False
    return bool(raw.strip())


def salad_matches(canonical_name: str, class_name: str) -> bool:
    """Whether a Salad GPU class is exactly the canonical model."""
    return is_cuda_gpu("salad", class_name) and canonical("salad", class_name) == canonical_name
