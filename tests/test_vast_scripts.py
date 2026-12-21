"""The read-only Vast scripts (``scripts/vast_supply_filters.py``, ``scripts/vast_boot_join.py``):
one attempt per request (an SDK retry would break the 2 s spacing), and an error's text never
printed (vastai-sdk puts ``api_key`` in the URL, which a requests error repeats)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import lab.backends.skypilot as skypilot_mod

SECRET = "SECRETKEY1234567890abcdef"
SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_script_{name}", SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _Http:
    retry = 3
    timeout = 120


class _Client:
    """Like vastai-sdk: a ``client`` with ``retry``/``timeout``; every search fails with the
    URL, key included, in its message."""

    def __init__(self) -> None:
        self.client = _Http()
        self.retries_seen: list[int] = []

    def search_offers(self, **kw: Any) -> Any:
        self.retries_seen.append(self.client.retry)
        raise RuntimeError(f"500 Server Error for url: https://console.vast.ai/api/v0/bundles/"
                           f"?api_key={SECRET}&q=x")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _Client:
    c = _Client()
    monkeypatch.setattr(skypilot_mod, "_get_vast_client", lambda: c)
    return c


def test_boot_join_makes_one_attempt_and_never_prints_the_error(
    tmp_path: Path, client: _Client, capsys: pytest.CaptureFixture[str],
) -> None:
    run = tmp_path / "runs" / "20261221-120000-abcdef"
    run.mkdir(parents=True)
    (run / "fleet_state.json").write_text(json.dumps({"machines": {"m01": {
        "provider": "vast", "host_id": 7, "rented_at": "2026-12-21T12:00:00+00:00",
        "ready_at": "2026-12-21T12:02:00+00:00", "gpu_name": "RTX 4090"}}}))
    rc = _load("vast_boot_join").main([str(tmp_path / "runs")])
    out = capsys.readouterr()
    assert rc != 0
    assert client.retries_seen == [1]
    assert SECRET not in out.out + out.err
    assert "RuntimeError" in out.err


def test_supply_filters_makes_one_attempt_per_query_and_never_prints_the_error(
    client: _Client, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load("vast_supply_filters")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    mod.main([])
    out = capsys.readouterr()
    assert client.retries_seen and set(client.retries_seen) == {1}
    assert SECRET not in out.out + out.err


def test_nothing_lists_the_account_through_the_sdks_show_instances() -> None:
    """Review round 2 (g): the SDK's ``show_instances`` raises on a stopped rental, so no module
    or script calls it -- only ``all_instance_rows``' fallback for a client without
    ``show_instances_v1``."""
    import re

    root = Path(__file__).resolve().parents[1]
    calls = re.compile(r"""(\.show_instances\(\)|call\(\s*["']show_instances["'])""")
    found = []
    for path in [*sorted((root / "src" / "lab").rglob("*.py")), *sorted(SCRIPTS.glob("*.py"))]:
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if calls.search(line):
                found.append(f"{path.relative_to(root)}:{n}")
    assert len(found) == 1 and found[0].startswith("src/lab/fleet/vast.py:"), found
