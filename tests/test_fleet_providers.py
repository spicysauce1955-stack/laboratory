"""Provider-neutral fleet types and canonical GPU names (multi-provider Task 1)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fleet_pin import canon_actions

from lab.fleet.decide import Rent
from lab.fleet.gpus import canonical, is_cuda_gpu, runpod_id, salad_matches
from lab.fleet.providers.base import (
    KeyFileError,
    ListingError,
    Offer,
    RentResult,
    id_sort_key,
    model_key,
    read_key,
)
from lab.fleet.vast import VastListingError


def test_id_sort_key_orders_ints_like_ints_and_before_strings() -> None:
    assert sorted([10, 9, "runpod:a"], key=id_sort_key) == [9, 10, "runpod:a"]


def test_model_key_is_bare_for_vast() -> None:
    assert model_key("vast", "RTX 4090") == "RTX 4090"
    assert model_key("salad", "RTX 4090") == "salad:RTX 4090"


def test_canonical_names() -> None:
    assert canonical("runpod", "NVIDIA GeForce RTX 4090") == "RTX 4090"
    assert canonical("salad", "RTX 4090 (24 GB)") == "RTX 4090"
    assert canonical("salad", "RTX 4090 Laptop (16 GB)") == "RTX 4090 Laptop"
    assert canonical("salad", "RTX 4090 D (24 GB)") == "RTX 4090 D"
    # Vast spells it "RTX 4080S" (research/18-vast-fleet rates and preview data).
    assert canonical("runpod", "NVIDIA GeForce RTX 4080 SUPER") == "RTX 4080S"
    assert canonical("salad", "RTX 4080 SUPER (16 GB)") == "RTX 4080S"
    assert canonical("vast", "RTX 4080S") == "RTX 4080S"


def test_runpod_id_and_salad_matches() -> None:
    assert runpod_id("RTX 4090") == "NVIDIA GeForce RTX 4090"
    assert runpod_id("RTX 4080S") == "NVIDIA GeForce RTX 4080 SUPER"
    assert runpod_id("Titan Xp") is None
    assert salad_matches("RTX 4090", "RTX 4090 (24 GB)")
    assert not salad_matches("RTX 4090", "RTX 4090 Laptop (16 GB)")
    assert not salad_matches("RTX 4090", "RTX 4090 D (24 GB)")


def test_amd_and_buckets_are_not_cuda() -> None:
    assert is_cuda_gpu("salad", "AMD RX 7900 XTX (24GB)") is False
    assert is_cuda_gpu("salad", "Stable Diffusion Compatible") is False
    assert is_cuda_gpu("salad", "GTX 1070, 1080, 1080Ti (8 GB)") is False
    assert is_cuda_gpu("salad", "RTX 4090 (24 GB)") is True


def test_read_key_env_file_and_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for v in ("LABX_KEY", "LABX_KEY_FILE"):
        monkeypatch.delenv(v, raising=False)
    assert read_key("LABX_KEY") is None
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "k.txt").write_text("  from-file\n")
    monkeypatch.setenv("LABX_KEY_FILE", "~/k.txt")
    assert read_key("LABX_KEY") == "from-file"
    monkeypatch.setenv("LABX_KEY", "from-env")
    assert read_key("LABX_KEY") == "from-env"
    monkeypatch.delenv("LABX_KEY")
    monkeypatch.setenv("LABX_KEY_FILE", "~/missing.txt")
    with pytest.raises(KeyFileError):
        read_key("LABX_KEY")


def test_rent_result_offer_refused_is_the_adapters_verdict() -> None:
    assert RentResult(None, "x", refused=True, status=403).offer_refused is False
    assert RentResult(None, "x", refused=True, status=403, refuse_offer=True).offer_refused
    assert RentResult(None, "x", status=429).rate_limited


def test_vast_listing_error_is_a_listing_error() -> None:
    assert issubclass(VastListingError, ListingError)


def test_vast_offer_defaults_keep_pin_shape() -> None:
    offer = Offer(
        offer_id=5, machine_id=10_005, gpu_name="RTX 4090", num_gpus=1, dph_total=0.4,
        reliability=0.99, cpu_cores=16.0, compute_cap=890, cuda_max_good=12.8, disk_gb=100.0,
        inet_down_cost_per_gb=0.001, geolocation="US", dlperf=50.0,
    )
    got = canon_actions([Rent(offer=offer, slice_usd=0.25, reason="test")])
    assert got == (
        '[{"explore":false,"numbers":{},"offer":{"compute_cap":890,"cpu_cores":16.0,'
        '"cuda_max_good":12.8,"disk_gb":100.0,"dlperf":50.0,"dph_total":0.4,'
        '"geolocation":"US","gpu_name":"RTX 4090","inet_down_cost_per_gb":0.001,'
        '"inet_up_cost_per_gb":null,"machine_id":10005,"num_gpus":1,"offer_id":5,'
        '"reliability":0.99},"reason":"test","slice_usd":0.25,"type":"Rent"}]'
    )
