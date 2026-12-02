"""GPU family names -> the ``nvidia.com/gpu.product`` labels they run on. Pure, no I/O."""

from __future__ import annotations

from typing import NamedTuple

FAMILY_PRODUCTS: dict[str, tuple[str, ...]] = {
    "H100": ("NVIDIA-H100-80GB-HBM3", "NVIDIA-H100-PCIe", "NVIDIA-H100-SXM5-80GB"),
    "H100-NVL": ("NVIDIA-H100-NVL",),
    "H200": ("NVIDIA-H200", "NVIDIA-H200-141GB"),
    "A100": ("NVIDIA-A100-SXM4-40GB", "NVIDIA-A100-PCIE-40GB"),
    "A100-80GB": ("NVIDIA-A100-SXM4-80GB", "NVIDIA-A100-80GB-PCIe"),
    "L40S": ("NVIDIA-L40S",),
    "L4": ("NVIDIA-L4",),
    "A10": ("NVIDIA-A10", "NVIDIA-A10G"),
    "T4": ("Tesla-T4", "NVIDIA-T4"),
}

CPU_KEY = "CPU"


def cap_key(name: str) -> str:
    """The cap bucket a GPU name counts against: upper-cased, as ``--gpus`` stores every cap
    (``parse_caps``), so a raw product label (``NVIDIA-A100-80GB-PCIe``) finds its cap (M2)."""
    return name.strip().upper()


class GpuChoice(NamedTuple):
    cap_key: str  # the per-model cap bucket: a family name, a raw product label, or "CPU"
    products: tuple[str, ...]  # acceptable ``nvidia.com/gpu.product`` values
    count: int  # type: ignore[assignment]  # 0 = CPU-only; shadows tuple.count by contract


def resolve(accelerators: str | None, known_products: set[str] | None = None) -> GpuChoice:
    """Resolve ``"H100:2"`` (family or raw product label, optional ``:count``) to a choice.

    ``None``/blank means CPU-only. With ``known_products`` (the labels the cluster really has)
    the products are narrowed to those present; a family with none present raises.
    """
    text = (accelerators or "").strip()
    if not text:
        return GpuChoice(CPU_KEY, (), 0)
    name, sep, num = text.partition(":")
    name = name.strip()
    count = 1
    if sep:
        if not num.strip().isdigit() or int(num) < 1:
            raise ValueError(f"bad GPU count in {accelerators!r}: expected NAME or NAME:N (N>=1)")
        count = int(num)
    if not name:
        raise ValueError(f"missing GPU name in {accelerators!r}")
    if cap_key(name) in FAMILY_PRODUCTS:
        name = cap_key(name)
        products = FAMILY_PRODUCTS[name]
    elif known_products is not None and name in known_products:
        products = (name,)
    elif name.startswith(("NVIDIA-", "Tesla-")):
        products = (name,)  # a raw product label
    else:
        raise ValueError(
            f"unknown GPU {name!r}: use a family ({', '.join(sorted(FAMILY_PRODUCTS))}) "
            "or a raw nvidia.com/gpu.product label"
        )
    if known_products is not None:
        present = tuple(p for p in products if p in known_products)
        if not present:
            raise ValueError(
                f"no node has {name!r} (looked for {', '.join(products)}); "
                f"products present: {', '.join(sorted(known_products)) or 'none'}"
            )
        products = present
    return GpuChoice(cap_key(name), products, count)  # the products keep the label's own case
